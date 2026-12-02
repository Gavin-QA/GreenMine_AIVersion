# -*- coding: utf-8 -*-
"""
core/engines/base.py —— 3D 渲染引擎策略基类与通用进程树采样工具

将伴生 UE5 像素流与纯前端 WebGL (Three.js / Cesium) 的生命周期探测、健康检查、
进程指标采集与实时 FPS 采样抽象为统一契约，彻底消除跨架构条件分支与语义借壳。
"""

import logging
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Dict, List, Optional

import psutil

logger = logging.getLogger("core.engines")


class RenderEngineAdapter(ABC):
    """3D 渲染引擎适配器抽象基类"""

    engine_type: str = "base"
    display_name: str = "3D 渲染引擎"
    card_title: str = "渲染引擎 (Commit / RAM)"
    chart_title: str = "3D 渲染引擎与帧率 / GPU (CPU / 内存 / FPS)"
    fps_label: str = "FPS"
    default_orbit_button: str = "right"

    @abstractmethod
    def wait_ready(self, launcher: Any, app_cfg: Dict[str, Any], timeout: float = 40.0) -> None:
        """等待渲染引擎核心底座就绪"""

    def should_skip_startup_reload(self) -> bool:
        """启动挂载后是否跳过防御性 Ctrl+R 刷新"""
        return True

    @abstractmethod
    def startup_reload_reason(self) -> str:
        """跳过启动防御性刷新的说明日志"""

    @abstractmethod
    def reload_block_message(self) -> str:
        """拦截页面 reload() 时的引擎级安全告警文案"""

    @abstractmethod
    def probe_health(self, driver: Any) -> Dict[str, Any]:
        """探测三维渲染引擎或画布在交互后的健康状态"""

    @abstractmethod
    def collect_process_metrics(
        self,
        app_name: str,
        cfg: Dict[str, Any],
        proc_cache: Dict[int, psutil.Process],
        lock: Any,
    ) -> Dict[str, Any]:
        """采集渲染引擎进程树资源占用（返回标准 render_* 字段）"""

    @abstractmethod
    def collect_fps(
        self,
        ws: Any,
        eval_val: Dict[str, Any],
        app_name: str,
        target_page_id: str,
        fps_cache: Dict[str, Dict[str, float]],
    ) -> Optional[float]:
        """采集当前渲染引擎的实时帧率 (FPS)"""

    def snapshot_crash_baseline(self, app_name: str = "", app_cfg: Optional[Dict[str, Any]] = None) -> bool:
        """测试前锚定渲染引擎崩溃基线（默认无操作，由具体原生引擎适配器覆写）"""
        return False

    def harvest_crash_diagnostics(
        self,
        perf_timeline: Optional[List[Dict[str, Any]]] = None,
        include_ensures: bool = False,
        app_name: str = "",
    ) -> Dict[str, Any]:
        """增量收割渲染引擎崩溃现场与诊断摘要（默认返回空健康结果）"""
        return {
            "has_fatal_crash": False,
            "process_exited": False,
            "fatal_crashes": [],
            "ensure_warnings": [],
            "log_fatal_hits": [],
            "diagnostic_text": "",
        }

    # ------------------------------------------------------------------
    # 通用进程探测与采样辅助方法
    # ------------------------------------------------------------------
    @staticmethod
    def empty_process_metrics(reuses_electron_tree: bool = False) -> Dict[str, Any]:
        return {
            "render_pid": None,
            "render_cpu_percent": None,
            "render_cpu_raw_percent": None,
            "render_memory_mb": None,
            "render_commit_mb": None,
            "render_online": False,
            "reuses_electron_tree": reuses_electron_tree,
        }

    @staticmethod
    def get_process_cpu_mem(
        proc: psutil.Process,
        proc_cache: Dict[int, psutil.Process],
        lock: Any,
    ) -> Dict[str, Any]:
        """非阻塞采集单个进程的 CPU 与物理内存 (MB)"""
        with lock:
            cached = proc_cache.get(proc.pid)
            if not cached or not cached.is_running():
                proc_cache[proc.pid] = proc
                cached = proc
                try:
                    cached.cpu_percent(interval=None)
                except Exception:
                    pass
            try:
                cpu = cached.cpu_percent(interval=None)
                mem_mb = round(cached.memory_info().rss / (1024 * 1024), 2)
                return {"cpu": cpu, "mem_mb": mem_mb, "alive": True}
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                return {"cpu": 0.0, "mem_mb": 0.0, "alive": False}

    @staticmethod
    def find_app_processes(
        app_name: str,
        cfg: Dict[str, Any],
        ue_target: str = "",
    ) -> List[psutil.Process]:
        """按应用维度精确匹配伴生进程或 Electron Launcher 进程树，杜绝跨应用串线"""
        exe_path = cfg.get("exe_path", "") or ""
        exe_stem = Path(exe_path).name.lower() if exe_path else ""
        app_keyword = (app_name or "").lower()
        ue_lower = (ue_target or "").strip().lower()
        ue_stem = ue_lower.replace(".exe", "") if ue_lower else ""

        candidates: List[psutil.Process] = []
        for p in psutil.process_iter(["pid", "name", "exe"]):
            try:
                pname = (p.info.get("name") or "").lower()
                pexe = (p.info.get("exe") or "").lower()
                is_match = False
                if ue_lower and (ue_lower in pname or (ue_stem and ue_stem in pname)):
                    is_match = True
                elif exe_stem and exe_stem in pname:
                    is_match = True
                elif app_keyword and app_keyword in pexe and (
                    "se-launcher" in pname or "electron" in pname or app_keyword in pname
                ):
                    is_match = True
                if is_match:
                    candidates.append(p)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return candidates

    @staticmethod
    def check_fatal_overlay_texts(page: Any, extra_keywords: Optional[List[str]] = None) -> List[str]:
        """检查页面可见文本中是否出现致命渲染断连/崩溃告警"""
        if not page or page.is_closed():
            return []
        keywords = list(extra_keywords or []) + ["renderer process crashed"]
        js_check = """
        (kws) => {
            const errs = [];
            const bodyText = (document.body && document.body.innerText) ? document.body.innerText : '';
            const lowerBody = bodyText.toLowerCase();
            for (const kw of kws) {
                if (lowerBody.includes(String(kw).toLowerCase())) {
                    errs.push(`页面出现三维渲染异常告警文案: "${kw}"`);
                }
            }
            return errs;
        }
        """
        try:
            res = page.evaluate(js_check, keywords)
            return [str(x) for x in res if x] if isinstance(res, list) else []
        except Exception as e:
            return [f"渲染进程无响应或 JS 执行超时: {e}"]
