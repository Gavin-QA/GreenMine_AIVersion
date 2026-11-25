# -*- coding: utf-8 -*-
"""
core/engines/ue5.py —— 伴生 UE5 像素流 (WebRTC PixelStreaming) 渲染引擎适配器
"""

import logging
import time
from typing import Any, Dict, List, Optional

import psutil

from utils.system_guard import SystemMemoryGuard
from .base import RenderEngineAdapter

logger = logging.getLogger("core.engines.ue5")


class UE5EngineAdapter(RenderEngineAdapter):
    """伴生 UE5 引擎与 WebRTC 像素流适配器"""

    engine_type = "ue5"
    display_name = "伴生 UE5 引擎"
    card_title = "伴生 UE5 (Commit / RAM)"
    chart_title = "伴生 UE5 引擎与 WebRTC 像素流 / GPU (CPU / 内存 / FPS)"
    fps_label = "WebRTC FPS"
    default_orbit_button = "right"

    def wait_ready(self, launcher: Any, app_cfg: Dict[str, Any], timeout: float = 40.0) -> None:
        ue_name = str(app_cfg.get("ue_process_name") or "").strip()
        if not ue_name:
            return
        try:
            launcher.wait_for_ue_process(process_name=ue_name, timeout=timeout)
        except Exception as e:
            logger.error(f"❌ 伴生 UE 核心引擎探测失败: {e}")
            raise

    def startup_reload_reason(self) -> str:
        return "🛡️ [UE Protection] 检测到伴生 UE 引擎模式，跳过 Ctrl+R 防御性刷新以守护 WebRTC 像素流稳定。"

    def reload_block_message(self) -> str:
        return "🚫 [UE Protection] 检测到页面刷新请求已拦截！在 WebRTC 像素流架构下，严禁刷新网页以防 UE 崩溃断流！"

    def probe_health(self, driver: Any) -> Dict[str, Any]:
        page = getattr(driver, "page", None)
        if not page or page.is_closed():
            return {"healthy": False, "issues": ["Electron 页面句柄已关闭或断开"]}

        issues: List[str] = []
        if hasattr(driver, "probe_webgl_context_health"):
            for wi in driver.probe_webgl_context_health():
                issues.append(str(wi.get("msg") or "WebGL 上下文丢失"))

        js_video_check = """
        () => {
            const errs = [];
            const vw = window.innerWidth || 1920;
            const vh = window.innerHeight || 1080;
            const videos = document.querySelectorAll('video');
            videos.forEach((v, idx) => {
                const r = v.getBoundingClientRect();
                if (r.width >= vw * 0.45 && r.height >= vh * 0.45) {
                    if (v.error) {
                        errs.push(`UE5 像素流 Video[#${idx}] 媒体解码报错 (code=${v.error.code})`);
                    } else if (v.ended) {
                        errs.push(`UE5 像素流 Video[#${idx}] 推流已中断 (ended=true)`);
                    } else if (v.srcObject && (v.readyState === 0 || v.videoWidth === 0)) {
                        errs.push(`UE5 像素流 Video[#${idx}] 视频帧尺寸归零/断流 (readyState=${v.readyState}, videoWidth=${v.videoWidth})`);
                    }
                }
            });
            return errs;
        }
        """
        try:
            vid_errs = page.evaluate(js_video_check)
            if isinstance(vid_errs, list):
                issues.extend(str(x) for x in vid_errs if x)
        except Exception as e:
            issues.append(f"渲染进程无响应或 JS 执行超时: {e}")

        issues.extend(
            self.check_fatal_overlay_texts(
                page,
                extra_keywords=[
                    "WebRTC disconnected",
                    "Pixel Streaming disconnected",
                    "像素流已断开",
                    "推流连接断开",
                ],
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
        ue_target = str(cfg.get("ue_process_name") or f"{app_name}.exe").strip()
        candidates = self.find_app_processes(app_name, cfg, ue_target=ue_target)
        if not candidates:
            return self.empty_process_metrics(reuses_electron_tree=False)

        main_ue = None
        max_rss = -1
        for p in candidates:
            try:
                rss = p.memory_info().rss
                if rss > max_rss:
                    max_rss = rss
                    main_ue = p
            except Exception:
                continue

        if not main_ue:
            return self.empty_process_metrics(reuses_electron_tree=False)

        stats = self.get_process_cpu_mem(main_ue, proc_cache, lock)
        detailed_mem = SystemMemoryGuard.get_process_detailed_memory(main_ue.pid)
        logical_cores = psutil.cpu_count(logical=True) or 1
        raw_cpu = stats["cpu"]
        normalized_cpu = round(raw_cpu / logical_cores, 2) if raw_cpu is not None else None

        return {
            "render_pid": main_ue.pid,
            "render_cpu_percent": normalized_cpu,
            "render_cpu_raw_percent": round(raw_cpu, 2) if raw_cpu is not None else None,
            "render_memory_mb": stats["mem_mb"],
            "render_commit_mb": detailed_mem.get("private_mb", 0.0),
            "cpu_cores": logical_cores,
            "render_online": True,
            "reuses_electron_tree": False,
        }

    def collect_fps(
        self,
        ws: Any,
        eval_val: Dict[str, Any],
        app_name: str,
        target_page_id: str,
        fps_cache: Dict[str, Dict[str, float]],
    ) -> Optional[float]:
        if not eval_val.get("video", 0):
            return None
        now_t = time.time()
        current_frames = eval_val.get("frames", 0)
        fps_key = f"{app_name}_{target_page_id}"
        fps = None
        prev_state = fps_cache.get(fps_key)
        if prev_state and prev_state.get("time") and (now_t - prev_state["time"] > 0.5):
            dt = now_t - prev_state["time"]
            dframes = current_frames - prev_state["frames"]
            if dframes >= 0:
                fps = round(dframes / dt, 1)
        fps_cache[fps_key] = {"frames": current_frames, "time": now_t}
        return fps
