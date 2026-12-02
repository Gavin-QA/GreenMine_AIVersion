# -*- coding: utf-8 -*-
"""
tests/test_ue_crash_and_perf.py —— 通用 UE5 崩溃收割器、全栈显存/Commit 性能断言与多应用配置单元测试
"""

import sys
from pathlib import Path
from types import SimpleNamespace

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from config.settings import settings
from core.browser.driver import ElectronDriver
from core.engines.ue5 import UE5EngineAdapter
from utils.ue_crash_harvester import UECrashHarvester


def _write_crash_xml(crash_dir: Path, crash_type: str, err_msg: str, seconds: int = 120) -> None:
    crash_dir.mkdir(parents=True, exist_ok=True)
    xml_body = f"""<?xml version="1.0" encoding="UTF-8"?>
<FGenericCrashContext>
  <RuntimeProperties>
    <CrashType>{crash_type}</CrashType>
    <SecondsSinceStart>{seconds}</SecondsSinceStart>
    <ErrorMessage>{err_msg}</ErrorMessage>
  </RuntimeProperties>
</FGenericCrashContext>
"""
    (crash_dir / "CrashContext.runtime-xml").write_text(xml_body, encoding="utf-8")


def test_ue_crash_harvester_baseline_isolation_and_classification(tmp_path: Path):
    saved = tmp_path / "DemoUE" / "Saved"
    crashes = saved / "Crashes"
    logs = saved / "Logs"
    crashes.mkdir(parents=True)
    logs.mkdir(parents=True)

    # 1. 基线前的历史崩溃和历史报错日志必须被忽略
    _write_crash_xml(crashes / "UECC-OLD-CRASH", "Crash", "Old Fatal error before test")
    log_file = logs / "DemoUE.log"
    log_file.write_text("[2026.12.02] Fatal error: old crash before test\n", encoding="utf-8")

    harvester = UECrashHarvester(
        app_name="demo_ue",
        app_cfg={"ue_saved_dir": str(saved), "ue_process_name": ""},
    )
    assert harvester.snapshot_baseline() is True

    # 基线后未发生新异常 -> 健康
    clean_res = harvester.harvest()
    assert clean_res["has_fatal_crash"] is False
    assert clean_res["fatal_crashes"] == []
    assert clean_res["log_fatal_hits"] == []

    # 2. 新增非致命 Ensure -> 默认不判致命崩溃，归入 ensure_warnings
    _write_crash_xml(crashes / "UECC-NEW-ENSURE", "Ensure", "Ensure condition failed: SwapChain4")
    ensure_res = harvester.harvest(include_ensures=False)
    assert ensure_res["has_fatal_crash"] is False
    assert len(ensure_res["ensure_warnings"]) == 1

    # 3. 新增真实致命 Crash Dump + 日志追加 D3D12 报错 -> 立即判定致命崩溃并生成诊断文本
    _write_crash_xml(
        crashes / "UECC-NEW-FATAL",
        "GPUCrash",
        "Fatal error: DXGI_ERROR_DEVICE_REMOVED\n0x00007ff61111 DemoUE.exe!FD3D12DynamicRHI::TerminateOnGPUCrash() []",
        seconds=480,
    )
    with open(log_file, "a", encoding="utf-8") as f:
        f.write("[2026.12.02] LogD3D12RHI: Error: DXGI_ERROR_DEVICE_HUNG detected!\n")

    fatal_res = harvester.harvest()
    assert fatal_res["has_fatal_crash"] is True
    assert len(fatal_res["fatal_crashes"]) == 1
    assert fatal_res["fatal_crashes"][0]["crash_type"] == "GPUCrash"
    assert fatal_res["fatal_crashes"][0]["seconds_since_start"] == 480
    assert len(fatal_res["fatal_crashes"][0]["callstack_top"]) == 1
    assert len(fatal_res["log_fatal_hits"]) == 1
    assert fatal_res["log_fatal_hits"][0]["category"] == "GPU_DEVICE_REMOVED"

    timeline = [
        {"companion_mem_mb": 3100, "companion_commit_mb": 5200, "gpu_memory_mb": 6400, "gpu_usage_percent": 92, "webrtc_fps": 28},
        {"companion_mem_mb": 3400, "companion_commit_mb": 5800, "gpu_memory_mb": 7900, "gpu_usage_percent": 99, "webrtc_fps": 14},
    ]
    report = UECrashHarvester.format_diagnostic_report(fatal_res, perf_timeline=timeline)
    assert "UECC-NEW-FATAL" in report
    assert "DXGI_ERROR_DEVICE_HUNG" in report
    assert "UE_Commit(末/峰)=5800/5800MB" in report
    assert "GPU_VRAM(末/峰)=7900/7900MB" in report
    assert "WebRTC_FPS(末/低)=14.0/14.0" in report


def test_check_memory_leak_ue_commit_vram_and_fps_thresholds():
    # 构造轻量无浏览器依赖的 driver 实例，仅测试 check_memory_leak 核心判定逻辑
    driver = ElectronDriver.__new__(ElectronDriver)
    driver._cdp_disconnected = True
    driver.page = None
    driver.engine = SimpleNamespace()
    driver.memory_baseline = {
        "timestamp": 1000.0,
        "js_heap_used_mb": 80.0,
        "dom_nodes": 500,
        "js_event_listeners": 120,
        "echarts_instances": 0,
        "canvas_count": 0,
        "video_count": 1,
        "companion_name": "LongMang.exe",
        "companion_mem_mb": 2000.0,
        "companion_commit_mb": 3000.0,
        "gpu_memory_mb": 4000.0,
        "gpu_usage_percent": 45.0,
        "webrtc_fps": 30.0,
        "host_load_percent": 40,
        "host_avail_mb": 16000.0,
    }
    driver.memory_timeline = [dict(driver.memory_baseline)]

    healthy_snap = dict(driver.memory_baseline)
    healthy_snap.update({
        "timestamp": 1120.0,
        "companion_mem_mb": 2300.0,
        "companion_commit_mb": 3400.0,
        "gpu_memory_mb": 4500.0,
        "webrtc_fps": 26.0,
    })
    driver.record_memory_snapshot = lambda label="", set_as_baseline=False, trigger_gc=False: healthy_snap

    ok, summary, _ = driver.check_memory_leak(
        label="healthy",
        max_companion_commit_mb=8192.0,
        max_companion_growth_mb=1024.0,
        max_gpu_memory_mb=8192.0,
        max_gpu_growth_mb=1024.0,
        min_fps=15.0,
        trigger_gc=False,
    )
    assert ok is True
    assert "Commit=3400.0MB" in summary
    assert "VRAM=4500.0MB" in summary
    assert "FPS=26.0" in summary

    # 模拟 UE Commit 暴涨 + VRAM 暴涨 + WebRTC FPS 掉帧
    bad_snap = dict(driver.memory_baseline)
    bad_snap.update({
        "timestamp": 1200.0,
        "companion_mem_mb": 3500.0,
        "companion_commit_mb": 9500.0,
        "gpu_memory_mb": 9200.0,
        "webrtc_fps": 6.0,
    })
    driver.record_memory_snapshot = lambda label="", set_as_baseline=False, trigger_gc=False: bad_snap

    ok_bad, bad_summary, _ = driver.check_memory_leak(
        label="breach",
        max_companion_commit_mb=8192.0,
        max_companion_growth_mb=2048.0,
        max_gpu_memory_mb=8192.0,
        max_gpu_growth_mb=2048.0,
        min_fps=10.0,
        trigger_gc=False,
    )
    assert ok_bad is False
    assert "虚拟提交量(Commit)超限" in bad_summary
    assert "独立显卡显存(VRAM)超限" in bad_summary
    assert "独立显卡显存(VRAM)相对基线净增长超限" in bad_summary
    assert "WebRTC 像素流实时帧率跌破下限" in bad_summary


def test_longmang_standard_config_and_adapter():
    settings.reload()
    assert "longmang" in settings.get_app_keys()
    cfg = settings.get_app_config("longmang")
    assert cfg.get("engine_type") == "ue5"
    assert cfg.get("ue_process_name") == "LongMang.exe"
    assert cfg.get("env_check", {}).get("enabled") is False
    assert settings.get_app_engine_type("longmang") == "ue5"

    adapter = UE5EngineAdapter()
    # 验证按应用隔离的基线锚定接口无异常
    adapter.snapshot_crash_baseline(app_name="longmang", app_cfg=cfg)
    diag = adapter.harvest_crash_diagnostics(app_name="longmang")
    assert diag["has_fatal_crash"] is False


def test_vision_menu_scanner_engine_c_and_markdown_sync():
    from utils.menu_scanner import (
        _normalize_vision_coord,
        _scan_menus_vision_with_driver,
        format_menu_markdown_section,
    )

    assert _normalize_vision_coord(0.5, 2560) == 1280
    assert _normalize_vision_coord(50, 2560) == 1280
    assert _normalize_vision_coord(500, 2560) == 1280

    class _DummyDriver:
        def __init__(self):
            self.hovers = []
            self._shot_idx = 0

        def get_viewport_info(self):
            return {"width": 2560, "height": 1440}

        def hover(self, x, y, delay_after=0.3):
            self.hovers.append((x, y))

        def capture_screenshot_base64(self):
            self._shot_idx += 1
            return f"b64_img_{self._shot_idx}"

    class _DummyVision:
        def _call_llm(self, system_prompt="", user_prompt="", base64_image=None, base64_images=None):
            if base64_image is not None:
                return {
                    "menus": [
                        {"title": "安全管理", "x_percent": 0.44, "y_percent": 0.055},
                        {"title": "首页", "x_percent": 0.36, "y_percent": 0.055},
                        {"title": "退出", "x_percent": 0.96, "y_percent": 0.055},
                    ]
                }
            if "【首页】" in user_prompt:
                return {"has_dropdown": False, "submenus": []}
            if "【安全管理】" in user_prompt:
                return {"has_dropdown": True, "submenus": ["人员定位", "安全监测", "安全管理"]}
            return {"has_dropdown": False, "submenus": []}

    driver = _DummyDriver()
    entries, src = _scan_menus_vision_with_driver(
        driver=driver,
        app_key="longmang",
        hover_delay=0.0,
        vision_agent=_DummyVision(),
    )
    assert "Engine C" in src
    # “退出”应被过滤，“首页”排在“安全管理”之前（按 x 升序），且重名一级项不重复录入为二级项
    assert [(e.l1, e.l2, e.has_dropdown) for e in entries] == [
        ("首页", "首页", False),
        ("安全管理", "人员定位", True),
        ("安全管理", "安全监测", True),
    ]
    md = format_menu_markdown_section("longmang", entries)
    assert "### 二、全量菜单结构与导航映射表" in md
    assert "| **2** | **安全管理** | 人员定位 |" in md

