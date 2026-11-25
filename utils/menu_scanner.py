# -*- coding: utf-8 -*-
"""
utils/menu_scanner.py —— 离线全量菜单自动扫描与规则文档同步工具

核心特性：
1. 100% 离线、零大模型、零网络依赖：纯代码自动识别大屏一级/二级菜单结构。
2. 双引擎架构：
   - 引擎 A (Static Bundle Scanner): 直接解析本地前端构建包 (BIG_SCREEN_DIST/assets/screenConfig*.js)，
     通过纯 Python 词法/递归下降 JS 字面量解析器毫秒级提取完整菜单树、路由路径与左右分布。
   - 引擎 B (Live CDP DOM Scanner): 当项目无 screenConfig 前端包（如老 UE5 架构）时，
     通过 Electron CDP 挂载页面并在顶栏导航逐项执行物理悬停探测，离线采集全部下拉二级菜单。
3. 自动同步更新 `docs/explore_rules_<app>.md` 的“二、全量菜单结构与导航映射表”，
   完整保留上半部分交互规则，生成严格兼容 PageMapBuilder.parse_base_rules() 的 Markdown 表格。
"""

import argparse
import json
import logging
import os
import re
import sys
import time
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from config.settings import Settings, settings
from utils.env_checker import load_launcher_config, resolve_launcher_config_path

logger = logging.getLogger("utils.menu_scanner")


@dataclass
class MenuEntry:
    l1: str
    l2: str
    case_name: str
    path: str = ""
    side: str = ""
    has_dropdown: bool = True


# =============================================================================
# 纯 Python 安全 JS 对象/数组字面量解析器 (零 eval / 零 Node 依赖)
# =============================================================================

class _JSLiteralParser:
    """将压缩后的 JS 数组/对象字面量安全解析为 Python 原生结构"""

    def __init__(self, text: str, pos: int = 0):
        self.text = text
        self.n = len(text)
        self.pos = pos

    def _skip_ws(self):
        while self.pos < self.n and self.text[self.pos] in " \t\r\n":
            self.pos += 1

    def parse(self) -> Any:
        self._skip_ws()
        if self.pos >= self.n:
            raise ValueError("Unexpected EOF")
        ch = self.text[self.pos]
        if ch == "[":
            return self._parse_array()
        if ch == "{":
            return self._parse_object()
        if ch in ("'", '"', "`"):
            return self._parse_string()
        if ch == "!":
            # 处理压缩后的布尔值 !0 / !1
            self.pos += 1
            val = self.parse()
            return not bool(val)
        if ch == "-" or ch.isdigit():
            return self._parse_number()
        return self._parse_ident_or_expr()

    def _parse_string(self) -> str:
        quote = self.text[self.pos]
        self.pos += 1
        out: List[str] = []
        while self.pos < self.n:
            ch = self.text[self.pos]
            if ch == "\\":
                self.pos += 1
                if self.pos >= self.n:
                    break
                esc = self.text[self.pos]
                esc_map = {
                    "n": "\n",
                    "r": "\r",
                    "t": "\t",
                    "b": "\b",
                    "f": "\f",
                    "\\": "\\",
                    "'": "'",
                    '"': '"',
                    "`": "`",
                    "/": "/",
                }
                if esc in esc_map:
                    out.append(esc_map[esc])
                    self.pos += 1
                elif esc == "u":
                    hex_str = self.text[self.pos + 1:self.pos + 5]
                    if len(hex_str) == 4 and all(c in "0123456789abcdefABCDEF" for c in hex_str):
                        out.append(chr(int(hex_str, 16)))
                        self.pos += 5
                    else:
                        out.append(esc)
                        self.pos += 1
                elif esc == "x":
                    hex_str = self.text[self.pos + 1:self.pos + 3]
                    if len(hex_str) == 2 and all(c in "0123456789abcdefABCDEF" for c in hex_str):
                        out.append(chr(int(hex_str, 16)))
                        self.pos += 3
                    else:
                        out.append(esc)
                        self.pos += 1
                else:
                    out.append(esc)
                    self.pos += 1
            elif ch == quote:
                self.pos += 1
                return "".join(out)
            else:
                out.append(ch)
                self.pos += 1
        return "".join(out)

    def _parse_number(self) -> Any:
        start = self.pos
        if self.text[self.pos] == "-":
            self.pos += 1
        while self.pos < self.n and (self.text[self.pos].isdigit() or self.text[self.pos] in ".eE+-"):
            if self.text[self.pos] in "+-" and self.text[self.pos - 1] not in "eE":
                break
            self.pos += 1
        raw = self.text[start:self.pos]
        try:
            return float(raw) if ("." in raw or "e" in raw or "E" in raw) else int(raw)
        except ValueError:
            return raw

    def _parse_ident_or_expr(self) -> Any:
        if self.text.startswith("void 0", self.pos):
            self.pos += 6
            return None
        start = self.pos
        while self.pos < self.n and (self.text[self.pos].isalnum() or self.text[self.pos] in "_$."):
            self.pos += 1
        ident = self.text[start:self.pos]
        if ident == "true":
            return True
        if ident == "false":
            return False
        if ident in ("null", "undefined"):
            return None
        # 若遇到函数调用表达式（如 foo(...)），跳过括号体以防卡死
        self._skip_ws()
        if self.pos < self.n and self.text[self.pos] == "(":
            depth = 0
            while self.pos < self.n:
                c = self.text[self.pos]
                if c in ("'", '"', "`"):
                    self._parse_string()
                    continue
                if c == "(":
                    depth += 1
                elif c == ")":
                    depth -= 1
                    self.pos += 1
                    if depth <= 0:
                        break
                    continue
                self.pos += 1
        return ident

    def _parse_array(self) -> list:
        assert self.text[self.pos] == "["
        self.pos += 1
        items = []
        while self.pos < self.n:
            self._skip_ws()
            if self.pos < self.n and self.text[self.pos] == "]":
                self.pos += 1
                return items
            items.append(self.parse())
            self._skip_ws()
            if self.pos < self.n and self.text[self.pos] == ",":
                self.pos += 1
            elif self.pos < self.n and self.text[self.pos] == "]":
                self.pos += 1
                return items
            else:
                raise ValueError(f"Expected ',' or ']' at pos {self.pos}: {self.text[self.pos:self.pos+30]}")
        return items

    def _parse_object(self) -> dict:
        assert self.text[self.pos] == "{"
        self.pos += 1
        obj: Dict[str, Any] = {}
        while self.pos < self.n:
            self._skip_ws()
            if self.pos < self.n and self.text[self.pos] == "}":
                self.pos += 1
                return obj
            # 读取 key（支持引号字符串或裸标识符）
            if self.text[self.pos] in ("'", '"', "`"):
                key = self._parse_string()
            else:
                k_start = self.pos
                while self.pos < self.n and (self.text[self.pos].isalnum() or self.text[self.pos] in "_$"):
                    self.pos += 1
                key = self.text[k_start:self.pos]
                if not key:
                    raise ValueError(f"Invalid object key at pos {self.pos}: {self.text[self.pos:self.pos+30]}")
            self._skip_ws()
            if self.pos >= self.n or self.text[self.pos] != ":":
                raise ValueError(f"Expected ':' after key '{key}' at pos {self.pos}")
            self.pos += 1
            val = self.parse()
            obj[key] = val
            self._skip_ws()
            if self.pos < self.n and self.text[self.pos] == ",":
                self.pos += 1
            elif self.pos < self.n and self.text[self.pos] == "}":
                self.pos += 1
                return obj
            else:
                raise ValueError(f"Expected ',' or '}}' at pos {self.pos}: {self.text[self.pos:self.pos+30]}")
        return obj


def _extract_selector_var_name(js_text: str, app_key: str) -> Optional[str]:
    """
    从 screenConfig-*.js 的路由选择函数中识别目标应用对应的菜单数组变量名。
    支持两种 Vite/Rolldown 常见打包形态：
    1) 三元表达式: function m(){let e=`honglin`;return e===`maping`||e===`mp`?l:e===`zhaiwan`?d:e===`yulinxi`?u:e===`honglin`?f:d}
    2) if 分支:     function p(){let e=`yulinxi`;if(e===`maping`||e===`mp`)return c;...if(e===`yulinxi`)return l;...}
    """
    fn_pattern = re.compile(
        r"function\s+\w+\(\)\{let\s+(\w+)\s*=\s*(['\"`])([^'\"`]+)\2;(.*?)\}"
    )
    for m in fn_pattern.finditer(js_text):
        var_alias = m.group(1)
        default_app = m.group(3).strip()
        body = m.group(4)
        # 仅锁定包含路由分支判断的 selector 函数
        if f"{var_alias}===" not in body:
            continue

        # 优先按传入 app_key 匹配，其次回退脚本内默认打包目标 default_app
        for candidate_key in [app_key, default_app]:
            if not candidate_key:
                continue
            # 形态 A: e===`honglin`?f  或  e===`maping`||e===`mp`?l
            ternary_pat = re.compile(
                rf"{re.escape(var_alias)}===(['\"`]){re.escape(candidate_key)}\1(?:\s*\|\|[^?]+)?\?(\w+)"
            )
            tm = ternary_pat.search(body)
            if tm:
                return tm.group(2)

            # 形态 B: if(e===`yulinxi`)return l  或  if(e===`maping`||...)return c
            if_pat = re.compile(
                rf"if\([^)]*{re.escape(var_alias)}===(['\"`]){re.escape(candidate_key)}\1[^)]*\)return\s+(\w+)"
            )
            im = if_pat.search(body)
            if im:
                return im.group(2)

    return None


def _parse_var_array(js_text: str, var_name: str) -> Optional[list]:
    """从 JS 文本中查找并解析指定变量名绑定的菜单数组"""
    assign_pat = re.compile(
        rf"(?:^|[,\s;]|(?:var|let|const)\s+){re.escape(var_name)}\s*=\s*(?!=)"
    )
    for m in assign_pat.finditer(js_text):
        pos = m.end()
        while pos < len(js_text) and js_text[pos] in " \t\r\n":
            pos += 1
        if js_text.startswith("[", pos):
            # 确保是对象数组 (排除空数组或其它简单赋值)
            if pos + 1 < len(js_text) and js_text[pos + 1] == "{":
                parsed = _JSLiteralParser(js_text, pos).parse()
                if isinstance(parsed, list):
                    return parsed
        elif js_text.startswith("JSON.parse(", pos):
            str_pos = pos + len("JSON.parse(")
            while str_pos < len(js_text) and js_text[str_pos] in " \t\r\n":
                str_pos += 1
            if str_pos < len(js_text) and js_text[str_pos] in ("'", '"', "`"):
                raw_json = _JSLiteralParser(js_text, str_pos).parse()
                if isinstance(raw_json, str):
                    parsed = json.loads(raw_json)
                    if isinstance(parsed, list):
                        return parsed
    return None


def _to_case_name(item: Dict[str, Any], l1: str, l2: str) -> str:
    """为菜单项生成规范的 test_xxx 用例标识符"""
    raw = str(item.get("name") or item.get("id") or item.get("path") or "").strip("/")
    if not raw:
        raw = f"{l1}_{l2}"
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", raw).strip("_").lower()
    if not slug:
        slug = "page"
    return slug if slug.startswith("test_") else f"test_{slug}"


def _normalize_menu_tree(raw_items: List[Dict[str, Any]]) -> List[MenuEntry]:
    """按前端实际渲染顺序（left -> right，同侧按 sort 升序）归一化一级/二级菜单"""
    side_rank = {"left": 0, "right": 1}

    visible_l1 = [
        it for it in raw_items
        if isinstance(it, dict)
        and it.get("visible", True) is not False
        and str(it.get("placement", "")).lower() != "hidden"
        and str(it.get("title", "")).strip()
    ]
    visible_l1.sort(
        key=lambda it: (
            side_rank.get(str(it.get("placement", "")).lower(), 2),
            float(it.get("sort") if it.get("sort") is not None else 9999),
        )
    )

    entries: List[MenuEntry] = []
    seen_pairs = set()

    for l1_item in visible_l1:
        l1_title = str(l1_item.get("title", "")).strip()
        placement = str(l1_item.get("placement", "")).lower()
        side_label = "左侧顶栏" if placement == "left" else ("右侧顶栏" if placement == "right" else "顶部导航")
        children = l1_item.get("children") or []
        visible_children = [
            ch for ch in children
            if isinstance(ch, dict)
            and ch.get("visible", True) is not False
            and str(ch.get("placement", "")).lower() != "hidden"
            and str(ch.get("title", "")).strip()
        ]

        if visible_children:
            visible_children.sort(
                key=lambda ch: float(ch.get("sort") if ch.get("sort") is not None else 9999)
            )
            for ch in visible_children:
                l2_title = str(ch.get("title", "")).strip()
                key = (l1_title, l2_title)
                if key in seen_pairs:
                    continue
                seen_pairs.add(key)
                entries.append(
                    MenuEntry(
                        l1=l1_title,
                        l2=l2_title,
                        case_name=_to_case_name(ch, l1_title, l2_title),
                        path=str(ch.get("path") or ch.get("redirect") or "").strip(),
                        side=side_label,
                        has_dropdown=True,
                    )
                )
        else:
            key = (l1_title, l1_title)
            if key in seen_pairs:
                continue
            seen_pairs.add(key)
            entries.append(
                MenuEntry(
                    l1=l1_title,
                    l2=l1_title,
                    case_name=_to_case_name(l1_item, l1_title, l1_title),
                    path=str(l1_item.get("path") or l1_item.get("redirect") or "").strip(),
                    side=side_label,
                    has_dropdown=False,
                )
            )

    return entries


def _resolve_big_screen_dist(app_key: str) -> Optional[Path]:
    """解析目标应用的前端静态包目录 BIG_SCREEN_DIST"""
    cfg_path = resolve_launcher_config_path(app_key)
    data = load_launcher_config(cfg_path)
    if data:
        dist_str = str(data.get("BIG_SCREEN_DIST") or "").strip()
        if dist_str and Path(dist_str).is_dir():
            return Path(dist_str)
    return None


def scan_menus_static(app_key: str) -> Tuple[List[MenuEntry], str]:
    """
    引擎 A：纯静态扫描前端构建包 (BIG_SCREEN_DIST/assets/screenConfig*.js)
    返回: (菜单条目列表, 诊断信息)
    """
    dist_dir = _resolve_big_screen_dist(app_key)
    if not dist_dir:
        return [], f"未在 Launcher config.json 中找到有效的 BIG_SCREEN_DIST 目录 (app={app_key})"

    candidates = sorted((dist_dir / "assets").glob("screenConfig*.js")) if (dist_dir / "assets").is_dir() else []
    if not candidates:
        candidates = sorted(dist_dir.rglob("screenConfig*.js"))
    if not candidates:
        return [], f"前端包目录 {dist_dir} 中不包含 screenConfig*.js，无法静态提取菜单"

    sc_file = candidates[0]
    js_text = sc_file.read_text(encoding="utf-8", errors="ignore")
    var_name = _extract_selector_var_name(js_text, app_key)
    if not var_name:
        return [], f"在 {sc_file.name} 中未能识别应用 '{app_key}' 对应的菜单变量"

    raw_items = _parse_var_array(js_text, var_name)
    if not raw_items:
        return [], f"在 {sc_file.name} 中未能解析变量 '{var_name}' 的菜单数组"

    entries = _normalize_menu_tree(raw_items)
    if not entries:
        return [], f"变量 '{var_name}' 解析后无有效可见菜单项"

    return entries, f"静态解析 {sc_file} (变量 `{var_name}`)"


# =============================================================================
# 引擎 B：实机 CDP DOM 悬停扫描 (零 AI、纯 Playwright 物理悬停兜底)
# =============================================================================

def scan_menus_live(app_key: str, start_delay: float = 12.0) -> Tuple[List[MenuEntry], str]:
    """
    引擎 B：不调用大模型，直接启动目标客户端并通过 CDP DOM 探针逐项悬停顶栏一级菜单，
    采集全部真实可见的二级下拉菜单。
    """
    os.environ["ACTIVE_APP"] = app_key
    # 刷新全局 settings 单例以匹配目标应用
    refreshed = Settings()
    for k, v in refreshed.__dict__.items():
        setattr(settings, k, v)

    from core.browser import ElectronDriver

    driver = ElectronDriver()
    entries: List[MenuEntry] = []
    seen_pairs = set()

    js_find_top_nav = """
    () => {
        const vw = window.innerWidth || 2560;
        const buttons = [];
        const candidates = document.querySelectorAll('button, [role="button"], [role="menuitem"], .nav-item, [class*="menu-item"], [class*="nav"] > div, [class*="header"] button');
        const seen = new Set();
        const ignoreRe = /^(退出|关闭|隐藏|一键隐藏|一键展开|展开|收起|确定|取消|返回|\\d{2}:\\d{2}|\\d{4}[-/])/;

        for (const el of candidates) {
            const r = el.getBoundingClientRect();
            if (r.width < 36 || r.height < 20 || r.height > 120) continue;
            if (r.top < 0 || r.top > 140 || r.left < 0 || r.right > vw) continue;
            const style = window.getComputedStyle(el);
            if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') continue;
            const txt = (el.innerText || '').trim().replace(/\\s+/g, ' ');
            if (!txt || txt.length > 16 || txt.length < 2) continue;
            if (ignoreRe.test(txt)) continue;
            if (!/[\\u4e00-\\u9fa5]/.test(txt)) continue;
            const key = txt + '@' + Math.round(r.left / 10);
            if (seen.has(key)) continue;
            seen.add(key);
            buttons.push({
                text: txt,
                x: Math.round(r.left + r.width / 2),
                y: Math.round(r.top + r.height / 2),
                left: r.left,
                bottom: r.bottom
            });
        }
        buttons.sort((a, b) => a.left - b.left);
        return buttons;
    }
    """

    js_find_dropdown = """
    (parentBtn) => {
        const items = [];
        const seen = new Set();
        const containers = document.querySelectorAll('.el-dropdown-menu, .ant-dropdown, [class*="dropdown"], [class*="submenu"], [class*="popover"], [role="menu"]');
        for (const box of containers) {
            const br = box.getBoundingClientRect();
            const bs = window.getComputedStyle(box);
            if (br.width <= 10 || br.height <= 10 || bs.display === 'none' || bs.visibility === 'hidden' || bs.opacity === '0') continue;
            if (br.top > 480 || br.bottom < parentBtn.bottom - 15) continue;
            if (Math.abs((br.left + br.width / 2) - parentBtn.x) > 360) continue;

            const children = box.querySelectorAll('li, a, button, [role="menuitem"], div, span');
            for (const ch of children) {
                if (ch.children.length > 2) continue;
                const cr = ch.getBoundingClientRect();
                const cs = window.getComputedStyle(ch);
                if (cr.width <= 10 || cr.height <= 10 || cs.display === 'none' || cs.visibility === 'hidden') continue;
                const txt = (ch.innerText || '').trim().replace(/\\s+/g, ' ');
                if (!txt || txt.length > 24 || txt === parentBtn.text) continue;
                if (!/[\\u4e00-\\u9fa5]/.test(txt)) continue;
                if (seen.has(txt)) continue;
                seen.add(txt);
                items.push(txt);
            }
        }
        return items;
    }
    """

    try:
        page = driver.start()
        driver.wait(start_delay)
        frames = getattr(page, "frames", None) or [page.main_frame]

        nav_buttons_with_frame = []
        for frame in frames:
            try:
                if frame.is_detached():
                    continue
                frame_offset = {"x": 0, "y": 0}
                try:
                    el = frame.frame_element()
                    box = el.bounding_box() if el else None
                    if box:
                        frame_offset = {"x": box["x"], "y": box["y"]}
                except Exception:
                    pass
                btns = frame.evaluate(js_find_top_nav) or []
                for b in btns:
                    b["abs_x"] = int(round(b["x"] + frame_offset["x"]))
                    b["abs_y"] = int(round(b["y"] + frame_offset["y"]))
                    nav_buttons_with_frame.append((frame, b))
            except Exception:
                continue

        # 合并跨 frame 同名顶栏按钮并按水平坐标排序
        nav_buttons_with_frame.sort(key=lambda pair: pair[1]["abs_x"])

        for frame, btn in nav_buttons_with_frame:
            l1 = btn["text"]
            driver.hover(btn["abs_x"], btn["abs_y"], delay_after=0.45)
            sub_items: List[str] = []
            try:
                sub_items = frame.evaluate(js_find_dropdown, btn) or []
            except Exception:
                sub_items = []

            if sub_items:
                for l2 in sub_items:
                    if (l1, l2) in seen_pairs:
                        continue
                    seen_pairs.add((l1, l2))
                    entries.append(
                        MenuEntry(
                            l1=l1,
                            l2=l2,
                            case_name=_to_case_name({}, l1, l2),
                            side="顶部导航",
                            has_dropdown=True,
                        )
                    )
            else:
                if (l1, l1) not in seen_pairs:
                    seen_pairs.add((l1, l1))
                    entries.append(
                        MenuEntry(
                            l1=l1,
                            l2=l1,
                            case_name=_to_case_name({}, l1, l1),
                            side="顶部导航",
                            has_dropdown=False,
                        )
                    )
    finally:
        driver.close()

    return entries, f"实机 CDP DOM 悬停扫描 (app={app_key})"


def scan_menus(app_key: str, mode: str = "auto") -> Tuple[List[MenuEntry], str]:
    """统一入口：auto 模式下优先静态极速解析，未命中再回退实机 CDP 扫描"""
    mode = (mode or "auto").strip().lower()
    if mode in ("auto", "static"):
        entries, msg = scan_menus_static(app_key)
        if entries or mode == "static":
            return entries, msg
        logger.info(f"ℹ️ {msg}，自动切换至引擎 B（实机 CDP 悬停扫描）...")
    return scan_menus_live(app_key)


# =============================================================================
# Markdown 规则文档同步写入器 (严格兼容 PageMapBuilder.parse_base_rules)
# =============================================================================

def _build_default_rules_header(app_key: str) -> str:
    app_display = settings.get_app_display_name(app_key) if hasattr(settings, "get_app_display_name") else app_key
    engine_type = settings.get_app_engine_type(app_key) if hasattr(settings, "get_app_engine_type") else "ue5"
    render_desc = (
        "纯前端 Three.js / Cesium WebGL 渲染（默认左键轨道旋转）"
        if engine_type == "webgl"
        else "UE 像素流推流（WebRTC/Canvas 渲染）"
    )
    return (
        f"### 一、自主探索模式交互规则（{app_display}大屏项目）\n\n"
        "1. **菜单常显与默认初始状态**：\n"
        "   - 屏幕顶部横向常驻显示一级业务导航菜单。\n"
        "2. **菜单交互机制与悬停展开**：\n"
        "   - 具备下拉子菜单的一级菜单需先 `hover` 悬停展开后再点击二级菜单；无下拉子菜单的独立一级菜单可直接点击进入。\n"
        "3. **防误触与破坏性按钮禁止点击**：\n"
        "   - 严禁点击退出、关机、关闭系统或“一键隐藏/收起面板”按钮。\n"
        f"4. **三维渲染规范**：\n"
        f"   - 中央三维数字孪生场景采用 {render_desc}，3D 交互仅使用 `rotate_3d`、`zoom`、`canvas_stress_drag`。\n"
        "5. **接口与数据断言规则**：\n"
        "   - 严格遵守矿山大屏“三大铁律”：UI 必须忠于 API，动态必须流动，数据不能违背物理常识。\n\n"
    )


def format_menu_markdown_section(app_key: str, entries: List[MenuEntry]) -> str:
    app_display = settings.get_app_display_name(app_key) if hasattr(settings, "get_app_display_name") else app_key
    lines = [
        f"### 二、全量菜单结构与导航映射表（{app_display}实际大屏基准）",
        "",
        "| 序号 | 一级菜单 | 二级菜单 | 用例名称 | 备注 |",
        "|:---:|---|---|---|---|",
    ]
    for idx, entry in enumerate(entries, 1):
        route_hint = f"（路由: `{entry.path}`）" if entry.path else ""
        if entry.has_dropdown:
            remark = f"{entry.side} · 悬停【{entry.l1}】展开下拉项点击进入{route_hint}"
        else:
            remark = f"{entry.side} · 点击【{entry.l1}】直接进入{route_hint}"
        lines.append(
            f"| **{idx}** | **{entry.l1}** | {entry.l2} | {entry.case_name} | {remark} |"
        )
    lines.append("")
    return "\n".join(lines)


def update_explore_rules_doc(app_key: str, entries: List[MenuEntry], dry_run: bool = False) -> Path:
    """将扫描结果同步至 docs/explore_rules_<app_key>.md，保留上半部分交互规则"""
    docs_dir = PROJECT_ROOT / "docs"
    docs_dir.mkdir(parents=True, exist_ok=True)
    doc_path = docs_dir / f"explore_rules_{app_key}.md"

    section_md = format_menu_markdown_section(app_key, entries)
    if doc_path.exists():
        existing = doc_path.read_text(encoding="utf-8")
        marker = re.search(r"^###\s*二、", existing, flags=re.MULTILINE)
        if marker:
            header = existing[:marker.start()].rstrip() + "\n\n"
        else:
            header = existing.rstrip() + "\n\n"
    else:
        header = _build_default_rules_header(app_key)

    new_content = header + section_md
    if not dry_run:
        doc_path.write_text(new_content, encoding="utf-8")
    return doc_path


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    parser = argparse.ArgumentParser(description="离线全量菜单自动扫描与规则文档同步工具 (零 AI / 零网络)")
    parser.add_argument("--app", type=str, help="指定应用代号 (如 honglin, yulinxi, zhaiwan)")
    parser.add_argument("--all", action="store_true", help="批量扫描 config.yaml 中全部应用")
    parser.add_argument("--mode", choices=["auto", "static", "live"], default="auto", help="扫描引擎模式 (默认 auto: 静态优先)")
    parser.add_argument("--write", action="store_true", help="将扫描结果写入 docs/explore_rules_<app>.md")
    parser.add_argument("--json", action="store_true", help="以 JSON 格式输出结果")
    args = parser.parse_args()

    if not args.app and not args.all:
        parser.error("请通过 --app <代号> 或 --all 指定待扫描应用")

    target_apps = settings.get_app_keys() if args.all else [args.app.strip()]
    summary = {}

    for app_key in target_apps:
        entries, source_info = scan_menus(app_key, mode=args.mode)
        summary[app_key] = {
            "source": source_info,
            "count": len(entries),
            "menus": [asdict(e) for e in entries],
        }
        if not args.json:
            print("=" * 72)
            print(f"[{app_key}] 扫描来源: {source_info} | 共识别 {len(entries)} 条菜单项")
            for idx, e in enumerate(entries, 1):
                kind = "下拉" if e.has_dropdown else "直达"
                print(f"  {idx:02d}. [{e.side}][{kind}] {e.l1} -> {e.l2}  ({e.path or '-'})")

        if entries and args.write:
            doc_path = update_explore_rules_doc(app_key, entries, dry_run=False)
            if not args.json:
                print(f"  ✅ 已写入规则文档: {doc_path}")

    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
