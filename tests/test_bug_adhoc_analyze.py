"""在线 AI 缺陷分析与 UE 崩溃文件解析接口单元测试"""

from __future__ import annotations

import base64
import json
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from server.database import Base, get_db
from server.models import BugRecord
from server.routers import bugs as bugs_router_mod
from utils.ue_crash_harvester import UECrashHarvester


SAMPLE_CRASH_XML = """<?xml version="1.0" encoding="UTF-8"?>
<FGenericCrashContext>
  <RuntimeProperties>
    <CrashType>GPUCrash</CrashType>
    <ErrorMessage>Fatal error: D3D12 Device Hung (DXGI_ERROR_DEVICE_REMOVED)</ErrorMessage>
    <PCallStack>
      LongMang!FD3D12DynamicRHI::TerminateOnGPUCrash() [D3D12Util.cpp:891]
      LongMang!FD3D12CommandContext::RHIEndFrame() [D3D12Commands.cpp:412]
      LongMang!FRendererModule::BeginRenderingViewFamily() [SceneRendering.cpp:1024]
    </PCallStack>
    <EngineVersion>5.3.2-0+++UE5+Release-5.3</EngineVersion>
    <ProcessName>LongMang-Win64-Shipping.exe</ProcessName>
  </RuntimeProperties>
</FGenericCrashContext>
"""

SAMPLE_UE_LOG = """[2026.12.14-10.10.01:123][  0]LogInit: Display: Starting Engine
[2026.12.14-10.11.02:456][120]LogD3D12RHI: Error: GPU Crash dump Triggered
[2026.12.14-10.11.02:457][120]LogWindows: Error: Fatal error: [File:D:/build/D3D12Util.cpp] [Line: 891]
[2026.12.14-10.11.02:458][120]LogWindows: Error: Unhandled Exception: EXCEPTION_ACCESS_VIOLATION reading address 0x0000000000000010
"""

# 1x1 透明 PNG
TINY_PNG_B64 = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)


def _make_test_app_and_session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    app = FastAPI()
    app.include_router(bugs_router_mod.router)

    def _override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db
    return app, TestingSessionLocal


def test_parse_uploaded_crash_xml_and_log():
    xml_res = UECrashHarvester.parse_uploaded_crash_file(
        "CrashContext.runtime-xml",
        SAMPLE_CRASH_XML.encode("utf-8"),
    )
    assert xml_res["file_type"] == "ue_crash_xml"
    assert xml_res["crash_type"] == "GPUCrash"
    assert "D3D12 Device Hung" in xml_res["error_message"]
    assert len(xml_res["callstack_top"]) >= 2
    assert "GPUCrash" in xml_res["summary_text"]

    log_res = UECrashHarvester.parse_uploaded_crash_file(
        "LongMang.log",
        SAMPLE_UE_LOG.encode("utf-8"),
    )
    assert log_res["file_type"] == "ue_log"
    assert len(log_res["fatal_hits"]) >= 2
    assert "EXCEPTION_ACCESS_VIOLATION" in log_res["summary_text"]


def test_parse_crash_file_endpoint():
    app, _ = _make_test_app_and_session()
    client = TestClient(app)

    resp = client.post(
        "/api/bugs/parse_crash_file",
        files={"file": ("CrashContext.runtime-xml", SAMPLE_CRASH_XML.encode("utf-8"), "application/xml")},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["file_type"] == "ue_crash_xml"
    assert data["crash_type"] == "GPUCrash"
    assert "D3D12" in data["summary_text"]

    empty_resp = client.post(
        "/api/bugs/parse_crash_file",
        files={"file": ("empty.log", b"", "text/plain")},
    )
    assert empty_resp.status_code == 400


def test_analyze_adhoc_endpoint(monkeypatch):
    app, _ = _make_test_app_and_session()
    client = TestClient(app)

    # 空输入校验
    bad_resp = client.post("/api/bugs/analyze_adhoc", json={"app_name": "longmang"})
    assert bad_resp.status_code == 400

    class _DummyAgent:
        model = "qwen-vl-max-test"

    captured = {}

    def _fake_analyze(agent, model, bug, app_key=None, screenshot_base64=None, screenshots_base64=None):
        captured["bug"] = bug
        captured["app_key"] = app_key
        captured["has_img"] = bool(screenshot_base64)
        captured["img_count"] = len(screenshots_base64 or [])
        return (
            "### AI 诊断报告\n- **问题定性**：UE GPU 显存崩溃",
            {
                "category": "UE 客户端/渲染崩溃",
                "root_cause": ["D3D12 设备挂起", "显存峰值超限"],
                "fix_action": "检查渲染资源释放与贴图流送池上限",
                "recommended_assignee": "张三 (UE研发)",
            },
        )

    monkeypatch.setattr("core.vision.agent.VisionAgent", _DummyAgent)
    monkeypatch.setattr("utils.bug_analysis_expert.analyze_bug_expertly", _fake_analyze)
    monkeypatch.setattr(
        "utils.zentao_sync.resolve_bug_assignee",
        lambda _bug: ("张三", "rule", ""),
    )

    resp = client.post(
        "/api/bugs/analyze_adhoc",
        json={
            "app_name": "longmang",
            "title": "切换场景后 UE 闪退",
            "ui_path": "生产管理 > 智能选矿",
            "step": "连续切换 3 次",
            "actual_error": "DXGI_ERROR_DEVICE_REMOVED",
            "screenshots_base64": [TINY_PNG_B64, TINY_PNG_B64 + "=="],
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["app_name"] == "longmang"
    assert body["category"] == "UE 客户端/渲染崩溃"
    assert body["root_cause"] == "- D3D12 设备挂起\n- 显存峰值超限"
    assert body["resolved_assignee"] == "张三"
    assert captured["has_img"] is True
    assert captured["img_count"] == 2
    assert captured["app_key"] == "longmang"


def test_adhoc_save_endpoint(monkeypatch, tmp_path: Path):
    app, TestingSessionLocal = _make_test_app_and_session()
    client = TestClient(app)

    global_bugs_dir = tmp_path / "global_bugs"
    runs_dir = tmp_path / "runs"

    monkeypatch.setattr("utils.paths.GLOBAL_BUGS_DIR", global_bugs_dir)
    monkeypatch.setattr(
        "utils.paths.get_run_dir",
        lambda run_id=None, app=None: (runs_dir / (app or "default") / (run_id or "adhoc")),
    )

    def _fake_save_bug_to_db(record_dict):
        db = TestingSessionLocal()
        try:
            row = BugRecord(
                id=record_dict["id"],
                run_id=record_dict["run_id"],
                app_name=record_dict["app"],
                title=record_dict["title"],
                severity=record_dict["severity"],
                status=record_dict["status"],
                assignee=record_dict["assignee"],
                ui_path=record_dict["ui_path"],
                target_element=record_dict["target_element"],
                step=record_dict["step"],
                actual_error=record_dict["actual_error"],
                analysis_notes=record_dict["analysis_notes"],
                remark=record_dict.get("remark"),
                screenshot_path=record_dict.get("screenshot"),
                occurrences=record_dict.get("occurrences", 1),
            )
            db.add(row)
            db.commit()
            return row.id
        finally:
            db.close()

    monkeypatch.setattr("utils.bug_db_sync.save_bug_to_db", _fake_save_bug_to_db)

    second_png_b64 = (
        "data:image/png;base64,"
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
    )
    resp = client.post(
        "/api/bugs/adhoc_save",
        json={
            "app_name": "longmang",
            "title": "智能选矿切换闪退",
            "ui_path": "生产管理 > 智能选矿",
            "step": "切换页面",
            "actual_error": "D3D12 Device Hung",
            "severity": "High",
            "assignee": "张三 (UE研发)",
            "analysis_notes": "### 诊断\n显存溢出",
            "screenshots_base64": [TINY_PNG_B64, second_png_b64],
            "remark": "现场验证",
        },
    )
    assert resp.status_code == 200
    saved = resp.json()
    assert saved["id"].startswith("BUG-")
    assert saved["app_name"] == "longmang"
    assert saved["assignee"] == "张三"
    assert saved["severity"] == "High"
    assert saved["screenshot_path"] is not None
    assert Path(saved["screenshot_path"]).exists()

    json_file = global_bugs_dir / "global_bugs_longmang.json"
    assert json_file.exists()
    items = json.loads(json_file.read_text(encoding="utf-8"))
    assert len(items) == 1
    assert items[0]["id"] == saved["id"]
    assert len(items[0]["extra_screenshots"]) == 1
    assert Path(items[0]["extra_screenshots"][0]).exists()


def test_format_analysis_field_and_relative_path():
    from utils.bug_analysis_expert import format_analysis_field
    from utils.paths import PROJECT_ROOT

    assert format_analysis_field(["原因一", "原因二"]) == "- 原因一\n- 原因二"
    assert format_analysis_field("['原因A', '原因B']") == "- 原因A\n- 原因B"
    assert format_analysis_field("单行根因") == "单行根因"

    rel = bugs_router_mod._to_project_rel_posix(PROJECT_ROOT / "reports" / "runs" / "honglin" / "a.png")
    assert rel == "reports/runs/honglin/a.png"


def test_adhoc_history_endpoint():
    app, TestingSessionLocal = _make_test_app_and_session()
    client = TestClient(app)

    db = TestingSessionLocal()
    try:
        db.add(
            BugRecord(
                id="BUG-20261214-001",
                run_id="adhoc_20261214",
                app_name="honglin",
                title="红林手工分析问题",
                severity="Medium",
                status="激活",
                assignee="陈贻雄",
                action_type="manual_adhoc",
            )
        )
        db.add(
            BugRecord(
                id="BUG-20261214-002",
                run_id="explore_20261214",
                app_name="honglin",
                title="自动探索问题（不应出现在adhoc历史中）",
                severity="Medium",
                status="激活",
                assignee="陈贻雄",
                action_type="click",
            )
        )
        db.commit()
    finally:
        db.close()

    resp = client.get("/api/bugs/adhoc_history?app_name=honglin&limit=10")
    assert resp.status_code == 200
    items = resp.json()
    assert len(items) == 1
    assert items[0]["id"] == "BUG-20261214-001"


def test_update_active_app_in_place_preserves_comments(monkeypatch, tmp_path: Path):
    from config import settings as settings_mod

    fake_cfg = tmp_path / "config.yaml"
    fake_cfg.write_text(
        '# 顶部注释\nactive_app: "zhaiwan"   # 当前激活测试的目标软件\napps:\n  zhaiwan:\n    name: 寨湾\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(settings_mod, "PROJECT_ROOT", tmp_path)

    s = settings_mod.Settings.__new__(settings_mod.Settings)
    assert s._update_active_app_in_place("honglin") is True

    updated = fake_cfg.read_text(encoding="utf-8")
    assert '# 顶部注释' in updated
    assert 'active_app: "honglin"   # 当前激活测试的目标软件' in updated
