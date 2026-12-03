from datetime import date
from io import BytesIO
from uuid import UUID

import pandas as pd
from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from models import Issue, MappingRun, Project, ReviewEvent, UploadBatch
from services.export_headers import EXPORT_HEADERS
from services.issue_fields import ISSUE_FIELDS, REJECT_REASON_KEY, effective_overdue_expression, overridden_expression

REPORT_FIELDS = (*ISSUE_FIELDS[:11], "canh_bao_qua_han", *ISSUE_FIELDS[11:])
STATUS_LABEL = {"confirmed": "Đã xác nhận", "rejected": "Đã từ chối", "pending_review": "Chờ duyệt"}
STATUS_COLUMNS = ("Trạng thái duyệt", "Lý do từ chối", "Duyệt lúc", "Người duyệt")


EXCEL_CONTROL_REPLACEMENT = {**{c: "\n" for c in "\x0b\x0c"}, **{c: " " for c in "\x1c\x1d\x1e\x1f"}}


def excel_text(value):
    """Text as it may be written to a worksheet. openpyxl refuses the control characters \\x01-\\x08, \\x0b, \\x0c and \\x0e-\\x1f (a PDF text
    layer can contain them) and one such character made the whole export fail. The export copy replaces them: vertical tab and form
    feed are line breaks, the file/group/record/unit separators \\x1c-\\x1f are word separators, any other one is dropped. Letters,
    Vietnamese diacritics, tab, newline and carriage return are untouched, and the stored issue in PostgreSQL is never modified.
    Only strings are changed."""
    if not isinstance(value, str):
        return value
    return ILLEGAL_CHARACTERS_RE.sub(lambda match: EXCEL_CONTROL_REPLACEMENT.get(match.group(), ""), value)


def _needs_classification_check():
    legacy_pdf = select(MappingRun.id).where(
        MappingRun.batch_id == Issue.batch_id,
        MappingRun.prompt_version == "pdf-v1",
        MappingRun.status == "completed",
    ).exists()
    bu_edited_classification = select(ReviewEvent.id).where(
        ReviewEvent.issue_id == Issue.id,
        ReviewEvent.changes.has_key("phan_loai_mang_viec"),
    ).exists()
    return Issue.phan_loai_mang_viec.is_not(None) & legacy_pdf & ~bu_edited_classification


def _filtered(query, project_ids, start, end, resolved):
    if project_ids:
        query = query.where(Issue.project_id.in_(project_ids))
    if resolved is not None:
        unresolved = or_(Issue.ket_qua_xu_ly.is_(None), Issue.ket_qua_xu_ly == "")
        query = query.where(~unresolved if resolved else unresolved)
    if start:
        query = query.where(Issue.thoi_gian_ghi_nhan >= start)
    if end:
        query = query.where(Issue.thoi_gian_ghi_nhan <= end)
    return query


def confirmed_rows(
    session: Session, project_ids: list[UUID] | None = None,
    start: date | None = None, end: date | None = None,
    resolved: bool | None = None,
) -> list[dict]:
    query = select(Issue, effective_overdue_expression().label("overdue"), _needs_classification_check(), Project.ten_du_an,
                   overridden_expression().label("adjusted")).join(
        UploadBatch, UploadBatch.id == Issue.batch_id,
    ).outerjoin(Project, Project.id == Issue.project_id).where(Issue.review_status == "confirmed", UploadBatch.status == "completed",
    )
    query = _filtered(query, project_ids, start, end, resolved)
    return [
        {**{key: getattr(issue, key) for key in ISSUE_FIELDS}, "du_an": issue.du_an or project_name,
         "canh_bao_qua_han": overdue,
         "_project_id": issue.project_id, "_legacy_pdf_g": needs_check, "_overdue_adjusted": adjusted}
        for issue, overdue, needs_check, project_name, adjusted in session.execute(query.order_by(Issue.created_at, Issue.stt, Issue.id))
    ]


def reject_reason(changes: dict | None) -> str:
    value = (changes or {}).get(REJECT_REASON_KEY)
    return value.strip() if isinstance(value, str) else ""


def report_rows(
    session: Session, project_ids: list[UUID] | None = None,
    start: date | None = None, end: date | None = None,
    resolved: bool | None = None,
) -> list[dict]:
    """Every issue of a completed document with its review state, newest review activity first.

    Same filters as `confirmed_rows`, but confirmed, rejected and pending issues are all returned so the detail table can
    show them. Each row carries `_status`, `_reject_reason`, `_reviewed_at`, `_reviewer`, `_filename`, `_issue_id` and
    `_created_at`. Order: the issues with a review event first, by the time of their latest event (confirm, edit or reject),
    then the untouched ones in document order. Totals, charts and the A–T sheet still use confirmed rows only.
    """
    ranked = select(
        ReviewEvent.issue_id.label("issue_id"), ReviewEvent.actor.label("actor"),
        ReviewEvent.created_at.label("at"), ReviewEvent.changes.label("changes"),
        func.row_number().over(partition_by=ReviewEvent.issue_id,
                               order_by=(ReviewEvent.created_at.desc(), ReviewEvent.id.desc())).label("rank"),
    ).subquery()
    latest = select(ranked).where(ranked.c.rank == 1).subquery()
    query = select(Issue, effective_overdue_expression().label("overdue"), _needs_classification_check(),
                   latest.c.at, latest.c.actor, latest.c.changes, UploadBatch.original_filename,
                   Project.ten_du_an, overridden_expression().label("adjusted")).join(
        UploadBatch, UploadBatch.id == Issue.batch_id,
    ).outerjoin(latest, latest.c.issue_id == Issue.id).outerjoin(
        Project, Project.id == Issue.project_id
    ).where(UploadBatch.status == "completed")
    query = _filtered(query, project_ids, start, end, resolved)
    query = query.order_by(latest.c.at.desc().nulls_last(), Issue.created_at, Issue.stt.asc().nulls_last(), Issue.id)
    rows = []
    for issue, overdue, needs_check, at, actor, changes, filename, project_name, adjusted in session.execute(query):
        rows.append({
            **{key: getattr(issue, key) for key in ISSUE_FIELDS}, "du_an": issue.du_an or project_name,
            "canh_bao_qua_han": overdue,
            "_project_id": issue.project_id, "_legacy_pdf_g": needs_check, "_overdue_adjusted": adjusted,
            "_status": issue.review_status,
            "_reject_reason": reject_reason(changes) if issue.review_status == "rejected" else "",
            "_reviewed_at": at, "_reviewer": actor if at else None,
            "_filename": filename, "_issue_id": issue.id, "_created_at": issue.created_at,
        })
    return rows


def document_order(rows: list[dict]) -> list[dict]:
    """Rows back in document order (the order of the A–T sheet), whatever order the screen showed them in."""
    return sorted(rows, key=lambda row: (row["_created_at"], row["stt"] is None, row["stt"] or 0, str(row["_issue_id"])))


def status_cells(row: dict, local_tz=None) -> tuple[str, str, str, str]:
    """(status label, rejection reason, reviewed at, reviewer) as display text for one report row."""
    at = row.get("_reviewed_at")
    if at is not None and local_tz is not None:
        at = at.astimezone(local_tz)
    reason = row.get("_reject_reason") or ""
    if row.get("_status") == "rejected" and not reason:
        reason = "Chưa ghi lý do"
    return (STATUS_LABEL.get(row.get("_status"), row.get("_status") or ""), reason,
            at.strftime("%d/%m/%Y %H:%M") if at else "", row.get("_reviewer") or "")


def report_frame(rows: list[dict]) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=REPORT_FIELDS).set_axis(EXPORT_HEADERS, axis=1)


def export_excel(rows: list[dict], status_rows: list[dict] | None = None, local_tz=None) -> bytes:
    """Sheet `HANDOVER` is the fixed 20-column A–T report (the rows passed, which callers limit to confirmed issues).

    `status_rows` adds a second sheet `Trạng thái duyệt` listing those rows with their review state and rejection reason.
    The A–T sheet itself is identical with or without it.
    """
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "HANDOVER"
    sheet.append(EXPORT_HEADERS)
    for number, row in enumerate(rows, 1):
        sheet.append([number, *(excel_text(row.get(key)) for key in REPORT_FIELDS[1:])])
        for cell in sheet[sheet.max_row]:
            if cell.data_type in {"f", "e"}:
                cell.data_type = "s"
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    if status_rows is not None:
        _status_sheet(workbook, rows, status_rows, local_tz)
    stream = BytesIO()
    workbook.save(stream)
    return stream.getvalue()


def _status_sheet(workbook: Workbook, at_rows: list[dict], status_rows: list[dict], local_tz) -> None:
    """Review state of every listed issue. Column `Dòng trong sheet HANDOVER` links a confirmed issue to its A–T row."""
    position = {row["_issue_id"]: number for number, row in enumerate(at_rows, 1) if "_issue_id" in row}
    sheet = workbook.create_sheet("Trạng thái duyệt")
    sheet.append(["STT nguồn", "Dự án", "Tài liệu", "Mô tả vấn đề", *STATUS_COLUMNS, "Dòng trong sheet HANDOVER"])
    for row in status_rows:
        sheet.append([row.get("stt"), *(excel_text(value) for value in (row.get("du_an"), row.get("_filename"), row.get("mo_ta_van_de"),
                                                                        *status_cells(row, local_tz))), position.get(row.get("_issue_id"))])
        for cell in sheet[sheet.max_row]:
            if cell.data_type in {"f", "e"}:
                cell.data_type = "s"
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
