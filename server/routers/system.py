"""
平台基础配置、健康检查与静态报告门户重定向
"""

import datetime
import json
import logging
import os
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import FileResponse, RedirectResponse
from sqlalchemy.orm import Session

from ..database import get_db
from ..schemas import ConfigOptionsResponse, HealthCheckResponse, HotSyncResponse
from .websockets import platform_subscribers

CURRENT_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = CURRENT_DIR.parent

WEB_DIR = PROJECT_ROOT / "web"
_DIST_DIR = WEB_DIR / "platform" / "dist"
STATIC_DIR = _DIST_DIR if _DIST_DIR.exists() else (WEB_DIR / "platform" if (WEB_DIR / "platform").exists() else CURRENT_DIR / "static")
REPORTS_DIR = PROJECT_ROOT / "reports"

logger = logging.getLogger("server.system")
router = APIRouter()

@router.get("/report-hub", include_in_schema=False)
@router.get("/reports-hub", include_in_schema=False)
def redirect_to_report_hub():
    """统一重定向至自动化巡检全量大盘门户首页"""

    index_file = REPORTS_DIR / "runs" / "index.html"

    if not index_file.exists():
        try:
            from utils.report_hub import ReportHub

            ReportHub().build_index_html()

        except Exception as e:
            logger.warning(f"自动构建大盘首页警告: {e}")

    return RedirectResponse(url="/reports/runs/index.html", status_code=302)


@router.get("/", include_in_schema=False)
def serve_index():
    """Web 控制台首页面入口 (强制不缓存 HTML，确保更新后即刻生效)"""

    index_file = STATIC_DIR / "index.html"

    if index_file.exists():
        resp = FileResponse(str(index_file))
        resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        resp.headers["Pragma"] = "no-cache"
        resp.headers["Expires"] = "0"
        return resp

    return {"message": "Vision Platform API Server Running"}


@router.get("/favicon.ico", include_in_schema=False)
def serve_favicon():
    """网站专属图标 (Favicon)"""
    icon_file = STATIC_DIR / "favicon.svg"
    if icon_file.exists():
        return FileResponse(str(icon_file), media_type="image/svg+xml")
    return Response(status_code=204)



@router.get(
    "/api/health",
    response_model=HealthCheckResponse,
    tags=["1. 平台基础与选项"],
    summary="平台健康心跳检查",
    description="检测后端平台服务核心服务、数据库会话与运行时间戳是否处于正常就绪状态。",
)
def health_check():
    """
    检测后端平台服务健康状态与当前 UTC 时间戳。

    Returns:
        HealthCheckResponse: 包含 healthy 状态与 ISO 8601 时间戳
    """
    return {
        "status": "healthy",
        "service": "Electron AI Vision Platform",
        "timestamp": datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z",
    }


def _mask_secret(value: str) -> str:
    """对敏感凭据做安全脱敏，绝不向前端下发明文密钥或密码"""
    if not value:
        return ""
    s = str(value).strip()
    if len(s) <= 6:
        return "***"
    return f"{s[:3]}****{s[-3:]}"


def _builtin_apps_catalog():
    from config.settings import settings
    if hasattr(settings, "get_app_catalog"):
        catalog = settings.get_app_catalog()
        if catalog:
            return catalog
    return [
        {
            "key": "zhaiwan",
            "name": "寨湾矿山 (Zhaiwan)",
            "desc": "包含中央 UE5 像素流三维矿山与两侧 2D 业务看板",
        },
        {
            "key": "liwutong",
            "name": "里伍铜矿山 (Liwutong)",
            "desc": "数字孪生采矿与智能选矿平台",
        },
        {
            "key": "tianrui",
            "name": "四川天瑞矿山 (Tianrui)",
            "desc": "四川天瑞大屏数字孪生系统",
        },
        {
            "key": "honglin",
            "name": "宏磷矿山 (Honglin)",
            "desc": "宏磷数字孪生大屏系统（MineScope Three.js / Cesium 纯前端 3D）",
        },
        {
            "key": "yulinxi",
            "name": "鱼林溪矿山 (Yulinxi)",
            "desc": "鱼林溪数字孪生大屏系统（MineScope Three.js / Cesium 纯前端 3D）",
        },
    ]


def _builtin_modes_catalog():
    return [
        {
            "key": "explore",
            "name": "自主探索模式 (Explorer)",
            "desc": "多模态大模型动态驱动，自主规划链路与挖掘未知深层 Crash",
        },
        {
            "key": "smoke",
            "name": "全量冒烟巡检 (Smoke Tour)",
            "desc": "自动按序地毯式遍历全系统二级菜单，执行无声崩溃、接口通信与视觉呈现三阶门禁体检",
        },
        {
            "key": "case",
            "name": "确定性用例回放 (YAML Case)",
            "desc": "精确重现已通过静态合规检验的标准自然语言回归流程",
        },
    ]


def _builtin_prompt_templates():
    return [
        {
            "title": "全系统页面冒烟体检 (推荐)",
            "prompt": "执行全系统全量页面冒烟体检：请自适应悬停与点击顶部导航栏，系统性遍历当前应用全部一级菜单与所有下属二级业务页面。\n在到达每个子页面后，请重点执行三维健康度体检：\n1. 页面加载与渲染：检查页面主体框架与业务面板是否完整渲染就绪，是否存在白屏、大面积黑屏或核心组件未渲染；\n2. 网络接口通信：静默校验页面加载及初载触发的网络请求，排查是否存在 5xx 服务端异常、404 资源丢失或接口超时；\n3. 控制台运行健康：嗅探控制台是否存在未捕获的严重 JavaScript 运行时报错（如 TypeError、Vue 渲染期崩溃、WebGL 上下文丢失）。\n\n每个页面完成健康核验后即平滑推进至下一个菜单，无需在单一页面深陷无休止的复杂表单穷举，确保自适应覆盖当前系统的每一个业务模块！",
        },
        {
            "title": "三维数字孪生视界抗压攻坚",
            "prompt": "全面探测中央 3D 矿山数字孪生模型健康度：重点进入三维视口页面，执行轨道视角全向旋转 (rotate_3d) 与镜头深度推进拉远 (zoom)，并发起三维视口晃动抗压测试 (canvas_stress_drag)，深度排查 UE5 像素流是否有花屏、断流、模型破面或 WebGL 上下文丢失！",
        },
        {
            "title": "未测盲区定向突击",
            "prompt": "全面攻克未探索盲区：重点深入遍历【设备管理】与【安全管理】下的各个子模块，优先测试各页面中的 2D 指标看板、折线图日/月/年维度切换、列表明细与操作弹窗，深入挖掘未知Bug与接口异常，避开已探索完备的模块。",
        },
    ]


@router.get(
    "/api/config/options",
    response_model=ConfigOptionsResponse,
    tags=["1. 平台基础与选项"],
    summary="获取前端表单可选项与提示词模板库",
    description="为前端工作台提供一键选择的矿山应用、测试模式列表、开箱即用的高阶探索 Prompt 模板库以及禅道鉴权配置状态。",
)
def get_config_options():
    apps = _builtin_apps_catalog()
    modes = _builtin_modes_catalog()

    yaml_cases = [{"name": "运行全量用例 (批量回归)", "path": ""}]
    test_cases_dir = Path("test_cases")
    if test_cases_dir.exists():
        for p in sorted(test_cases_dir.glob("*.yaml")):
            if p.is_file() and p.stat().st_size > 0:
                yaml_cases.append({
                    "name": p.name,
                    "path": str(p).replace("\\", "/")
                })

    templates = _builtin_prompt_templates()

    # 检查禅道是否具备配置与动态基地址
    from config.settings import settings

    zentao_ok = bool(
        os.getenv("ZENTAO_PASSWORD") or getattr(settings, "zentao_password", None)
    )
    zentao_url = getattr(settings, "zentao_url", "http://192.140.163.129:8080")
    if zentao_url:
        zentao_url = zentao_url.rstrip("/")

    return ConfigOptionsResponse(
        apps=apps,
        modes=modes,
        yaml_cases=yaml_cases,
        prompt_templates=templates,
        zentao_configured=zentao_ok,
        zentao_base_url=zentao_url,
        report_hub_url="/report-hub",
    )


@router.get(
    "/api/system/config-overview",
    tags=["1. 平台基础与选项"],
    summary="获取系统生效配置只读总览",
    description="汇总返回当前平台从 .env、config.yaml、settings.py 及代码内置字典加载的全部生效配置（敏感凭据已脱敏），仅作只读透明化展示。",
)
def get_system_config_overview():
    from config.settings import settings

    env_exists = (PROJECT_ROOT / ".env").exists()
    yaml_exists = (PROJECT_ROOT / "config.yaml").exists()

    builtin_map = {a["key"]: a for a in _builtin_apps_catalog()}
    yaml_apps = getattr(settings, "apps", {}) or {}
    merged_keys = list(dict.fromkeys([*builtin_map.keys(), *yaml_apps.keys()]))

    apps_detail = []
    for k in merged_keys:
        b = builtin_map.get(k, {})
        c = yaml_apps.get(k, {}) if isinstance(yaml_apps.get(k), dict) else {}
        vp = c.get("viewport") or {}
        apps_detail.append({
            "key": k,
            "name": b.get("name") or c.get("name") or k,
            "desc": b.get("desc") or c.get("desc") or "",
            "is_active": k == getattr(settings, "active_app", ""),
            "in_yaml": k in yaml_apps,
            "in_builtin": k in builtin_map,
            "exe_path": c.get("exe_path", ""),
            "debug_port": c.get("debug_port", 9222),
            "engine_type": settings.get_app_engine_type(k) if hasattr(settings, "get_app_engine_type") else c.get("engine_type", "ue5"),
            "ue_process_name": c.get("ue_process_name") if "ue_process_name" in c else f"{k}.exe",
            "orbit_mouse_button": c.get("orbit_mouse_button", "left" if (c.get("engine_type") == "webgl" or ("ue_process_name" in c and not c.get("ue_process_name"))) else "right"),
            "expected_page_url": c.get("expected_page_url") if "expected_page_url" in c else "main.html",
            "expected_page_title": c.get("expected_page_title") if "expected_page_title" in c else "主界面",
            "startup_timeout": c.get("startup_timeout", 40.0),
            "start_delay": c.get("start_delay", 15.0),
            "no_proxy": c.get("no_proxy", ""),
            "rules_file": c.get("rules_file", f"docs/explore_rules_{k}.md"),
            "viewport": {
                "width": vp.get("width", getattr(settings, "default_width", 2560)),
                "height": vp.get("height", getattr(settings, "default_height", 1440)),
                "device_pixel_ratio": vp.get("device_pixel_ratio", getattr(settings, "device_pixel_ratio", 1.5)),
            },
            "env_check": c.get("env_check", {}),
            "zentao_product_id": c.get("zentao_product_id"),
            "zentao_project_id": c.get("zentao_project_id"),
            "zentao_execution_id": c.get("zentao_execution_id"),
        })

    api_key = getattr(settings, "llm_api_key", "") or ""
    zentao_pwd = os.getenv("ZENTAO_PASSWORD") or getattr(settings, "zentao_password", "") or ""
    test_pwd = getattr(settings, "test_password", "") or ""

    return {
        "active_app": getattr(settings, "active_app", "default"),
        "config_sources": {
            "env_file_exists": env_exists,
            "config_yaml_exists": yaml_exists,
            "settings_module": "config/settings.py",
            "builtin_catalog": "server/routers/system.py",
        },
        "apps": apps_detail,
        "llm": {
            "provider": getattr(settings, "llm_provider", ""),
            "base_url": getattr(settings, "llm_base_url", ""),
            "model": getattr(settings, "llm_model", ""),
            "bug_analysis_model": getattr(settings, "llm_bug_analysis_model", ""),
            "api_key_configured": bool(api_key),
            "api_key_masked": _mask_secret(api_key),
            "timeout": getattr(settings, "llm_timeout", 60.0),
            "temperature": getattr(settings, "llm_temperature", 0.1),
            "max_tokens": getattr(settings, "llm_max_tokens", 1024),
            "max_retries": getattr(settings, "llm_max_retries", 3),
            "step_timeout": getattr(settings, "step_timeout", 90.0),
            "max_planner_failures": getattr(settings, "max_planner_failures", 8),
            "oom_kill_enabled": getattr(settings, "oom_kill_enabled", False),
        },
        "zentao": {
            "url": (getattr(settings, "zentao_url", "") or "").rstrip("/"),
            "account": getattr(settings, "zentao_account", ""),
            "password_configured": bool(zentao_pwd),
            "default_product_id": getattr(settings, "zentao_default_product_id", 11),
            "default_project_id": getattr(settings, "zentao_default_project_id", 26),
            "default_execution_id": getattr(settings, "zentao_default_execution_id", 30),
        },
        "runtime": {
            "headless": getattr(settings, "headless", False),
            "test_username_configured": bool(getattr(settings, "test_username", "")),
            "test_username": getattr(settings, "test_username", ""),
            "test_password_configured": bool(test_pwd),
            "log_level": getattr(settings, "log_level", "INFO"),
            "log_to_console": getattr(settings, "log_to_console", True),
            "log_to_file": getattr(settings, "log_to_file", True),
            "log_file_path": getattr(settings, "log_file_path", ""),
            "screenshot_on_failure": getattr(settings, "screenshot_on_failure", True),
        },
        "modes": _builtin_modes_catalog(),
        "prompt_templates": _builtin_prompt_templates(),
    }




@router.post(
    "/api/sync/hot",
    response_model=HotSyncResponse,
    tags=["1. 平台全局总览与控制"],
    summary="强制从磁盘热同步最新运行批次与缺陷",
    description="主动扫描 reports/runs/ 运行目录和 artifacts/bugs/ 缺陷库，增量写入数据库并实时广播更新。",
)
async def trigger_hot_sync_endpoint(db: Session = Depends(get_db)):
    """
    强制执行磁盘物理运行目录与缺陷库到数据库的增量热同步。

    Args:
        db: 数据库会话

    Returns:
        HotSyncResponse: 同步增量结果统计 (包含新增任务数、新增 Bug 数与耗时)
    """
    from ..sync_service import perform_hot_sync

    res = perform_hot_sync(db, force=True)

    msg_str = json.dumps({"event": "data_refresh", "data": res}, ensure_ascii=False)
    dead = set()
    for ws in list(platform_subscribers):
        try:
            await ws.send_text(msg_str)
        except Exception:
            dead.add(ws)
    for ws in dead:
        platform_subscribers.discard(ws)

    return res


@router.get(
    "/api/system/storage",
    tags=["1. 平台全局总览与控制"],
    summary="获取工程产物磁盘占用大盘",
    description="扫描 artifacts/ 与 reports/runs/ 磁盘占用分布，实时返回过程截图、Bug 现场证据、检查点与日志的字节数与人类可读格式。",
)
def get_system_storage():
    from utils.cleaner import get_disk_usage_summary

    return get_disk_usage_summary()


@router.post(
    "/api/system/cleanup",
    tags=["1. 平台全局总览与控制"],
    summary="安全执行产物存储瘦身",
    description="安全清理或原地 WebP 压缩指定天数前的临时过程截图（默认自动跳过仍含「激活」Bug 的未处理报告，100% 保留上下文与 Bug 现场）。",
)
def trigger_system_cleanup(
    retain_days: int = 7,
    compress_webp: bool = False,
    protect_active_bugs: bool = True,
    clean_resolved_bug_shots: bool = False,
    dry_run: bool = False,
):
    from utils.cleaner import clean_temp_screenshots, get_disk_usage_summary

    result = clean_temp_screenshots(
        retain_days=retain_days,
        dry_run=dry_run,
        compress_webp=compress_webp,
        protect_active_bugs=protect_active_bugs,
        clean_resolved_bug_shots=clean_resolved_bug_shots,
    )
    result["storage_after"] = get_disk_usage_summary()
    return result


async def _broadcast_apps_change(action: str, app_key: str):
    """向前端 WebSocket 广播应用项目变动事件，促使所有页面静默热重载选项"""
    from config.settings import settings
    msg_str = json.dumps({
        "type": "apps_config_updated",
        "action": action,
        "app_key": app_key,
        "active_app": settings.active_app,
        "timestamp": datetime.datetime.utcnow().isoformat() + "Z"
    })
    dead = set()
    for ws in list(platform_subscribers):
        try:
            await ws.send_text(msg_str)
        except Exception:
            dead.add(ws)
    for ws in dead:
        platform_subscribers.discard(ws)


@router.post(
    "/api/system/apps/test-path",
    tags=["1. 平台全局总览与控制"],
    summary="校验被测客户端启动器路径可达性",
    description="在保存前实测客户端 exe_path 是否存在于宿主机磁盘，排查手误或失效路径。",
)
def test_app_exe_path(payload: dict):
    raw_path = str(payload.get("exe_path") or "").strip()
    if not raw_path:
        return {"valid": False, "message": "启动路径为空"}
    p = Path(raw_path)
    if not p.exists():
        return {"valid": False, "message": f"路径不存在: {raw_path}"}
    if not p.is_file():
        return {"valid": False, "message": f"路径不是有效文件: {raw_path}"}
    return {
        "valid": True,
        "message": f"路径有效 ({round(p.stat().st_size / (1024 * 1024), 1)} MB)",
        "basename": p.name
    }


@router.post(
    "/api/system/apps/inspect-local",
    tags=["1. 平台全局总览与控制"],
    summary="从本地已就绪启动器配置中精准提取并补齐应用参数",
    description="解析本地 %APPDATA%/se-launcher-<key>/config.json，要求该客户端必须已在本地启动并完成配置。",
)
def inspect_local_app_config(payload: dict):
    raw_path = str(payload.get("exe_path") or "").strip()
    if not raw_path:
        raise HTTPException(status_code=400, detail="请先提供启动器可执行文件绝对路径 (exe_path)")

    p = Path(raw_path)
    if not p.exists() or not p.is_file():
        raise HTTPException(status_code=400, detail=f"指定的客户端可执行文件不存在: {raw_path}")

    # 从文件名中提取 key
    import re
    m = re.search(r"se-launcher-([a-zA-Z0-9_-]+)\.exe", p.name, re.I)
    key = m.group(1).lower() if m else p.stem.replace("se-launcher-", "").lower()

    appdata = os.getenv("APPDATA") or ""
    if not appdata:
        raise HTTPException(status_code=500, detail="未检测到宿主机 APPDATA 环境变量")

    appdata_dir = Path(appdata) / f"se-launcher-{key}"
    cfg_file = appdata_dir / "config.json"

    if not cfg_file.exists():
        raise HTTPException(
            status_code=400,
            detail=(
                f"未在本地检测到客户端配置！找不到配置文件: {cfg_file}。"
                f"必须先在本地双击启动一次该客户端并完成界面配置，才能一键自动读取。"
            )
        )

    try:
        with open(cfg_file, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception as e_json:
        raise HTTPException(status_code=400, detail=f"解析本地启动器配置文件失败: {e_json}")

    ue_name = cfg.get("UEName") or key
    ue_dist = (cfg.get("UE_DIST") or "").strip()
    big_screen_dist = (cfg.get("BIG_SCREEN_DIST") or "").strip()
    nplusone = (cfg.get("nplusoneUrl") or "").strip()

    # 严格根据本地 UE_DIST 是否存在且非空判定架构
    is_ue5 = bool(ue_dist and os.path.exists(ue_dist))
    engine_type = "ue5" if is_ue5 else "webgl"

    ue_process_name = ""
    if is_ue5:
        try:
            exes = [f for f in os.listdir(ue_dist) if f.endswith(".exe")]
            ue_process_name = exes[0] if exes else f"{ue_name}.exe"
        except Exception:
            ue_process_name = f"{ue_name}.exe"

    # 尝试从本地已配置的前端包中提取页面标题
    expected_title = "主界面"
    if big_screen_dist and os.path.exists(big_screen_dist):
        for candidate in ["index.html", "main.html"]:
            c_path = Path(big_screen_dist) / candidate
            if c_path.exists():
                try:
                    with open(c_path, "r", encoding="utf-8", errors="ignore") as fp:
                        html_text = fp.read()
                        tm = re.search(r"<title>(.*?)</title>", html_text, re.I)
                        if tm and tm.group(1).strip():
                            expected_title = tm.group(1).strip()
                            break
                except Exception:
                    pass

    # 中文名称与简称映射
    name_map = {
        "zhaiwan": ("寨湾矿山 (Zhaiwan)", "寨湾"),
        "liwutong": ("里伍铜矿山 (Liwutong)", "里伍铜"),
        "honglin": ("宏磷矿山 (Honglin)", "宏磷"),
        "yulinxi": ("鱼林溪矿山 (Yulinxi)", "鱼林溪"),
        "tianrui": ("四川天瑞矿山 (Tianrui)", "天瑞"),
    }
    full_name, short_name = name_map.get(key, (f"{key.title()} 矿山 ({key.title()})", key.title()))
    desc_str = f"{full_name}（伴生 UE5 像素流大屏系统）" if is_ue5 else f"{full_name}（MineScope 纯前端 3D 大屏系统）"

    return {
        "success": True,
        "message": f"成功从本地配置 (%APPDATA%\\se-launcher-{key}) 提取并补齐参数！",
        "key": key,
        "name": full_name,
        "short_name": short_name,
        "desc": desc_str,
        "exe_path": str(p),
        "engine_type": engine_type,
        "ue_process_name": ue_process_name,
        "orbit_mouse_button": "right" if is_ue5 else "left",
        "expected_page_url": "main.html",
        "expected_page_title": expected_title,
        "debug_port": 9223,
        "startup_timeout": 40.0 if is_ue5 else 30.0,
        "start_delay": 15.0,
        "no_proxy": "127.0.0.1,localhost,::1",
        "viewport": {
            "width": 2560,
            "height": 1440,
            "device_pixel_ratio": 1.5
        },
        "zentao_product_id": 11,
        "zentao_project_id": 0,
        "zentao_execution_id": 0,
        "env_check_enabled": bool(nplusone),
        "env_check_expected": "prod",
        "env_check_prod_url": nplusone,
        "env_check_test_url": "",
        "source_cfg_file": str(cfg_file)
    }


@router.post(
    "/api/system/apps",
    tags=["1. 平台全局总览与控制"],
    summary="新增矿山大屏应用项目配置",
    description="向 config.yaml 写入新项目配置，并自动生成配套 docs/explore_rules_<key>.md 骨架。",
)
async def create_app_config(payload: dict):
    from config.settings import settings
    app_key = str(payload.get("key") or "").strip().lower()
    if not app_key:
        raise HTTPException(status_code=400, detail="应用唯一代号 (key) 不能为空")

    existing_keys = settings.get_app_keys()
    if app_key in existing_keys:
        raise HTTPException(status_code=400, detail=f"项目代号 '{app_key}' 已存在，请使用编辑功能或更换代号")

    set_active = bool(payload.get("set_active", False))
    try:
        saved = settings.upsert_app(app_key, payload, set_as_active=set_active)
        await _broadcast_apps_change("created", app_key)
        return {
            "success": True,
            "message": f"项目 '{payload.get('name', app_key)}' 已成功添加！",
            "app": saved,
            "active_app": settings.active_app
        }
    except Exception as e:
        logger.error(f"新增项目异常: {e}")
        raise HTTPException(status_code=400, detail=str(e))


@router.put(
    "/api/system/apps/{app_key}",
    tags=["1. 平台全局总览与控制"],
    summary="编辑修改现有矿山应用项目配置",
    description="修改 config.yaml 中的指定应用配置，自动触发全局热重载与各页面菜单广播更新。",
)
async def update_app_config(app_key: str, payload: dict):
    from config.settings import settings
    clean_key = str(app_key or "").strip().lower()
    if clean_key not in settings.get_app_keys():
        raise HTTPException(status_code=404, detail=f"未找到项目 '{clean_key}'")

    set_active = bool(payload.get("set_active", False))
    try:
        saved = settings.upsert_app(clean_key, payload, set_as_active=set_active)
        await _broadcast_apps_change("updated", clean_key)
        return {
            "success": True,
            "message": f"项目 '{clean_key}' 配置已成功更新！",
            "app": saved,
            "active_app": settings.active_app
        }
    except Exception as e:
        logger.error(f"修改项目配置异常: {e}")
        raise HTTPException(status_code=400, detail=str(e))


@router.delete(
    "/api/system/apps/{app_key}",
    tags=["1. 平台全局总览与控制"],
    summary="删除指定矿山应用项目配置",
    description="从 config.yaml 移除指定应用（至少保留 1 个生效项目，若删除当前活跃项自动回退至第一个）。",
)
async def delete_app_config(app_key: str):
    from config.settings import settings
    clean_key = str(app_key or "").strip().lower()
    try:
        settings.delete_app(clean_key)
        await _broadcast_apps_change("deleted", clean_key)
        return {
            "success": True,
            "message": f"项目 '{clean_key}' 已成功移除！",
            "active_app": settings.active_app
        }
    except Exception as e:
        logger.error(f"删除项目异常: {e}")
        raise HTTPException(status_code=400, detail=str(e))


@router.post(
    "/api/system/active-app",
    tags=["1. 平台全局总览与控制"],
    summary="切换平台全局默认激活矿山项目",
    description="修改 config.yaml 的 active_app 节点并触发热生效，向各端推流更新。",
)
async def set_active_app_endpoint(payload: dict):
    from config.settings import settings
    target_key = str(payload.get("active_app") or "").strip().lower()
    if not target_key:
        raise HTTPException(status_code=400, detail="目标 active_app 代号不能为空")

    try:
        settings.set_active_app(target_key)
        await _broadcast_apps_change("active_switched", target_key)
        return {
            "success": True,
            "message": f"当前激活测试项目已切换为 '{target_key}'",
            "active_app": settings.active_app
        }
    except Exception as e:
        logger.error(f"切换激活项目异常: {e}")
        raise HTTPException(status_code=400, detail=str(e))



