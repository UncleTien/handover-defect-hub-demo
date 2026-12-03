from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from models import Issue, Project, ReviewEvent, UploadBatch
from services.issue_fields import (ISSUE_FIELDS, MAX_REJECT_REASON, MISSING_DESCRIPTION, OVERDUE_KEY, REJECT_REASON_KEY, STT_MAX,
                                   normalize_value, overdue_override_entry, rule_overdue)

MAX_OVERRIDE_REASON = 300


def inferred_stt_needs_individual_review(source_locator) -> bool:
    """True for a row whose printed STT was inferred (parser option E1, off). Such rows must not be confirmed in bulk: the screen that lets a BU acknowledge an
    inferred STT on its own does not exist yet, so a bulk confirmation would let it through unseen."""
    return isinstance(source_locator, dict) and source_locator.get("requires_bu_review") is True


def review_issues(
    sessions: sessionmaker[Session], issue_ids: list[UUID], actor: str,
    action: str, edits: dict | None = None, reason: str | None = None,
) -> None:
    actor = actor.strip()
    if not actor or "\x00" in actor or action not in {"confirmed", "rejected"}:
        raise ValueError("Thiếu tên BU hoặc thao tác không hợp lệ.")
    if not issue_ids or len(set(issue_ids)) != len(issue_ids):
        raise ValueError("Danh sách dòng không hợp lệ.")
    reason = (reason or "").strip()
    if reason and (action != "rejected" or "\x00" in reason or len(reason) > MAX_REJECT_REASON):
        raise ValueError(f"Lý do từ chối không hợp lệ (tối đa {MAX_REJECT_REASON} ký tự, chỉ dùng khi từ chối).")
    # `project_id` (column B, chosen from the project list) and `overdue_override` (column L, {"value": bool, "reason": str}) travel with
    # the field edits but are not issue columns: B changes the project link, L is stored only in the append-only review event.
    edits = dict(edits or {})
    project_choice = edits.pop("project_id", None)
    override = edits.pop("overdue_override", None)
    if (edits or project_choice or override) and (action != "confirmed" or len(issue_ids) != 1 or set(edits) - set(ISSUE_FIELDS)):
        raise ValueError("Trường chỉnh sửa không hợp lệ.")
    with sessions.begin() as session:
        batch_ids = select(Issue.batch_id).where(Issue.id.in_(issue_ids))
        batches = list(session.scalars(select(UploadBatch).where(
            UploadBatch.id.in_(batch_ids)
        ).order_by(UploadBatch.id).with_for_update()))
        if any(batch.status in {"processing", "pending"} for batch in batches):
            raise ValueError("Lượt tải đang xử lý.")
        if any(batch.status != "completed" for batch in batches):
            raise ValueError("Lượt tải xử lý chưa hoàn tất. Kiểm tra lỗi và xử lý lại trước khi xác nhận.")
        issues = list(session.scalars(select(Issue).where(
            Issue.id.in_(issue_ids)
        ).order_by(Issue.id).with_for_update()))
        if len(issues) != len(issue_ids) or any(i.review_status != "pending_review" for i in issues):
            raise ValueError("Có dòng không còn ở trạng thái chờ duyệt.")
        if action == "confirmed" and len(issues) > 1 and any(inferred_stt_needs_individual_review(i.source_locator) for i in issues):
            raise ValueError("Có dòng có STT suy luận; chưa hỗ trợ xác nhận hàng loạt các dòng này. Hãy xác nhận từng dòng.")
        wanted = {issue.project_id for issue in issues} | ({project_choice} if project_choice else set())
        project_names = dict(session.execute(select(Project.id, Project.ten_du_an).where(Project.id.in_(wanted))).tuples().all())
        if project_choice and project_choice not in project_names:
            raise ValueError("Dự án phải được chọn từ danh sách dự án.")
        today = session.scalar(select(func.current_date()))
        for issue in issues:
            changes = {}
            for key, value in edits.items():
                value = normalize_value(key, value)
                previous = getattr(issue, key)
                if key == "stt":
                    _check_stt(session, issue, value)
                if value != previous:
                    setattr(issue, key, value)
                    changes[key] = {"old": str(previous) if previous is not None else None,
                                    "new": str(value) if value is not None else None}
            if project_choice and project_choice != issue.project_id:
                # Only this issue moves: the upload batch and the other issues of the document keep their project.
                changes["project_id"] = {"old": str(issue.project_id), "new": str(project_choice),
                                         "old_name": project_names.get(issue.project_id), "new_name": project_names[project_choice]}
                issue.project_id = project_choice
            authoritative_project = project_names.get(issue.project_id)
            if action == "confirmed" and authoritative_project and issue.du_an != authoritative_project:
                previous = issue.du_an
                issue.du_an = authoritative_project
                changes["du_an"] = {"old": str(previous) if previous is not None else None,
                                     "new": authoritative_project}
            if action == "confirmed" and (
                not issue.mo_ta_van_de or issue.mo_ta_van_de.strip() == MISSING_DESCRIPTION
            ):
                raise ValueError("Cần bổ sung mô tả vấn đề trước khi xác nhận.")
            if override is not None:
                _record_override(issue, override, today, changes)
            issue.review_status = action
            issue.needs_review = False
            if action == "rejected" and reason:
                changes = {REJECT_REASON_KEY: reason}       # the reason travels with the append-only event
            session.add(ReviewEvent(issue_id=issue.id, actor=actor,
                                    action="edited" if (edits or project_choice or override) and changes else action,
                                    changes=changes or None))


def stt_problem(session: Session, issue: Issue, value: int | None) -> str | None:
    """Why `value` cannot be the STT of `issue`, or None. STT is a number inside one document, never an identity: the BU may correct it,
    it must stay a positive whole number and must not take a number another non-rejected row of the same document already has.
    Nothing else is renumbered."""
    if value is None:
        return "STT không được để trống khi đã có số thứ tự." if issue.stt is not None else None
    if not 1 <= value <= STT_MAX:
        return f"STT phải là số nguyên từ 1 đến {STT_MAX}."
    if value != issue.stt and session.scalar(select(Issue.id).where(
            Issue.batch_id == issue.batch_id, Issue.stt == value, Issue.id != issue.id, Issue.review_status != "rejected").limit(1)):
        return f"STT {value} đã được dùng cho một dòng khác của cùng tài liệu."
    return None


def _check_stt(session: Session, issue: Issue, value: int | None) -> None:
    if problem := stt_problem(session, issue, value):
        raise ValueError(problem)


def _record_override(issue: Issue, override: dict, today, changes: dict) -> None:
    """Keep a BU adjustment of column L: the value the rule gives for the final K and N, the BU's value, the reason. An adjustment equal
    to the rule's result (for instance after K or N was edited in the same review) changes nothing and is not stored."""
    value, reason = override.get("value"), str(override.get("reason") or "").strip()
    system = rule_overdue(issue.han_xu_ly, issue.ket_qua_xu_ly, today)
    if type(value) is not bool:
        raise ValueError("Điều chỉnh cảnh báo quá hạn không hợp lệ.")
    if value == system:
        return
    if issue.han_xu_ly is None:
        raise ValueError("Cần có hạn xử lý (K) mới điều chỉnh được cảnh báo quá hạn.")
    if not reason or len(reason) > MAX_OVERRIDE_REASON or "\x00" in reason:
        raise ValueError(f"Cần ghi lý do điều chỉnh cảnh báo quá hạn (tối đa {MAX_OVERRIDE_REASON} ký tự).")
    changes[OVERDUE_KEY] = overdue_override_entry(system, value, reason, issue.han_xu_ly, issue.ket_qua_xu_ly)
