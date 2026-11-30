"""
巡检任务生命周期调度与管理 (创建、查询、启动、停止、删除、日志、网络接口、环境基线)
"""

import asyncio
import datetime
import json
import logging
import os
import re
from pathlib import Path
from typing import List, Optional, Dict, Any

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Path as FastPath,
    BackgroundTasks,
)
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import TaskRun, BugRecord, PerformanceMetric, TaskQueueItem
from ..schemas import (
    TaskCreate,
    TaskResponse,
    TaskActionResponse,
    TaskDeleteResponse,
    TaskLogsResponse,
    TaskApisResponse,
    TaskEnvInfoResponse,
)
from ..task_manager import task_manager
from ..performance_monitor import performance_monitor
from utils.paths import PROJECT_ROOT, RUNS_DIR, find_run_dir

logger = logging.getLogger("server.tasks")
router = APIRouter()

@router.post(
    "/api/tasks",
    response_model=TaskResponse,
    tags=["2. 巡检任务生命周期调度"],
    summary="新建巡检任务",
    description="接收前端选项表单，持久化生成新的巡检任务定义记录并分配唯一 `task_id`，初始状态为 `pending`。",
)
def create_task(payload: TaskCreate, db: Session = Depends(get_db)):

    now = datetime.datetime.now()

    task_id = f"task_{now.strftime('%Y%m%d_%H%M%S')}"

    task = TaskRun(
        id=task_id,
        name=payload.name or f"自动化巡检 - {payload.app_name}",
        app_name=payload.app_name,
        mode=payload.mode,
        status="pending",
        macro_objective=payload.macro_objective,
        max_steps=payload.max_steps,
        max_times=payload.max_times,
        reset_memory=payload.reset_memory,
        ignore_errors=payload.ignore_errors,
        explore_context=payload.explore_context,
        case_path=payload.case_path,
        tour=payload.tour,
        resume_from=payload.resume_from,
        reexplore=payload.reexplore,
        start_delay=payload.start_delay,
        wait_ready=payload.wait_ready,
        wait_timeout=payload.wait_timeout,
        ignore_env_check=payload.ignore_env_check,
        trigger_type="manual",
        start_time=now,
    )

    db.add(task)

    db.commit()

    db.refresh(task)

    return task


def _attach_active_bugs_count(db: Session, tasks: List[TaskRun]) -> List[TaskRun]:
    """批量统计每个任务当前仍处于「激活」状态的缺陷数，避免 N+1 查询"""
    if not tasks:
        return tasks

    active_rows = (
        db.query(BugRecord.id, BugRecord.task_id, BugRecord.run_id)
        .filter(BugRecord.status == "激活")
        .all()
    )
    by_task_id = {}
    by_run_id = {}
    for bug_id, tid, rid in active_rows:
        if tid:
            by_task_id.setdefault(tid, set()).add(bug_id)
        if rid:
            by_run_id.setdefault(rid, set()).add(bug_id)

    for t in tasks:
        matched_ids = set(by_task_id.get(t.id, ()))
        if t.run_dir:
            run_name = Path(t.run_dir).name
            matched_ids.update(by_run_id.get(run_name, ()))
        t.active_bugs_count = len(matched_ids)
    return tasks


@router.get(
    "/api/tasks",
    response_model=List[TaskResponse],
    tags=["2. 巡检任务生命周期调度"],
    summary="分页查询巡检任务列表",
    description="支持按状态（`running`、`completed` 等）筛选，返回任务的覆盖率、执行步数与缺陷汇总等 KPI 指标。",
)
def list_tasks(
    status: Optional[str] = Query(
        default=None,
        description="任务状态过滤 (pending/running/completed/stopped/failed)",
    ),
    limit: int = Query(default=50, ge=1, le=200, description="单页最大拉取记录条数"),
    offset: int = Query(default=0, ge=0, description="分页偏移量"),
    sync: bool = Query(
        default=False,
        description="是否在查询前从磁盘执行增量热同步(默认False保障极速响应)",
    ),
    db: Session = Depends(get_db),
):

    if sync:
        from ..sync_service import perform_hot_sync

        perform_hot_sync(db, force=False)

    q = db.query(TaskRun).order_by(TaskRun.start_time.desc())

    if status:
        q = q.filter(TaskRun.status == status)
    else:
        # 核心铁律：历史巡检任务列表仅展示真正已拉起执行或已归档的任务
        # 处于排队中的调度计划只在“执行调度队列看板”中呈现，严禁在未真正执行前占位显示
        q = q.filter(TaskRun.status != "pending")

    tasks = q.offset(offset).limit(limit).all()
    return _attach_active_bugs_count(db, tasks)



@router.get(
    "/api/tasks/{task_id}",
    response_model=TaskResponse,
    tags=["2. 巡检任务生命周期调度"],
    summary="获取指定任务详情",
    description="获取指定任务当前的运行进展、子进程 PID、结束时间、产物报告链接以及最终 KPI。",
)
def get_task(
    task_id: str = FastPath(..., description="任务唯一标识码，如 task_20261102_153022"),
    db: Session = Depends(get_db),
):

    task = db.query(TaskRun).filter(TaskRun.id == task_id).first()

    if not task:
        raise HTTPException(status_code=404, detail="Task not found")

    _attach_active_bugs_count(db, [task])
    return task


@router.post(
    "/api/tasks/{task_id}/start",
    response_model=TaskActionResponse,
    tags=["2. 巡检任务生命周期调度"],
    summary="一键触发启动指定巡检任务",
    description="从数据库装载配置，组装参数拉起后台 Python 子进程，并自动挂载启动伴生性能采样守护线程与日志缓冲监听。",
)
def start_task_execution(
    task_id: str = FastPath(..., description="待启动的任务全局识别码"),
    db: Session = Depends(get_db),
):
    """
    异步启动指定的自动化巡检子进程。

    Args:
        task_id: 任务全局识别码
        db: 数据库会话

    Returns:
        TaskActionResponse: 包含状态码、提示信息、任务 ID 及拉起子进程 PID
    """
    task = db.query(TaskRun).filter(TaskRun.id == task_id).first()

    if not task:
        raise HTTPException(status_code=404, detail="Task not found")

    if task.status == "running":
        return {
            "code": 200,
            "message": "任务已经在运行中",
            "task_id": task_id,
            "pid": task.pid,
        }

    success = task_manager.start_task(task_id)

    if not success:
        raise HTTPException(
            status_code=500, detail="拉起任务进程失败，请检查运行环境或日志"
        )

    return {"code": 200, "message": "任务启动成功", "task_id": task_id}


@router.post(
    "/api/tasks/{task_id}/stop",
    response_model=TaskActionResponse,
    tags=["2. 巡检任务生命周期调度"],
    summary="一键优雅终止正在运行的任务",
    description="向目标 Electron 应用广播原生 WM_CLOSE 退出信号，并递归优雅终止子进程树，同时停止性能采集线程并回填终态产物。",
)
def stop_task_execution(
    task_id: str = FastPath(..., description="待停止的任务全局识别码"),
):
    """
    优雅终止正在运行的任务子进程及其渲染窗口。

    Args:
        task_id: 任务全局识别码

    Returns:
        TaskActionResponse: 终止操作执行结果
    """
    stopped = task_manager.stop_task(task_id)

    if not stopped:
        return {"code": 200, "message": "任务未在运行或已处于终态", "task_id": task_id}

    return {"code": 200, "message": "任务已安全终止并归档", "task_id": task_id}


def _async_cleanup_disk_and_hub(target_dir_str: Optional[str], force_delete_unarchived: bool = False):
    """后台异步清理物理磁盘产物（删除前强制执行归档校验；未配置归档或校验失败时保留原件）"""
    import shutil
    from utils.paths import RUNS_DIR
    if not target_dir_str:
        return
    try:
        p = Path(target_dir_str).resolve()
        if RUNS_DIR.resolve() not in p.parents:
            logger.warning(f"⚠️ [TaskDelete-Async] 目录 {p} 不在 reports/runs/ 围栏内，跳过清理以防误伤！")
            return
        if not p.exists():
            return

        if not force_delete_unarchived:
            raw_arch = os.environ.get("EVIDENCE_ARCHIVE_DIR", "").strip()
            if not raw_arch:
                try:
                    from config.settings import settings
                    raw_arch = str(getattr(settings, "evidence_archive_dir", "") or "").strip()
                except Exception:
                    raw_arch = ""
            if not raw_arch:
                logger.warning(f"🛡️ [TaskDelete-Guard] 未配置归档目录且未开启 force_delete_unarchived，保留物理目录证据: {p}")
                return
            from utils.evidence_index import verify_or_create_archive
            arch_root = Path(raw_arch).resolve()
            if arch_root == p or p in arch_root.parents:
                logger.warning(f"🛡️ [TaskDelete-Guard] 归档目录 ({arch_root}) 位于待删除目录 ({p}) 内部或与之重合，拒绝删除以防归档副本被连带销毁！")
                return
            files = [item for item in p.rglob("*") if item.is_file()]
            logger.info(
                "[TaskDelete-Guard] 开始归档校验 run_dir=%s files=%d archive_dir=%s",
                p,
                len(files),
                arch_root,
            )
            for index, item in enumerate(files, 1):
                ok, _ = verify_or_create_archive(item, archive_root=arch_root, run_id=p.name, source_root=p)
                if not ok:
                    logger.warning(
                        "🛡️ [TaskDelete-Guard] 文件归档校验失败 (%s, %d/%d)，中止删除并保留目录: %s",
                        item.name,
                        index,
                        len(files),
                        p,
                    )
                    return
                if index % 50 == 0 or index == len(files):
                    logger.info(
                        "[TaskDelete-Guard] 归档校验进度 run_dir=%s progress=%d/%d current=%s",
                        p.name,
                        index,
                        len(files),
                        item.name,
                    )

        logger.info("[TaskDelete-Async] 开始删除运行目录 run_dir=%s force_unarchived=%s", p, force_delete_unarchived)
        shutil.rmtree(p, ignore_errors=True)
        logger.info(f"🗑️ [TaskDelete-Async] 物理磁盘产物已校验归档并安全清理: {p}")
    except Exception as e:
        logger.error(f"后台异步删除物理磁盘产物失败: {e}")


@router.delete(
    "/api/tasks/{task_id}",
    response_model=TaskDeleteResponse,
    tags=["2. 巡检任务生命周期调度"],
    summary="安全注销指定任务（默认仅删数据库记录，保留磁盘原始证据）",
    description="默认仅删除数据库任务记录；若显式传入 cleanup_disk=true，需先确认存在可靠归档副本（或显式 force_delete_unarchived=true）才会清理磁盘文件。",
)
def delete_task_run(
    task_id: str = FastPath(..., description="待删除的任务全局识别码"),
    force: bool = Query(default=False, description="是否强制删除（忽略缺陷保护警报）"),
    cleanup_disk: bool = Query(default=False, description="是否同时清理磁盘物理运行目录（默认 False，保留原始证据）"),
    force_delete_unarchived: bool = Query(default=False, description="显式强制删除未归档的磁盘文件"),
    background_tasks: BackgroundTasks = None,
    db: Session = Depends(get_db),
):
    """
    安全级联删除指定任务的主记录、指标、运行步骤及磁盘物理产物。

    Args:
        task_id: 任务全局识别码
        force: 是否强制删除 (忽略已提禅道缺陷工单保护拦截)
        cleanup_disk: 是否同时清理物理磁盘上的截图与报告目录
        background_tasks: FastAPI 后台任务上下文
        db: 数据库会话

    Returns:
        TaskDeleteResponse: 包含状态码、清理任务 ID、物理路径与缺陷清理计数
    """
    from utils.paths import PROJECT_ROOT, RUNS_DIR, find_run_dir

    task = db.query(TaskRun).filter(TaskRun.id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="未找到指定的任务记录")

    # 1. 运行态安全互斥拦截：仅当物理子进程真实存活时才拦截；若物理进程已死但数据库残留 running，允许清理
    if task_manager.is_running(task_id):
        raise HTTPException(status_code=400, detail="该任务当前正在物理运行中，请先点击【终止】停止任务后再执行删除")

    # 2. 缺陷安全保护防呆
    associated_bugs = db.query(BugRecord).filter(BugRecord.task_id == task_id).all()
    zentao_bugs = [b for b in associated_bugs if b.zentao_id]
    if zentao_bugs and not force:
        raise HTTPException(
            status_code=409,
            detail=f"安全保护拦截：该任务关联了 {len(zentao_bugs)} 条已提交至禅道的有效缺陷工单 (如 #{zentao_bugs[0].zentao_id})！如确认放弃这些证据并强行清理，请传递 force=true 参数。"
        )

    target_dir = None
    # 3. 探查物理磁盘产物目录路径 (严格兼容 RUNS_DIR 相对路径与 PROJECT_ROOT 相对路径)
    if cleanup_disk:
        if task.run_dir:
            p = Path(task.run_dir.replace("\\", "/").strip("/"))
            if not p.is_absolute():
                if (RUNS_DIR / p).exists() and (RUNS_DIR / p).is_dir():
                    target_dir = RUNS_DIR / p
                elif (PROJECT_ROOT / p).exists() and (PROJECT_ROOT / p).is_dir():
                    target_dir = PROJECT_ROOT / p
            elif p.exists() and p.is_dir():
                target_dir = p
        if not target_dir:
            # 尝试通过 task_id / run_id 探查磁盘真实物理路径 (支持 explore_、smoke_、yaml_)
            clean_id = task.id.replace("task_", "")
            for prefix in ["", "explore_", "smoke_", "yaml_"]:
                cand_id = f"{prefix}{clean_id}" if prefix else clean_id
                cand = find_run_dir(cand_id)
                if cand and cand.exists() and cand.is_dir():
                    target_dir = cand
                    break

    # 4. 级联解除或清理关联 Bug
    if associated_bugs:
        for b in associated_bugs:
            if b.zentao_id:
                # 已提禅道的 Bug 仅解除 task_id 关联，保留其作为历史独立缺陷归档
                b.task_id = None
            else:
                # 未提禅道的草稿/临时 Bug 彻底从数据库删除
                db.delete(b)

    # 5. 级联清理关联的调度队列流水记录 (TaskQueueItem)
    from ..models import TaskQueueItem
    db.query(TaskQueueItem).filter(TaskQueueItem.task_id == task_id).delete()

    # 6. 删除任务主记录 (其 steps, metrics 与 queue_items 会通过 cascade='all, delete-orphan' 自动级联清理)
    db.delete(task)
    db.commit()

    # 7. 将耗时的磁盘清理（需先过归档校验）交由后台任务异步执行
    target_dir_str = str(target_dir.resolve()) if (cleanup_disk and target_dir and target_dir.exists()) else None
    if target_dir_str:
        from ..background_jobs import add_tracked_background_task, run_tracked_background_job

        job_name = f"task_artifact_cleanup:{task_id}"
        if background_tasks:
            add_tracked_background_task(
                background_tasks,
                job_name,
                _async_cleanup_disk_and_hub,
                target_dir_str,
                force_delete_unarchived,
            )
        else:
            import threading
            threading.Thread(
                target=run_tracked_background_job,
                args=(job_name, _async_cleanup_disk_and_hub, target_dir_str, force_delete_unarchived),
                daemon=True,
                name=f"BgTaskCleanup-{task_id[-12:]}",
            ).start()

    return {
        "code": 200,
        "message": "任务记录已安全注销" + ("（磁盘清理已按归档守卫校验执行）" if target_dir_str else "（本地磁盘原始证据已保留）"),
        "task_id": task_id,
        "deleted_disk_path": target_dir_str,
        "cleaned_bugs_count": len(associated_bugs),
    }


@router.get(
    "/api/tasks/{task_id}/logs",
    response_model=TaskLogsResponse,
    tags=["2. 巡检任务生命周期调度"],
    summary="拉取任务控制台日志切片",
    description="获取指定任务最近在控制台输出的日志文本切片（默认最近 150 行）。",
)
def get_task_logs(
    task_id: str = FastPath(..., description="待拉取日志的任务全局识别码"),
    tail: int = Query(default=150, ge=10, le=3000, description="读取最近日志行数"),
):
    """
    获取指定任务最近输出的控制台运行日志行。

    Args:
        task_id: 任务全局识别码
        tail: 获取的日志行数尾部切片

    Returns:
        TaskLogsResponse: 包含任务 ID、本次行数与日志列表
    """
    logs = task_manager.get_logs(task_id, tail=tail)

    return {"task_id": task_id, "count": len(logs), "logs": logs}



@router.get(
    "/api/tasks/{task_id}/apis",
    response_model=TaskApisResponse,
    tags=["2. 巡检任务生命周期调度"],
    summary="获取巡检任务捕获解析的业务 API 接口清单",
    description="自动解析底层网络监听池与单次报告中的 `api_registry.json`，将前端交互触发的全部后端接口分类呈现为 OpenAPI / Postman 风格契约清单。",
)
def get_task_apis(
    task_id: str = FastPath(..., description="巡检任务标识码"),
    db: Session = Depends(get_db),
):
    """
    解析并返回指定任务捕获到的业务 HTTP/WebSocket 接口契约清单。

    Args:
        task_id: 任务全局识别码
        db: 数据库会话

    Returns:
        TaskApisResponse: 包含汇总统计、页面归属映射与平铺接口列表
    """
    task = db.query(TaskRun).filter(TaskRun.id == task_id).first()

    if not task:
        raise HTTPException(status_code=404, detail="Task not found")

    run_dir = task.run_dir

    if not run_dir:
        # 尝试查找最新的 run 目录
        from utils.paths import get_all_run_folders

        runs = get_all_run_folders(app_name=task.app_name)

        if runs:
            run_dir = f"{task.app_name}/{runs[0].name}"

    if not run_dir:
        return {
            "task_id": task_id,
            "run_dir": None,
            "summary": {},
            "page_scopes": {},
            "global_flat_apis": [],
        }

    api_path = (
        PROJECT_ROOT
        / "reports"
        / "runs"
        / run_dir
        / "screenshots"
        / "api_registry.json"
    )

    if not api_path.exists():
        api_path = PROJECT_ROOT / "reports" / "runs" / run_dir / "api_registry.json"

    if not api_path.exists():
        return {
            "task_id": task_id,
            "run_dir": run_dir,
            "summary": {},
            "page_scopes": {},
            "global_flat_apis": [],
        }

    try:
        with open(api_path, "r", encoding="utf-8") as f:
            api_data = json.load(f)

        return {
            "task_id": task_id,
            "run_dir": run_dir,
            "summary": api_data.get("summary", {}),
            "page_scopes": api_data.get("page_scopes", {}),
            "global_flat_apis": api_data.get(
                "global_flat_apis", api_data.get("summary", {}).get("endpoints", [])
            ),
        }

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"解析已测接口清单失败: {e}")


@router.get(
    "/api/tasks/{task_id}/env_info",
    response_model=TaskEnvInfoResponse,
    tags=["2. 巡检任务生命周期调度"],
    summary="获取指定任务的案发/运行时环境基线快照 (env_info.json)",
    description="解析并返回该次巡检启动时的 2D 前端包版本路径、UE5 孪生工程版本路径、N+1 业务接口与推流网关配置。",
)
def get_task_env_info(
    task_id: str = FastPath(..., description="巡检任务标识码"),
    db: Session = Depends(get_db),
):
    """
    读取并返回该次巡检启动时的软硬件与网络基线快照 (env_info.json)。

    Args:
        task_id: 任务全局识别码
        db: 数据库会话

    Returns:
        TaskEnvInfoResponse: 包含环境快照对象与美化 JSON 文本
    """
    task = db.query(TaskRun).filter(TaskRun.id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")

    run_dir = task.run_dir or ""
    if run_dir.startswith("reports/runs/") or run_dir.startswith("reports\\runs\\"):
        run_dir = run_dir.replace("reports/runs/", "").replace("reports\\runs\\", "")

    if not run_dir:
        return {
            "task_id": task_id,
            "run_dir": None,
            "exists": False,
            "env_info": None,
            "raw_json": None,
            "message": "该任务尚未关联运行产物目录",
        }

    env_path = PROJECT_ROOT / "reports" / "runs" / run_dir / "env_info.json"
    if not env_path.exists():
        env_path = PROJECT_ROOT / "reports" / "runs" / Path(run_dir).name / "env_info.json"

    if not env_path.exists():
        return {
            "task_id": task_id,
            "run_dir": run_dir,
            "exists": False,
            "env_info": None,
            "raw_json": None,
            "message": "未采集到该批次的环境基线快照记录 (env_info.json 不存在)",
        }

    try:
        with open(env_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return {
            "task_id": task_id,
            "run_dir": run_dir,
            "exists": True,
            "env_info": data,
            "raw_json": json.dumps(data, indent=2, ensure_ascii=False),
            "message": "环境基线快照加载成功",
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"读取环境基线快照失败: {e}")


@router.get(
    "/api/tasks/stats/apps",
    tags=["2. 巡检任务生命周期调度"],
    summary="全量多应用历史运行统计聚合",
    description="直接从数据库全量历史记录聚合各矿山应用的累计运行次数、探索步数、总缺陷数与当前激活缺陷数（不受列表分页限制）。",
)
def get_apps_run_stats(db: Session = Depends(get_db)):
    """聚合全量历史任务与缺陷数据，供 Vue 首页展示全局与分矿山统计"""
    from sqlalchemy import func
    from config.settings import settings

    # 1. 全量任务聚合 (不分页)
    task_rows = (
        db.query(
            TaskRun.app_name,
            func.count(TaskRun.id).label("runs_count"),
            func.coalesce(func.sum(TaskRun.total_steps), 0).label("total_steps"),
        )
        .group_by(TaskRun.app_name)
        .all()
    )

    completed_rows = (
        db.query(TaskRun.app_name, func.count(TaskRun.id))
        .filter(TaskRun.status == "completed")
        .group_by(TaskRun.app_name)
        .all()
    )
    completed_by_app = {str(a or "").lower(): int(c or 0) for a, c in completed_rows}

    # 2. 全量去重缺陷聚合 (排除已合并的子记录，返回独立去重缺陷数与累计复现次数)
    bug_total_rows = (
        db.query(BugRecord.app_name, func.count(BugRecord.id), func.coalesce(func.sum(BugRecord.occurrences), 0))
        .filter(BugRecord.status != "已合并")
        .group_by(BugRecord.app_name)
        .all()
    )
    bug_active_rows = (
        db.query(BugRecord.app_name, func.count(BugRecord.id))
        .filter(BugRecord.status == "激活")
        .group_by(BugRecord.app_name)
        .all()
    )
    bugs_by_app = {str(a or "").lower(): int(c or 0) for a, c, _ in bug_total_rows}
    occ_by_app = {str(a or "").lower(): int(occ or 0) for a, _, occ in bug_total_rows}
    active_bugs_by_app = {str(a or "").lower(): int(c or 0) for a, c in bug_active_rows}

    # 3. 整合配置中的矿山显示名称
    apps_cfg = getattr(settings, "apps_config", {}) or {}
    default_names = {
        "zhaiwan": "寨湾矿山",
        "liwutong": "里伍铜矿",
        "tianrui": "四川天瑞",
        "honglin": "宏磷矿山",
        "yulinxi": "鱼林溪矿山",
    }

    app_stats_map: Dict[str, Dict[str, Any]] = {}

    def _ensure_app(key: str):
        k = (key or "zhaiwan").lower()
        if k not in app_stats_map:
            cfg_item = apps_cfg.get(k) or {}
            disp = cfg_item.get("name") or default_names.get(k) or k
            app_stats_map[k] = {
                "app_name": k,
                "display_name": disp,
                "runs_count": 0,
                "completed_runs": 0,
                "total_steps": 0,
                "bugs_count": 0,
                "active_bugs_count": 0,
                "total_occurrences": 0,
            }
        return app_stats_map[k]

    for app_key in apps_cfg.keys():
        _ensure_app(app_key)

    for app_key, r_cnt, s_sum in task_rows:
        item = _ensure_app(app_key)
        item["runs_count"] += int(r_cnt or 0)
        item["total_steps"] += int(s_sum or 0)
        item["completed_runs"] = completed_by_app.get(item["app_name"], 0)

    for app_key, b_cnt in bugs_by_app.items():
        item = _ensure_app(app_key)
        item["bugs_count"] = b_cnt
        item["total_occurrences"] = occ_by_app.get(item["app_name"], 0)

    for app_key, ab_cnt in active_bugs_by_app.items():
        item = _ensure_app(app_key)
        item["active_bugs_count"] = ab_cnt

    apps_list = sorted(
        app_stats_map.values(),
        key=lambda x: (x["runs_count"], x["total_steps"]),
        reverse=True,
    )

    global_summary = {
        "total_runs": sum(x["runs_count"] for x in apps_list),
        "completed_runs": sum(x["completed_runs"] for x in apps_list),
        "total_steps": sum(x["total_steps"] for x in apps_list),
        "total_bugs": sum(x["bugs_count"] for x in apps_list),
        "active_bugs": sum(x["active_bugs_count"] for x in apps_list),
    }

    return {
        "global": global_summary,
        "apps": apps_list,
    }


@router.post(
    "/api/tasks/{task_id}/report/generate",
    tags=["2. 巡检任务生命周期调度"],
    summary="按需生成指定任务的单次 HTML 报告",
    description="仅针对指定任务的运行目录按需渲染 report.html，不重建全局门户，也不自动触发飞书群通知。",
)
def generate_single_task_report(
    task_id: str = FastPath(..., description="待生成报告的任务全局识别码"),
    db: Session = Depends(get_db),
):
    task = db.query(TaskRun).filter(TaskRun.id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail=f"未找到任务记录: {task_id}")
    if task.status in ("running", "pending"):
        raise HTTPException(status_code=409, detail=f"任务当前处于 {task.status} 状态，请等待任务执行结束后再生成报告")

    target_dir = None
    if task.run_dir:
        cand = RUNS_DIR / task.run_dir
        if cand.exists() and cand.is_dir():
            target_dir = cand
    if not target_dir:
        clean_id = task.id.replace("task_", "")
        for prefix in ["", "explore_", "smoke_", "yaml_"]:
            cand_id = f"{prefix}{clean_id}" if prefix else clean_id
            cand = find_run_dir(cand_id)
            if cand and cand.exists() and cand.is_dir():
                target_dir = cand
                break

    # 任务 ID 在进程启动前生成，运行目录可能晚几秒创建，导致 task_id 与 run_id 时间戳不同。
    # 对缺少 run_dir 关联的历史/刚完成任务，按应用和任务开始时间做受限匹配。
    if not target_dir and task.app_name and task.start_time:
        try:
            matched = task_manager._find_run_on_disk(task.app_name, task.start_time)
            candidate = matched.get("target_dir") if matched else None
            if candidate and candidate.exists() and candidate.is_dir():
                target_dir = candidate
        except Exception as match_err:
            logger.warning(f"按任务时间匹配运行目录失败 ({task_id}): {match_err}")

    if not target_dir:
        raise HTTPException(status_code=404, detail="该任务尚未关联物理运行目录，无法生成报告")

    try:
        from utils.report_generator import ReportGenerator
        from utils.evidence_index import index_run_evidences

        reporter = ReportGenerator(target_dir)
        out_html = reporter.generate_html(disable_push=True, update_hub=False)
        rel_path = target_dir.resolve().relative_to(RUNS_DIR.resolve()).as_posix()
        report_url = f"/reports/runs/{rel_path}/report.html"

        task.run_dir = rel_path
        task.report_url = report_url
        db.commit()

        # 更新证据索引，纳入新生成的 report.html
        try:
            index_run_evidences(db, task.id, target_dir)
        except Exception:
            pass

        return {
            "code": 200,
            "success": True,
            "task_id": task.id,
            "run_dir": rel_path,
            "report_url": report_url,
            "report_file": str(out_html),
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"生成单次报告失败: {e}")


@router.get(
    "/api/tasks/{task_id}/evidences",
    tags=["2. 巡检任务生命周期调度"],
    summary="查询指定任务的证据元数据索引与步骤持久化计数",
    description="返回数据库中记录的证据文件元数据（类型、本地路径、归档状态、大小与 SHA-256 校验码）以及 StepRecord 持久化数量。",
)
def get_task_evidences(
    task_id: str = FastPath(..., description="任务全局识别码"),
    db: Session = Depends(get_db),
):
    from ..models import EvidenceRecord, StepRecord

    task = db.query(TaskRun).filter(TaskRun.id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail=f"未找到任务记录: {task_id}")

    ev_rows = db.query(EvidenceRecord).filter(EvidenceRecord.task_id == task_id).all()
    steps_count = db.query(StepRecord).filter(StepRecord.task_id == task_id).count()

    return {
        "task_id": task_id,
        "run_dir": task.run_dir,
        "report_url": task.report_url,
        "persisted_steps_count": steps_count,
        "evidences_count": len(ev_rows),
        "evidences": [
            {
                "id": e.id,
                "evidence_type": e.evidence_type,
                "file_name": e.file_name,
                "local_path": e.local_path,
                "archive_path": e.archive_path,
                "archive_verified": bool(e.archive_verified),
                "file_size": e.file_size,
                "sha256": e.sha256,
                "is_cleaned": bool(e.is_cleaned),
            }
            for e in ev_rows
        ],
    }



