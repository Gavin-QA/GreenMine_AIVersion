"""
utils/evidence_index.py —— 运行步骤持久化与证据文件元数据索引引擎
=============================================================================
职责边界：
1. 结构化步骤 (`StepRecord`) 与证据元数据 (`EvidenceRecord`) 写入 SQLite；
2. 原始日志、截图、JSON 报文仍留存于本地运行目录，绝不以 BLOB/Base64 塞入数据库；
3. 为清理程序提供严格的“归档副本存在性 + SHA-256 校验”守卫。
"""

from __future__ import annotations

import datetime
import hashlib
import logging
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from utils.paths import PROJECT_ROOT

logger = logging.getLogger("utils.evidence_index")


def compute_file_sha256(file_path: Path, chunk_size: int = 1024 * 1024) -> str:
    """流式计算文件 SHA-256 校验码，避免大文件内存溢出"""
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _classify_evidence(run_dir: Path, file_path: Path) -> Optional[str]:
    """根据相对路径与扩展名识别证据类型"""
    try:
        rel = file_path.relative_to(run_dir).as_posix()
    except ValueError:
        rel = file_path.name

    name_lower = file_path.name.lower()
    if rel.startswith("screenshots/"):
        if name_lower == "api_registry.json":
            return "api_registry"
        if name_lower == "memory_timeline.json":
            return "memory_timeline"
        if file_path.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
            return "screenshot"
        return "screenshot_meta"
    if rel.startswith("bugs/"):
        if file_path.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
            return "bug_screenshot"
        if file_path.suffix.lower() == ".json":
            return "bug_json"
    if rel.startswith("generated_cases/"):
        return "yaml_case"
    if name_lower.endswith(".log"):
        return "log"
    if name_lower == "summary.json":
        return "summary"
    if name_lower == "report.html":
        return "report_html"
    if name_lower == "page_tree.json":
        return "page_tree"
    if name_lower == "api_registry.json":
        return "api_registry"
    if name_lower == "memory_timeline.json":
        return "memory_timeline"
    return None


def index_run_evidences(db, task_id: str, run_dir: Path) -> int:
    """
    扫描指定运行目录，将原始证据文件的元数据（类型、相对路径、大小、SHA-256）写入 EvidenceRecord 表。
    返回新增或更新的索引条数。
    """
    from server.models import EvidenceRecord

    if not task_id or not run_dir or not run_dir.exists():
        return 0

    run_id = run_dir.name
    existing_rows = db.query(EvidenceRecord).filter(EvidenceRecord.task_id == task_id).all()
    existing_by_path: Dict[str, EvidenceRecord] = {r.local_path: r for r in existing_rows}

    count = 0
    for item in run_dir.rglob("*"):
        if not item.is_file():
            continue
        ev_type = _classify_evidence(run_dir, item)
        if not ev_type:
            continue

        try:
            rel_path = item.resolve().relative_to(PROJECT_ROOT.resolve()).as_posix()
        except ValueError:
            rel_path = str(item).replace("\\", "/")

        try:
            stat = item.stat()
            file_size = int(stat.st_size)
        except OSError:
            continue

        exist = existing_by_path.get(rel_path)
        if exist and exist.file_size == file_size and exist.sha256:
            if exist.is_cleaned:
                exist.is_cleaned = False
                count += 1
            continue

        try:
            sha256_hex = compute_file_sha256(item)
        except OSError:
            sha256_hex = None

        if exist:
            exist.evidence_type = ev_type
            exist.file_name = item.name
            exist.file_size = file_size
            exist.sha256 = sha256_hex
            exist.is_cleaned = False
        else:
            rec = EvidenceRecord(
                task_id=task_id,
                run_id=run_id,
                evidence_type=ev_type,
                file_name=item.name,
                local_path=rel_path,
                file_size=file_size,
                sha256=sha256_hex,
                archive_verified=False,
                is_cleaned=False,
            )
            db.add(rec)
            existing_by_path[rel_path] = rec
        count += 1

    if count > 0:
        db.commit()
    return count


def persist_run_steps(db, task_id: str, steps_data: List[Dict[str, Any]]) -> int:
    """
    将运行解析出的步骤列表持久化到 StepRecord 表。
    若该任务已有步骤记录则跳过，避免重复写入。
    """
    from server.models import StepRecord

    if not task_id or not steps_data:
        return 0

    existing_count = db.query(StepRecord).filter(StepRecord.task_id == task_id).count()
    if existing_count > 0:
        return 0

    inserted = 0
    for idx, st in enumerate(steps_data, 1):
        step_num = st.get("step") or st.get("step_num") or idx
        try:
            step_num = int(step_num)
        except (ValueError, TypeError):
            step_num = idx

        ts = None
        raw_ts = st.get("time") or st.get("timestamp")
        if raw_ts:
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f", "%H:%M:%S"):
                try:
                    parsed = datetime.datetime.strptime(str(raw_ts).strip()[:26], fmt)
                    if fmt == "%H:%M:%S":
                        now_d = datetime.datetime.now().date()
                        parsed = datetime.datetime.combine(now_d, parsed.time())
                    ts = parsed
                    break
                except ValueError:
                    continue

        rec = StepRecord(
            task_id=task_id,
            step_number=step_num,
            step_type=str(st.get("step_type") or ("planner" if str(st.get("action") or "").lower() == "plan" else "worker"))[:32],
            action_type=str(st.get("action") or st.get("action_type") or "click")[:32],
            target_element=str(st.get("target") or st.get("target_element") or "")[:256] or None,
            ui_path=str(st.get("ui_path") or st.get("page_scope") or "")[:256] or None,
            thought=str(st.get("thought") or st.get("prompt") or "") or None,
            status=str(st.get("status") or "success")[:32],
            screenshot_path=str(st.get("screenshot") or st.get("screenshot_path") or "")[:256] or None,
            timestamp=ts or datetime.datetime.utcnow(),
        )
        db.add(rec)
        inserted += 1

    if inserted > 0:
        db.commit()
    return inserted


def verify_or_create_archive(
    local_file: Path,
    archive_root: Optional[Path] = None,
    run_id: str = "",
    source_root: Optional[Path] = None,
) -> Tuple[bool, Optional[str]]:
    """
    在清理本地原件前确认或创建可靠归档副本并校验 SHA-256。
    若未配置有效归档目录、归档目录位于待清理源目录内部，或校验失败，返回 (False, None)，清理程序必须保留原件。
    """
    if not local_file.exists() or not local_file.is_file():
        return False, None

    if archive_root is None:
        return False, None

    try:
        arch_resolved = Path(archive_root).resolve()
        local_resolved = local_file.resolve()

        # 安全边界：禁止归档目录与待清理目录重合或位于其内部，防止删除原目录时连带销毁归档副本
        if arch_resolved == local_resolved.parent or local_resolved.parent in arch_resolved.parents:
            logger.warning(f"归档目录 ({arch_resolved}) 位于待清理目录内部，拒绝归档！")
            return False, None
        if source_root is not None:
            src_resolved = Path(source_root).resolve()
            if arch_resolved == src_resolved or src_resolved in arch_resolved.parents:
                logger.warning(f"归档目录 ({arch_resolved}) 位于待清理源目录 ({src_resolved}) 内部，拒绝归档！")
                return False, None

        archive_root = arch_resolved
        if not archive_root.exists():
            archive_root.mkdir(parents=True, exist_ok=True)
        try:
            rel = local_resolved.relative_to(PROJECT_ROOT.resolve())
        except ValueError:
            rel = Path(run_id or "misc") / local_file.name

        dest = archive_root / rel
        if dest.resolve() == local_resolved:
            return False, None
        dest.parent.mkdir(parents=True, exist_ok=True)

        local_sha = compute_file_sha256(local_file)
        if dest.exists() and dest.stat().st_size == local_file.stat().st_size:
            if compute_file_sha256(dest) == local_sha:
                return True, str(dest.resolve()).replace("\\", "/")

        shutil.copy2(local_file, dest)
        if dest.exists() and compute_file_sha256(dest) == local_sha:
            return True, str(dest.resolve()).replace("\\", "/")
        return False, None
    except Exception as e:
        logger.warning(f"归档校验失败 ({local_file}): {e}")
        return False, None
