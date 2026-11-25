# -*- coding: utf-8 -*-
"""
core/engines/webgl.py —— 纯前端 3D (Three.js / Cesium / MineScope WebGL) 渲染引擎适配器
"""

import json
import logging
from typing import Any, Dict, List, Optional

import psutil

from utils.system_guard import SystemMemoryGuard
from .base import RenderEngineAdapter

logger = logging.getLogger("core.engines.webgl")


class WebGLEngineAdapter(RenderEngineAdapter):
    """纯前端 Three.js / Cesium WebGL 渲染引擎适配器（无伴生 UE 进程）"""

    engine_type = "webgl"
    display_name = "WebGL 3D 渲染进程树"
    card_title = "WebGL 3D 进程树 (Commit / RAM)"
    chart_title = "WebGL 3D 渲染进程与帧率 / GPU (CPU / 内存 / FPS)"
    fps_label = "WebGL FPS"
    default_orbit_button = "left"

    def wait_ready(self, launcher: Any, app_cfg: Dict[str, Any], timeout: float = 40.0) -> None:
        logger.info("🌐 [WebGL Engine] 当前应用为纯前端 3D 渲染架构，无需等待伴生 UE 进程。")

    def startup_reload_reason(self) -> str:
        return "🛡️ [WebGL Protection] 检测到纯前端 Three.js/WebGL 3D 引擎，跳过 Ctrl+R 防御性刷新以防止 3D 资产重载卡顿。"

    def reload_block_message(self) -> str:
        return "🚫 [WebGL Protection] 检测到页面刷新请求已拦截！在纯前端 3D 大屏下严禁刷新网页以防大型模型重载卡顿，已安全转换为路由回退。"

    def probe_health(self, driver: Any) -> Dict[str, Any]:
        page = getattr(driver, "page", None)
        if not page or page.is_closed():
            return {"healthy": False, "issues": ["Electron 页面句柄已关闭或断开"]}

        issues: List[str] = []
        if hasattr(driver, "probe_webgl_context_health"):
            for wi in driver.probe_webgl_context_health():
                issues.append(str(wi.get("msg") or "WebGL 上下文丢失"))

        issues.extend(
            self.check_fatal_overlay_texts(
                page,
                extra_keywords=["CONTEXT_LOST_WEBGL", "WebGL context lost"],
            )
        )
        return {"healthy": len(issues) == 0, "issues": issues}

    def collect_process_metrics(
        self,
        app_name: str,
        cfg: Dict[str, Any],
        proc_cache: Dict[int, psutil.Process],
        lock: Any,
    ) -> Dict[str, Any]:
        candidates = self.find_app_processes(app_name, cfg, ue_target="")
        if not candidates:
            return self.empty_process_metrics(reuses_electron_tree=True)

        main_proc = None
        max_rss = -1
        total_cpu = 0.0
        total_mem_mb = 0.0
        total_commit_mb = 0.0

        for p in candidates:
            try:
                rss = p.memory_info().rss
                if rss > max_rss:
                    max_rss = rss
                    main_proc = p
            except Exception:
                continue
            stats = self.get_process_cpu_mem(p, proc_cache, lock)
            total_cpu += stats["cpu"]
            total_mem_mb += stats["mem_mb"]
            detailed = SystemMemoryGuard.get_process_detailed_memory(p.pid)
            total_commit_mb += detailed.get("private_mb", 0.0)

        if not main_proc:
            return self.empty_process_metrics(reuses_electron_tree=True)

        logical_cores = psutil.cpu_count(logical=True) or 1
        return {
            "render_pid": main_proc.pid,
            "render_cpu_percent": round(total_cpu / logical_cores, 2),
            "render_cpu_raw_percent": round(total_cpu, 2),
            "render_memory_mb": round(total_mem_mb, 2),
            "render_commit_mb": round(total_commit_mb, 2),
            "cpu_cores": logical_cores,
            "render_online": True,
            "reuses_electron_tree": True,
        }

    def collect_fps(
        self,
        ws: Any,
        eval_val: Dict[str, Any],
        app_name: str,
        target_page_id: str,
        fps_cache: Dict[str, Dict[str, float]],
    ) -> Optional[float]:
        if not eval_val.get("canvas", 0):
            return None
        raf_script = """
        (() => new Promise((resolve) => {
            if (typeof requestAnimationFrame !== 'function') { resolve(null); return; }
            let frames = 0;
            const start = performance.now();
            function tick(now) {
                frames += 1;
                const elapsed = now - start;
                if (elapsed >= 250) {
                    resolve(elapsed > 0 ? Math.round((frames * 1000 / elapsed) * 10) / 10 : null);
                } else {
                    requestAnimationFrame(tick);
                }
            }
            requestAnimationFrame(tick);
        }))()
        """
        try:
            ws.send(json.dumps({
                "id": 4,
                "method": "Runtime.evaluate",
                "params": {"expression": raf_script, "awaitPromise": True, "returnByValue": True},
            }))
            raf_raw = ws.recv()
            raf_val = json.loads(raf_raw).get("result", {}).get("result", {}).get("value")
            if isinstance(raf_val, (int, float)):
                return float(raf_val)
        except Exception as e:
            logger.debug(f"[WebGLEngineAdapter] rAF FPS 采样跳过: {e}")
        return None
