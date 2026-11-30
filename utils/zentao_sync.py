"""
==============================================================================
utils/zentao_sync.py —— 禅道缺陷双向绑定与自动提单同步工具 (ZenTao Bug Sync Engine)
==============================================================================

功能与职责：
1. 身份与血缘标记：
   - 提交到禅道时，标题自动带上【AI自动化·<矿山名称>】[BUG-ID] 标识
   - 提交富文本详单，包含：触发业务路径、报错堆栈/接口失败快照、复现频次、AI 根因分析笔记、完整测试报告回溯链接
2. 双向闭环与自动回填：
   - 提交成功后自动获取禅道生成的 Bug 编号 (zentao_id)，并自动回填至全局缺陷知识库 (artifacts/bugs/global_bugs_*.json)
     以及单次运行目录中的 (reports/runs/<app>/<run_id>/bugs/<bug_id>.json)
   - 状态联动流转为“已提单”
3. 支持人工手动绑定：
   - 针对在禅道网页端已有人工建单或历史单据的情况，支持一键将本地 Bug ID 绑定至指定禅道号
"""

from __future__ import annotations

import argparse
import html
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

# Windows GBK 终端保护
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

PROJECT_ROOT = Path(__file__).parent.parent.resolve()
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from config.settings import settings
from utils.paths import GLOBAL_BUGS_DIR, get_all_run_folders

logger = logging.getLogger("zentao_sync")
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

APP_NAME_MAP = {
    **(settings.get_app_name_map() if hasattr(settings, "get_app_name_map") else {}),
    "default": "寨湾矿山"
}


class ZenTaoClient:
    def __init__(self, url: Optional[str] = None, account: Optional[str] = None, password: Optional[str] = None):
        import requests
        self.url = (url or settings.zentao_url or "http://192.140.163.129:8080").rstrip("/")
        self.account = account or settings.zentao_account or "guoxiaoqi"
        self.password = password or settings.zentao_password or ""
        self.default_product_id = getattr(settings, "zentao_default_product_id", 11) or 11
        self.default_project_id = getattr(settings, "zentao_default_project_id", 0) or 0
        self.default_execution_id = getattr(settings, "zentao_default_execution_id", 0) or 0
        self._token: Optional[str] = None
        self.session = requests.Session()
        self.session.trust_env = False  # 禁用本地系统 HTTP 代理，直连内网禅道服务器

    def get_token(self) -> str:
        """获取或复用禅道 REST API 访问令牌"""
        if self._token:
            return self._token

        token_url = f"{self.url}/api.php/v1/tokens"
        payload = {"account": self.account, "password": self.password}
        try:
            resp = self.session.post(token_url, json=payload, timeout=15)
            if resp.status_code not in (200, 201):
                raise RuntimeError(f"禅道鉴权失败 (HTTP {resp.status_code}): {resp.text}")
            res_json = resp.json()
            token = res_json.get("token")
            if not token:
                raise RuntimeError(f"响应中未包含 token: {res_json}")
            self._token = token
            return token
        except Exception as e:
            logger.error(f"连接禅道服务器 {self.url} 失败: {e}")
            raise

    def get_products(self) -> List[Dict[str, Any]]:
        """列出当前用户有权访问的禅道产品列表"""
        token = self.get_token()
        url = f"{self.url}/api.php/v1/products"
        resp = self.session.get(url, headers={"Token": token}, timeout=15)
        resp.raise_for_status()
        data = resp.json()
        return data.get("products", [])

    def get_projects(self, limit: int = 100) -> List[Dict[str, Any]]:
        """列出当前用户有权访问的禅道项目列表"""
        token = self.get_token()
        url = f"{self.url}/api.php/v1/projects?limit={limit}"
        resp = self.session.get(url, headers={"Token": token}, timeout=15)
        resp.raise_for_status()
        data = resp.json()
        return data.get("projects", [])

    def get_executions(self, project_id: int) -> List[Dict[str, Any]]:
        """列出指定项目关联的执行/迭代列表"""
        token = self.get_token()
        url = f"{self.url}/api.php/v1/projects/{int(project_id)}/executions"
        resp = self.session.get(url, headers={"Token": token}, timeout=15)
        if resp.status_code != 200:
            return []
        data = resp.json()
        return data.get("executions", [])

    def get_modules(self, product_id: int) -> List[Dict[str, Any]]:
        """列出指定产品关联的 Bug 模块列表"""
        token = self.get_token()
        url = f"{self.url}/api.php/v1/modules?id={int(product_id)}&type=bug"
        resp = self.session.get(url, headers={"Token": token}, timeout=15)
        if resp.status_code != 200:
            return []
        data = resp.json()
        return data.get("modules", [])

    def get_builds(self, project_id: int) -> List[Dict[str, Any]]:
        """列出指定项目关联的构建版本列表（按 ID 降序去重）"""
        token = self.get_token()
        url = f"{self.url}/api.php/v1/projects/{int(project_id)}/builds"
        resp = self.session.get(url, headers={"Token": token}, timeout=15)
        if resp.status_code != 200:
            return []
        data = resp.json()
        raw_builds = data.get("builds", [])
        seen = set()
        unique_builds = []
        for b in raw_builds:
            bid = b.get("id")
            if bid is None or bid in seen:
                continue
            seen.add(bid)
            unique_builds.append(b)
        unique_builds.sort(key=lambda x: int(x.get("id") or 0), reverse=True)
        return unique_builds

    def get_users(self, limit: int = 200) -> List[Dict[str, Any]]:
        """列出禅道系统成员列表"""
        token = self.get_token()
        url = f"{self.url}/api.php/v1/users?limit={int(limit)}"
        resp = self.session.get(url, headers={"Token": token}, timeout=15)
        if resp.status_code != 200:
            return []
        data = resp.json()
        return data.get("users", [])

    def upload_file(self, file_path: Path | str, timeout: tuple[int, int] = (10, 90)) -> Optional[Dict[str, Any]]:
        """
        向禅道服务器预上传附件/截图图片（支持大图轻量压缩与连接重置自动重试）
        返回: {"id": file_id, "url": "/index.php?m=file&f=read&..."} 或 None (失败时)
        """
        p = Path(file_path).resolve()
        if not p.exists() or not p.is_file():
            logger.warning(f"待上传附件不存在: {file_path}")
            return None

        token = self.get_token()
        url = f"{self.url}/api.php/v1/files"

        upload_name = p.name
        mime = "image/png" if p.suffix.lower() == ".png" else "image/jpeg"
        file_bytes = p.read_bytes()

        # 若截图超过 1.5MB，自动压缩为轻量 JPEG，避免触发禅道服务端上传体限制或连接重置
        if len(file_bytes) > 1.5 * 1024 * 1024:
            try:
                from PIL import Image
                import io

                img = Image.open(io.BytesIO(file_bytes))
                if img.mode in ("RGBA", "P"):
                    img = img.convert("RGB")
                if img.width > 1920:
                    scale = 1920.0 / float(img.width)
                    img = img.resize((1920, int(img.height * scale)), Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=85)
                file_bytes = buf.getvalue()
                upload_name = f"{p.stem}.jpg"
                mime = "image/jpeg"
                logger.info(f"🗜️ 截图体积较大，已自动轻量化压缩为 {len(file_bytes) / 1024:.0f}KB 后上传: {upload_name}")
            except Exception as ce:
                logger.debug(f"截图预压缩跳过: {ce}")

        for attempt in range(2):
            try:
                files = {"imgFile": (upload_name, file_bytes, mime)}
                headers = {"Token": token}
                if attempt > 0:
                    headers["Connection"] = "close"
                resp = self.session.post(url, files=files, headers=headers, timeout=timeout)
                if resp.status_code in (200, 201):
                    res_json = resp.json()
                    if "id" in res_json:
                        logger.info(f"📤 案发现场截图成功预上传至禅道 (fileID: {res_json['id']}): {upload_name}")
                        return res_json
                logger.warning(f"预上传附件到禅道失败 (HTTP {resp.status_code}): {resp.text}")
                return None
            except Exception as e:
                if attempt == 0:
                    logger.warning(f"预上传附件到禅道连接异常，正在新建连接重试 ({e})")
                    continue
                logger.warning(f"预上传附件到禅道异常 (重试后仍失败): {e}")
        return None

    def submit_bug(
        self,
        product_id: int,
        title: str,
        steps_html: str,
        severity: int = 3,
        pri: int = 3,
        bug_type: str = "codeerror",
        assigned_to: Optional[str] = None,
        project_id: Optional[int] = None,
        execution_id: Optional[int] = None,
        module_id: int = 0,
        deadline: Optional[str] = None,
        opened_build: Optional[List[str]] = None,
        os_name: str = "windows",
        browser_name: str = "electron",
        files: Optional[List[int]] = None,
    ) -> Dict[str, Any]:
        """向禅道提交缺陷"""
        token = self.get_token()
        url = f"{self.url}/api.php/v1/bugs"
        payload = {
            "product": int(product_id),
            "title": title,
            "steps": steps_html,
            "severity": int(severity),
            "pri": int(pri),
            "type": bug_type or "codeerror",
            "module": int(module_id or 0),
            "os": os_name or "windows",
            "browser": browser_name or "electron",
        }
        if assigned_to:
            payload["assignedTo"] = assigned_to
        if project_id:
            payload["project"] = int(project_id)
        if execution_id:
            payload["execution"] = int(execution_id)
        if deadline:
            payload["deadline"] = deadline
        if opened_build:
            payload["openedBuild"] = [str(b) for b in opened_build if str(b).strip()]
        else:
            payload["openedBuild"] = ["trunk"]
        if files:
            payload["files"] = files

        resp = self.session.post(url, json=payload, headers={"Token": token}, timeout=(10, 60))
        if resp.status_code not in (200, 201):
            raise RuntimeError(f"提交禅道缺陷失败 (HTTP {resp.status_code}): {resp.text}")
        return resp.json()

    def update_bug(
        self,
        bug_id: int,
        steps_html: Optional[str] = None,
        title: Optional[str] = None,
        severity: Optional[int] = None,
        assigned_to: Optional[str] = None,
        project_id: Optional[int] = None,
        execution_id: Optional[int] = None,
        files: Optional[List[int]] = None,
    ) -> Dict[str, Any]:
        """更新禅道已有的缺陷单据"""
        token = self.get_token()
        url = f"{self.url}/api.php/v1/bugs/{int(bug_id)}"
        payload = {}
        if steps_html:
            payload["steps"] = steps_html
        if title:
            payload["title"] = title
        if severity is not None:
            payload["severity"] = int(severity)
            payload["pri"] = int(severity)
        if assigned_to:
            payload["assignedTo"] = assigned_to
        if project_id:
            payload["project"] = int(project_id)
        if execution_id:
            payload["execution"] = int(execution_id)
        if files:
            payload["files"] = files

        resp = self.session.put(url, json=payload, headers={"Token": token}, timeout=30)
        if resp.status_code not in (200, 201):
            raise RuntimeError(f"更新禅道缺陷失败 (HTTP {resp.status_code}): {resp.text}")
        return resp.json()


def pick_default_opened_builds(
    builds: List[Dict[str, Any]],
    product_id: Optional[int] = None,
) -> List[str]:
    """
    智能挑选影响版本（openedBuild）：
    1. 若指定了 product_id 且该产品下存在构建版本，优先在对应产品版本中筛选，否则在项目全部构建版本中筛选；
    2. 优先各自挑选最近 1 条 `web` 版本和最近 1 条 `ue` 版本（合计 2 条）；
    3. 若不足 2 条，则从其余最近构建版本中补足至 2 条；若完全无版本则回退 ["trunk"]。
    """
    if not builds:
        return ["trunk"]

    pool = builds
    if product_id is not None:
        prod_matched = [b for b in builds if str(b.get("product") or "") == str(product_id)]
        if prod_matched:
            pool = prod_matched

    sorted_pool = sorted(pool, key=lambda x: int(x.get("id") or 0), reverse=True)
    selected_ids: List[str] = []

    latest_web = next((b for b in sorted_pool if "web" in str(b.get("name") or "").lower()), None)
    latest_ue = next((b for b in sorted_pool if "ue" in str(b.get("name") or "").lower()), None)

    for item in (latest_web, latest_ue):
        if item and item.get("id") is not None:
            bid = str(item["id"])
            if bid not in selected_ids:
                selected_ids.append(bid)

    if len(selected_ids) < 2:
        for b in sorted_pool:
            bid = str(b.get("id") or "")
            if bid and bid not in selected_ids:
                selected_ids.append(bid)
            if len(selected_ids) >= 2:
                break

    return selected_ids or ["trunk"]


def resolve_bug_app_key(
    bug: Optional[Dict[str, Any]],
    explicit_app: Optional[str] = None,
    global_file: Optional[Path] = None,
    run_files: Optional[List[Path]] = None,
) -> str:
    """
    智能解析 Bug 所属矿山项目 (zhaiwan / tianrui / liwutong)：
    防呆四级降级机制：
    1. 用户显式命令行参数或请求入参 (explicit_app)
    2. Bug 自身属性 (bug['app'])
    3. 全局库物理文件名 (global_file: 如 global_bugs_zhaiwan.json)
    4. 关联运行目录 / 截图路径 (run_files / screenshot: 如 reports/runs/zhaiwan/...)
    5. 关联设备或内容上下文识别 (如 zhaiwan_fan_xxx)
    6. 最终兜底 settings.active_app
    """
    # 1. 显式参数
    if explicit_app and explicit_app.strip():
        app_c = explicit_app.strip().lower()
        if app_c in APP_NAME_MAP:
            return app_c

    # 2. Bug 自身字段
    if bug and isinstance(bug, dict):
        raw_app = bug.get("app")
        if raw_app and str(raw_app).strip().lower() in APP_NAME_MAP:
            return str(raw_app).strip().lower()

    # 3. 来源全局库物理文件名
    if global_file:
        gf_str = str(global_file.name).lower()
        for k in APP_NAME_MAP:
            if f"global_bugs_{k}" in gf_str:
                return k

    # 4. 运行目录路径
    if run_files:
        for rf in run_files:
            rf_str = rf.as_posix().lower()
            for k in APP_NAME_MAP:
                if f"/runs/{k}/" in rf_str or f"\\runs\\{k}\\" in rf_str:
                    return k

    # 5. 上下文与设备/路径识别
    if bug and isinstance(bug, dict):
        text_corp = f"{bug.get('run_id', '')} {bug.get('ui_path', '')} {bug.get('screenshot', '')} {bug.get('crash_screenshot', '')} {bug.get('target_element', '')} {bug.get('title', '')} {bug.get('actual', '')}".lower()
        if any(w in text_corp for w in ("zhaiwan", "寨湾", "寨湾二期")):
            return "zhaiwan"
        if any(w in text_corp for w in ("tianrui", "天瑞", "马边")):
            return "tianrui"
        if any(w in text_corp for w in ("liwutong", "里伍", "里伍铜")):
            return "liwutong"
        if any(w in text_corp for w in ("honglin", "宏磷")):
            return "honglin"
        if any(w in text_corp for w in ("yulinxi", "鱼林溪")):
            return "yulinxi"

    # 6. 最终回退
    return getattr(settings, "active_app", "zhaiwan") or "zhaiwan"


def find_bug_in_databases(bug_id: str, app_name: Optional[str] = None) -> tuple[Optional[Dict[str, Any]], Optional[Path], List[Path]]:
    """在全局库与运行目录中精准定位 Bug 数据与对应的物理文件路径"""
    matched_bug: Optional[Dict[str, Any]] = None
    matched_global_file: Optional[Path] = None
    matched_run_files: List[Path] = []

    # 1. 查找全局库文件
    candidates = []
    if app_name:
        candidates.append(GLOBAL_BUGS_DIR / f"global_bugs_{app_name}.json")
    active_app = getattr(settings, "active_app", "zhaiwan")
    candidates.append(GLOBAL_BUGS_DIR / f"global_bugs_{active_app}.json")
    candidates.append(GLOBAL_BUGS_DIR / "global_bugs_zhaiwan.json")
    candidates.append(GLOBAL_BUGS_DIR / "global_bugs_liwutong.json")
    candidates.append(GLOBAL_BUGS_DIR / "global_bugs.json")

    # 去重
    seen_paths = set()
    unique_candidates = []
    for c in candidates:
        if c.resolve() not in seen_paths and c.exists():
            seen_paths.add(c.resolve())
            unique_candidates.append(c)

    for g_path in unique_candidates:
        try:
            with open(g_path, "r", encoding="utf-8") as f:
                bugs = json.load(f)
            for b in bugs:
                if b.get("id") == bug_id:
                    matched_bug = b
                    matched_global_file = g_path
                    break
            if matched_bug:
                break
        except Exception as e:
            logger.debug(f"读取 {g_path} 异常: {e}")

    # 2. 查找运行目录中的 bug json
    for r_dir in get_all_run_folders():
        r_bug_file = r_dir / "bugs" / f"{bug_id}.json"
        if r_bug_file.exists():
            matched_run_files.append(r_bug_file)
            if not matched_bug:
                try:
                    with open(r_bug_file, "r", encoding="utf-8") as rf:
                        matched_bug = json.load(rf)
                except Exception:
                    pass

    return matched_bug, matched_global_file, matched_run_files


def resolve_bug_assignee(bug: Dict[str, Any], override: Optional[str] = None) -> tuple[str, str, str]:
    """
    智能解析缺陷指派人：
    - 前端问题 -> 陈贻雄 (account: chenyixiong)
    - 后端问题 -> 梅本霞 (account: meibenxia)
    返回元组: (真实姓名, 禅道账号, 判定原因)
    """
    import re

    ASSIGNEE_MAP = {
        "chenyixiong": ("陈贻雄", "chenyixiong", "前端"),
        "陈贻雄": ("陈贻雄", "chenyixiong", "前端"),
        "前端": ("陈贻雄", "chenyixiong", "前端"),
        "tongjiabao": ("童佳宝", "tongjiabao", "前端"),
        "童佳宝": ("童佳宝", "tongjiabao", "前端"),
        "meibenxia": ("梅本霞", "meibenxia", "后端"),
        "梅本霞": ("梅本霞", "meibenxia", "后端"),
        "后端": ("梅本霞", "meibenxia", "后端"),
        "liyuncong": ("李云骢", "liyuncong", "数据接入"),
        "李云骢": ("李云骢", "liyuncong", "数据接入"),
        "jinzhengwu": ("靳正武", "jinzhengwu", "数据接入"),
        "靳正武": ("靳正武", "jinzhengwu", "数据接入"),
        "数据接入": ("李云骢", "liyuncong", "数据接入"),
    }

    # 1. 人工显式传参指定
    if override:
        key = override.strip().lower()
        for k, v in ASSIGNEE_MAP.items():
            if k.lower() == key:
                return v[0], v[1], f"人工指定 ({v[2]})"
        return override.strip(), override.strip(), "人工指定"

    # 2. 缺陷单据中已存在有效指派人 (且不是默认的 Unassigned)
    existing = bug.get("assignee")
    if existing and existing not in ("Unassigned", "", "待定", "未知", None):
        for k, v in ASSIGNEE_MAP.items():
            if k.lower() == str(existing).strip().lower():
                return v[0], v[1], f"历史归属 ({v[2]})"

    notes = str(bug.get("analysis_notes") or "")
    actual = str(bug.get("actual") or bug.get("error_log") or "")
    title = str(bug.get("title") or "")
    full_text = f"{title}\n{notes}\n{actual}"

    # 3. 优先根据 AI 智能初诊备注 (analysis_notes) 的研判建议
    if "建议优先联系后端" in notes or "由后端" in notes or "联系后端" in notes or "后端团队" in notes:
        return "梅本霞", "meibenxia", "AI智能初诊研判为后端问题"
    if "建议优先由前端" in notes or "建议优先联系前端" in notes or "由前端" in notes or "联系前端" in notes or "前端大屏开发" in notes:
        return "陈贻雄", "chenyixiong", "AI智能初诊研判为前端问题"

    # 4. 后端核心特征打分
    backend_score = 0
    backend_reasons = []

    # 5xx 状态码或网络底层通信错误
    if re.search(r'\b(500|502|503|504)\b|api_biz_error|httpUtils_error|ERR_CONNECTION_|ERR_EMPTY_RESPONSE|Internal Server Error', full_text, re.I):
        backend_score += 4
        backend_reasons.append("接口5xx/网络通讯异常")

    # 数据库/SQL/接口业务错误码
    if re.search(r'Unknown column|SQLException|SQL|Error 1054|code:\s*(?:7|500)\b', full_text, re.I):
        backend_score += 5
        backend_reasons.append("SQL/数据库或服务端错误码")

    # 接口缺失字段 / 缺乏后端数据支撑 / 后端上游脏数据与ERP量纲异常
    if re.search(r'缺乏后端数据支撑|缺少与.*?相关的字段|API响应数据中缺少|所有候选接口中均无对应字段|缺失关键数据源|接口未提供|未提供.*?字段', full_text):
        backend_score += 3
        backend_reasons.append("接口未提供必要业务字段")

    if re.search(r'后端接口脏数据|ERP量纲异常|接口原始字段中.*?荒谬|后端返回脏值', full_text):
        backend_score += 5
        backend_reasons.append("后端上游脏数据或ERP量纲失真")

    # 5. 前端核心特征打分
    frontend_score = 0
    frontend_reasons = []

    # JS 语法报错、无声致命崩溃、显存/内存泄漏或 WebGL 画布崩溃
    if re.search(
        r'page_error|renderer_crash|webgl_crash|前端无声致命崩溃|前端内存/显存资源泄漏|前端渲染计算异常|'
        r'JSHeap|CONTEXT_LOST_WEBGL|ChunkLoadError|Uncaught TypeError|Uncaught ReferenceError|'
        r'ResizeObserver|Cannot read propert|is not a function|ERR_CONTENT_LENGTH_MISMATCH',
        full_text,
        re.I
    ):
        frontend_score += 5
        frontend_reasons.append("前端无声崩溃/内存泄漏/WebGL渲染异常")

    # 前端图表、组件、绑定错误
    if re.search(r'前端图表渲染错误|前端渲染层错误|前端组件在动态绑定时|前端数据映射错误|样式错乱|白屏|未渲染', full_text):
        frontend_score += 4
        frontend_reasons.append("前端图表/组件渲染绑定错误")

    # 数值显示或单位换算偏差
    if re.search(r'物理不可行|单位换算|前端展示.*?与接口.*?不一致', full_text):
        frontend_score += 2
        frontend_reasons.append("UI与接口报文展示偏差")

    # 综合判定
    if backend_score > frontend_score:
        return "梅本霞", "meibenxia", f"后端特征 ({', '.join(backend_reasons)})"
    elif frontend_score > backend_score:
        return "陈贻雄", "chenyixiong", f"前端特征 ({', '.join(frontend_reasons)})"

    # 默认兜底：UI自动化测试默认指派前端大屏开发
    return "陈贻雄", "chenyixiong", "默认指派前端大屏开发"


def ensure_bug_ai_analysis(bug: Dict[str, Any], global_file: Optional[Path] = None, run_files: Optional[List[Path]] = None) -> str:
    """
    智能前置 AI 守卫：
    若 Bug 尚未拥有 AI 归因研判，提单前自动调用大模型进行实时诊断并回填本地单据，确保禅道工单具有完整分析。
    """
    notes = bug.get("analysis_notes")
    if notes and notes.strip() and notes.strip() != "AI 暂未录入复盘备注":
        return notes

    logger.info(f"🧠 [Pre-submit AI Guard] 检测到缺陷 [{bug.get('id')}] 缺少 AI 分析，正在调起大模型进行实时研判...")
    try:
        from core.vision.agent import VisionAgent
        from config import settings
        from utils.backfill_bug_analysis import analyze_single_bug

        model = getattr(settings, "bug_analysis_model", "qwen3-vl-plus") or "qwen3-vl-plus"
        agent = VisionAgent()
        formatted_notes = analyze_single_bug(agent, model, bug)
        bug["analysis_notes"] = formatted_notes

        # 立即回填到全局缺陷库和运行目录
        if global_file and global_file.exists():
            try:
                with open(global_file, "r", encoding="utf-8") as gf:
                    g_data = json.load(gf)
                for gb in g_data:
                    if gb.get("id") == bug.get("id"):
                        gb["analysis_notes"] = formatted_notes
                        break
                with open(global_file, "w", encoding="utf-8") as gf:
                    json.dump(g_data, gf, ensure_ascii=False, indent=2)
            except Exception as ge:
                logger.debug(f"回填全局库分析备注失败: {ge}")

        if run_files:
            for rf in run_files:
                try:
                    with open(rf, "r", encoding="utf-8") as rff:
                        r_data = json.load(rff)
                    r_data["analysis_notes"] = formatted_notes
                    with open(rf, "w", encoding="utf-8") as rff:
                        json.dump(r_data, rff, ensure_ascii=False, indent=2)
                except Exception as rfe:
                    logger.debug(f"回填运行单据分析备注失败: {rfe}")

        logger.info(f"✨ [Pre-submit AI Guard] 实时研判成功完成并已回填单据！")
        return formatted_notes
    except Exception as e:
        logger.warning(f"⚠️ [Pre-submit AI Guard] 自动补全 AI 分析失败 (跳过): {e}")
        return bug.get("analysis_notes") or "AI 暂未录入复盘备注"


def find_bug_screenshot(bug: Dict[str, Any], run_files: Optional[List[Path]] = None) -> Optional[Path]:
    """
    智能检索缺陷的最佳案发现场证据图片：
    1. 优先检查是否存在局部高精 ROI 切片图 (如 BUG-XXXX_roi.png 或 explore_step_<step>_roi.png)
    2. 检查单据中显式声明的 screenshot / crash_screenshot 字段
    3. 检查单次运行目录中的 bugs/ 归档快照 (BUG-XXXX.png 或 BUG-XXXX_*.png)
    4. 检查单次运行目录中的 screenshots/ 巡检动作原图
    """
    bug_id = bug.get("id")
    from utils.paths import find_run_dir

    # 1. 检查 bug 本身记录的 screenshot / crash_screenshot 属性
    raw_shot = bug.get("screenshot") or bug.get("crash_screenshot")
    if raw_shot:
        raw_p = Path(raw_shot)
        if raw_p.is_absolute() and raw_p.exists():
            roi_cand = raw_p.parent / f"{raw_p.stem}_roi{raw_p.suffix}"
            if roi_cand.exists():
                return roi_cand
            return raw_p
        rel_p = PROJECT_ROOT / raw_shot
        if rel_p.exists():
            roi_cand = rel_p.parent / f"{rel_p.stem}_roi{rel_p.suffix}"
            if roi_cand.exists():
                return roi_cand
            return rel_p

    # 2. 从 run_files 检索
    target_run_dirs: List[Path] = []
    if run_files:
        for rf in run_files:
            r_dir = rf.parent.parent
            if r_dir.exists() and r_dir not in target_run_dirs:
                target_run_dirs.append(r_dir)

    # 3. 补充从 run_id 检索
    run_id = bug.get("run_id")
    if run_id:
        r_cand = find_run_dir(run_id)
        if r_cand and r_cand not in target_run_dirs:
            target_run_dirs.append(r_cand)

    for r_dir in target_run_dirs:
        bugs_dir = r_dir / "bugs"
        shots_dir = r_dir / "screenshots"

        # 优先 1: bugs/<id>_roi.png
        if bug_id:
            roi_file = bugs_dir / f"{bug_id}_roi.png"
            if roi_file.exists():
                return roi_file

        # 优先 2: screenshots/explore_step_<global_step>_roi.png
        g_step = bug.get("global_step")
        if g_step and shots_dir.exists():
            step_roi = shots_dir / f"explore_step_{g_step}_roi.png"
            if step_roi.exists():
                return step_roi

        # 优先 3: bugs/<id>.png
        if bug_id:
            std_file = bugs_dir / f"{bug_id}.png"
            if std_file.exists():
                return std_file
            # 增量快照 bugs/<id>_*.png
            matching = sorted(bugs_dir.glob(f"{bug_id}*.png"))
            if matching:
                return matching[0]

        # 优先 4: screenshots/hover_step_<global_step>_*.png
        if g_step and shots_dir.exists():
            hover_shots = sorted(shots_dir.glob(f"hover_step_{g_step}_*.png"))
            if hover_shots:
                return hover_shots[0]
            step_shot = shots_dir / f"explore_step_{g_step}.jpg"
            if step_shot.exists():
                return step_shot
            step_shot_png = shots_dir / f"explore_step_{g_step}.png"
            if step_shot_png.exists():
                return step_shot_png

    return None


def image_to_base64_data_uri(img_path: Optional[Path], max_width: int = 900, quality: int = 75) -> Optional[str]:
    """
    将本地图片文件压缩转换为高质量且轻量化的 Base64 Data URI，供禅道富文本内嵌渲染
    """
    if not img_path:
        return None
    p = Path(img_path).resolve()
    if not p.exists() or not p.is_file():
        return None

    try:
        from PIL import Image
        import io
        import base64

        img = Image.open(p)
        if img.mode in ("RGBA", "P"):
            img = img.convert("RGB")
        if img.width > max_width:
            scale = max_width / float(img.width)
            new_height = int(img.height * scale)
            img = img.resize((max_width, new_height), Image.Resampling.LANCZOS)

        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality)
        b64_str = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"data:image/jpeg;base64,{b64_str}"
    except Exception as e:
        logger.debug(f"Pillow 压缩处理图片 {p.name} 异常 ({e})，回退原始二进制读取")
        try:
            import base64
            mime = "image/png" if p.suffix.lower() == ".png" else "image/jpeg"
            raw_b64 = base64.b64encode(p.read_bytes()).decode("ascii")
            return f"data:{mime};base64,{raw_b64}"
        except Exception as e2:
            logger.warning(f"读取图片二进制失败: {e2}")
            return None


def format_zentao_bug_title(
    raw_title: Optional[str],
    ui_path: Optional[str] = None,
    app_chinese: str = "寨湾矿山",
) -> str:
    """
    格式化提交至禅道的缺陷标题：
    保留【AI自动化·<矿山名称>】来源标识，剥离内部 [BUG-xxx] 与 [explore_/smoke_/yaml_xxx] 批次号，并将业务路径前置。
    """
    import re
    title = str(raw_title or "自动化探索发现异常").strip()
    title = re.sub(r"^【AI自动化(?:·[^】]*)?】\s*", "", title)
    title = re.sub(r"^\[BUG-\d{8}-\d+\]\s*", "", title)
    title = re.sub(r"^\[(?:explore|smoke|yaml)_\d{8}_\d+\]\s*", "", title)
    title = title.strip() or "自动化探索发现异常"

    clean_path = str(ui_path or "").strip()
    if clean_path in ("", "未知", "未知路径", "首页/未知", "未指定", "None"):
        clean_path = ""

    ai_prefix = f"【AI自动化·{app_chinese}】"
    if clean_path and not (title.startswith(f"【{clean_path}】") or title.startswith(f"[{clean_path}]")):
        return f"{ai_prefix}【{clean_path}】{title}"
    return f"{ai_prefix}{title}"


def collect_reproducible_modules(bug: Dict[str, Any]) -> List[str]:
    """汇总缺陷关联的所有去重可复现业务模块路径"""
    invalid = {"", "无", "未知", "未知路径", "首页/未知", "未指定", "None"}
    seen: List[str] = []

    def _add(val: Any):
        s = str(val or "").strip()
        if s and s not in invalid and s not in seen:
            seen.append(s)

    for m in (bug.get("affected_modules") or []):
        _add(m)
    _add(bug.get("first_ui_path"))
    _add(bug.get("ui_path"))
    for h in (bug.get("recurrence_history") or []):
        if isinstance(h, dict):
            _add(h.get("ui_path"))
    return seen


def format_bug_details_html(
    bug: Dict[str, Any],
    app_key: str,
    assignee_name: str = "",
    assignee_account: str = "",
    run_files: Optional[List[Path]] = None,
    screenshot_path: Optional[Path] = None,
    uploaded_image_url: Optional[str] = None,
) -> tuple[str, Optional[Path]]:
    """组织提交给禅道的结构化富文本内容（内嵌案发现场高精截图）"""
    app_chinese = APP_NAME_MAP.get(app_key, "寨湾矿山")
    bug_id_str = html.escape(str(bug.get("id") or "未知"))
    ui_path = html.escape(str(bug.get("ui_path") or "首页/未知"))
    actual_error = html.escape(str(bug.get("actual") or bug.get("error_log") or "无报错日志"))
    occurrences = bug.get("occurrences", 1)
    run_id = html.escape(str(bug.get("run_id") or "未知"))
    date_str = html.escape(str(bug.get("date") or bug.get("last_seen") or "未知"))
    raw_analysis = str(bug.get("analysis_notes") or "AI 暂未录入复盘备注")
    from utils.bug_analysis_expert import markdown_to_zentao_rich_html
    analysis_rich_html = markdown_to_zentao_rich_html(raw_analysis)

    if any(k in assignee_account or k in assignee_name for k in ("chenyixiong", "陈贻雄", "tongjiabao", "童佳宝")):
        assignee_role = "前端开发"
    elif any(k in assignee_account or k in assignee_name for k in ("liyuncong", "李云骢", "jinzhengwu", "靳正武")):
        assignee_role = "数据接入"
    else:
        assignee_role = "后端开发"

    # 智能查找案发现场截图：优先使用预上传至禅道的服务器URL，若未上传则回退到本地压缩Base64
    shot_file = screenshot_path or find_bug_screenshot(bug, run_files)
    shot_img_html = ""
    if uploaded_image_url:
        shot_img_html = (
            f"<hr/>"
            f"<p><strong>【案发现场快照】</strong> (凭证文件: <code>{shot_file.name if shot_file else 'screenshot.png'}</code>)</p>"
            f"<div style='margin-top:8px;'>"
            f"<img src='{uploaded_image_url}' style='max-width:100%;border-radius:6px;border:1px solid #cbd5e1;box-shadow:0 2px 8px rgba(0,0,0,0.1);' alt='Bug现场快照'/>"
            f"</div>"
        )
    elif shot_file:
        data_uri = image_to_base64_data_uri(shot_file)
        if data_uri:
            shot_img_html = (
                f"<hr/>"
                f"<p><strong>【案发现场快照】</strong> (凭证文件: <code>{shot_file.name}</code>)</p>"
                f"<div style='margin-top:8px;'>"
                f"<img src='{data_uri}' style='max-width:100%;border-radius:6px;border:1px solid #cbd5e1;box-shadow:0 2px 8px rgba(0,0,0,0.1);' alt='Bug现场快照'/>"
                f"</div>"
            )

    repro_modules = collect_reproducible_modules(bug)
    repro_modules_html = " 、 ".join(f"<code>{html.escape(m)}</code>" for m in repro_modules) if repro_modules else f"<code>{ui_path}</code>"

    html_parts = [
        f"<p><strong>【测试来源】</strong>Electron Vision AI 自动化多模态探索巡检系统</p>",
        f"<p><strong>【缺陷编号】</strong><code>{bug_id_str}</code></p>",
        f"<p><strong>【所属矿山】</strong>{app_chinese} (App: {app_key})</p>",
        f"<p><strong>【测试记录】</strong><code>{run_id}</code> (首次发现: {date_str}，历史累计复现: {occurrences} 次)</p>",
        f"<p><strong>【业务路径】</strong>📍 <code>{ui_path}</code></p>",
        f"<p><strong>【可复现模块】</strong>🔁 {repro_modules_html}</p>",
        f"<p><strong>【责任指派】</strong>👤 <strong>{assignee_name}</strong> ({assignee_role})</p>",
        f"<hr/>",
        f"<p><strong>【案发现场异常 / 接口堆栈】</strong></p>",
        f"<pre style='background:#f1f5f9;color:#0f172a;padding:10px;border-radius:4px;border:1px solid #cbd5e1;font-family:monospace;white-space:pre-wrap;'>{actual_error}</pre>",
        shot_img_html,
        f"<hr/>",
        f"<p><strong>【AI 架构师智能归因与研发整改指引】</strong></p>",
        f"{analysis_rich_html}",
    ]
    return "".join(html_parts), shot_file


def rebuild_run_reports(run_files: List[Path]):
    """异步或同步重新渲染受缺陷变更影响的运行报告及统一大盘"""
    if not run_files:
        return
    import time

    started = time.monotonic()
    affected_run_dirs = set(rf.parent.parent for rf in run_files if rf.parent.name == "bugs")
    logger.info(
        "[ReportRebuild] 开始重建缺陷关联报告 runs=%d input_files=%d",
        len(affected_run_dirs),
        len(run_files),
    )
    for rd in affected_run_dirs:
        run_started = time.monotonic()
        try:
            from utils.report_generator import ReportGenerator
            ReportGenerator(rd).generate_html(disable_push=True, update_hub=False)
            logger.info(
                "[ReportRebuild] 单次报告完成 run_dir=%s elapsed=%.1fs",
                rd,
                time.monotonic() - run_started,
            )
        except Exception as re_err:
            logger.exception("[ReportRebuild] 单次报告失败 run_dir=%s error=%s", rd, re_err)
    try:
        hub_started = time.monotonic()
        from utils.report_hub import ReportHub
        ReportHub().build_index_html()
        logger.info("[ReportRebuild] 门户索引完成 elapsed=%.1fs", time.monotonic() - hub_started)
    except Exception as hub_err:
        logger.exception("[ReportRebuild] 门户索引失败 error=%s", hub_err)
    finally:
        logger.info(
            "[ReportRebuild] 后台报告重建结束 elapsed=%.1fs",
            time.monotonic() - started,
        )


def update_bug_records(
    bug_id: str,
    zentao_id: str,
    global_file: Optional[Path],
    run_files: List[Path],
    assignee: Optional[str] = None,
    sync_reports: bool = True
) -> bool:
    """将禅道 ID、指派人 和已提单状态同步持久化写入所有目标文件"""
    zentao_id_str = str(zentao_id).strip()
    updated = False

    # 1. 更新全局缺陷库
    if global_file and global_file.exists():
        try:
            with open(global_file, "r", encoding="utf-8") as f:
                bugs = json.load(f)
            changed = False
            for b in bugs:
                if b.get("id") == bug_id:
                    b["zentao_id"] = zentao_id_str
                    b["status"] = "已提单"
                    if assignee:
                        b["assignee"] = assignee
                    changed = True
                    break
            if changed:
                with open(global_file, "w", encoding="utf-8") as f:
                    json.dump(bugs, f, ensure_ascii=False, indent=2)
                extra = f", assignee: {assignee}" if assignee else ""
                logger.info(f"💾 已更新全局缺陷库: {global_file.name} (zentao_id: {zentao_id_str}{extra})")
                updated = True
        except Exception as e:
            logger.error(f"更新全局缺陷库 {global_file} 失败: {e}")

    # 2. 更新运行目录单据
    for rf in run_files:
        try:
            with open(rf, "r", encoding="utf-8") as f:
                b_data = json.load(f)
            b_data["zentao_id"] = zentao_id_str
            b_data["status"] = "已提单"
            if assignee:
                b_data["assignee"] = assignee
            with open(rf, "w", encoding="utf-8") as f:
                json.dump(b_data, f, ensure_ascii=False, indent=2)
            logger.info(f"💾 已更新运行单据: {rf.as_posix()} (zentao_id: {zentao_id_str})")
            updated = True
        except Exception as e:
            logger.error(f"更新运行单据 {rf} 失败: {e}")

    # 3. 自动重新渲染受影响运行目录的 report.html 并更新大盘
    if updated and sync_reports:
        rebuild_run_reports(run_files)

    return updated


def main():
    parser = argparse.ArgumentParser(description="禅道缺陷双向绑定与自动提单工具")
    parser.add_argument("--list-products", action="store_true", help="列出当前禅道实例中所有可访问的产品")
    parser.add_argument("--list-projects", action="store_true", help="列出当前禅道实例中所有可访问的项目及其执行/迭代")
    parser.add_argument("--submit-bug", type=str, help="指定本地 Bug ID 并自动提交到禅道 (如 BUG-20261023-003)")
    parser.add_argument("--update-bug", type=str, help="重新研判并同步更新已在禅道创建的缺陷内容 (如 BUG-20261023-004)")
    parser.add_argument("--bind", type=str, help="指定本地 Bug ID 进行手动绑定")
    parser.add_argument("--zentao-id", type=str, help="与 --bind 搭配使用的禅道 Bug 编号 (如 852)")
    parser.add_argument("--assignee", type=str, help="指定指派人 (如 '陈贻雄' / '梅本霞'，不填则根据AI及报错智能研判)")
    parser.add_argument("--product-id", type=int, help="禅道产品 ID (默认自动匹配当前应用或读取配置)")
    parser.add_argument("--project-id", type=int, help="禅道项目 ID (默认自动匹配当前应用或读取配置)")
    parser.add_argument("--execution-id", type=int, help="禅道执行/迭代 ID (默认自动匹配当前应用或读取配置)")
    parser.add_argument("--app", type=str, help="所属矿山应用 (zhaiwan / liwutong，默认自适应)")

    args = parser.parse_args()
    client = ZenTaoClient()

    if args.list_products:
        try:
            products = client.get_products()
            print("\n📋 禅道可用产品列表 (Product List):")
            print("-" * 55)
            for p in products:
                print(f"  • ID: {p.get('id'):<4} | 名称: {p.get('name')}")
            print("-" * 55)
            print(f"👉 当前配置默认产品 ID: {client.default_product_id}\n")
        except Exception as e:
            print(f"❌ 获取产品列表失败: {e}")
            sys.exit(1)
        return

    if args.list_projects:
        try:
            projects = client.get_projects()
            print("\n📋 禅道可用项目与执行列表 (Project & Execution List):")
            print("-" * 65)
            for p in projects:
                p_id = p.get('id')
                p_name = p.get('name')
                print(f"  📂 [项目] ID: {p_id:<4} | 名称: {p_name}")
                try:
                    executions = client.get_executions(p_id)
                    for ex in executions:
                        print(f"      └── 🚀 [执行/迭代] ID: {ex.get('id'):<4} | 名称: {ex.get('name')}")
                except Exception:
                    pass
            print("-" * 65)
            print(f"👉 当前默认项目 ID: {client.default_project_id} | 默认执行 ID: {client.default_execution_id}\n")
        except Exception as e:
            print(f"❌ 获取项目列表失败: {e}")
            sys.exit(1)
        return

    if args.bind:
        bug_id = args.bind.strip()
        if not args.zentao_id:
            print("❌ 手动绑定模式必须提供 --zentao-id 参数，例如: --bind BUG-20261023-003 --zentao-id 852")
            sys.exit(1)
        zentao_id = str(args.zentao_id).strip()

        bug, g_file, r_files = find_bug_in_databases(bug_id, args.app)
        if not bug:
            print(f"❌ 在本地缺陷知识库及运行目录中未找到 Bug: {bug_id}")
            sys.exit(1)

        assignee_name = None
        if args.assignee:
            assignee_name, _, _ = resolve_bug_assignee(bug, args.assignee)

        ok = update_bug_records(bug_id, zentao_id, g_file, r_files, assignee=assignee_name)
        if ok:
            print(f"🎉 成功完成双向绑定！Bug {bug_id} ↔ 禅道 #{zentao_id} (状态联动: 已提单)")
            if assignee_name:
                print(f"👤 已更新指派人: {assignee_name}")
            print(f"🔗 禅道查看直达链接: {client.url}/index.php?m=bug&f=view&bugID={zentao_id}")
        else:
            print(f"❌ 绑定写入失败，请检查文件权限")
            sys.exit(1)
        return

    if args.update_bug:
        bug_id = args.update_bug.strip()
        bug, g_file, r_files = find_bug_in_databases(bug_id, args.app)
        if not bug:
            print(f"❌ 在本地缺陷知识库及运行目录中未找到 Bug: {bug_id}")
            sys.exit(1)

        zen_id = bug.get("zentao_id")
        if not zen_id:
            print(f"❌ 缺陷 [{bug_id}] 尚未关联禅道单号，请先使用 --submit-bug 提交！")
            sys.exit(1)

        app_key = resolve_bug_app_key(bug, explicit_app=args.app, global_file=g_file, run_files=r_files)
        app_chinese = APP_NAME_MAP.get(app_key, "寨湾矿山")
        app_cfg = settings.get_app_config(app_key)

        target_project_id = args.project_id or app_cfg.get("zentao_project_id") or client.default_project_id or None
        target_execution_id = args.execution_id or app_cfg.get("zentao_execution_id") or client.default_execution_id or None

        final_title = format_zentao_bug_title(
            bug.get("title"), ui_path=bug.get("ui_path"), app_chinese=app_chinese
        )

        # 智能前置 AI 守卫：自动补齐分析
        ensure_bug_ai_analysis(bug, g_file, r_files)

        # 智能研判责任人
        assignee_name, assignee_account, reason = resolve_bug_assignee(bug, args.assignee)

        # 预上传现场截图至禅道 (先传图再更新单据，彻底杜绝图片丢失)
        shot_file = find_bug_screenshot(bug, r_files)
        uploaded_info = None
        if shot_file:
            print(f"  • 正在预上传案发现场截图至禅道: {shot_file.name}...")
            uploaded_info = client.upload_file(shot_file)
            if uploaded_info:
                print(f"  • 案发快照预上传成功 (fileID: {uploaded_info.get('id')})")
            else:
                print("  • 预上传未成功，自动回退至内嵌压缩 Base64 兜底")

        uploaded_url = uploaded_info.get("url") if uploaded_info else None
        uploaded_file_ids = [uploaded_info["id"]] if (uploaded_info and "id" in uploaded_info) else []

        steps_html, shot_file = format_bug_details_html(
            bug, app_key, assignee_name, assignee_account,
            run_files=r_files, screenshot_path=shot_file, uploaded_image_url=uploaded_url
        )
        shot_str = f"{shot_file.name} (已成功上传并内嵌至禅道)" if uploaded_url else (f"{shot_file.name} (内嵌Base64)" if shot_file else "无可用快照")

        print(f"\n🔄 正在同步更新禅道缺陷 #{zen_id}...")
        print(f"  • 缺陷单号: #{zen_id} ({bug_id})")
        print(f"  • 标题名称: {final_title}")
        print(f"  • 所属项目: {target_project_id if target_project_id else '未关联'}")
        print(f"  • 所属执行: {target_execution_id if target_execution_id else '未关联'}")
        print(f"  • 案发凭证: {shot_str}")
        print(f"  • 指派人员: {assignee_name} ({assignee_account})")
        print(f"  • 归因判定: {reason}")

        try:
            client.update_bug(
                bug_id=int(zen_id),
                title=final_title,
                steps_html=steps_html,
                assigned_to=assignee_account,
                project_id=target_project_id,
                execution_id=target_execution_id,
                files=uploaded_file_ids if uploaded_file_ids else None,
            )
            update_bug_records(bug_id, str(zen_id), g_file, r_files, assignee=assignee_name)
            print(f"✅ 禅道缺陷 #{zen_id} 已成功刷新并同步至最新版本！")
            print(f"🔗 禅道查看直达链接: {client.url}/index.php?m=bug&f=view&bugID={zen_id}\n")
        except Exception as e:
            print(f"❌ 更新禅道缺陷失败: {e}")
            sys.exit(1)
        return

    if args.submit_bug:
        bug_id = args.submit_bug.strip()

        bug, g_file, r_files = find_bug_in_databases(bug_id, args.app)
        if not bug:
            print(f"❌ 在本地缺陷知识库及运行目录中未找到 Bug: {bug_id}")
            sys.exit(1)

        app_key = resolve_bug_app_key(bug, explicit_app=args.app, global_file=g_file, run_files=r_files)
        app_chinese = APP_NAME_MAP.get(app_key, "寨湾矿山")
        app_cfg = settings.get_app_config(app_key)

        target_product_id = args.product_id or app_cfg.get("zentao_product_id") or client.default_product_id
        target_project_id = args.project_id or app_cfg.get("zentao_project_id") or client.default_project_id or None
        target_execution_id = args.execution_id or app_cfg.get("zentao_execution_id") or client.default_execution_id or None

        final_title = format_zentao_bug_title(
            bug.get("title"), ui_path=bug.get("ui_path"), app_chinese=app_chinese
        )

        # 禅道严重度 mapping (High->2, Medium->3, Low->4, 1~4直通)
        from utils.bug_enricher import normalize_severity
        sev_int = normalize_severity(bug.get("severity", 3))

        # 智能前置 AI 守卫：自动补齐分析
        ensure_bug_ai_analysis(bug, g_file, r_files)

        # 智能研判责任人
        assignee_name, assignee_account, reason = resolve_bug_assignee(bug, args.assignee)

        # 预上传现场截图至禅道 (先传图再提交缺陷，彻底杜绝图片丢失)
        shot_file = find_bug_screenshot(bug, r_files)
        uploaded_info = None
        if shot_file:
            print(f"  • 正在预上传案发现场截图至禅道: {shot_file.name}...")
            uploaded_info = client.upload_file(shot_file)
            if uploaded_info:
                print(f"  • 案发快照预上传成功 (fileID: {uploaded_info.get('id')})")
            else:
                print("  • 预上传未成功，自动回退至内嵌压缩 Base64 兜底")

        uploaded_url = uploaded_info.get("url") if uploaded_info else None
        uploaded_file_ids = [uploaded_info["id"]] if (uploaded_info and "id" in uploaded_info) else []

        steps_html, shot_file = format_bug_details_html(
            bug, app_key, assignee_name, assignee_account,
            run_files=r_files, screenshot_path=shot_file, uploaded_image_url=uploaded_url
        )
        shot_str = f"{shot_file.name} (已成功上传并内嵌至禅道)" if uploaded_url else (f"{shot_file.name} (内嵌Base64)" if shot_file else "无可用快照")

        print(f"\n🚀 正在向禅道提交缺陷...")
        print(f"  • 禅道地址: {client.url}")
        print(f"  • 产品 ID:  {target_product_id}")
        print(f"  • 项目 ID:  {target_project_id if target_project_id else '未关联'}")
        print(f"  • 执行 ID:  {target_execution_id if target_execution_id else '未关联'}")
        print(f"  • 缺陷标题: {final_title}")
        print(f"  • 案发凭证: {shot_str}")
        print(f"  • 严重等级: {sev_int}")
        print(f"  • 指派人员: {assignee_name} ({assignee_account})")
        print(f"  • 归因判定: {reason}")

        try:
            res = client.submit_bug(
                product_id=target_product_id,
                title=final_title,
                steps_html=steps_html,
                severity=sev_int,
                pri=sev_int,
                assigned_to=assignee_account,
                project_id=target_project_id,
                execution_id=target_execution_id,
                files=uploaded_file_ids if uploaded_file_ids else None,
            )
            zen_id = res.get("id")
            if not zen_id:
                raise RuntimeError(f"提单成功但未能解析出禅道 Bug ID: {res}")

            print(f"✅ 禅道提单成功！分配单号: #{zen_id}")
            update_bug_records(bug_id, str(zen_id), g_file, r_files, assignee=assignee_name)
            print(f"🎉 本地缺陷库已自动回填关联，指派人已锁定为【{assignee_name}】，状态流转为【已提单】！")
            print(f"🔗 禅道查看直达链接: {client.url}/index.php?m=bug&f=view&bugID={zen_id}\n")
        except Exception as e:
            print(f"❌ 提单失败: {e}")
            sys.exit(1)
        return

    parser.print_help()


if __name__ == "__main__":
    main()
