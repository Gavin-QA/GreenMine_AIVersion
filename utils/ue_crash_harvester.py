# -*- coding: utf-8 -*-
"""
utils/ue_crash_harvester.py —— 通用 UE5 崩溃现场与致命日志收割器 (Standard Product Module)

核心职责（完全通用，零项目硬编码，适用于所有 engine_type == "ue5" 应用）：
1. 自动发现目标 UE5 工程的 Saved 目录（依次尝试：显式配置 -> 运行中 UE 进程路径反推 -> Launcher config.json 的 UE_DIST）。
2. 在测试开始前锚定基线快照（已有 UECC-* 崩溃目录集合 + 活跃 .log 文件字节偏移），确保历史遗留崩溃绝不污染本次结果。
3. 在健康探测或步骤失败/收尾时增量收割：
   - 新增 UECC-* 崩溃目录并解析 CrashContext.runtime-xml（自动区分致命 Crash/Assert/GPUCrash 与非致命 Ensure）；
   - 新增 UE 日志片段中的致命错误特征（Fatal error / D3D12 Device Removed / Out of video memory / 像素流断连等）；
   - 伴生 UE 进程意外退出检测。
4. 结合内存/显存时序轨迹生成结构化诊断摘要，直接附着到标准测试报告与 Bug 档案中。
"""

import logging
import os
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import psutil

logger = logging.getLogger("utils.ue_crash_harvester")

# 非致命断言类型（Development 构建启动期常见，默认归类为告警而非致命崩溃）
NON_FATAL_CRASH_TYPES = {"ensure", "ensurealways", "stall"}

# UE 日志中代表真实致命崩溃或显存/渲染崩溃的特征正则
FATAL_LOG_PATTERNS: List[Tuple[str, re.Pattern]] = [
    ("GPU_DEVICE_REMOVED", re.compile(r"DXGI_ERROR_DEVICE_(REMOVED|HUNG|RESET)|GPU\s+Crash|D3D\s+Device\s+was\s+lost|D3D12RHI.*Fatal", re.IGNORECASE)),
    ("OUT_OF_VIDEO_MEMORY", re.compile(r"Out\s+of\s+video\s+memory|Ran\s+out\s+of\s+memory|VirtualAlloc\s+failed", re.IGNORECASE)),
    ("UE_FATAL_ERROR", re.compile(r"Fatal\s+error:|Assertion\s+failed:|Unhandled\s+Exception:|EXCEPTION_ACCESS_VIOLATION", re.IGNORECASE)),
    ("PIXEL_STREAM_FATAL", re.compile(r"LogPixelStreaming.*(Fatal|Crash|Disconnected\s+from\s+signalling)", re.IGNORECASE)),
]


class UECrashHarvester:
    """通用 UE5 崩溃与致命日志增量收割器"""

    def __init__(self, app_name: str = "", app_cfg: Optional[Dict[str, Any]] = None):
        self.app_name = app_name or ""
        self.app_cfg = dict(app_cfg or {})
        self.saved_dir: Optional[Path] = None
        self.baseline_crash_dirs: Set[str] = set()
        self.baseline_log_offsets: Dict[str, int] = {}
        self.baseline_ue_alive: bool = False
        self.baseline_ue_pid: Optional[int] = None
        self._baseline_taken: bool = False

    # ------------------------------------------------------------------
    # 1. 自动发现 UE Saved 目录（零硬编码）
    # ------------------------------------------------------------------
    @staticmethod
    def _find_saved_dir_from_root(root: Path, project_hint: str = "") -> Optional[Path]:
        """在给定 UE 发行根目录或可执行文件祖先目录中定位 <Project>/Saved 目录"""
        if not root or not root.exists():
            return None

        # 情况 A：直接传入的就是 Saved 目录
        if root.name.lower() == "saved" and root.is_dir():
            return root

        # 情况 B：优先按项目名提示匹配 <root>/<ProjectHint>/Saved
        if project_hint:
            direct = root / project_hint / "Saved"
            if direct.is_dir():
                return direct

        # 情况 C：当前目录下直接有 Saved
        if (root / "Saved").is_dir():
            return root / "Saved"

        # 情况 D：扫描一级子目录（跳过 Engine）寻找 <SubDir>/Saved
        try:
            for child in root.iterdir():
                if child.is_dir() and child.name.lower() not in ("engine", "windows", "bin", "binaries"):
                    cand = child / "Saved"
                    if cand.is_dir():
                        return cand
        except OSError:
            pass
        return None

    def discover_saved_dir(self) -> Optional[Path]:
        """按优先级自动发现目标 UE5 工程的 Saved 目录"""
        if self.saved_dir and self.saved_dir.is_dir():
            return self.saved_dir

        ue_proc_name = str(self.app_cfg.get("ue_process_name") or "").strip()
        project_hint = Path(ue_proc_name).stem if ue_proc_name else ""

        # 1) 显式配置（可选标准字段）
        explicit_saved = str(self.app_cfg.get("ue_saved_dir") or "").strip()
        if explicit_saved:
            found = self._find_saved_dir_from_root(Path(explicit_saved), project_hint)
            if found:
                self.saved_dir = found
                return found

        # 2) 从运行中的伴生 UE 进程可执行文件路径自动反推
        if ue_proc_name:
            target_lower = ue_proc_name.lower()
            target_stem = Path(ue_proc_name).stem.lower()
            for proc in psutil.process_iter(["pid", "name", "exe"]):
                try:
                    pname = (proc.info.get("name") or "").lower()
                    pexe = proc.info.get("exe") or ""
                    if not pexe:
                        continue
                    if pname == target_lower or (target_stem and target_stem in pname):
                        exe_path = Path(pexe)
                        # 向上回溯最多 4 层（兼容 <UE_DIST>/Proj.exe 与 <UE_DIST>/Proj/Binaries/Win64/Proj-Win64-Shipping.exe）
                        cur = exe_path.parent
                        for _ in range(4):
                            found = self._find_saved_dir_from_root(cur, project_hint)
                            if found:
                                self.saved_dir = found
                                return found
                            if cur.parent == cur:
                                break
                            cur = cur.parent
                except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
                    continue

        # 3) 从 Electron Launcher 的 AppData config.json 中自动读取 UE_DIST + UEName
        try:
            from utils.env_checker import load_launcher_config, resolve_launcher_config_path

            exe_path = str(self.app_cfg.get("exe_path") or "").strip()
            launcher_stem = Path(exe_path).stem if exe_path else self.app_name
            for candidate_key in dict.fromkeys([k for k in (launcher_stem, self.app_name) if k]):
                cfg_path = resolve_launcher_config_path(candidate_key)
                launcher_cfg = load_launcher_config(cfg_path)
                if not launcher_cfg:
                    continue
                ue_dist = str(launcher_cfg.get("UE_DIST") or "").strip()
                ue_name = str(launcher_cfg.get("UEName") or project_hint).strip()
                if ue_dist:
                    found = self._find_saved_dir_from_root(Path(ue_dist), ue_name)
                    if found:
                        self.saved_dir = found
                        return found
        except Exception as e:
            logger.debug(f"[UECrashHarvester] 从 Launcher 配置推导 UE Saved 目录跳过: {e}")

        return None

    # ------------------------------------------------------------------
    # 2. 锚定基线（隔离历史崩溃与历史日志）
    # ------------------------------------------------------------------
    def _find_running_ue_pid(self) -> Optional[int]:
        ue_proc_name = str(self.app_cfg.get("ue_process_name") or "").strip().lower()
        if not ue_proc_name:
            return None
        ue_stem = Path(ue_proc_name).stem.lower()
        best_pid = None
        best_rss = -1
        for proc in psutil.process_iter(["pid", "name"]):
            try:
                pname = (proc.info.get("name") or "").lower()
                if pname == ue_proc_name or (ue_stem and ue_stem in pname):
                    rss = proc.memory_info().rss
                    if rss > best_rss:
                        best_rss = rss
                        best_pid = proc.pid
            except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
                continue
        return best_pid

    def snapshot_baseline(self) -> bool:
        """记录测试开始前的 UE 崩溃目录集合、日志偏移量与进程存活基线"""
        self.baseline_ue_pid = self._find_running_ue_pid()
        self.baseline_ue_alive = self.baseline_ue_pid is not None
        self.baseline_crash_dirs.clear()
        self.baseline_log_offsets.clear()

        saved = self.discover_saved_dir()
        if not saved:
            self._baseline_taken = True
            return False

        crashes_dir = saved / "Crashes"
        if crashes_dir.is_dir():
            try:
                for entry in crashes_dir.iterdir():
                    if entry.is_dir():
                        self.baseline_crash_dirs.add(entry.name)
            except OSError:
                pass

        logs_dir = saved / "Logs"
        if logs_dir.is_dir():
            try:
                for log_file in logs_dir.glob("*.log"):
                    if log_file.is_file():
                        self.baseline_log_offsets[str(log_file)] = log_file.stat().st_size
            except OSError:
                pass

        self._baseline_taken = True
        logger.info(
            f"📌 [UECrashHarvester] 已锚定 UE 崩溃基线: saved={saved} "
            f"(历史崩溃目录={len(self.baseline_crash_dirs)}, 追踪日志={len(self.baseline_log_offsets)}, "
            f"UE_PID={self.baseline_ue_pid})"
        )
        return True

    # ------------------------------------------------------------------
    # 3. 解析单个 UECC-* 崩溃目录与日志增量
    # ------------------------------------------------------------------
    @staticmethod
    def parse_crash_context_xml_text(raw_xml: str, source_name: str = "CrashContext.runtime-xml") -> Dict[str, Any]:
        """从 XML 文本解析 UE5 CrashContext.runtime-xml 核心崩溃类型、错误信息与堆栈前段"""
        info: Dict[str, Any] = {
            "dir_name": source_name,
            "path": source_name,
            "crash_type": "Unknown",
            "is_fatal": True,
            "seconds_since_start": None,
            "error_message": "",
            "callstack_top": [],
        }
        if not raw_xml or not raw_xml.strip():
            return info

        try:
            root = ET.fromstring(raw_xml)
            props = root.find("RuntimeProperties")
            if props is None:
                return info

            crash_type = (props.findtext("CrashType") or "Unknown").strip()
            err_msg = (props.findtext("ErrorMessage") or "").strip()
            sec_str = (props.findtext("SecondsSinceStart") or "").strip()
            callstack_raw = (props.findtext("CallStack") or props.findtext("PCallStack") or "").strip()

            info["crash_type"] = crash_type
            info["is_fatal"] = crash_type.lower() not in NON_FATAL_CRASH_TYPES
            if sec_str.isdigit():
                info["seconds_since_start"] = int(sec_str)

            msg_lines = [ln.strip() for ln in err_msg.splitlines() if ln.strip()]
            info["error_message"] = msg_lines[0][:300] if msg_lines else ""

            stack_lines: List[str] = []
            if callstack_raw:
                stack_lines = [ln.strip() for ln in callstack_raw.splitlines() if ln.strip()]
            elif len(msg_lines) > 1:
                stack_lines = [ln for ln in msg_lines[1:] if "!" in ln or "0x" in ln]
            info["callstack_top"] = stack_lines[:15]
        except Exception as e:
            info["parse_error"] = str(e)
        return info

    @staticmethod
    def parse_crash_context(crash_dir: Path) -> Dict[str, Any]:
        """解析 UE5 CrashContext.runtime-xml 提取核心崩溃类型、错误信息与堆栈前段"""
        info: Dict[str, Any] = {
            "dir_name": crash_dir.name,
            "path": str(crash_dir),
            "crash_type": "Unknown",
            "is_fatal": True,
            "seconds_since_start": None,
            "error_message": "",
            "callstack_top": [],
        }
        xml_path = crash_dir / "CrashContext.runtime-xml"
        if not xml_path.is_file():
            return info

        try:
            raw_xml = xml_path.read_text(encoding="utf-8", errors="ignore")
            parsed = UECrashHarvester.parse_crash_context_xml_text(raw_xml, source_name=crash_dir.name)
            parsed["path"] = str(crash_dir)
            parsed["callstack_top"] = (parsed.get("callstack_top") or [])[:10]
            return parsed
        except Exception as e:
            info["parse_error"] = str(e)
        return info

    @staticmethod
    def scan_log_text_fatal_entries(raw_text: str, source_name: str = "ue.log", max_hits: int = 12) -> List[Dict[str, str]]:
        """从纯文本日志中扫描致命崩溃与显存/D3D12 报错特征行"""
        hits: List[Dict[str, str]] = []
        if not raw_text:
            return hits
        for line in raw_text.splitlines():
            clean = line.strip()
            if not clean:
                continue
            for tag, pat in FATAL_LOG_PATTERNS:
                if pat.search(clean):
                    hits.append({
                        "file": source_name,
                        "category": tag,
                        "line": clean[:320],
                    })
                    if len(hits) >= max_hits:
                        return hits
                    break
        return hits

    @staticmethod
    def parse_uploaded_crash_file(filename: str, content_bytes: bytes) -> Dict[str, Any]:
        """
        解析用户上传的 UE 崩溃文件（CrashContext.runtime-xml / *.log / *.txt），
        返回结构化解析信息与可直接注入 AI 诊断的格式化摘要文本。
        """
        safe_name = os.path.basename(filename or "crash_file")
        # 仅保留末尾最多 2MB 文本，避免超大开发日志拖慢解析
        if len(content_bytes) > 2 * 1024 * 1024:
            text = content_bytes[-2 * 1024 * 1024:].decode("utf-8", errors="ignore")
        else:
            text = content_bytes.decode("utf-8", errors="ignore")

        is_xml = (
            safe_name.lower().endswith(".xml")
            or safe_name.lower().endswith(".runtime-xml")
            or "<FGenericCrashContext" in text[:4000]
        )

        if is_xml:
            parsed = UECrashHarvester.parse_crash_context_xml_text(text, source_name=safe_name)
            sec = parsed.get("seconds_since_start")
            sec_txt = f" | 运行时长: {sec}s" if sec is not None else ""
            fatal_label = "致命崩溃" if parsed.get("is_fatal") else "非致命 Ensure 告警"
            lines = [
                f"[UE 崩溃上下文解析] 文件: {safe_name}",
                f"崩溃类型: {parsed.get('crash_type')} ({fatal_label}){sec_txt}",
                f"核心报错: {parsed.get('error_message') or '无摘要'}",
            ]
            stack_top = parsed.get("callstack_top") or []
            if stack_top:
                lines.append("调用栈前段:")
                lines.extend(f"  {s}" for s in stack_top)
            return {
                "filename": safe_name,
                "file_type": "ue_crash_xml",
                "crash_type": parsed.get("crash_type"),
                "is_fatal": bool(parsed.get("is_fatal")),
                "seconds_since_start": sec,
                "error_message": parsed.get("error_message") or "",
                "callstack_top": stack_top,
                "fatal_hits": [],
                "summary_text": "\n".join(lines),
            }

        fatal_hits = UECrashHarvester.scan_log_text_fatal_entries(text, source_name=safe_name, max_hits=15)
        tail_lines = [ln.strip() for ln in text.splitlines() if ln.strip()][-30:]
        lines = [f"[UE 日志解析] 文件: {safe_name}"]
        if fatal_hits:
            lines.append(f"命中致命/关键异常 ({len(fatal_hits)} 条):")
            for hit in fatal_hits:
                lines.append(f"  [{hit['category']}] {hit['line']}")
        else:
            lines.append("未命中标准 Fatal/D3D12/OOM 特征关键字，已提取日志末尾关键片段供 AI 研判:")
        if tail_lines:
            lines.append("日志末尾片段:")
            lines.extend(f"  {ln[:280]}" for ln in tail_lines[-20:])

        first_msg = fatal_hits[0]["line"] if fatal_hits else (tail_lines[-1][:240] if tail_lines else "")
        return {
            "filename": safe_name,
            "file_type": "ue_log",
            "crash_type": fatal_hits[0]["category"] if fatal_hits else "LogTail",
            "is_fatal": bool(fatal_hits),
            "seconds_since_start": None,
            "error_message": first_msg,
            "callstack_top": [],
            "fatal_hits": fatal_hits,
            "summary_text": "\n".join(lines),
        }

    def _scan_log_fatal_entries(self, saved: Path, max_hits: int = 8) -> List[Dict[str, str]]:
        """增量扫描 Saved/Logs/*.log 中自基线以来新出现的致命崩溃特征行"""
        logs_dir = saved / "Logs"
        if not logs_dir.is_dir():
            return []

        hits: List[Dict[str, str]] = []
        try:
            # 跳过 cef3.log，聚焦 UE 主日志
            log_files = sorted(
                [p for p in logs_dir.glob("*.log") if p.is_file() and p.name.lower() != "cef3.log"],
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )[:3]
        except OSError:
            return []

        for lf in log_files:
            try:
                size = lf.stat().st_size
                prev_offset = self.baseline_log_offsets.get(str(lf), 0)
                if size < prev_offset:
                    # 日志被轮转/重建，从头扫描
                    prev_offset = 0
                if size == prev_offset:
                    continue

                # 最多读取最近 2MB 增量，避免超大 Development 日志拖慢
                read_start = max(prev_offset, size - 2 * 1024 * 1024)
                with open(lf, "rb") as f:
                    f.seek(read_start)
                    chunk = f.read().decode("utf-8", errors="ignore")

                for line in chunk.splitlines():
                    clean = line.strip()
                    if not clean:
                        continue
                    for tag, pat in FATAL_LOG_PATTERNS:
                        if pat.search(clean):
                            hits.append({
                                "file": lf.name,
                                "category": tag,
                                "line": clean[:320],
                            })
                            if len(hits) >= max_hits:
                                return hits
                            break
            except OSError:
                continue
        return hits

    def harvest(self, include_ensures: bool = False) -> Dict[str, Any]:
        """
        执行一次增量崩溃取证。
        返回结构化字典：
        - has_fatal_crash: bool（进程异常退出 / 新增致命 Crash / 新增日志致命特征）
        - process_exited: bool
        - fatal_crashes: List[dict]
        - ensure_warnings: List[dict]
        - log_fatal_hits: List[dict]
        - saved_dir: Optional[str]
        """
        saved = self.discover_saved_dir()
        curr_pid = self._find_running_ue_pid()
        process_exited = bool(self.baseline_ue_alive and curr_pid is None)

        fatal_crashes: List[Dict[str, Any]] = []
        ensure_warnings: List[Dict[str, Any]] = []
        log_fatal_hits: List[Dict[str, str]] = []

        if saved:
            crashes_dir = saved / "Crashes"
            if crashes_dir.is_dir():
                try:
                    new_dirs = sorted(
                        [
                            d for d in crashes_dir.iterdir()
                            if d.is_dir() and d.name not in self.baseline_crash_dirs
                        ],
                        key=lambda d: d.stat().st_mtime,
                        reverse=True,
                    )
                    for cdir in new_dirs[:10]:
                        parsed = self.parse_crash_context(cdir)
                        if parsed["is_fatal"]:
                            fatal_crashes.append(parsed)
                        else:
                            ensure_warnings.append(parsed)
                except OSError:
                    pass

            log_fatal_hits = self._scan_log_fatal_entries(saved)

        has_fatal = process_exited or bool(fatal_crashes) or bool(log_fatal_hits)
        if include_ensures and ensure_warnings:
            has_fatal = True

        return {
            "has_fatal_crash": has_fatal,
            "process_exited": process_exited,
            "baseline_ue_pid": self.baseline_ue_pid,
            "current_ue_pid": curr_pid,
            "fatal_crashes": fatal_crashes,
            "ensure_warnings": ensure_warnings,
            "log_fatal_hits": log_fatal_hits,
            "saved_dir": str(saved) if saved else None,
        }

    # ------------------------------------------------------------------
    # 4. 格式化输出（融合性能轨迹尾部摘要，供 Bug 报告与日志直读）
    # ------------------------------------------------------------------
    @staticmethod
    def format_diagnostic_report(
        harvest_result: Dict[str, Any],
        perf_timeline: Optional[List[Dict[str, Any]]] = None,
    ) -> str:
        """将崩溃收割结果与崩溃前性能水位合并为紧凑清晰的诊断文本"""
        if not harvest_result:
            return ""

        lines: List[str] = []
        if harvest_result.get("process_exited"):
            lines.append(
                f"💥 [UE 进程崩溃退出] 伴生 UE 进程在运行期间意外消失 "
                f"(基线 PID={harvest_result.get('baseline_ue_pid')} -> 当前无进程)"
            )

        for fc in harvest_result.get("fatal_crashes") or []:
            sec = fc.get("seconds_since_start")
            sec_txt = f", 运行时长={sec}s" if sec is not None else ""
            lines.append(
                f"💥 [UE Crash Dump] {fc.get('dir_name')} (Type={fc.get('crash_type')}{sec_txt}): "
                f"{fc.get('error_message') or '无摘要'}"
            )
            stack_top = fc.get("callstack_top") or []
            if stack_top:
                lines.append("   堆栈前段:\n   " + "\n   ".join(stack_top[:6]))

        for hit in (harvest_result.get("log_fatal_hits") or [])[:5]:
            lines.append(f"🔥 [UE Log {hit.get('category')}] ({hit.get('file')}): {hit.get('line')}")

        ensures = harvest_result.get("ensure_warnings") or []
        if ensures and not lines:
            # 仅在没有致命崩溃时作为补充线索列出
            lines.append(
                f"⚠️ [UE Non-Fatal Ensure] 新增 {len(ensures)} 条 Ensure 告警: "
                f"{ensures[0].get('error_message', '')[:160]}"
            )

        # 附带崩溃前性能轨迹摘要（最近 12 个采样点 ≈ 60 秒）
        if perf_timeline and lines:
            recent = perf_timeline[-12:]
            ue_rams = [float(s.get("companion_mem_mb") or 0) for s in recent if s.get("companion_mem_mb")]
            ue_commits = [float(s.get("companion_commit_mb") or 0) for s in recent if s.get("companion_commit_mb")]
            vrams = [float(s.get("gpu_memory_mb") or 0) for s in recent if s.get("gpu_memory_mb") is not None]
            gpus = [float(s.get("gpu_usage_percent") or 0) for s in recent if s.get("gpu_usage_percent") is not None]
            fps_list = [float(s.get("webrtc_fps")) for s in recent if s.get("webrtc_fps") is not None]

            perf_parts: List[str] = []
            if ue_rams:
                perf_parts.append(f"UE_RAM(末/峰)={ue_rams[-1]:.0f}/{max(ue_rams):.0f}MB")
            if ue_commits:
                perf_parts.append(f"UE_Commit(末/峰)={ue_commits[-1]:.0f}/{max(ue_commits):.0f}MB")
            if vrams:
                perf_parts.append(f"GPU_VRAM(末/峰)={vrams[-1]:.0f}/{max(vrams):.0f}MB")
            if gpus:
                perf_parts.append(f"GPU_Load(末/峰)={gpus[-1]:.0f}%/{max(gpus):.0f}%")
            if fps_list:
                perf_parts.append(f"WebRTC_FPS(末/低)={fps_list[-1]:.1f}/{min(fps_list):.1f}")
            if perf_parts:
                lines.append(f"📊 [崩溃前性能水位(近{len(recent)}点)] " + " | ".join(perf_parts))

        return "\n".join(lines)
