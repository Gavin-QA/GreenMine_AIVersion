"""后台任务的可观测性封装。

Starlette/FastAPI 的 BackgroundTasks 会在响应处理结束前运行；Uvicorn 关闭时
会等待这些工作。此处记录任务身份、开始/结束、耗时，并定期提示仍在运行的任务。
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from typing import Any, Callable, Dict, Optional

logger = logging.getLogger("server.background_jobs")
_jobs_lock = threading.Lock()
_active_jobs: Dict[str, Dict[str, Any]] = {}


def run_tracked_background_job(
    job_name: str,
    func: Callable[..., Any],
    *args: Any,
    warn_after_seconds: float = 10.0,
    heartbeat_seconds: float = 15.0,
    **kwargs: Any,
) -> Any:
    """执行命名后台工作，记录生命周期，并在长任务期间定期输出存活日志。"""
    job_id = uuid.uuid4().hex[:10]
    started = time.monotonic()
    done = threading.Event()
    job = {
        "job_id": job_id,
        "name": job_name,
        "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "started_monotonic": started,
        "thread": threading.current_thread().name,
    }
    with _jobs_lock:
        _active_jobs[job_id] = job

    logger.info("[后台任务] 开始 job_id=%s name=%s thread=%s", job_id, job_name, job["thread"])

    def report_long_running() -> None:
        if done.wait(max(0.1, warn_after_seconds)):
            return
        while not done.is_set():
            elapsed = time.monotonic() - started
            logger.warning(
                "[后台任务] 仍在运行 job_id=%s name=%s elapsed=%.1fs thread=%s",
                job_id,
                job_name,
                elapsed,
                job["thread"],
            )
            if done.wait(max(1.0, heartbeat_seconds)):
                return

    watchdog = threading.Thread(
        target=report_long_running,
        name=f"BgJobWatch-{job_id}",
        daemon=True,
    )
    watchdog.start()

    outcome = "completed"
    try:
        result = func(*args, **kwargs)
        return result
    except BaseException:
        outcome = "failed"
        logger.exception("[后台任务] 执行失败 job_id=%s name=%s", job_id, job_name)
        raise
    finally:
        done.set()
        elapsed = time.monotonic() - started
        with _jobs_lock:
            _active_jobs.pop(job_id, None)
        logger.info(
            "[后台任务] 结束 job_id=%s name=%s outcome=%s elapsed=%.1fs",
            job_id,
            job_name,
            outcome,
            elapsed,
        )


def add_tracked_background_task(
    background_tasks: Any,
    job_name: str,
    func: Callable[..., Any],
    *args: Any,
    **kwargs: Any,
) -> None:
    """把同步函数登记到 FastAPI BackgroundTasks，并记录排队事件。"""
    logger.info("[后台任务] 已排队 name=%s", job_name)
    background_tasks.add_task(run_tracked_background_job, job_name, func, *args, **kwargs)


def get_active_background_jobs() -> list[Dict[str, Any]]:
    """返回当前活动后台任务的只读快照，供关停诊断与健康检查使用。"""
    now = time.monotonic()
    with _jobs_lock:
        return [
            {
                "job_id": job["job_id"],
                "name": job["name"],
                "started_at": job["started_at"],
                "elapsed_seconds": round(now - job["started_monotonic"], 1),
                "thread": job["thread"],
            }
            for job in _active_jobs.values()
        ]
