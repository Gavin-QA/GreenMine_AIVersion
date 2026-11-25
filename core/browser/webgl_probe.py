# -*- coding: utf-8 -*-
"""
core/browser/webgl_probe.py —— 纯前端 3D (Three.js / Cesium / MineScope WebGL) 探针 Mixin

核心职责：
1. 跨 Frame (主页面 + 同源/独立 iframe) 扫描所有可见 <canvas> 的 WebGL 上下文健康度，捕获 CONTEXT_LOST_WEBGL；
2. 采集 WebGL 画布规模与基于 requestAnimationFrame 的实时渲染帧率 (FPS)；
3. 为无伴生 UE 进程的纯前端 3D 大屏提供独立的底层存活与渲染性能感知能力。
"""

import logging
from typing import Any, Dict, List

from config.settings import settings

logger = logging.getLogger("core.browser")


class WebGLProbeMixin:
    """Three.js / Cesium 纯前端 3D 渲染健康度与帧率探针 Mixin"""

    def is_webgl_engine(self) -> bool:
        """判断当前激活应用是否采用纯前端 WebGL 3D 渲染架构"""
        return getattr(settings, "engine_type", "ue5") == "webgl"

    def probe_webgl_context_health(self) -> List[Dict[str, Any]]:
        """
        遍历主页面与全部子 Frame，检测所有非 ECharts 可见 <canvas> 的 WebGL 上下文是否丢失 (Context Lost)。
        """
        page = getattr(self, "page", None)
        if not page or page.is_closed():
            return []

        js_probe = """
        () => {
            const issues = [];
            const canvases = document.querySelectorAll('canvas');
            canvases.forEach((cv, idx) => {
                const rect = cv.getBoundingClientRect();
                if (rect.width <= 0 || rect.height <= 0) return;
                // 跳过 2D ECharts 实例画布，避免对其调用 getContext('webgl')
                if (cv.hasAttribute('_echarts_instance_') || (cv.parentElement && cv.parentElement.hasAttribute('_echarts_instance_'))) {
                    return;
                }
                try {
                    const gl = cv.getContext('webgl2', { failIfMajorPerformanceCaveat: false })
                            || cv.getContext('webgl', { failIfMajorPerformanceCaveat: false });
                    if (gl && typeof gl.isContextLost === 'function' && gl.isContextLost()) {
                        issues.push({
                            type: 'webgl_crash',
                            msg: `Canvas[#${idx}](${Math.round(rect.width)}x${Math.round(rect.height)}) WebGL 渲染上下文已丢失 (CONTEXT_LOST_WEBGL)`,
                            fatal: true
                        });
                    }
                } catch (e) {}
            });
            return issues;
        }
        """

        all_issues: List[Dict[str, Any]] = []
        frames = getattr(page, "frames", None) or [page.main_frame]
        for frame in frames:
            try:
                if frame.is_detached():
                    continue
                res = frame.evaluate(js_probe)
                if isinstance(res, list) and res:
                    frame_url = (frame.url or "")[:120]
                    for item in res:
                        if isinstance(item, dict):
                            item["frame_url"] = frame_url
                            all_issues.append(item)
            except Exception:
                continue
        return all_issues

    def probe_webgl_scene_stats(self, sample_ms: int = 350) -> Dict[str, Any]:
        """
        统计主页面及全部子 Frame 中的 Canvas / WebGL 画布规模，并采样 requestAnimationFrame 实时 FPS。
        """
        stats: Dict[str, Any] = {
            "canvas_count": 0,
            "webgl_canvas_count": 0,
            "iframe_count": 0,
            "max_canvas_size": {"width": 0, "height": 0},
            "raf_fps": None,
        }
        page = getattr(self, "page", None)
        if not page or page.is_closed():
            return stats

        js_scan = """
        () => {
            const canvases = document.querySelectorAll('canvas');
            let webglCount = 0;
            let maxW = 0;
            let maxH = 0;
            canvases.forEach((cv) => {
                const r = cv.getBoundingClientRect();
                if (r.width <= 0 || r.height <= 0) return;
                const isEcharts = cv.hasAttribute('_echarts_instance_') || (cv.parentElement && cv.parentElement.hasAttribute('_echarts_instance_'));
                if (!isEcharts) {
                    try {
                        const gl = cv.getContext('webgl2', { failIfMajorPerformanceCaveat: false })
                                || cv.getContext('webgl', { failIfMajorPerformanceCaveat: false });
                        if (gl) {
                            webglCount += 1;
                            if (r.width * r.height > maxW * maxH) {
                                maxW = Math.round(r.width);
                                maxH = Math.round(r.height);
                            }
                        }
                    } catch (e) {}
                }
            });
            return {
                canvas_count: canvases.length,
                webgl_canvas_count: webglCount,
                iframe_count: document.querySelectorAll('iframe').length,
                max_w: maxW,
                max_h: maxH
            };
        }
        """

        primary_frame = page.main_frame
        best_area = 0
        frames = getattr(page, "frames", None) or [page.main_frame]
        for frame in frames:
            try:
                if frame.is_detached():
                    continue
                res = frame.evaluate(js_scan)
                if not isinstance(res, dict):
                    continue
                stats["canvas_count"] += int(res.get("canvas_count", 0))
                stats["webgl_canvas_count"] += int(res.get("webgl_canvas_count", 0))
                stats["iframe_count"] += int(res.get("iframe_count", 0))
                w = int(res.get("max_w", 0))
                h = int(res.get("max_h", 0))
                if w * h > best_area:
                    best_area = w * h
                    stats["max_canvas_size"] = {"width": w, "height": h}
                    primary_frame = frame
            except Exception:
                continue

        sample_ms = max(150, min(1000, int(sample_ms)))
        js_raf = f"""
        () => new Promise((resolve) => {{
            if (typeof requestAnimationFrame !== 'function') {{
                resolve(null);
                return;
            }}
            let frames = 0;
            const start = performance.now();
            function tick(now) {{
                frames += 1;
                const elapsed = now - start;
                if (elapsed >= {sample_ms}) {{
                    resolve(elapsed > 0 ? Math.round((frames * 1000 / elapsed) * 10) / 10 : null);
                }} else {{
                    requestAnimationFrame(tick);
                }}
            }}
            requestAnimationFrame(tick);
        }})
        """
        try:
            fps_val = primary_frame.evaluate(js_raf)
            if isinstance(fps_val, (int, float)):
                stats["raf_fps"] = float(fps_val)
        except Exception as e:
            logger.debug(f"[WebGLProbe] rAF FPS 采样跳过: {e}")

        return stats
