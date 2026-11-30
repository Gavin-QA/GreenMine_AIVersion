"""
=============================================================================
Electron Vision AI - 巡检任务生命周期进程树管理与串行队列调度器 (TaskManager)
=============================================================================
本模块作为平台底层进程控制中枢，负责：
1. 异步拉起 Python CLI 巡检子进程树，并深度接管其 stdout/stderr 实时流；
2. 实时解析控制台步数正则，精准回填任务当前执行步数与进度；
3. 原生支持 WebSocket 终端流广播分发，提供实时行级推流；
4. 优雅停机：向 Electron 应用广播原生 WM_CLOSE，并递归优雅终止孤儿进程树；
5. 串行独占队列调度：基于后台守护线程，支持多任务按优先级与预约时间自动轮流拉起。
"""

import asyncio
import datetime
import json
import logging
import os
import re
import subprocess
import sys
import threading
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Set
import psutil

import time
from .database import SessionLocal
from .models import TaskRun, TaskQueueItem

logger = logging.getLogger("server.task_manager")
PROJECT_ROOT = Path(__file__).resolve().parent.parent

# 正则表达式识别控制台中的当前步数
RE_WORKER_STEP = re.compile(r"\(Global:\s*(\d+)/")
RE_RUNNER_STEP = re.compile(r"\[Step\s*(\d+)/")
RE_STEP_TAG = re.compile(r"explore_step_(\d+)")


class TaskManager:
    """自动化巡检进程中枢调度器 (管理任务生命周期、日志流与当前步数探针)"""

    def __init__(self):
        self.active_processes: Dict[str, subprocess.Popen] = {}
        self.log_buffers: Dict[str, List[str]] = {}
        self.current_steps: Dict[str, int] = {}
        self.websocket_subscribers: Dict[str, Set[asyncio.Queue]] = {}
        self._task_runtime_meta: Dict[str, Dict[str, Any]] = {}
        self._pending_resume_chain_meta: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._queue_worker_thread: Optional[threading.Thread] = None
        self._stop_queue_event = threading.Event()
        self.start_queue_worker()

    def get_current_step(self, task_id: str) -> Optional[int]:
        """获取任务当前正在执行的步数"""
        with self._lock:
            return self.current_steps.get(task_id)

    def is_running(self, task_id: str) -> bool:
        """检查指定任务是否仍有活跃进程正在执行"""
        with self._lock:
            if task_id in self.active_processes:
                proc = self.active_processes[task_id]
                return proc.poll() is None
            return False

    def start_task(self, task_id: str) -> bool:
        """从数据库拉取任务定义并拉起执行子进程与伴生性能采样引擎"""
        with self._lock:
            if task_id in self.active_processes:
                proc = self.active_processes[task_id]
                if proc.poll() is None:
                    logger.warning(f"任务 [{task_id}] 已在运行中 (PID: {proc.pid})")
                    return False

        db = SessionLocal()
        task: Optional[TaskRun] = None
        try:
            task = db.query(TaskRun).filter(TaskRun.id == task_id).first()
            if not task:
                logger.error(f"未找到任务记录: {task_id}")
                return False

            # 组装 CLI 命令行参数
            python_exe = sys.executable
            cmd = [python_exe, "main.py"]

            if task.mode == "explore":
                if getattr(task, "tour", False):
                    cmd.append("--tour")
                    if task.macro_objective:
                        cmd.extend(["--explore", task.macro_objective])
                else:
                    cmd.extend(["--explore", task.macro_objective or "全量自主探索"])
                cmd.extend(["--max-steps", str(task.max_steps)])
                cmd.extend(["--max-times", str(task.max_times)])
                if task.reset_memory:
                    cmd.append("--reset-memory")
                if task.ignore_errors:
                    cmd.append("--ignore-errors")
                if task.explore_context:
                    cmd.extend(["--explore-context", task.explore_context])
                if getattr(task, "resume_from", None):
                    cmd.extend(["--resume-from", task.resume_from])
                if getattr(task, "reexplore", None):
                    cmd.extend(["--reexplore", task.reexplore])
                if getattr(task, "start_delay", None) is not None:
                    cmd.extend(["--start-delay", str(task.start_delay)])
                if getattr(task, "wait_ready", None):
                    cmd.extend(["--wait-ready", task.wait_ready])
                    if getattr(task, "wait_timeout", None) is not None:
                        cmd.extend(["--wait-timeout", str(task.wait_timeout)])
                if getattr(task, "ignore_env_check", False):
                    cmd.append("--ignore-env-check")

            elif task.mode in ("smoke", "tour"):
                # 全量二级业务菜单极速冒烟巡检
                cmd.append("--tour")
                if task.macro_objective:
                    cmd.extend(["--explore", task.macro_objective])
                if getattr(task, "max_times", None):
                    cmd.extend(["--max-times", str(task.max_times)])
                if task.ignore_errors:
                    cmd.append("--ignore-errors")
                if task.explore_context:
                    cmd.extend(["--explore-context", task.explore_context])
                if getattr(task, "start_delay", None) is not None:
                    cmd.extend(["--start-delay", str(task.start_delay)])
                if getattr(task, "ignore_env_check", False):
                    cmd.append("--ignore-env-check")

            elif task.mode == "case":
                if task.case_path:
                    cmd.extend(["--case", task.case_path])
                else:
                    cmd.append("--all")
                if task.ignore_errors:
                    cmd.append("--ignore-errors")
                if getattr(task, "start_delay", None) is not None:
                    cmd.extend(["--start-delay", str(task.start_delay)])
                if getattr(task, "wait_ready", None):
                    cmd.extend(["--wait-ready", task.wait_ready])
                    if getattr(task, "wait_timeout", None) is not None:
                        cmd.extend(["--wait-timeout", str(task.wait_timeout)])
                if getattr(task, "ignore_env_check", False):
                    cmd.append("--ignore-env-check")

            elif task.mode == "all":
                cmd.append("--all")
                if task.ignore_errors:
                    cmd.append("--ignore-errors")

            logger.info(f"🚀 拉起任务子进程 [{task_id}]: {' '.join(cmd)}")

            # 启动子进程，重定向标准输出和错误流
            env = os.environ.copy()
            env["PYTHONUNBUFFERED"] = "1"
            env.pop("ELECTRON_RUN_AS_NODE", None)
            if task.app_name:
                env["ACTIVE_APP"] = task.app_name
                env["VISION_ACTIVE_APP"] = task.app_name
            env["VISION_TRIGGER_TYPE"] = getattr(task, "trigger_type", None) or "manual"
            if getattr(task, "name", None):
                env["VISION_TASK_NAME"] = task.name

            process = subprocess.Popen(
                cmd,
                cwd=str(PROJECT_ROOT),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1
            )

            # 更新任务数据库状态
            task.status = "running"
            task.pid = process.pid
            task.start_time = datetime.datetime.now()
            db.commit()

            now_mono = time.monotonic()
            now_wall = time.time()
            max_times_val = int(getattr(task, "max_times", 0) or 0)
            with self._lock:
                self.active_processes[task_id] = process
                self.log_buffers[task_id] = []
                self.current_steps[task_id] = 0
                inherited = self._pending_resume_chain_meta.pop(task_id, None) or {}
                root_deadline_wall = inherited.get("root_deadline_wall")
                if not root_deadline_wall and max_times_val > 0:
                    root_deadline_wall = now_wall + max_times_val * 60.0
                self._task_runtime_meta[task_id] = {
                    "started_mono": now_mono,
                    "started_wall": now_wall,
                    "last_activity_mono": now_mono,
                    "max_times": max_times_val,
                    "root_deadline_wall": root_deadline_wall,
                    "auto_resume_depth": int(inherited.get("auto_resume_depth", 0)),
                    "origin_max_steps": int(inherited.get("origin_max_steps") or getattr(task, "max_steps", 2000) or 2000),
                    "origin_task_name": inherited.get("origin_task_name") or (task.name or task_id),
                    "app_name": task.app_name,
                    "mode": task.mode,
                    "tour": bool(getattr(task, "tour", False)),
                    "terminating": False,
                }

            # 启动独立线程异步读取子进程日志流
            t = threading.Thread(
                target=self._log_monitor_worker,
                args=(task_id, process),
                daemon=True
            )
            t.start()

            # 自动挂载拉起全景性能监控探针 (UE + Chrome + CDP + GPU)
            try:
                from .performance_monitor import performance_monitor
                performance_monitor.start_monitoring(task_id, app_name=task.app_name, interval_sec=5.0)
            except Exception as e_perf:
                logger.warning(f"挂载性能监控探针失败 (不影响任务主干): {e_perf}")

            return True

        except Exception as e:
            logger.error(f"拉起任务 [{task_id}] 异常: {e}")
            if task:
                task.status = "failed"
                task.error_message = str(e)
                db.commit()
            return False
        finally:
            db.close()

    def _log_monitor_worker(self, task_id: str, process: subprocess.Popen):
        """异步消费并存储子进程日志输出，实时提取当前执行步骤"""
        logger.info(f"📖 日志监听线程启动 [{task_id}], PID: {process.pid}")
        try:
            for line in iter(process.stdout.readline, ""):
                if not line:
                    break
                line_str = line.rstrip()
                with self._lock:
                    meta = self._task_runtime_meta.get(task_id)
                    if meta is not None:
                        meta["last_activity_mono"] = time.monotonic()
                    buf = self.log_buffers.setdefault(task_id, [])
                    buf.append(line_str)
                    if len(buf) > 3000:
                        self.log_buffers[task_id] = buf[-3000:]

                    # 探测日志里的步数标记
                    m1 = RE_WORKER_STEP.search(line_str)
                    m2 = RE_RUNNER_STEP.search(line_str)
                    m3 = RE_STEP_TAG.search(line_str)
                    if m1:
                        self.current_steps[task_id] = int(m1.group(1))
                    elif m2:
                        self.current_steps[task_id] = int(m2.group(1))
                    elif m3:
                        self.current_steps[task_id] = int(m3.group(1))

                # 广播给该任务的 WebSocket 订阅队列
                self._broadcast_log(task_id, line_str)

        except Exception as e:
            logger.debug(f"读取任务 [{task_id}] 日志流中断: {e}")
        finally:
            process.stdout.close()
            exit_code = process.wait()
            logger.info(f"🏁 任务进程已退出 [{task_id}], Exit Code: {exit_code}")
            
            # 停止关联的后台性能采样引擎
            try:
                from .performance_monitor import performance_monitor
                performance_monitor.stop_monitoring(task_id)
            except Exception:
                pass

            self._finalize_task_run(task_id, exit_code)

    def _finalize_task_run(self, task_id: str, exit_code: int):
        """任务结束后的终态收尾与数据同步"""
        finalize_started = time.monotonic()
        logger.info("[TaskFinalize] 开始任务收尾 task_id=%s exit_code=%s", task_id, exit_code)
        db = SessionLocal()
        try:
            task: Optional[TaskRun] = db.query(TaskRun).filter(TaskRun.id == task_id).first()
            if task:
                task.exit_code = exit_code
                task.end_time = datetime.datetime.now()
                if task.start_time:
                    delta = task.end_time - task.start_time
                    sec = int(delta.total_seconds())
                    h = sec // 3600
                    m = (sec % 3600) // 60
                    s = sec % 60
                    task.duration = f"{h}h {m}m {s}s" if h > 0 else f"{m}m {s}s"

                if task.status != "stopped":
                    task.status = "completed" if exit_code == 0 else "failed"

                if exit_code != 0 and not task.error_message:
                    with self._lock:
                        buf = self.log_buffers.get(task_id, [])
                    err_lines = []
                    for l in reversed(buf[-50:]):
                        err_lines.append(l)
                        if "Traceback" in l:
                            break
                    if err_lines:
                        err_lines.reverse()
                        task.error_message = "\n".join(err_lines[-10:])
                    else:
                        task.error_message = f"Process exited with non-zero code {exit_code}"

                # 从磁盘运行目录 (summary.json / 运行日志) 回填产物指标，不依赖任何 HTML 或 runs_data.js
                self._enrich_task_metrics_from_runs(task, db=db)
                db.commit()

                # RPA 执行器生命周期联动：同步更新队列项状态
                self._update_queue_item_on_task_finish(db, task_id, task.status, task.error_message)
                logger.info(
                    "[TaskFinalize] 任务收尾完成 task_id=%s status=%s run_dir=%s steps=%s elapsed=%.2fs",
                    task_id,
                    task.status,
                    task.run_dir,
                    task.total_steps,
                    time.monotonic() - finalize_started,
                )
            else:
                logger.warning("[TaskFinalize] 找不到任务数据库记录 task_id=%s", task_id)

        except Exception as e:
            logger.exception("[TaskFinalize] 任务收尾异常 task_id=%s error=%s", task_id, e)
        finally:
            with self._lock:
                self.active_processes.pop(task_id, None)
                self._task_runtime_meta.pop(task_id, None)
            db.close()

    def _enrich_task_metrics_from_runs(self, task: TaskRun, db=None):
        """从对应应用的专属运行目录 (summary.json / 运行日志) 中精准同步统计指标，不依赖 HTML 或 runs_data.js"""
        try:
            target_app = (task.app_name or "").lower()
            matched_run = self._find_run_on_disk(target_app, task.start_time)

            if not matched_run:
                logger.info(f"任务 [{task.id}] 未找到属于该任务的独立运行目录，不覆写运行指标")
                return

            kpi = matched_run.get("kpi", {})
            task.total_steps = kpi.get("total_steps", 0)
            task.planner_phases = kpi.get("planner_phases", 0)
            task.coverage_rate = float(kpi.get("page_coverage_rate", 0.0))
            task.bugs_count = kpi.get("bugs_count", 0)
            task.apis_count = kpi.get("apis_count", 0)
            task.yaml_steps_count = kpi.get("yaml_steps_count", 0)
            task.run_dir = matched_run.get("rel_path")

            # report.html 未生成时 report_url 必须保持为 None，绝不写入不存在的报告地址
            task.report_url = matched_run.get("report_url")

            # 持久化结构化步骤 (StepRecord) 与证据元数据索引 (EvidenceRecord)
            if db is not None and matched_run.get("target_dir"):
                try:
                    from utils.evidence_index import persist_run_steps, index_run_evidences
                    steps_data = matched_run.get("steps") or []
                    if steps_data:
                        persist_run_steps(db, task.id, steps_data)
                    index_run_evidences(db, task.id, matched_run["target_dir"])
                except Exception as e_idx:
                    logger.debug(f"持久化步骤或证据索引异常 (非致命): {e_idx}")

            logger.info(f"✅ 成功为任务 [{task.id}] 精准挂载产物: {task.run_dir} (report_url={task.report_url})")
        except Exception as e:
            logger.debug(f"回填运行产物数据异常: {e}")

    def _find_run_on_disk(self, app_name: str, task_start: Optional[datetime.datetime]) -> Optional[Dict[str, Any]]:
        """直接扫描磁盘产物目录，优先读取 summary.json，缺失时解析运行日志补齐 summary.json（绝不自动生成 HTML）"""
        import json
        if not app_name:
            return None
        app_runs_dir = PROJECT_ROOT / "reports" / "runs" / app_name
        if not app_runs_dir.exists():
            return None

        candidates = []
        for prefix in ("explore_*", "smoke_*", "yaml_*"):
            for p in app_runs_dir.rglob(prefix):
                if p.is_dir():
                    candidates.append(p)

        if not candidates:
            return None

        # 按修改时间倒序排列
        candidates.sort(key=lambda d: d.stat().st_mtime, reverse=True)

        target_dir = None
        if task_start:
            for cand in candidates:
                name = cand.name
                parts = name.split("_")
                if len(parts) >= 3:
                    try:
                        dir_dt = datetime.datetime.strptime(f"{parts[1]}_{parts[2][:6]}", "%Y%m%d_%H%M%S")
                        if abs((dir_dt - task_start).total_seconds()) <= 600:  # 10分钟容差
                            target_dir = cand
                            break
                    except Exception:
                        pass
        if not target_dir and candidates:
            target_dir = candidates[0]

        if not target_dir:
            return None

        report_file = target_dir / "report.html"
        summary_file = target_dir / "summary.json"
        rel_path = str(target_dir.resolve().relative_to((PROJECT_ROOT / "reports" / "runs").resolve())).replace("\\", "/")
        report_url = f"/reports/runs/{rel_path}/report.html" if report_file.exists() else None

        kpi: Dict[str, Any] = {}
        steps_list: List[Dict[str, Any]] = []

        # 1. 优先读取结构化 summary.json
        if summary_file.exists():
            try:
                sum_data = json.loads(summary_file.read_text(encoding="utf-8"))
                kpi = {
                    "total_steps": sum_data.get("total_steps", 0),
                    "planner_phases": sum_data.get("planner_phases", 0),
                    "page_coverage_rate": sum_data.get("page_coverage_rate", 0.0),
                    "bugs_count": sum_data.get("bugs_count", 0),
                    "apis_count": sum_data.get("apis_count", 0),
                    "yaml_steps_count": sum_data.get("yaml_steps_count", 0),
                }
            except Exception:
                kpi = {}

        # 2. 若需完整步骤用于 StepRecord 或 summary.json 缺失/不完整，从日志与产物直接解析（不生成 HTML）
        try:
            from utils.report_generator import ReportGenerator
            reporter = ReportGenerator(target_dir)
            data = reporter.parse_run_data()
            steps_list = data.get("steps", [])
            if not kpi or (kpi.get("total_steps", 0) == 0 and len(steps_list) > 0):
                kpi = data.get("kpi", {})
                reporter.export_summary_json(status="completed", data=data)
        except Exception as e_parse:
            logger.debug(f"解析运行目录日志异常 ({target_dir.name}): {e_parse}")

        return {
            "app": app_name,
            "rel_path": rel_path,
            "report_url": report_url,
            "kpi": kpi,
            "steps": steps_list,
            "target_dir": target_dir,
        }

    def stop_task(
        self,
        task_id: str,
        reason: Optional[str] = None,
        final_status: str = "stopped",
        queue_status: str = "canceled",
    ) -> bool:
        """优雅终止执行中的任务并停止性能监控守护进程"""
        # 1. 率先停止性能采集守护
        try:
            from .performance_monitor import performance_monitor
            performance_monitor.stop_monitoring(task_id)
        except Exception:
            pass

        proc = None
        with self._lock:
            proc = self.active_processes.get(task_id)

        if not proc or proc.poll() is not None:
            logger.warning(f"任务 [{task_id}] 进程未在运行或已退出，同步数据库状态为终止终态")
            db = SessionLocal()
            try:
                task = db.query(TaskRun).filter(TaskRun.id == task_id).first()
                if task and task.status == "running":
                    task.status = final_status
                    task.end_time = datetime.datetime.now()
                    if reason:
                        task.error_message = reason
                    db.commit()
                self._update_queue_item_on_task_finish(
                    db,
                    task_id,
                    final_status if final_status != "stopped" else "stopped",
                    reason or "用户手动终止任务 (检测到进程已退出)",
                )
            finally:
                db.close()
            with self._lock:
                self.active_processes.pop(task_id, None)
                self._task_runtime_meta.pop(task_id, None)
            return True

        logger.info(f"🛑 正在优雅停止任务 [{task_id}] (PID: {proc.pid})... {f'原因: {reason}' if reason else ''}")

        # 2. 尝试使用 electron_launcher 广播 WM_CLOSE 原生退出信号
        try:
            from utils.electron_launcher import ElectronLauncher
            ElectronLauncher.dismiss_native_dialogs(proc.pid)
        except Exception:
            pass

        # 3. 通过 psutil 优雅终止整个进程树
        try:
            parent = psutil.Process(proc.pid)
            children = parent.children(recursive=True)
            for child in children:
                try:
                    child.terminate()
                except Exception:
                    pass
            parent.terminate()

            # 等待最多 5 秒
            gone, alive = psutil.wait_procs([parent] + children, timeout=5)
            for p in alive:
                try:
                    p.kill()
                except Exception:
                    pass

            db = SessionLocal()
            try:
                task = db.query(TaskRun).filter(TaskRun.id == task_id).first()
                if task:
                    task.status = final_status
                    task.end_time = datetime.datetime.now()
                    if reason:
                        task.error_message = reason
                    db.commit()
                    self._update_queue_item_on_task_finish(
                        db,
                        task_id,
                        queue_status,
                        reason or "用户手动终止任务",
                    )
            finally:
                db.close()

            with self._lock:
                self.active_processes.pop(task_id, None)
                self._task_runtime_meta.pop(task_id, None)

            logger.info(f"✅ 任务 [{task_id}] 进程树已完全停止")
            return True

        except Exception as e:
            logger.error(f"停止任务 [{task_id}] 进程异常: {e}")
            return False

    def get_logs(self, task_id: str, tail: int = 200) -> List[str]:
        """获取任务当前的内存日志切片；若为服务重启后或磁盘热同步的历史任务，则自动从运行目录 .log 文件兜底读取"""
        with self._lock:
            buf = self.log_buffers.get(task_id, [])
            if buf:
                return buf[-tail:] if tail > 0 else list(buf)

        # 内存缓冲为空时，兜底读取磁盘运行目录下的日志文件
        db = SessionLocal()
        try:
            task = db.query(TaskRun).filter(TaskRun.id == task_id).first()
            if not task or not task.run_dir:
                return []
            run_path = PROJECT_ROOT / "reports" / "runs" / task.run_dir
            if not run_path.is_dir():
                return []
            log_candidates = list(run_path.glob("*.log"))
            if not log_candidates:
                return []

            preferred = None
            for name in ("explorer.log", "smoke_tour.log"):
                cand = run_path / name
                if cand.is_file() and cand.stat().st_size > 0:
                    preferred = cand
                    break
            if not preferred:
                preferred = max(log_candidates, key=lambda p: p.stat().st_size)

            lines = preferred.read_text(encoding="utf-8", errors="replace").splitlines()
            return lines[-tail:] if tail > 0 else lines
        except Exception as e:
            logger.debug(f"[TaskManager] 兜底读取任务 [{task_id}] 磁盘日志失败: {e}")
            return []
        finally:
            db.close()

    def subscribe_logs(self, task_id: str) -> asyncio.Queue:
        """创建针对特定任务的 WebSocket 日志广播通道"""
        queue = asyncio.Queue()
        with self._lock:
            subs = self.websocket_subscribers.setdefault(task_id, set())
            subs.add(queue)
        return queue

    def unsubscribe_logs(self, task_id: str, queue: asyncio.Queue):
        """移除 WebSocket 订阅"""
        with self._lock:
            subs = self.websocket_subscribers.get(task_id)
            if subs:
                subs.discard(queue)
                if not subs:
                    self.websocket_subscribers.pop(task_id, None)

    def _broadcast_log(self, task_id: str, line: str):
        """非阻塞广播日志"""
        with self._lock:
            subs = list(self.websocket_subscribers.get(task_id, []))
        for q in subs:
            try:
                q.put_nowait(line)
            except Exception:
                pass

    # =========================================================================
    # RPA 执行器：串行队列调度器 (Queue Worker & Environment Cleaner)
    # =========================================================================

    def start_queue_worker(self):
        """启动队列消费守护线程"""
        if self._queue_worker_thread and self._queue_worker_thread.is_alive():
            return
        self._stop_queue_event.clear()
        self._queue_worker_thread = threading.Thread(
            target=self._queue_worker_loop,
            daemon=True,
            name="task_queue_executor"
        )
        self._queue_worker_thread.start()
        logger.info("🤖 [QueueExecutor] 任务串行调度执行器守护线程已激活")

    def stop_queue_worker(self):
        """优雅关闭队列守护线程"""
        self._stop_queue_event.set()

    def _clean_host_processes_for_app(self, app_name: str, target_port: int = 9223):
        """
        RPA 标准前置环境清洗：
        拉起新项目前，彻底关闭同机可能残留的旧 Launcher 进程树及伴生 UE 进程，释放 9223 CDP 端口与显存。
        """
        logger.info(f"🧹 [QueueExecutor] 正在执行前置环境深度清洗 (目标应用: {app_name})...")
        from config.settings import settings
        launcher_names = (
            settings.get_all_launcher_exes()
            if hasattr(settings, "get_all_launcher_exes")
            else ["se-launcher-zhaiwan.exe", "se-launcher-tianrui.exe", "se-launcher-liwutong.exe", "se-launcher-honglin.exe", "se-launcher-yulinxi.exe", "se-launcher.exe"]
        )
        ue_names = (
            settings.get_all_ue_process_names()
            if hasattr(settings, "get_all_ue_process_names")
            else ["zhaiwan.exe", "tianrui.exe", "liwutong.exe"]
        )

        # 1. 递归树形销毁所有矿山启动器与 UE 进程
        for name in launcher_names + ue_names:
            try:
                subprocess.run(["taskkill", "/F", "/T", "/IM", name], capture_output=True)
            except Exception:
                pass

        # 2. 深度回收 9223 CDP 端口，防止端口残留僵死导致新实例无法绑定调试通道
        try:
            for conn in psutil.net_connections(kind="tcp"):
                if conn.laddr and conn.laddr.port == target_port and conn.status == psutil.CONN_LISTEN:
                    if conn.pid:
                        logger.warning(f"⚠️ 发现端口 {target_port} 被僵尸进程 (PID: {conn.pid}) 占用，正在强制回收释放...")
                        try:
                            p = psutil.Process(conn.pid)
                            p.kill()
                        except Exception:
                            subprocess.run(["taskkill", "/F", "/T", "/PID", str(conn.pid)], capture_output=True)
        except Exception as net_e:
            logger.debug(f"端口占用扫描跳过: {net_e}")

        time.sleep(2.5) # 缓冲等待 Windows 完全回收内核 socket 句柄

    def _update_queue_item_on_task_finish(self, db, task_id: str, status: str, error_message: Optional[str] = None):
        """任务终态触发队列记录流转"""
        try:
            q_item = db.query(TaskQueueItem).filter(
                TaskQueueItem.task_id == task_id,
                TaskQueueItem.status.in_(["running", "pending"])
            ).first()
            if q_item:
                q_item.status = "completed" if status == "completed" else ("canceled" if status in ("stopped", "canceled") else "failed")
                q_item.finished_at = datetime.datetime.now()
                if error_message:
                    q_item.error_message = error_message
                db.commit()
                logger.info(f"🤖 [QueueExecutor] 队列项 [{q_item.id}] 状态已流转为: {q_item.status}")
        except Exception as e:
            logger.debug(f"更新队列项状态异常: {e}")

    def _schedule_next_recurring_task(self, db, prev_q: TaskQueueItem):
        """周期巡检计划自动计算下次执行时刻并生成新一轮排队记录"""
        try:
            import uuid
            prev_task = db.query(TaskRun).filter(TaskRun.id == prev_q.task_id).first()
            if not prev_task:
                return

            now = datetime.datetime.now()
            base_time = prev_q.scheduled_at or now

            # 解析 time_of_day (如 "18:35:00")
            h, m, s = base_time.hour, base_time.minute, base_time.second
            if prev_q.time_of_day:
                parts = prev_q.time_of_day.split(":")
                if len(parts) >= 1: h = int(parts[0])
                if len(parts) >= 2: m = int(parts[1])
                if len(parts) >= 3: s = int(parts[2])

            next_dt = None
            if prev_q.cron_mode == "daily":
                interval = int(prev_q.cron_spec) if (prev_q.cron_spec and prev_q.cron_spec.isdigit()) else 1
                next_dt = (base_time + datetime.timedelta(days=interval)).replace(hour=h, minute=m, second=s, microsecond=0)
                while next_dt <= now:
                    next_dt += datetime.timedelta(days=interval)
            elif prev_q.cron_mode == "weekly":
                raw_days = [int(x.strip()) for x in (prev_q.cron_spec or "1").split(",") if x.strip().isdigit()]
                if not raw_days:
                    raw_days = [1]
                for delta in range(1, 8):
                    cand = (now + datetime.timedelta(days=delta)).replace(hour=h, minute=m, second=s, microsecond=0)
                    if cand.isoweekday() in raw_days and cand > now:
                        next_dt = cand
                        break
                if not next_dt:
                    next_dt = (now + datetime.timedelta(days=7)).replace(hour=h, minute=m, second=s, microsecond=0)
            elif prev_q.cron_mode == "monthly":
                day_of_month = int(prev_q.cron_spec) if (prev_q.cron_spec and prev_q.cron_spec.isdigit()) else 1
                year = now.year
                month = now.month + 1
                if month > 12:
                    year += 1
                    month = 1
                import calendar
                max_d = calendar.monthrange(year, month)[1]
                next_dt = datetime.datetime(year, month, min(day_of_month, max_d), h, m, s)

            if not next_dt:
                return

            new_task_id = f"task_{now.strftime('%Y%m%d_%H%M%S')}"
            new_task = TaskRun(
                id=new_task_id,
                name=prev_task.name,
                app_name=prev_task.app_name,
                mode=prev_task.mode,
                status="pending",
                macro_objective=prev_task.macro_objective,
                max_steps=prev_task.max_steps,
                max_times=prev_task.max_times,
                reset_memory=prev_task.reset_memory,
                ignore_errors=prev_task.ignore_errors,
                case_path=prev_task.case_path,
                tour=prev_task.tour,
                resume_from=prev_task.resume_from,
                reexplore=prev_task.reexplore,
                start_delay=prev_task.start_delay,
                wait_ready=prev_task.wait_ready,
                wait_timeout=prev_task.wait_timeout,
                ignore_env_check=prev_task.ignore_env_check,
                explore_context=prev_task.explore_context,
                trigger_type="scheduled",
                start_time=now,
            )
            db.add(new_task)
            db.flush()

            new_queue_id = f"queue_{now.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
            new_q = TaskQueueItem(
                id=new_queue_id,
                task_id=new_task.id,
                priority=prev_q.priority,
                status="pending",
                scheduled_at=next_dt,
                cron_mode=prev_q.cron_mode,
                cron_spec=prev_q.cron_spec,
                time_of_day=prev_q.time_of_day,
                is_active=prev_q.is_active,
                created_at=now,
            )
            db.add(new_q)
            db.commit()
            logger.info(f"🔄 [RecurringSchedule] 已自动为周期计划排期下一次巡检: {next_dt.strftime('%Y-%m-%d %H:%M:%S')} (Task: {new_task.id})")
        except Exception as e:
            logger.error(f"周期计划自动推演下次任务失败: {e}")

    @staticmethod
    def _inject_stalled_trap_into_checkpoint(run_dir_path: Path, stall_minutes: float) -> Optional[str]:
        """
        锁 1（防重踩陷阱）：若僵死进程留下了 checkpoint/inflight_objective.json，
        在断点续跑前将其写入 global_history.json 标记为已跳过陷阱，并清理占位文件。
        返回被标记跳过的 sub_objective（若有）。
        """
        chk_dir = run_dir_path / "checkpoint"
        inflight_file = chk_dir / "inflight_objective.json"
        hist_file = chk_dir / "global_history.json"
        if not inflight_file.exists():
            return None

        try:
            payload = json.loads(inflight_file.read_text(encoding="utf-8"))
            sub_obj = (payload.get("sub_objective") or "").strip()
        except Exception as e:
            logger.warning(f"读取 inflight_objective.json 失败: {e}")
            sub_obj = ""

        if sub_obj:
            history: List[str] = []
            if hist_file.exists():
                try:
                    loaded = json.loads(hist_file.read_text(encoding="utf-8"))
                    if isinstance(loaded, list):
                        history = loaded
                except Exception:
                    history = []
            trap_entry = (
                f"子目标: '{sub_obj}' (因进程连续 {stall_minutes:.0f} 分钟无响应被平台强杀，"
                f"已标记为死锁陷阱跳过)"
            )
            history.append(trap_entry)
            chk_dir.mkdir(parents=True, exist_ok=True)
            hist_file.write_text(json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8")
            logger.warning(f"🚧 [AutoResume TrapGuard] 已将僵死子目标写入断点历史跳过清单: {sub_obj}")

        try:
            inflight_file.unlink()
        except Exception:
            pass
        return sub_obj or None

    def _maybe_schedule_auto_resume(
        self,
        db,
        task_id: str,
        meta: Dict[str, Any],
        now_wall: float,
        stall_minutes: float,
        max_resume_retries: int,
    ) -> Optional[str]:
        """
        进程因无进展僵死被平台强杀后的受控 --resume-from 断点续跑评估 (4 把防死循环安全锁)：
        1. 陷阱跳过标记：强杀前把 inflight_objective 写入 global_history.json，防重踩同一个坑；
        2. 次数封顶：同一任务链最多自动续跑 max_resume_retries 次 (默认 2 次)；
        3. 剩余预算扣减 + 强制关闭 reset_memory：严格沿用原任务总截止时间与剩余步数；
        4. 极速崩溃/无有效检查点熔断：存活不足 3 分钟或未产出任何检查点时放弃续跑。
        """
        prev_task: Optional[TaskRun] = db.query(TaskRun).filter(TaskRun.id == task_id).first()
        if not prev_task:
            return None

        # 仅针对非 tour 的自主探索任务启用断点续跑
        if prev_task.mode != "explore" or bool(getattr(prev_task, "tour", False)):
            logger.info(f"⏭️ [AutoResume] 任务 [{task_id}] 模式为 {prev_task.mode} (tour={getattr(prev_task, 'tour', False)})，不触发断点续跑。")
            return None

        # 锁 2：续跑次数封顶
        current_depth = int(meta.get("auto_resume_depth", 0))
        if current_depth >= max_resume_retries:
            logger.warning(
                f"🛑 [AutoResume] 任务 [{task_id}] 已达最大自动续跑次数上限 ({current_depth}/{max_resume_retries})，终止续跑防止死循环。"
            )
            return None

        # 锁 4a：极速崩溃/启动故障判定 (存活不足 3 分钟不续跑)
        started_wall = float(meta.get("started_wall") or now_wall)
        alive_sec = max(0.0, now_wall - started_wall)
        if alive_sec < 180.0:
            logger.warning(
                f"🛑 [AutoResume] 任务 [{task_id}] 仅存活 {alive_sec:.1f}s (< 180s)，疑似启动/环境级故障，放弃自动续跑。"
            )
            return None

        # 定位运行目录 (优先数据库已回填，其次磁盘扫描)
        rel_run_dir = prev_task.run_dir
        target_dir_path: Optional[Path] = None
        if rel_run_dir:
            cand = PROJECT_ROOT / "reports" / "runs" / rel_run_dir
            if cand.exists():
                target_dir_path = cand
        if target_dir_path is None:
            matched = self._find_run_on_disk((prev_task.app_name or "").lower(), prev_task.start_time)
            if matched and matched.get("target_dir"):
                target_dir_path = Path(matched["target_dir"])
                rel_run_dir = matched.get("rel_path")

        # 锁 4b：必须存在有效断点文件 (global_history.json 或 inflight_objective.json)
        if not target_dir_path or not rel_run_dir:
            logger.warning(f"🛑 [AutoResume] 任务 [{task_id}] 未找到有效运行目录，放弃自动续跑。")
            return None

        chk_dir = target_dir_path / "checkpoint"
        has_checkpoint = (chk_dir / "global_history.json").exists() or (chk_dir / "inflight_objective.json").exists()
        if not has_checkpoint:
            logger.warning(f"🛑 [AutoResume] 任务 [{task_id}] 运行目录缺少有效 checkpoint 文件，放弃自动续跑。")
            return None

        # 锁 1：把正在执行的卡死目标标记为陷阱跳过写入 global_history.json
        self._inject_stalled_trap_into_checkpoint(target_dir_path, stall_minutes=stall_minutes)

        # 锁 3：扣减剩余墙钟时间与剩余步数预算
        root_deadline_wall = meta.get("root_deadline_wall")
        if root_deadline_wall:
            remaining_mins = int((float(root_deadline_wall) - now_wall) // 60)
        else:
            prev_max_times = int(prev_task.max_times or 60)
            elapsed_mins = int(alive_sec // 60)
            remaining_mins = prev_max_times - elapsed_mins
            root_deadline_wall = now_wall + max(0, remaining_mins) * 60.0

        if remaining_mins < 10:
            logger.warning(
                f"🛑 [AutoResume] 任务 [{task_id}] 剩余可用时间仅 {remaining_mins} 分钟 (< 10 分钟)，不再触发续跑。"
            )
            return None

        with self._lock:
            mem_steps = int(self.current_steps.get(task_id, 0))
        done_steps = max(int(prev_task.total_steps or 0), mem_steps)
        prev_max_steps = int(prev_task.max_steps or 2000)
        remaining_steps = prev_max_steps - done_steps
        if remaining_steps < 10:
            logger.warning(
                f"🛑 [AutoResume] 任务 [{task_id}] 剩余步数预算仅 {remaining_steps} 步 (< 10 步)，不再触发续跑。"
            )
            return None

        next_depth = current_depth + 1
        now_dt = datetime.datetime.now()
        origin_name = meta.get("origin_task_name") or (prev_task.name or task_id)
        new_task_id = f"task_{now_dt.strftime('%Y%m%d_%H%M%S')}_r{next_depth}_{uuid.uuid4().hex[:4]}"

        new_task = TaskRun(
            id=new_task_id,
            name=f"{origin_name} [断点续跑#{next_depth}]",
            app_name=prev_task.app_name,
            mode=prev_task.mode,
            status="pending",
            macro_objective=prev_task.macro_objective,
            max_steps=remaining_steps,
            max_times=remaining_mins,
            reset_memory=False,  # 强制关闭 reset_memory，确保 --resume-from 记忆完整生效
            ignore_errors=prev_task.ignore_errors,
            case_path=prev_task.case_path,
            tour=False,
            resume_from=rel_run_dir,
            reexplore=prev_task.reexplore,
            start_delay=prev_task.start_delay,
            wait_ready=prev_task.wait_ready,
            wait_timeout=prev_task.wait_timeout,
            ignore_env_check=prev_task.ignore_env_check,
            explore_context=prev_task.explore_context,
            trigger_type="auto_resume",
            start_time=now_dt,
        )
        db.add(new_task)
        db.flush()

        queue_id = f"queue_resume_{now_dt.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        queue_item = TaskQueueItem(
            id=queue_id,
            task_id=new_task_id,
            priority=0,  # 最高优先级立即接棒
            status="pending",
            scheduled_at=now_dt,
            cron_mode="once",
            is_active=1,
            created_at=now_dt,
        )
        db.add(queue_item)
        db.commit()

        with self._lock:
            self._pending_resume_chain_meta[new_task_id] = {
                "auto_resume_depth": next_depth,
                "root_deadline_wall": root_deadline_wall,
                "origin_max_steps": int(meta.get("origin_max_steps") or prev_max_steps),
                "origin_task_name": origin_name,
            }

        logger.warning(
            f"🔄 [AutoResume] 已为僵死任务 [{task_id}] 排入受控断点续跑任务 [{new_task_id}] "
            f"(第 {next_depth}/{max_resume_retries} 次续跑 | resume_from={rel_run_dir} | "
            f"剩余预算: {remaining_mins} 分钟 / {remaining_steps} 步)"
        )
        return new_task_id

    def _check_active_tasks_health(
        self,
        db,
        now_mono: Optional[float] = None,
        now_wall: Optional[float] = None,
    ) -> List[Dict[str, Any]]:
        """
        平台侧活跃任务健康巡检守护：
        1. 墙钟硬超时强杀：超过 max_times + hard_timeout_grace（默认 5 分钟）必强杀收尾，绝不续跑；
        2. 无进展僵死熔断：超过 stall_timeout（默认 20 分钟）无新日志输出，强杀并按 4 把安全锁评估受控续跑。
        """
        from config.settings import settings

        now_mono = time.monotonic() if now_mono is None else now_mono
        now_wall = time.time() if now_wall is None else now_wall

        stall_timeout_sec = float(getattr(settings, "stall_timeout", 1200.0) or 1200.0)
        hard_grace_sec = float(getattr(settings, "hard_timeout_grace", 300.0) or 300.0)
        max_resume_retries = int(getattr(settings, "max_auto_resume_retries", 2) or 2)

        actions_taken: List[Dict[str, Any]] = []
        to_handle: List[tuple] = []

        with self._lock:
            for tid, proc in list(self.active_processes.items()):
                if proc.poll() is not None:
                    continue
                meta = self._task_runtime_meta.get(tid)
                if not meta or meta.get("terminating"):
                    continue

                max_times = int(meta.get("max_times") or 0)
                root_deadline_wall = meta.get("root_deadline_wall")
                started_mono = float(meta.get("started_mono") or now_mono)
                last_activity_mono = float(meta.get("last_activity_mono") or started_mono)

                elapsed_sec = max(0.0, now_mono - started_mono)
                idle_sec = max(0.0, now_mono - last_activity_mono)

                hard_expired = False
                if max_times > 0:
                    if root_deadline_wall and now_wall >= float(root_deadline_wall) + hard_grace_sec:
                        hard_expired = True
                    elif elapsed_sec >= max_times * 60.0 + hard_grace_sec:
                        hard_expired = True

                if hard_expired:
                    meta["terminating"] = True
                    to_handle.append(("hard_timeout", tid, dict(meta), elapsed_sec, idle_sec))
                elif stall_timeout_sec > 0 and idle_sec >= stall_timeout_sec:
                    meta["terminating"] = True
                    to_handle.append(("stalled", tid, dict(meta), elapsed_sec, idle_sec))

        for kind, tid, meta_snap, elapsed_sec, idle_sec in to_handle:
            app_name = meta_snap.get("app_name")
            if kind == "hard_timeout":
                max_t = int(meta_snap.get("max_times") or 0)
                reason = (
                    f"触发平台墙钟硬超时保护：任务运行已达 {elapsed_sec / 60.0:.1f} 分钟 "
                    f"(上限 {max_t} 分钟 + 宽限 {hard_grace_sec / 60.0:.0f} 分钟)，已自动强杀并收尾"
                )
                logger.critical(f"⏰ [HardTimeoutGuard] {reason} (task_id={tid})")
                self.stop_task(tid, reason=reason, final_status="failed", queue_status="failed")
                if app_name:
                    try:
                        self._clean_host_processes_for_app(app_name)
                    except Exception:
                        pass
                actions_taken.append({"action": "hard_timeout", "task_id": tid, "resumed_task_id": None})
            elif kind == "stalled":
                stall_mins = idle_sec / 60.0
                reason = (
                    f"触发平台无进展僵死熔断：任务连续 {stall_mins:.1f} 分钟无任何日志输出 "
                    f"(阈值 {stall_timeout_sec / 60.0:.0f} 分钟)，判定底层死锁已自动强杀"
                )
                logger.critical(f"🧊 [StallGuard] {reason} (task_id={tid})")
                self.stop_task(tid, reason=reason, final_status="failed", queue_status="failed")
                if app_name:
                    try:
                        self._clean_host_processes_for_app(app_name)
                    except Exception:
                        pass
                resumed_id = self._maybe_schedule_auto_resume(
                    db=db,
                    task_id=tid,
                    meta=meta_snap,
                    now_wall=now_wall,
                    stall_minutes=stall_mins,
                    max_resume_retries=max_resume_retries,
                )
                actions_taken.append({"action": "stalled", "task_id": tid, "resumed_task_id": resumed_id})

        return actions_taken

    def _queue_worker_loop(self):
        """执行器调度主循环：检查常驻调度计划与排队就绪任务，串行调度执行"""
        while not self._stop_queue_event.is_set():
            try:
                time.sleep(4.0)

                db = SessionLocal()
                try:
                    now_local = datetime.datetime.now()

                    # 1. 常驻调度计划巡检扫描 (SchedulePlan)
                    from .models import SchedulePlan
                    from .schedule_service import parse_time_parts, calculate_next_run_time, spawn_task_from_plan, DuplicatePlanTaskError

                    active_plans = db.query(SchedulePlan).filter(
                        SchedulePlan.is_active == 1,
                        SchedulePlan.next_run_time != None,
                        SchedulePlan.next_run_time <= now_local
                    ).all()

                    for plan in active_plans:
                        try:
                            # 校验生命周期是否已超过 end_date
                            if plan.end_date and now_local.strftime("%Y-%m-%d") > plan.end_date:
                                plan.is_active = 0
                                plan.status = "expired"
                                plan.next_run_time = None
                                db.commit()
                                logger.info(f"🏁 调度计划 [{plan.name}] 已到达结束日期 {plan.end_date}，自动标记为已到期。")
                                continue

                            # 校验每日执行窗口 end_time (例如 23:59:59)
                            if plan.end_time:
                                end_h, end_m, end_s = parse_time_parts(plan.end_time, 23, 59, 59)
                                daily_deadline = datetime.datetime(now_local.year, now_local.month, now_local.day, end_h, end_m, end_s)
                                if now_local > daily_deadline:
                                    if plan.conflict_policy == "skip":
                                        logger.warning(f"⚠️ 调度计划 [{plan.name}] 触发时刻已超出每日允许时间窗口 ({plan.end_time})，策略为跳过本次。")
                                        plan.next_run_time = calculate_next_run_time(
                                            cron_mode=plan.cron_mode,
                                            cron_spec=plan.cron_spec,
                                            start_time_str=plan.start_time,
                                            start_date_str=plan.start_date,
                                            end_date_str=plan.end_date,
                                            after_time=now_local,
                                        )
                                        db.commit()
                                        continue

                            # 检查冲突策略：如果上一次下发的任务仍在执行或排队
                            if plan.last_task_id:
                                last_run = db.query(TaskRun).filter(TaskRun.id == plan.last_task_id).first()
                                if last_run and last_run.status in ("pending", "running"):
                                    if plan.conflict_policy == "skip":
                                        logger.warning(f"⚠️ 调度计划 [{plan.name}] 上次任务 [{plan.last_task_id}] 仍在执行/排队中，根据策略跳过本次触发。")
                                        plan.next_run_time = calculate_next_run_time(
                                            cron_mode=plan.cron_mode,
                                            cron_spec=plan.cron_spec,
                                            start_time_str=plan.start_time,
                                            start_date_str=plan.start_date,
                                            end_date_str=plan.end_date,
                                            after_time=now_local,
                                        )
                                        db.commit()
                                        continue

                            # 实例化生成真实任务并注入 TaskQueueItem
                            try:
                                spawn_task_from_plan(plan, db, trigger_type="scheduled")
                            except DuplicatePlanTaskError:
                                if plan.conflict_policy == "skip":
                                    logger.warning(f"⚠️ 调度计划 [{plan.name}] 队列中已有未完成实例，根据策略跳过本次触发。")
                                    plan.next_run_time = calculate_next_run_time(
                                        cron_mode=plan.cron_mode,
                                        cron_spec=plan.cron_spec,
                                        start_time_str=plan.start_time,
                                        start_date_str=plan.start_date,
                                        end_date_str=plan.end_date,
                                        after_time=now_local,
                                    )
                                    db.commit()
                                else:
                                    logger.info(f"⏳ 调度计划 [{plan.name}] 队列中已有未完成实例，策略为顺延等待。")
                        except Exception as plan_err:
                            logger.error(f"下发调度计划 [{plan.id}] 异常: {plan_err}")
                            # 防死循环雪崩：如果本次下发失败，安全推演下一次执行时间或单次任务标记为失败，避免每 4 秒疯狂重试刷屏
                            try:
                                if plan.cron_mode == "once":
                                    plan.status = "failed"
                                    plan.is_active = 0
                                    plan.next_run_time = None
                                else:
                                    plan.next_run_time = calculate_next_run_time(
                                        cron_mode=plan.cron_mode,
                                        cron_spec=plan.cron_spec,
                                        start_time_str=plan.start_time,
                                        start_date_str=plan.start_date,
                                        end_date_str=plan.end_date,
                                        after_time=now_local + datetime.timedelta(minutes=1),
                                    )
                                db.commit()
                            except Exception as recover_err:
                                logger.warning(f"调度计划 [{plan.id}] 异常恢复失败: {recover_err}")
                                db.rollback()

                    # 1.5 平台侧活跃任务健康巡检 (墙钟硬超时强杀 + 无进展僵死熔断与受控断点续跑)
                    try:
                        self._check_active_tasks_health(db)
                    except Exception as health_err:
                        logger.error(f"活跃任务健康巡检异常: {health_err}")

                    # 2. 检查当前是否有任务正在执行中 (保证单机独占执行)
                    with self._lock:
                        has_active = any(p.poll() is None for p in self.active_processes.values())
                    if has_active:
                        continue

                    # 3. 查找优先级最高、创建最早的 pending 队列项
                    # 若配置了 scheduled_at，需已到达计划时间
                    next_item = db.query(TaskQueueItem).filter(
                        TaskQueueItem.status == "pending",
                        (TaskQueueItem.scheduled_at == None) | (TaskQueueItem.scheduled_at <= now_local)
                    ).order_by(
                        TaskQueueItem.priority.asc(),
                        TaskQueueItem.created_at.asc()
                    ).first()

                    if not next_item:
                        continue

                    task_id = next_item.task_id
                    task = db.query(TaskRun).filter(TaskRun.id == task_id).first()
                    if not task:
                        next_item.status = "failed"
                        next_item.error_message = "关联的任务记录不存在"
                        db.commit()
                        continue

                    if task.status == "completed":
                        next_item.status = "completed"
                        db.commit()
                        continue

                    # 标记队列项为 running
                    next_item.status = "running"
                    next_item.started_at = datetime.datetime.now()
                    db.commit()

                    logger.info(f"🤖 [QueueExecutor] 命中就绪调度项 [{next_item.id}] 任务: {task.name} ({task.id})，准备拉起...")

                    # 1. 深度环境清洗与端口回收
                    self._clean_host_processes_for_app(task.app_name)

                    # 2. 拉起任务执行
                    started = self.start_task(task_id)
                    if not started:
                        next_item.status = "failed"
                        next_item.error_message = "执行器启动子进程失败"
                        db.commit()
                finally:
                    db.close()

            except Exception as e:
                logger.error(f"🤖 [QueueExecutor] 调度循环异常: {e}")
                time.sleep(5.0)


task_manager = TaskManager()

