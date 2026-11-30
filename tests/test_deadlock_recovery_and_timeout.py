# -*- coding: utf-8 -*-
"""
死锁自愈、硬超时强杀与受控断点续跑单元测试
==============================================================================
覆盖验证以下核心稳定性防线：
1. 驱动层 CDP 不健康降级：截图/CDP 超时后跳过无超时的同步 GC 与 evaluate，防止主线程挂死；
2. Worker 截图超时逃逸：主截图超时且 Esc 解冻无效时升级为死锁冷重启，且不提前销毁外部看门狗；
3. ExplorerAgent 全程守护：Worker 开跑前落盘 inflight_objective.json、完成后清理，第 4 轮 CDP 不健康时跳过内存巡检；
4. 平台侧墙钟硬超时强杀：运行超 max_times + 宽限期必强杀收尾且绝不触发续跑；
5. 平台侧僵死熔断与受控 --resume-from 四把防死循环安全锁（陷阱跳过标记、次数封顶、预算扣减与关闭 reset_memory、极速崩溃不续跑）。

运行方式：
    .venv/Scripts/python.exe -m pytest tests/test_deadlock_recovery_and_timeout.py -v
"""

import datetime
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

PROJECT_ROOT = Path(__file__).parent.parent.resolve()
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.browser.driver import ElectronDriver
from core.explorer_agent.agent import ExplorerAgent
from core.explorer_agent.watchdog import StepWatchdog
from core.explorer_agent.worker import ExplorerWorker
from server.database import Base
from server.models import TaskQueueItem, TaskRun
from server.task_manager import TaskManager


@pytest.fixture()
def isolated_db(tmp_path):
    """隔离的 SQLite 临时测试库，绝不触碰生产库。"""
    db_file = tmp_path / "test_deadlock_tm.db"
    engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False},
    )
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    yield TestingSessionLocal
    engine.dispose()


def _make_task_manager(monkeypatch) -> TaskManager:
    monkeypatch.setattr(TaskManager, "start_queue_worker", lambda self: None)
    tm = TaskManager()
    return tm


class _FakeProc:
    def __init__(self, pid: int = 99999):
        self.pid = pid
        self._rc = None

    def poll(self):
        return self._rc


def test_driver_cdp_unhealthy_skips_blocking_cdp_calls(monkeypatch):
    """CDP 标记为超时不健康时，collect_garbage_cdp 与 get_memory_metrics 必须直接降级跳过同步 CDP 调用。"""
    driver = ElectronDriver.__new__(ElectronDriver)
    driver._cdp_disconnected = False
    driver._cdp_unhealthy = False
    driver._last_cdp_timeout_ts = 0.0
    driver._cdp_unhealthy_reason = ""
    driver._last_renderer_metrics = {"js_heap_used_mb": 42.5, "dom_nodes": 321}
    driver.current_page_scope = "home"

    called = {"cdp": False, "eval": False}

    class _FakeContext:
        def new_cdp_session(self, _page):
            called["cdp"] = True
            raise AssertionError("不健康状态下严禁发起无超时 CDP 会话！")

    class _FakePage:
        context = _FakeContext()

        def is_closed(self):
            return False

        def evaluate(self, _script):
            called["eval"] = True
            raise AssertionError("不健康状态下严禁发起无超时 page.evaluate！")

    driver.page = _FakePage()
    driver.mark_cdp_timeout("Page.screenshot Timeout 30000ms exceeded")

    assert driver.is_cdp_unhealthy() is True
    assert driver.collect_garbage_cdp() is False

    snap = driver.get_memory_metrics(label="planner_round_4", trigger_gc=True)
    assert snap["js_heap_used_mb"] == 42.5
    assert snap["dom_nodes"] == 321
    assert called == {"cdp": False, "eval": False}

    driver.clear_cdp_timeout()
    assert driver.is_cdp_unhealthy() is False


def test_worker_screenshot_timeout_escalates_to_deadlock_and_restarts(tmp_path, monkeypatch):
    """Worker 截图超时且 Esc 补救无效时，必须升级为死锁逃逸、执行冷重启且不销毁外部 watchdog。"""
    restarted = {"count": 0}
    cdp_marked = {"count": 0}

    class _TimeoutDriver:
        def capture_screenshot_base64(self, _path):
            raise RuntimeError("Page.screenshot: Timeout 30000ms exceeded.")

        def mark_cdp_timeout(self, _reason=""):
            cdp_marked["count"] += 1

        def restart_app(self):
            restarted["count"] += 1

    # 跳过真实 pyautogui / 原生弹窗调用，加速测试
    monkeypatch.setattr("time.sleep", lambda _s: None)

    worker = ExplorerWorker(
        driver=_TimeoutDriver(),
        vision=SimpleNamespace(),
        bug_reporter=SimpleNamespace(),
        explore_dir=tmp_path,
        log_dir=tmp_path,
        checkpoint_dir=tmp_path,
        run_id="test_run_01",
    )

    external_watchdog = StepWatchdog(timeout_sec=300.0, driver=None)
    external_watchdog.start()
    try:
        res = worker.run_sub_task(
            sub_objective="进入【首页】下的【资料管理】",
            budget=5,
            context="",
            global_history=[],
            page_tree={},
            watchdog=external_watchdog,
        )
        assert res["stuck_deadlock"] is True
        assert "截图超时" in res["deadlock_reason"]
        assert cdp_marked["count"] >= 1
        assert restarted["count"] == 1
        # 外部传入的看门狗生命周期由调用方掌管，Worker 绝不能提前 stop
        assert external_watchdog._running is True
    finally:
        external_watchdog.stop()


def test_agent_inflight_objective_and_skips_unhealthy_memory_probe(tmp_path):
    """验证 ExplorerAgent 在 Worker 执行前写入 inflight 占位符、完成后清理，且第 4 轮 CDP 不健康时跳过内存巡检。"""
    mem_check_called = {"count": 0}
    inflight_seen_during_worker = {}

    class _FakeDriver:
        def record_memory_snapshot(self, **_kwargs):
            return {}

        def is_cdp_unhealthy(self):
            return True

        def check_memory_leak(self, **_kwargs):
            mem_check_called["count"] += 1
            return True, "ok", {}

    agent = ExplorerAgent.__new__(ExplorerAgent)
    agent.driver = _FakeDriver()
    agent.vision = SimpleNamespace()
    agent.bug_reporter = SimpleNamespace()
    agent.run_id = "test_run_agent"
    agent.explore_dir = tmp_path
    agent.checkpoint_dir = tmp_path / "checkpoint"
    agent.checkpoint_dir.mkdir(parents=True, exist_ok=True)
    agent.page_tree = {}
    agent.container_stack = []
    agent.is_panel_hidden = False
    agent.mailing_dialog_open = False
    agent.last_l2_route = None
    agent.current_path = []
    agent.active_tab = None

    rounds = {"n": 0}

    class _FakePlanner:
        consecutive_failures = 0

        def plan_next_task(self, **_kwargs):
            rounds["n"] += 1
            if rounds["n"] <= 4:
                return {"early_stop": False, "sub_objective": f"子目标_{rounds['n']}", "budget": 1}
            return {"early_stop": True, "sub_objective": "探索完成", "budget": 0}

    class _FakeWorker:
        def run_sub_task(self, **kwargs):
            inflight_path = agent.checkpoint_dir / "inflight_objective.json"
            inflight_seen_during_worker[rounds["n"]] = json.loads(inflight_path.read_text(encoding="utf-8"))
            assert kwargs.get("watchdog") is not None
            return {
                "steps_used": 1,
                "trajectory": [],
                "container_stack": [],
                "is_panel_hidden": False,
                "mailing_dialog_open": False,
                "last_l2_route": None,
                "active_tab": None,
            }

    agent.planner = _FakePlanner()
    agent.worker = _FakeWorker()
    agent._finish_exploration = lambda *args, **kwargs: None

    stats = agent.start_exploration(objective="测试", max_steps=10, max_time_mins=60)
    assert stats["planner_steps"] == 5
    assert inflight_seen_during_worker[4]["sub_objective"] == "子目标_4"
    # 正常完成后占位文件已清理
    assert not (agent.checkpoint_dir / "inflight_objective.json").exists()
    # 第 4 轮因 driver.is_cdp_unhealthy() 为真，必须跳过 check_memory_leak
    assert mem_check_called["count"] == 0


def test_task_manager_hard_timeout_kills_without_resume(isolated_db, monkeypatch):
    """墙钟硬超时强杀后必须终止任务、标记失败，且绝不触发断点续跑。"""
    tm = _make_task_manager(monkeypatch)
    db = isolated_db()
    try:
        task_id = "task_hard_timeout_001"
        db.add(TaskRun(
            id=task_id,
            name="寨湾晚间测试",
            app_name="zhaiwan",
            mode="explore",
            status="running",
            max_steps=2000,
            max_times=60,
            reset_memory=True,
            start_time=datetime.datetime.now() - datetime.timedelta(minutes=70),
        ))
        db.commit()

        stopped_calls = []
        monkeypatch.setattr(
            tm,
            "stop_task",
            lambda tid, reason=None, final_status="stopped", queue_status="canceled": (
                stopped_calls.append((tid, reason, final_status, queue_status)) or True
            ),
        )
        monkeypatch.setattr(tm, "_clean_host_processes_for_app", lambda _app: None)

        now_mono = 10000.0
        now_wall = 1700000000.0
        tm.active_processes[task_id] = _FakeProc()
        tm._task_runtime_meta[task_id] = {
            "started_mono": now_mono - 4000.0,        # 已运行 66.7 分钟 (> 60m + 5m)
            "started_wall": now_wall - 4000.0,
            "last_activity_mono": now_mono - 10.0,    # 刚有日志，未僵死
            "max_times": 60,
            "root_deadline_wall": now_wall - 400.0,   # 已超过截止时间 + 300s 宽限
            "auto_resume_depth": 0,
            "origin_max_steps": 2000,
            "origin_task_name": "寨湾晚间测试",
            "app_name": "zhaiwan",
            "mode": "explore",
            "tour": False,
            "terminating": False,
        }

        actions = tm._check_active_tasks_health(db, now_mono=now_mono, now_wall=now_wall)
        assert len(actions) == 1
        assert actions[0]["action"] == "hard_timeout"
        assert actions[0]["resumed_task_id"] is None
        assert len(stopped_calls) == 1
        assert stopped_calls[0][2] == "failed"
        assert "墙钟硬超时" in stopped_calls[0][1]
        # 绝不创建续跑任务
        assert db.query(TaskRun).count() == 1
    finally:
        db.close()


def test_task_manager_stall_guard_injects_trap_and_auto_resumes_with_locks(isolated_db, tmp_path, monkeypatch):
    """验证僵死熔断及 4 把防死循环安全锁：陷阱写入、次数封顶、预算扣减+关闭reset_memory、极速崩溃不续跑。"""
    tm = _make_task_manager(monkeypatch)
    db = isolated_db()
    try:
        # 准备模拟运行目录及 inflight_objective.json
        rel_dir = "zhaiwan/2026-11/explore_20261129_183007"
        fake_runs_root = tmp_path / "reports" / "runs" / rel_dir
        chk_dir = fake_runs_root / "checkpoint"
        chk_dir.mkdir(parents=True, exist_ok=True)
        (chk_dir / "global_history.json").write_text(
            json.dumps(["执行子目标: '矿山简介' (完成)"], ensure_ascii=False),
            encoding="utf-8",
        )
        (chk_dir / "inflight_objective.json").write_text(
            json.dumps({"sub_objective": "进入【首页】下的【资料管理】并点击下载", "planner_step": 4, "steps_taken": 21}, ensure_ascii=False),
            encoding="utf-8",
        )

        monkeypatch.setattr("server.task_manager.PROJECT_ROOT", tmp_path)
        monkeypatch.setattr(tm, "stop_task", lambda *_args, **_kwargs: True)
        monkeypatch.setattr(tm, "_clean_host_processes_for_app", lambda _app: None)

        task_id = "task_stalled_001"
        db.add(TaskRun(
            id=task_id,
            name="【寨湾】晚间全量测试",
            app_name="zhaiwan",
            mode="explore",
            status="running",
            macro_objective="全量巡检",
            max_steps=2000,
            max_times=900,
            reset_memory=True,
            ignore_errors=True,
            run_dir=rel_dir,
            total_steps=22,
            start_time=datetime.datetime.now() - datetime.timedelta(minutes=30),
        ))
        db.commit()

        now_mono = 20000.0
        now_wall = 1700000000.0
        tm.active_processes[task_id] = _FakeProc()
        tm.current_steps[task_id] = 22
        tm._task_runtime_meta[task_id] = {
            "started_mono": now_mono - 1800.0,        # 已存活 30 分钟 (> 3 分钟)
            "started_wall": now_wall - 1800.0,
            "last_activity_mono": now_mono - 1300.0,  # 超过 20 分钟 (1200s) 无输出
            "max_times": 900,
            "root_deadline_wall": now_wall + 870 * 60.0,
            "auto_resume_depth": 0,
            "origin_max_steps": 2000,
            "origin_task_name": "【寨湾】晚间全量测试",
            "app_name": "zhaiwan",
            "mode": "explore",
            "tour": False,
            "terminating": False,
        }

        actions = tm._check_active_tasks_health(db, now_mono=now_mono, now_wall=now_wall)
        assert len(actions) == 1
        assert actions[0]["action"] == "stalled"
        resumed_id = actions[0]["resumed_task_id"]
        assert resumed_id is not None

        # 锁 1 验证：inflight_objective 已被写入 global_history.json 标记跳过并清理占位文件
        assert not (chk_dir / "inflight_objective.json").exists()
        updated_hist = json.loads((chk_dir / "global_history.json").read_text(encoding="utf-8"))
        assert len(updated_hist) == 2
        assert "资料管理" in updated_hist[-1] and "死锁陷阱跳过" in updated_hist[-1]

        # 锁 3 验证：续跑任务强制关闭 reset_memory、扣减剩余时间与步数、高优先级入队
        resumed_task = db.query(TaskRun).filter(TaskRun.id == resumed_id).first()
        assert resumed_task is not None
        assert resumed_task.resume_from == rel_dir
        assert bool(resumed_task.reset_memory) is False
        assert resumed_task.max_times == 870
        assert resumed_task.max_steps == 1978
        assert resumed_task.trigger_type == "auto_resume"
        assert tm._pending_resume_chain_meta[resumed_id]["auto_resume_depth"] == 1

        q_item = db.query(TaskQueueItem).filter(TaskQueueItem.task_id == resumed_id).first()
        assert q_item is not None and q_item.priority == 0 and q_item.status == "pending"

        # 锁 2 验证：达到续跑次数上限 (depth=2 >= 2) 后绝不再续跑
        res_limit = tm._maybe_schedule_auto_resume(
            db=db,
            task_id=task_id,
            meta={**tm._task_runtime_meta[task_id], "auto_resume_depth": 2},
            now_wall=now_wall,
            stall_minutes=21.0,
            max_resume_retries=2,
        )
        assert res_limit is None

        # 锁 4 验证：存活不足 3 分钟 (120s < 180s) 判定环境/启动级故障，绝不续跑
        res_fast_crash = tm._maybe_schedule_auto_resume(
            db=db,
            task_id=task_id,
            meta={**tm._task_runtime_meta[task_id], "started_wall": now_wall - 120.0},
            now_wall=now_wall,
            stall_minutes=21.0,
            max_resume_retries=2,
        )
        assert res_fast_crash is None
    finally:
        db.close()
