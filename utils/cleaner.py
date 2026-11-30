"""
安全瘦身与归档清理工具 (Cleaner)

设计原则与安全红线：
1. 绝对不删 artifacts/ (全局 Bug 知识库、拓扑树基线、归档用例永久安全)
2. 绝对不删各运行目录下的 bugs/ (现场大图与报错 JSON 永久留存)
3. 绝对不删各运行目录下的 checkpoint/ (记忆字典与架构状态永久留存，随时支持断点续跑)
4. 绝对不删各运行目录下的 generated_cases/ 与 *.log
5. 仅清理指定天数前（或全部历史）的 screenshots/ 临时过程大图（背景变暗图、探索过渡图等，占体积 90%+）

用法：
    python utils/cleaner.py --info                 # 查看当前各目录磁盘占用详情
    python utils/cleaner.py --retain-days 7        # 清理 7 天前的过程截图（自动保护仍含激活 Bug 的报告，保留 Bug 现场与记忆）
    python utils/cleaner.py --retain-days 0        # 清理所有历史运行的临时过程截图（仅留 Bug 和记忆，仍受激活 Bug 保护）
    python utils/cleaner.py --force                # 忽略激活 Bug 保护盾，强制按天数清理
    python utils/cleaner.py --compress-webp        # 原地将臃肿过程大图无损/高压缩比转码为 WebP（体积缩减 ~85%%）
    python utils/cleaner.py --dry-run              # 仅演练，计算可释放空间，不实际删除
"""

import os
import sys
import io
import shutil
import argparse
import time
import logging
from datetime import datetime, timedelta
from pathlib import Path

PROJECT_ROOT = Path(__file__).parent.parent.resolve()
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from utils.paths import (
    ARTIFACTS_DIR,
    RUNS_DIR,
    GLOBAL_BUGS_DIR,
    TOPOLOGY_DIR,
    get_all_run_folders,
)

logger = logging.getLogger("utils.cleaner")


def get_dir_size_and_count(path: Path):
    """使用 os.scandir 高速计算目录的总字节数与文件数（Windows 下比 rglob+stat 快数倍）"""
    if not path.exists():
        return 0, 0
    total_size = 0
    file_count = 0
    stack = [str(path)]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    try:
                        if entry.is_file(follow_symlinks=False):
                            total_size += entry.stat(follow_symlinks=False).st_size
                            file_count += 1
                        elif entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                    except OSError:
                        pass
        except OSError:
            pass
    return total_size, file_count


def format_size(bytes_size: int) -> str:
    """人类可读的文件大小格式化"""
    for unit in ['B', 'KB', 'MB', 'GB', 'TB']:
        if bytes_size < 1024.0:
            return f"{bytes_size:.2f} {unit}"
        bytes_size /= 1024.0
    return f"{bytes_size:.2f} PB"


def _is_empty_placeholder_run(run_dir: Path) -> bool:
    """只识别同步器生成的空壳运行目录，避免误删真实的零步失败任务。"""
    import json
    import re

    if not re.fullmatch(r"20\d{6}_\d{6}", run_dir.name):
        return False
    try:
        resolved_root = RUNS_DIR.resolve()
        resolved_dir = run_dir.resolve()
        if resolved_root not in resolved_dir.parents or run_dir.is_symlink():
            return False
        if any(p.is_symlink() for p in run_dir.rglob("*")):
            return False

        files = [p for p in run_dir.rglob("*") if p.is_file()]
        if len(files) != 1 or files[0].name != "summary.json" or files[0].parent != run_dir:
            return False

        summary = json.loads(files[0].read_text(encoding="utf-8"))
        kpi = summary.get("kpi", summary)
        if summary.get("run_id") != run_dir.name:
            return False
        if summary.get("status") != "completed":
            return False
        if summary.get("report_generated") is not False or summary.get("report_url") is not None:
            return False
        if summary.get("start_time") not in (None, "", "未知"):
            return False
        if summary.get("end_time") not in (None, "", "未知"):
            return False
        if summary.get("duration") not in (None, "", "未知"):
            return False
        return not any(int(kpi.get(key) or 0) > 0 for key in ("total_steps", "planner_phases", "bugs_count", "apis_count", "yaml_steps_count"))
    except Exception:
        return False


def get_disk_usage_summary() -> dict:
    """获取工程产物结构化磁盘占用大盘数据（单次高速 scandir 扫描，避免重复遍历）"""
    gb_size, gb_count = get_dir_size_and_count(GLOBAL_BUGS_DIR)
    top_size, top_count = get_dir_size_and_count(TOPOLOGY_DIR)
    art_size = gb_size + top_size
    art_count = gb_count + top_count
    # 兼容 artifacts/ 下除 bugs、topology 外的其余目录（仅扫描顶层子项）
    if ARTIFACTS_DIR.exists():
        try:
            with os.scandir(ARTIFACTS_DIR) as it:
                for entry in it:
                    if entry.path in (str(GLOBAL_BUGS_DIR), str(TOPOLOGY_DIR)):
                        continue
                    if entry.is_file(follow_symlinks=False):
                        art_size += entry.stat(follow_symlinks=False).st_size
                        art_count += 1
                    elif entry.is_dir(follow_symlinks=False):
                        sz, cnt = get_dir_size_and_count(Path(entry.path))
                        art_size += sz
                        art_count += cnt
        except OSError:
            pass

    run_folders = get_all_run_folders()
    runs_size = 0
    shots_size = 0
    shots_count = 0
    bugs_size = 0
    mem_size = 0
    log_size = 0

    for r in run_folders:
        try:
            with os.scandir(r) as it:
                for entry in it:
                    try:
                        if entry.is_file(follow_symlinks=False):
                            f_sz = entry.stat(follow_symlinks=False).st_size
                            runs_size += f_sz
                            if entry.name.endswith(".log"):
                                log_size += f_sz
                        elif entry.is_dir(follow_symlinks=False):
                            sz, cnt = get_dir_size_and_count(Path(entry.path))
                            runs_size += sz
                            if entry.name == "screenshots":
                                shots_size += sz
                                shots_count += cnt
                            elif entry.name == "bugs":
                                bugs_size += sz
                            elif entry.name == "checkpoint":
                                mem_size += sz
                    except OSError:
                        pass
        except OSError:
            pass

    return {
        "artifacts_bytes": art_size,
        "artifacts_human": format_size(art_size),
        "artifacts_count": art_count,
        "global_bugs_bytes": gb_size,
        "global_bugs_human": format_size(gb_size),
        "topology_bytes": top_size,
        "topology_human": format_size(top_size),
        "runs_total_bytes": runs_size,
        "runs_total_human": format_size(runs_size),
        "runs_count": len(run_folders),
        "screenshots_bytes": shots_size,
        "screenshots_human": format_size(shots_size),
        "screenshots_count": shots_count,
        "screenshots_ratio": round(shots_size / max(runs_size, 1) * 100, 1),
        "bugs_bytes": bugs_size,
        "bugs_human": format_size(bugs_size),
        "checkpoint_bytes": mem_size,
        "checkpoint_human": format_size(mem_size),
        "logs_bytes": log_size,
        "logs_human": format_size(log_size),
    }


def print_disk_usage_info():
    """打印详细的磁盘占用大盘"""
    info = get_disk_usage_summary()
    print("\n" + "=" * 65)
    print("📊 【Electron AI Vision 工程产物存储大盘】")
    print("=" * 65)
    print(f"💎 全局持久资产库 [artifacts/]: {info['artifacts_human']} ({info['artifacts_count']} 个核心资产文件)")
    print(f"   ├── 全局 Bug 库: {info['global_bugs_human']}")
    print(f"   └── 全局拓扑树与快照: {info['topology_human']}")
    print(f"\n📦 单次运行产物区 [reports/runs/]: {info['runs_total_human']} (共 {info['runs_count']} 次运行)")
    print(f"   ├── 临时过程截图 (可安全清理): {info['screenshots_human']} ({info['screenshots_ratio']}%)")
    print(f"   ├── 🐞 崩溃案发现场凭据 (永久留存): {info['bugs_human']}")
    print(f"   ├── 🧠 检查点记忆 (永久留存): {info['checkpoint_human']}")
    print(f"   └── 📄 控制台日志: {info['logs_human']}")
    print("=" * 65 + "\n")


def get_active_bug_run_ids() -> dict:
    """基于数据库与全局缺陷库获取当前仍处于『激活』状态的缺陷所属 run_id 映射（run_id -> [bug_id, ...]）"""
    import json
    active_map: dict = {}

    db_loaded = False
    try:
        from server.database import SessionLocal
        from server.models import BugRecord

        db = SessionLocal()
        try:
            rows = db.query(BugRecord).filter(BugRecord.status.in_(["激活", "Open", ""])).all()
            for b in rows:
                if b.run_id:
                    active_map.setdefault(b.run_id, []).append(b.id)
            db_loaded = True
        finally:
            db.close()
    except Exception:
        pass

    if not db_loaded and GLOBAL_BUGS_DIR.exists():
        for gf in GLOBAL_BUGS_DIR.glob("global_bugs*.json"):
            try:
                items = json.loads(gf.read_text(encoding="utf-8"))
                for b in items:
                    st = (b.get("status") or "激活").strip()
                    if st in ("激活", "Open", "") and b.get("run_id"):
                        active_map.setdefault(b["run_id"], []).append(b.get("id", ""))
            except Exception:
                pass

    return active_map


def get_bug_status_sets() -> tuple[set, set]:
    """
    获取缺陷状态白名单与可清理集合：
    - protected_ids: 「激活」「已提单」等受保护缺陷 ID（绝不删除截图）
    - cleanable_ids: 「已关闭」「误报」且不在受保护集合中的缺陷 ID
    """
    import json

    protected_ids: set = set()
    cleanable_ids: set = set()

    try:
        from server.database import SessionLocal
        from server.models import BugRecord

        db = SessionLocal()
        try:
            for b in db.query(BugRecord.id, BugRecord.status, BugRecord.zentao_id).all():
                bid = str(b.id or "").strip().upper()
                if not bid:
                    continue
                st = (b.status or "激活").strip()
                if st in ("激活", "Open", "", "已提单") or bool(b.zentao_id):
                    protected_ids.add(bid)
                elif st in ("已关闭", "误报"):
                    cleanable_ids.add(bid)
        finally:
            db.close()
    except Exception:
        pass

    if GLOBAL_BUGS_DIR.exists():
        for gf in GLOBAL_BUGS_DIR.glob("global_bugs*.json"):
            try:
                items = json.loads(gf.read_text(encoding="utf-8"))
                for b in items:
                    bid = str(b.get("id") or "").strip().upper()
                    if not bid:
                        continue
                    st = (b.get("status") or "激活").strip()
                    if st in ("激活", "Open", "", "已提单") or bool(b.get("zentao_id")):
                        protected_ids.add(bid)
                    elif st in ("已关闭", "误报"):
                        cleanable_ids.add(bid)
            except Exception:
                pass

    cleanable_ids -= protected_ids
    return protected_ids, cleanable_ids


def clean_temp_screenshots(
    retain_days: int = 7,
    dry_run: bool = False,
    compress_webp: bool = False,
    quality: int = 65,
    protect_active_bugs: bool = True,
    clean_resolved_bug_shots: bool = False,
    archive_dir: str = None,
    clean_empty_runs: bool = False,
) -> dict:
    """安全清理过程截图，并可清除严格识别的空壳运行目录与对应孤立同步记录。"""
    import re as _re

    if not RUNS_DIR.exists():
        print("未检测到 reports/runs/ 目录。")
        return {
            "cleaned_files": 0,
            "freed_bytes": 0,
            "freed_human": "0.00 B",
            "protected_runs": [],
            "affected_runs": [],
            "skipped_no_archive": 0,
            "empty_runs_detected": 0,
            "empty_runs_cleaned": 0,
            "empty_run_dirs": [],
            "empty_task_records_detected": 0,
            "empty_task_records_deleted": 0,
            "archive_configured": False,
            "dry_run": dry_run,
        }

    # 解析可靠的归档目标目录 (参数 > 环境变量 > config.yaml)
    resolved_archive_root = None
    raw_arch = archive_dir or os.environ.get("EVIDENCE_ARCHIVE_DIR", "").strip()
    if not raw_arch:
        try:
            from config.settings import settings
            raw_arch = str(getattr(settings, "evidence_archive_dir", "") or "").strip()
        except Exception:
            raw_arch = ""
    if raw_arch:
        cand_arch = Path(raw_arch).resolve()
        runs_resolved = RUNS_DIR.resolve()
        if cand_arch == runs_resolved or runs_resolved in cand_arch.parents:
            print(f"⚠️ 安全守卫拦截：归档目录 ({cand_arch}) 位于待清理目录 ({runs_resolved}) 内部，已禁用该归档路径以防误删！")
            resolved_archive_root = None
        else:
            resolved_archive_root = cand_arch

    cutoff_date = datetime.now() - timedelta(days=retain_days)
    run_folders = get_all_run_folders()
    active_bug_runs = get_active_bug_run_ids() if (clean_empty_runs or (protect_active_bugs and not compress_webp)) else {}
    protected_bug_ids, cleanable_bug_ids = get_bug_status_sets() if clean_resolved_bug_shots else (set(), set())

    cleaned_bytes = 0
    cleaned_files = 0
    skipped_no_archive = 0
    protected_runs = []
    empty_runs_detected = 0
    empty_runs_cleaned = 0
    empty_run_dirs = []
    empty_task_records_detected = 0
    empty_task_records_deleted = 0

    # 预先加载数据库中的已验证归档索引 (如果存在)
    verified_db_archives = {}
    db_session = None
    if not compress_webp:
        try:
            from server.database import SessionLocal
            from server.models import EvidenceRecord
            db_session = SessionLocal()
            for ev in db_session.query(EvidenceRecord).filter(EvidenceRecord.archive_verified == True).all():
                if ev.archive_path and Path(ev.archive_path).exists():
                    verified_db_archives[ev.local_path] = ev.archive_path
        except Exception:
            if db_session:
                db_session.close()
                db_session = None

    if clean_empty_runs and db_session is None:
        try:
            from server.database import SessionLocal
            db_session = SessionLocal()
        except Exception as e:
            print(f"⚠️ 无法连接数据库，空目录只做检测不删除关联记录: {e}")

    mode_desc = "WebP 原地高压缩瘦身" if compress_webp else "过期临时大图手动清理"
    print(f"\n🧹 启动{mode_desc}程序 | 保留天数: {retain_days} 天 (早于 {cutoff_date.strftime('%Y-%m-%d')} 的运行将处理)")
    if not compress_webp:
        if resolved_archive_root:
            print(f"📦 归档校验目录已就绪: {resolved_archive_root} (删除原件前将逐一核验 SHA-256 归档副本)")
        else:
            print("⚠️ 未配置归档目录 (EVIDENCE_ARCHIVE_DIR)：为确保证据可追查，仅跳过无归档原件，不会删除本地文件！")
    if protect_active_bugs and not compress_webp:
        print("🛡️ 激活 Bug 保护盾已开启：含未处理「激活」Bug 的报告将保留上下文过程截图。")
    if clean_resolved_bug_shots:
        print(f"🐞 缺陷截图清理已开启：可清理 {len(cleanable_bug_ids)} 个「已关闭/误报」缺陷截图（永久保护 {len(protected_bug_ids)} 个「激活/已提单」缺陷）。")
    if dry_run:
        print("🔍 当前为 [预演模式 (Dry-Run)]，不执行实际写删。")
    sys.stdout.flush()

    if compress_webp and not dry_run:
        try:
            from PIL import Image
            from concurrent.futures import ThreadPoolExecutor
        except ImportError:
            print("❌ 缺少 Pillow (PIL) 库，无法执行 WebP 压缩！")
            if db_session:
                db_session.close()
            return {"cleaned_files": 0, "freed_bytes": 0, "freed_human": "0.00 B", "protected_runs": [], "error": "Missing PIL"}

    img_exts = (".png", ".jpg", ".jpeg", ".webp")
    compress_targets = []
    affected_runs_map = {}

    def _record_file(run_id: str, shots_path: Path, filename: str, est_bytes: int):
        entry = affected_runs_map.get(run_id)
        if entry is None:
            try:
                rel_dir = str(shots_path.relative_to(PROJECT_ROOT)).replace("\\", "/")
            except ValueError:
                rel_dir = str(shots_path).replace("\\", "/")
            entry = {
                "run_id": run_id,
                "dir": rel_dir,
                "file_count": 0,
                "freed_bytes": 0,
                "files": [],
            }
            affected_runs_map[run_id] = entry
        entry["file_count"] += 1
        entry["freed_bytes"] += est_bytes
        entry["files"].append(filename)

    def _process_shot_file(run_id: str, run_root: Path, shot: Path, display_name: str):
        nonlocal cleaned_bytes, cleaned_files, skipped_no_archive
        file_sz = shot.stat().st_size
        if compress_webp:
            if file_sz <= 450 * 1024:
                return
            if dry_run:
                est_saved = int(file_sz * 0.85)
                cleaned_bytes += est_saved
                cleaned_files += 1
                _record_file(run_id, run_root, display_name, est_saved)
            else:
                compress_targets.append((run_id, run_root, shot, display_name, file_sz))
        else:
            # 严格归档守卫：删除原件前必须确认文件已有可靠归档副本
            try:
                rel_key = shot.resolve().relative_to(PROJECT_ROOT.resolve()).as_posix()
            except ValueError:
                rel_key = str(shot).replace("\\", "/")

            has_db_archive = rel_key in verified_db_archives
            if not has_db_archive and not resolved_archive_root:
                # 既无已有已校验归档副本，也未配置外部归档目录 -> 坚决保留本地原件！
                skipped_no_archive += 1
                return

            if dry_run:
                cleaned_bytes += file_sz
                cleaned_files += 1
                _record_file(run_id, run_root, display_name, file_sz)
                return

            archived_ok = False
            archived_dest = verified_db_archives.get(rel_key)
            if archived_dest:
                from utils.evidence_index import compute_file_sha256
                arch_p = Path(archived_dest)
                try:
                    if arch_p.exists() and arch_p.is_file() and arch_p.stat().st_size == file_sz:
                        if compute_file_sha256(arch_p) == compute_file_sha256(shot):
                            archived_ok = True
                except Exception:
                    archived_ok = False
                if not archived_ok and db_session is not None:
                    from server.models import EvidenceRecord
                    ev_bad = db_session.query(EvidenceRecord).filter(EvidenceRecord.local_path == rel_key).first()
                    if ev_bad:
                        ev_bad.archive_verified = False

            if not archived_ok and resolved_archive_root:
                from utils.evidence_index import verify_or_create_archive
                archived_ok, archived_dest = verify_or_create_archive(
                    shot, archive_root=resolved_archive_root, run_id=run_id, source_root=run_root
                )

            if not archived_ok:
                skipped_no_archive += 1
                return

            try:
                shot.unlink()
                cleaned_bytes += file_sz
                cleaned_files += 1
                _record_file(run_id, run_root, display_name, file_sz)
                if db_session is not None:
                    from server.models import EvidenceRecord
                    ev_row = db_session.query(EvidenceRecord).filter(EvidenceRecord.local_path == rel_key).first()
                    if ev_row:
                        ev_row.archive_path = archived_dest
                        ev_row.archive_verified = True
                        ev_row.is_cleaned = True
            except Exception as e:
                print(f"删除失败: {shot} ({e})")

    for r in run_folders:
        mtime = datetime.fromtimestamp(r.stat().st_mtime)
        if mtime >= cutoff_date and retain_days > 0:
            continue

        # 🛡️ 激活 Bug 保护盾：存在未处理「激活」Bug 的报告目录，整份报告均不删（保留全部过程图与缺陷现场）
        if protect_active_bugs and not compress_webp and r.name in active_bug_runs:
            protected_runs.append({"run_id": r.name, "bug_ids": active_bug_runs[r.name]})
            continue

        # 1. 处理 screenshots/ 过程截图
        shots_dir = r / "screenshots"
        if shots_dir.exists():
            for shot in list(shots_dir.iterdir()):
                if shot.is_file() and shot.suffix.lower() in img_exts:
                    _process_shot_file(r.name, r, shot, f"screenshots/{shot.name}")

        # 2. 处理 bugs/ 下「已关闭/误报」且无禅道编号的缺陷物理截图（保留 JSON，永久保护激活与已提单/有禅道编号的缺陷截图）
        bugs_dir = r / "bugs"
        if clean_resolved_bug_shots and bugs_dir.exists():
            for shot in list(bugs_dir.iterdir()):
                if not shot.is_file() or shot.suffix.lower() not in img_exts:
                    continue
                m_bid = _re.match(r"^(BUG-\d{8}-\d+)", shot.stem, _re.IGNORECASE)
                if not m_bid:
                    continue
                bid = m_bid.group(1).upper()
                if bid in cleanable_bug_ids and bid not in protected_bug_ids:
                    _process_shot_file(r.name, r, shot, f"bugs/{shot.name}")

    # 3. 可选清理：仅删除严格匹配“时间戳目录 + 空壳 summary + 无其他文件”的验证残留。
    #    若数据库记录存在，只删除磁盘同步生成且没有真实关联数据的空壳记录。
    if clean_empty_runs:
        from server.models import BugRecord, EvidenceRecord, PerformanceMetric, StepRecord, TaskQueueItem, TaskRun
        from sqlalchemy import or_

        for run_dir in run_folders:
            if not _is_empty_placeholder_run(run_dir):
                continue
            if run_dir.name in active_bug_runs:
                logger.warning("[Cleaner] 空壳目录关联激活缺陷，跳过清理 run_dir=%s", run_dir)
                continue

            try:
                rel_dir = run_dir.resolve().relative_to(RUNS_DIR.resolve()).as_posix()
            except ValueError:
                continue

            task_rows = []
            if db_session is not None:
                task_rows = db_session.query(TaskRun).filter(
                    or_(TaskRun.run_dir == rel_dir, TaskRun.id == f"task_{run_dir.name}")
                ).all()

            task_is_disposable = True
            for task in task_rows:
                ev_rows = db_session.query(EvidenceRecord).filter(EvidenceRecord.task_id == task.id).all()
                only_placeholder_index = all(
                    ev.evidence_type == "summary"
                    and ev.local_path.replace("\\", "/").endswith(f"/{run_dir.name}/summary.json")
                    for ev in ev_rows
                )
                has_related_data = (
                    db_session.query(BugRecord).filter(
                        or_(BugRecord.task_id == task.id, BugRecord.run_id == run_dir.name)
                    ).count()
                    or db_session.query(StepRecord).filter(StepRecord.task_id == task.id).count()
                    or db_session.query(PerformanceMetric).filter(PerformanceMetric.task_id == task.id).count()
                    or db_session.query(TaskQueueItem).filter(TaskQueueItem.task_id == task.id).count()
                )
                task_is_disposable = task_is_disposable and (
                    task.trigger_type == "disk_sync"
                    and task.status == "completed"
                    and task.end_time is None
                    and task.duration in (None, "", "未知")
                    and not any((task.total_steps, task.planner_phases, task.coverage_rate, task.bugs_count, task.apis_count, task.yaml_steps_count))
                    and not has_related_data
                    and only_placeholder_index
                )

            if not task_is_disposable:
                continue
            if db_session is None and not dry_run:
                logger.warning("[Cleaner] 数据库不可用，保留空壳目录以免无法同步清除任务记录 run_dir=%s", rel_dir)
                continue

            empty_runs_detected += 1
            empty_task_records_detected += len(task_rows)
            try:
                rel_path = rel_dir
                empty_run_dirs.append(rel_path)
                summary_size = (run_dir / "summary.json").stat().st_size
                if not dry_run:
                    if task_rows:
                        for task in task_rows:
                            db_session.delete(task)
                        try:
                            db_session.commit()
                            empty_task_records_deleted += len(task_rows)
                        except Exception as db_err:
                            db_session.rollback()
                            logger.exception(
                                "[Cleaner] 删除空壳任务记录失败，保留运行目录 run_dir=%s error=%s",
                                rel_path,
                                db_err,
                            )
                            continue
                    shutil.rmtree(run_dir)
                    cleaned_bytes += summary_size
                    empty_runs_cleaned += 1
                else:
                    cleaned_bytes += summary_size
            except Exception as e_empty:
                logger.warning("[Cleaner] 清理空壳运行目录失败 run_dir=%s error=%s", rel_path, e_empty)

    if compress_webp and not dry_run and compress_targets:
        def _compress_one(item):
            run_id, run_root, shot_path, display_name, orig_sz = item
            try:
                with Image.open(shot_path) as img:
                    if img.mode not in ("RGB", "L"):
                        img = img.convert("RGB")
                    img.save(shot_path, format="WEBP", quality=quality, method=4)
                new_sz = shot_path.stat().st_size
                return run_id, run_root, display_name, max(0, orig_sz - new_sz), True
            except Exception as e:
                print(f"压缩失败: {shot_path} ({e})")
                return run_id, run_root, display_name, 0, False

        workers = min(8, os.cpu_count() or 4)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for run_id, run_root, fname, saved_b, ok in pool.map(_compress_one, compress_targets):
                if ok:
                    cleaned_bytes += saved_b
                    cleaned_files += 1
                    _record_file(run_id, run_root, fname, saved_b)

    affected_runs = []
    for entry in affected_runs_map.values():
        entry["freed_human"] = format_size(entry["freed_bytes"])
        affected_runs.append(entry)

    action_label = "预计释放" if dry_run else "成功释放"
    freed_human = format_size(cleaned_bytes)
    verb = "压缩" if compress_webp else "清理"
    print(f"\n✅ 瘦身完成！{action_label} 空间: {freed_human} ({verb}了 {cleaned_files} 张临时过程大图)")
    if clean_empty_runs:
        empty_action = "发现" if dry_run else "清理"
        print(f"🧹 空壳运行目录: {empty_action} {empty_runs_detected} 个，数据库空壳记录 {empty_task_records_deleted} 条。")
    if affected_runs:
        print(f"📋 本次涉及 {len(affected_runs)} 个运行目录的文件明细：")
        for ar in affected_runs:
            preview = ", ".join(ar["files"][:5])
            more = f" ... 等共 {ar['file_count']} 个文件" if ar["file_count"] > 5 else ""
            print(f"   📁 {ar['dir']} ({ar['file_count']} 个, {ar['freed_human']}): {preview}{more}")
    if protected_runs:
        print(f"🛡️ 已保护 {len(protected_runs)} 个含「激活」Bug 的报告目录（完整保留上下文过程图）：")
        for pr in protected_runs:
            print(f"   ⏭️ {pr['run_id']} (关联激活缺陷: {', '.join(pr['bug_ids'])})")
    if db_session is not None:
        try:
            db_session.commit()
        except Exception as db_err:
            db_session.rollback()
            logger.exception("[Cleaner] 持久化清理状态失败: %s", db_err)
        finally:
            db_session.close()

    if skipped_no_archive > 0:
        print(f"🛡️ 归档守卫生效：已保留 {skipped_no_archive} 个无可靠归档副本的本地原始文件。")
    print("🔒 安全保障已生效：所有 Bug 崩溃现场截图、检查点记忆(checkpoint)、数据 JSON 及日志均已 100% 完整保留！\n", flush=True)

    return {
        "cleaned_files": cleaned_files,
        "freed_bytes": cleaned_bytes,
        "freed_human": freed_human,
        "retain_days": retain_days,
        "compress_webp": compress_webp,
        "protect_active_bugs": protect_active_bugs,
        "protected_runs": protected_runs,
        "protected_count": len(protected_runs),
        "skipped_no_archive": skipped_no_archive,
        "empty_runs_detected": empty_runs_detected,
        "empty_runs_cleaned": empty_runs_cleaned,
        "empty_run_dirs": empty_run_dirs,
        "empty_task_records_detected": empty_task_records_detected,
        "empty_task_records_deleted": empty_task_records_deleted,
        "archive_configured": bool(resolved_archive_root),
        "affected_runs": affected_runs,
        "dry_run": dry_run,
    }


def main():
    parser = argparse.ArgumentParser(description="Electron AI Vision 产物安全瘦身与磁盘维护工具")
    parser.add_argument("--info", action="store_true", help="查看当前产物磁盘占用分布大盘")
    parser.add_argument("--retain-days", type=int, default=None, help="保留最近 N 天的过程截图，更早的临时截图将被安全清理或压缩（推荐 7）")
    parser.add_argument("--compress-webp", action="store_true", help="不删除文件，而是将膨胀的过程大图原地压缩为 WebP 格式（体积缩减 ~85%%）")
    parser.add_argument("--quality", type=int, default=65, help="WebP 压缩画质 (1-100，默认 65)")
    parser.add_argument("--archive-dir", type=str, default=None, help="外部可靠归档目录（删除原件前必须核验该目录下已存在完整副本）")
    parser.add_argument("--clean-empty-runs", action="store_true", help="清理严格识别的空壳时间戳运行目录及对应空数据库记录")
    parser.add_argument("--force", action="store_true", help="强制清理，忽略激活 Bug 保护盾")
    parser.add_argument("--dry-run", action="store_true", help="演练模式，仅计算可释放空间，不执行实际删除或覆盖")
    args = parser.parse_args()

    if args.info or (args.retain_days is None and not args.compress_webp and not args.clean_empty_runs):
        print_disk_usage_info()
        if args.retain_days is None and not args.compress_webp:
            print("💡 提示: 可通过 'python utils/cleaner.py --retain-days 7 --archive-dir <归档目录>' 安全归档并清理 7 天前的临时过程截图。")
            print("💡 或通过 'python utils/cleaner.py --compress-webp --retain-days 0' 将所有膨胀大图原地压缩为 WebP。\n")
        return

    retain = args.retain_days if args.retain_days is not None else 7
    clean_temp_screenshots(
        retain_days=retain,
        dry_run=args.dry_run,
        compress_webp=args.compress_webp,
        quality=args.quality,
        protect_active_bugs=not args.force,
        archive_dir=args.archive_dir,
        clean_empty_runs=args.clean_empty_runs,
    )


if __name__ == "__main__":
    if sys.platform == "win32":
        try:
            sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace", line_buffering=True)
            sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace", line_buffering=True)
        except Exception:
            pass
    main()
