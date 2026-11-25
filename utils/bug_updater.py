"""
==============================================================================
utils/bug_updater.py —— 全局与单次运行缺陷多端统一同步核心引擎
==============================================================================

职责：
1. 统一维护缺陷生命周期状态、责任人、严重度、排查说明、禅道单号的写回逻辑；
2. 一处修改，多端同步：
   - 全局知识库：artifacts/bugs/global_bugs*.json
   - 单次测试运行目录：reports/runs/<app>/<run_id>/bugs/<bug_id>.json
   - SQLite / MySQL 平台持久化数据库：BugRecord
3. 杜绝在各个服务与脚本中重复复制代码，提供唯一的 Single Source of Truth。
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from utils.paths import GLOBAL_BUGS_DIR, get_all_run_folders
from utils.bug_enricher import normalize_severity_label

logger = logging.getLogger("bug_updater")


def _find_run_bug_files(run_dir: Path, bug_id: str) -> List[Path]:
    """定位单次运行目录下匹配 bug_id 的全部 JSON 文件（兼容 <bug_id>.json 与 <bug_id>_<ts>.json）"""
    bugs_dir = run_dir / "bugs"
    if not bugs_dir.exists():
        return []
    matched = []
    for cand in bugs_dir.glob(f"{bug_id}*.json"):
        if cand.stem == bug_id or cand.stem.startswith(f"{bug_id}_"):
            matched.append(cand)
    return matched


def update_bug_record(data: Dict[str, Any]) -> Dict[str, Any]:
    """统一更新缺陷属性，同步文件 JSON 与数据库记录

    :param data: 包含 bug_id, status, severity, assignee, ui_path, analysis_notes, zentao_id 的字典
    :return: 包含 success, bug_id, updated_targets 或 error 的结果字典
    """
    bug_id = data.get("bug_id")
    if not bug_id:
        return {"success": False, "error": "缺少必要的 bug_id 参数"}

    new_title = data.get("title")
    new_target_element = data.get("target_element")
    new_status = data.get("status")
    new_severity = normalize_severity_label(data.get("severity")) if "severity" in data and data.get("severity") is not None else None
    new_assignee = data.get("assignee")
    new_ui_path = data.get("ui_path")
    new_analysis = data.get("analysis_notes")
    new_remark = data.get("remark")
    new_zentao_id = data.get("zentao_id")

    success = False
    updated_targets: List[str] = []

    def _apply_updates(target_dict: dict):
        if new_title is not None:
            target_dict["title"] = new_title
        if new_target_element is not None:
            target_dict["target_element"] = new_target_element
        if new_status:
            target_dict["status"] = new_status
        if new_severity is not None:
            target_dict["severity"] = new_severity
        if new_assignee is not None:
            target_dict["assignee"] = new_assignee
        if new_ui_path is not None:
            target_dict["ui_path"] = new_ui_path
        if new_analysis is not None:
            target_dict["analysis_notes"] = new_analysis
        if "remark" in data:
            target_dict["remark"] = new_remark
        if new_zentao_id is not None:
            z_val = str(new_zentao_id).strip()
            target_dict["zentao_id"] = z_val
            # 若填入了禅道单号且状态为空或激活，自动流转为'已提单'
            if z_val and not new_status and target_dict.get("status") in ("激活", "待处理", "", None, "Open"):
                target_dict["status"] = "已提单"

    # 1. 更新全局缺陷知识库 (artifacts/bugs/global_bugs*.json)
    if GLOBAL_BUGS_DIR.exists():
        for bug_file in GLOBAL_BUGS_DIR.glob("global_bugs*.json"):
            try:
                with open(bug_file, "r", encoding="utf-8") as f:
                    bugs = json.load(f)
                file_changed = False
                for b in bugs:
                    if b.get("id") == bug_id:
                        _apply_updates(b)
                        success = True
                        file_changed = True
                        updated_targets.append(bug_file.name)
                        break
                if file_changed:
                    with open(bug_file, "w", encoding="utf-8") as f:
                        json.dump(bugs, f, ensure_ascii=False, indent=2)
            except Exception as e:
                logger.warning(f"更新全局缺陷库 {bug_file.name} 异常: {e}")

    # 2. 更新对应单次测试运行目录 (reports/runs/<app>/<YYYY-MM>/<run_id>/bugs/<bug_id>[_<ts>].json)
    for run_dir in get_all_run_folders():
        run_bug_files = _find_run_bug_files(run_dir, bug_id)
        if run_bug_files:
            run_updated = False
            for run_bug_file in run_bug_files:
                try:
                    with open(run_bug_file, "r", encoding="utf-8") as rf:
                        b_data = json.load(rf)
                    _apply_updates(b_data)
                    with open(run_bug_file, "w", encoding="utf-8") as rf:
                        json.dump(b_data, rf, ensure_ascii=False, indent=2)
                    success = True
                    run_updated = True
                    updated_targets.append(f"{run_dir.name}/bugs/{run_bug_file.name}")
                except Exception as e:
                    logger.warning(f"更新运行目录 Bug 文件异常 ({run_bug_file}): {e}")
            if run_updated:
                try:
                    from utils.report_generator import ReportGenerator
                    ReportGenerator(run_dir).generate_html(disable_push=True, update_hub=False)
                    updated_targets.append(f"{run_dir.name}/report.html")
                except Exception as rge:
                    logger.debug(f"重新渲染 {run_dir.name}/report.html 跳过: {rge}")

    # 3. 同步持久化至 SQLite/MySQL 平台数据库
    try:
        from server.database import SessionLocal
        from server.models import BugRecord
        db = SessionLocal()
        b_rec = db.query(BugRecord).filter(BugRecord.id == bug_id).first()
        if b_rec:
            if new_title is not None:
                b_rec.title = new_title
            if new_target_element is not None:
                b_rec.target_element = new_target_element
            if new_status:
                b_rec.status = new_status
            if new_severity is not None:
                b_rec.severity = new_severity
            if new_assignee:
                b_rec.assignee = new_assignee
            if new_ui_path:
                b_rec.ui_path = new_ui_path
            if new_zentao_id is not None:
                b_rec.zentao_id = str(new_zentao_id).strip()
                if b_rec.zentao_id and not new_status and b_rec.status in ("激活", "待处理", "", None, "Open"):
                    b_rec.status = "已提单"
            if new_analysis:
                b_rec.analysis_notes = new_analysis
            if "remark" in data:
                b_rec.remark = new_remark
            db.commit()
            updated_targets.append("database.BugRecord")
        db.close()
    except Exception as de:
        # 当在无 DB 环境或离线独立执行时静默忽略
        logger.debug(f"同步更新数据库 Bug 记录异常 (非致命): {de}")

    if success or "database.BugRecord" in updated_targets:
        return {"success": True, "bug_id": bug_id, "updated": updated_targets}
    return {"success": False, "bug_id": bug_id, "error": f"未找到编号为 '{bug_id}' 的缺陷记录"}


def delete_bug_record(bug_id: str) -> Dict[str, Any]:
    """统一物理注销/删除缺陷，同步清理 JSON 文件与数据库记录

    :param bug_id: 缺陷唯一编号，如 BUG-20261101-002
    :return: 包含 success, bug_id, deleted_targets 或 error 的字典
    """
    if not bug_id:
        return {"success": False, "error": "缺少必要的 bug_id 参数"}

    deleted_targets: List[str] = []

    # 1. 从全局缺陷知识库 (artifacts/bugs/global_bugs*.json) 中剔除
    if GLOBAL_BUGS_DIR.exists():
        for bug_file in GLOBAL_BUGS_DIR.glob("global_bugs*.json"):
            try:
                with open(bug_file, "r", encoding="utf-8") as f:
                    bugs = json.load(f)
                orig_len = len(bugs)
                bugs = [b for b in bugs if b.get("id") != bug_id]
                if len(bugs) < orig_len:
                    with open(bug_file, "w", encoding="utf-8") as f:
                        json.dump(bugs, f, ensure_ascii=False, indent=2)
                    deleted_targets.append(bug_file.name)
            except Exception as e:
                logger.warning(f"从全局缺陷库 {bug_file.name} 删除 Bug {bug_id} 异常: {e}")

    # 2. 从单次运行目录 (reports/runs/<app>/<YYYY-MM>/<run_id>/bugs/<bug_id>[_<ts>].json) 中抹除文件
    for run_dir in get_all_run_folders():
        run_bug_files = _find_run_bug_files(run_dir, bug_id)
        if run_bug_files:
            run_deleted = False
            for run_bug_file in run_bug_files:
                try:
                    run_bug_file.unlink(missing_ok=True)
                    deleted_targets.append(f"{run_dir.name}/bugs/{run_bug_file.name}")
                    run_deleted = True
                except Exception as e:
                    logger.warning(f"删除运行目录 Bug 文件异常 ({run_bug_file}): {e}")
            if run_deleted:
                try:
                    from utils.report_generator import ReportGenerator
                    ReportGenerator(run_dir).generate_html(disable_push=True, update_hub=False)
                    deleted_targets.append(f"{run_dir.name}/report.html")
                except Exception as rge:
                    logger.debug(f"删除缺陷后重新渲染 {run_dir.name}/report.html 跳过: {rge}")

    # 3. 从数据库中彻底删除记录
    try:
        from server.database import SessionLocal
        from server.models import BugRecord
        db = SessionLocal()
        b_rec = db.query(BugRecord).filter(BugRecord.id == bug_id).first()
        if b_rec:
            db.delete(b_rec)
            db.commit()
            deleted_targets.append("database.BugRecord")
        db.close()
    except Exception as de:
        logger.debug(f"从数据库删除 Bug 记录异常 (非致命): {de}")

    return {"success": True, "bug_id": bug_id, "deleted_targets": deleted_targets}


def merge_bug_records(source_id: str, target_id: str, sync_status: bool = True, assignee: Optional[str] = None) -> Dict[str, Any]:
    """统一合并同源缺陷：将源缺陷 (source_id) 合并至目标主缺陷 (target_id)

    :param source_id: 被合并的源缺陷编号 (如 BUG-20261125-008)
    :param target_id: 合并归属的目标主缺陷编号 (如 BUG-20261125-007)
    :param sync_status: 是否继承源缺陷状态 (若源缺陷为误报/已关闭，主缺陷同步转为相同状态并继承关闭原因)
    :param assignee: 合并后的主缺陷责任人 (默认保留主缺陷责任人)
    :return: 包含 success, total_occurrences, affected_modules, status 等信息的字典
    """
    if not source_id or not target_id:
        return {"success": False, "error": "缺少必要的 source_id 或 target_id 参数"}
    if source_id == target_id:
        return {"success": False, "error": "无法将缺陷合并至自身"}

    updated_targets: List[str] = []

    def _higher_severity(s1: Optional[str], s2: Optional[str]) -> str:
        s1_n = normalize_severity_label(s1) if s1 else "Medium"
        s2_n = normalize_severity_label(s2) if s2 else "Medium"
        order = {"Critical": 4, "High": 3, "Medium": 2, "Low": 1}
        return s1_n if order.get(s1_n, 2) >= order.get(s2_n, 2) else s2_n

    source_found = False
    target_found = False
    final_occurrences = 1
    final_modules: List[str] = []
    final_status = "激活"

    # 1. 更新全局缺陷库 (artifacts/bugs/global_bugs*.json)
    if GLOBAL_BUGS_DIR.exists():
        for bug_file in GLOBAL_BUGS_DIR.glob("global_bugs*.json"):
            try:
                with open(bug_file, "r", encoding="utf-8") as f:
                    bugs = json.load(f)

                src_b = next((b for b in bugs if b.get("id") == source_id), None)
                tgt_b = next((b for b in bugs if b.get("id") == target_id), None)

                if src_b:
                    source_found = True
                if tgt_b:
                    target_found = True

                if src_b and tgt_b:
                    # 1) 频次相加
                    src_occ = int(src_b.get("occurrences") or 1)
                    tgt_occ = int(tgt_b.get("occurrences") or 1)
                    tgt_b["occurrences"] = tgt_occ + src_occ
                    final_occurrences = tgt_b["occurrences"]

                    # 2) 受影响模块合并
                    mods = set(tgt_b.get("affected_modules") or [])
                    if tgt_b.get("ui_path"):
                        mods.add(str(tgt_b["ui_path"]).strip())
                    if src_b.get("ui_path"):
                        mods.add(str(src_b["ui_path"]).strip())
                    for m in (src_b.get("affected_modules") or []):
                        if m:
                            mods.add(str(m).strip())
                    mods.discard("")
                    mods.discard("无")
                    tgt_b["affected_modules"] = sorted(list(mods))
                    final_modules = tgt_b["affected_modules"]

                    # 3) 严重程度取最高
                    tgt_b["severity"] = _higher_severity(tgt_b.get("severity"), src_b.get("severity"))

                    # 4) 责任人覆盖/保留
                    if assignee:
                        tgt_b["assignee"] = assignee

                    # 5) 标签并集
                    t_tags = set(tgt_b.get("tags") or [])
                    s_tags = set(src_b.get("tags") or [])
                    t_tags.update(s_tags)
                    t_tags.add("同源合并")
                    tgt_b["tags"] = list(t_tags)

                    # 6) 复现历史融合
                    t_hist = list(tgt_b.get("recurrence_history") or [])
                    s_hist = list(src_b.get("recurrence_history") or [])
                    if not s_hist:
                        s_hist = [{
                            "run_id": src_b.get("run_id"),
                            "timestamp": src_b.get("last_seen") or src_b.get("date"),
                            "step": src_b.get("step"),
                            "ui_path": src_b.get("ui_path"),
                            "target_element": src_b.get("target_element"),
                            "action_type": src_b.get("action_type") or "API_ASSERT",
                            "actual_error": src_b.get("actual") or src_b.get("actual_error"),
                            "screenshot": src_b.get("screenshot"),
                            "before_screenshot": src_b.get("before_screenshot"),
                            "merged_from": source_id,
                        }]
                    else:
                        for item in s_hist:
                            if isinstance(item, dict) and "merged_from" not in item:
                                item["merged_from"] = source_id

                    tgt_b["recurrence_history"] = (t_hist + s_hist)[-15:]

                    # 7) 状态协同 (若 source 为误报或已关闭，且 sync_status 为 True)
                    if sync_status and src_b.get("status") in ("误报", "已关闭"):
                        tgt_b["status"] = src_b.get("status")
                        inh_remark = f"[继承自已合并缺陷 {source_id} 误报/关闭说明]: {src_b.get('remark') or '无'}"
                        if tgt_b.get("remark"):
                            if inh_remark not in tgt_b["remark"]:
                                tgt_b["remark"] = f"{tgt_b['remark']}\n{inh_remark}"
                        else:
                            tgt_b["remark"] = inh_remark

                    final_status = tgt_b.get("status", "激活")

                    # 8) 源缺陷流转为 "已合并"
                    src_b["status"] = "已合并"
                    src_b["merged_into"] = target_id
                    src_note = f"已合并至同源主缺陷 [{target_id}]"
                    if src_b.get("remark"):
                        if src_note not in src_b["remark"]:
                            src_b["remark"] = f"{src_note}。原说明: {src_b['remark']}"
                    else:
                        src_b["remark"] = src_note

                    with open(bug_file, "w", encoding="utf-8") as f:
                        json.dump(bugs, f, ensure_ascii=False, indent=2)
                    updated_targets.append(bug_file.name)

            except Exception as e:
                logger.warning(f"合并全局缺陷库 {bug_file.name} 异常: {e}")

    # 2. 持久化同步至 SQLite 数据库
    try:
        from server.database import SessionLocal
        from server.models import BugRecord
        db = SessionLocal()
        src_rec = db.query(BugRecord).filter(BugRecord.id == source_id).first()
        tgt_rec = db.query(BugRecord).filter(BugRecord.id == target_id).first()

        if src_rec:
            source_found = True
        if tgt_rec:
            target_found = True

        if src_rec and tgt_rec:
            tgt_rec.occurrences = int(tgt_rec.occurrences or 1) + int(src_rec.occurrences or 1)
            final_occurrences = tgt_rec.occurrences

            tgt_rec.severity = _higher_severity(tgt_rec.severity, src_rec.severity)

            if assignee:
                tgt_rec.assignee = assignee

            tgt_extra = {}
            if tgt_rec.extra_data:
                try:
                    tgt_extra = json.loads(tgt_rec.extra_data)
                except Exception:
                    tgt_extra = {}

            src_extra = {}
            if src_rec.extra_data:
                try:
                    src_extra = json.loads(src_rec.extra_data)
                except Exception:
                    src_extra = {}

            mods = set(tgt_extra.get("affected_modules") or [])
            if tgt_rec.ui_path:
                mods.add(str(tgt_rec.ui_path).strip())
            if src_rec.ui_path:
                mods.add(str(src_rec.ui_path).strip())
            for m in (src_extra.get("affected_modules") or []):
                if m:
                    mods.add(str(m).strip())
            mods.discard("")
            mods.discard("无")
            tgt_extra["affected_modules"] = sorted(list(mods))
            final_modules = tgt_extra["affected_modules"]

            t_hist = list(tgt_extra.get("recurrence_history") or [])
            s_hist = list(src_extra.get("recurrence_history") or [])
            if not s_hist:
                s_hist = [{
                    "run_id": src_rec.run_id,
                    "timestamp": src_rec.last_seen.strftime("%Y-%m-%d %H:%M:%S") if src_rec.last_seen else "",
                    "step": src_rec.step,
                    "ui_path": src_rec.ui_path,
                    "target_element": src_rec.target_element,
                    "action_type": src_rec.action_type or "API_ASSERT",
                    "actual_error": src_rec.actual_error,
                    "screenshot": src_rec.screenshot_path,
                    "before_screenshot": src_rec.before_screenshot_path,
                    "merged_from": source_id,
                }]
            else:
                for item in s_hist:
                    if isinstance(item, dict) and "merged_from" not in item:
                        item["merged_from"] = source_id

            tgt_extra["recurrence_history"] = (t_hist + s_hist)[-15:]
            merged_children = list(set((tgt_extra.get("merged_children") or []) + [source_id]))
            tgt_extra["merged_children"] = merged_children
            tgt_rec.extra_data = json.dumps(tgt_extra, ensure_ascii=False)

            if sync_status and src_rec.status in ("误报", "已关闭"):
                tgt_rec.status = src_rec.status
                inh_remark = f"[继承自已合并缺陷 {source_id} 误报/关闭说明]: {src_rec.remark or '无'}"
                if tgt_rec.remark:
                    if inh_remark not in tgt_rec.remark:
                        tgt_rec.remark = f"{tgt_rec.remark}\n{inh_remark}"
                else:
                    tgt_rec.remark = inh_remark

            final_status = tgt_rec.status

            src_rec.status = "已合并"
            src_note = f"已合并至同源主缺陷 [{target_id}]"
            if src_rec.remark:
                if src_note not in src_rec.remark:
                    src_rec.remark = f"{src_note}。原说明: {src_rec.remark}"
            else:
                src_rec.remark = src_note

            src_extra["merged_into"] = target_id
            src_rec.extra_data = json.dumps(src_extra, ensure_ascii=False)

            db.commit()
            updated_targets.append("database.BugRecord")
        db.close()
    except Exception as dbe:
        logger.warning(f"同步合并数据库 BugRecord 异常: {dbe}")

    if not source_found:
        return {"success": False, "error": f"源缺陷 [{source_id}] 不存在"}
    if not target_found:
        return {"success": False, "error": f"目标主缺陷 [{target_id}] 不存在"}

    return {
        "success": True,
        "source_id": source_id,
        "target_id": target_id,
        "total_occurrences": final_occurrences,
        "affected_modules": final_modules,
        "status": final_status,
        "updated_targets": updated_targets,
    }

