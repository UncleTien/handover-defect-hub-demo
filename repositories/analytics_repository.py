"""Read-only aggregate queries for the Analytics page (Phase 4).

Every function takes the same `Filters` and goes through `scoped()`, so the two tabs cannot disagree about what a
filter means. Nothing here writes, calls an LLM or touches columns A-T. Two scopes exist and are never mixed:

* CONFIRMED: issues with review_status = 'confirmed' in an upload batch with status = 'completed'
  (the same population as the Báo cáo page and the Enrichment eligibility rule).
* ALL: every extracted issue, whatever its review status (pipeline progress and the optional quality scope).

NULL rules: a text value counts as filled only if it is not NULL and not blank (`btrim`); numbers and dates are
filled when not NULL. A date filter excludes issues whose record date (column C) is NULL, exactly as the Báo cáo
page does; `Filters.excluded_by_date` reports how many.
"""
from dataclasses import dataclass
from datetime import date
from uuid import UUID

from sqlalchemy import Date, and_, cast, func, literal, or_, select
from sqlalchemy.orm import Session

from models import CostEvent, Issue, MappingRun, Project, ReviewEvent, UploadBatch

CONFIRMED, ALL = "confirmed", "all"
NO_CATEGORY = ""        # filter token for "chưa phân loại" (column F NULL or blank)
YEAR_MIN = 2000         # same plausibility floor as services/quality_service.py
ENRICHMENT_TASK = "ai_enrichment"

# Column letter -> (label, model attribute, kind). Kind "text" is filled when non-blank.
COVERAGE_COLUMNS = {
    "C": ("Ngày ghi nhận", "thoi_gian_ghi_nhan", "value"),
    "D": ("Vị trí", "vi_tri_pham_vi", "text"),
    "F": ("Phân loại hạng mục", "phan_loai_hang_muc", "text"),
    "G": ("Phân loại mảng việc", "phan_loai_mang_viec", "text"),
    "H": ("Phương án xử lý", "phuong_an_xu_ly", "text"),
    "K": ("Hạn xử lý", "han_xu_ly", "value"),
    "M": ("Chi phí xử lý", "chi_phi_xu_ly", "value"),
    "N": ("Kết quả xử lý", "ket_qua_xu_ly", "raw"),
    "P": ("Chi phí phát sinh 5 năm", "chi_phi_phat_sinh_5_nam", "value"),
    "Q": ("Đánh giá mức độ", "danh_gia_muc_do", "text"),
    "R": ("Nguyên nhân gốc rễ", "nguyen_nhan_goc_re", "text"),
    "S": ("Đề xuất phương án", "de_xuat_phuong_an", "text"),
    "T": ("Giải pháp ngăn chặn", "giai_phap_ngan_chan", "text"),
}


@dataclass(frozen=True)
class Filters:
    project_ids: tuple[UUID, ...] = ()
    batch_ids: tuple[UUID, ...] = ()
    record_from: date | None = None
    record_to: date | None = None
    categories: tuple[str, ...] = ()        # column F values; NO_CATEGORY = chưa phân loại

    @property
    def date_active(self) -> bool:
        return self.record_from is not None or self.record_to is not None

    def without_categories(self) -> "Filters":
        return Filters(self.project_ids, self.batch_ids, self.record_from, self.record_to, ())


def filled(column, kind: str = "text"):
    """"text": not NULL and not blank after trimming. "raw": the BRD overdue rule's own test (not NULL and not ''), used for column N."""
    if kind == "text":
        return func.nullif(func.btrim(column), "").is_not(None)
    if kind == "raw":
        return and_(column.is_not(None), column != "")
    return column.is_not(None)


def f_bucket():
    """Column F normalised: NULL and blank both become NO_CATEGORY."""
    return func.coalesce(func.nullif(func.btrim(Issue.phan_loai_hang_muc), ""), NO_CATEGORY)


def scoped(columns, scope: str, f: Filters):
    query = select(*columns).select_from(Issue).join(UploadBatch, UploadBatch.id == Issue.batch_id)
    if scope == CONFIRMED:
        query = query.where(Issue.review_status == "confirmed", UploadBatch.status == "completed")
    elif scope != ALL:
        raise ValueError(f"scope không hợp lệ: {scope}")
    if f.project_ids:
        query = query.where(Issue.project_id.in_(f.project_ids))
    if f.batch_ids:
        query = query.where(Issue.batch_id.in_(f.batch_ids))
    if f.record_from:
        query = query.where(Issue.thoi_gian_ghi_nhan >= f.record_from)
    if f.record_to:
        query = query.where(Issue.thoi_gian_ghi_nhan <= f.record_to)
    if f.categories:
        query = query.where(f_bucket().in_(f.categories))
    return query


def reference_date(today: date | None):
    return literal(today, Date) if today else func.current_date()


def database_today(session: Session) -> date:
    return session.scalar(select(func.current_date()))


def count(session: Session, scope: str, f: Filters) -> int:
    return session.scalar(scoped([func.count(Issue.id)], scope, f)) or 0


def excluded_by_date(session: Session, scope: str, f: Filters) -> int:
    """Issues that match every other filter but have no record date, so an active date filter cannot place them."""
    if not f.date_active:
        return 0
    base = Filters(f.project_ids, f.batch_ids, None, None, f.categories)
    return session.scalar(scoped([func.count(Issue.id)], scope, base).where(Issue.thoi_gian_ghi_nhan.is_(None))) or 0


# ------------------------------------------------------------------ options for the filter bar
def project_options(session: Session) -> list[tuple[UUID, str, int]]:
    rows = session.execute(select(Project.id, Project.ten_du_an, func.count(Issue.id)).join(Issue, Issue.project_id == Project.id)
                           .group_by(Project.id, Project.ten_du_an).order_by(Project.ten_du_an)).all()
    return [(pid, name, n) for pid, name, n in rows]


def batch_options(session: Session, project_ids: tuple[UUID, ...] = ()) -> list[tuple[UUID, str, str, int]]:
    query = (select(UploadBatch.id, UploadBatch.original_filename, func.coalesce(Project.ten_du_an, ""), func.count(Issue.id))
             .join(Issue, Issue.batch_id == UploadBatch.id).outerjoin(Project, Project.id == UploadBatch.project_id)
             .group_by(UploadBatch.id, UploadBatch.original_filename, Project.ten_du_an)
             .order_by(UploadBatch.original_filename, UploadBatch.id))
    if project_ids:
        query = query.where(UploadBatch.project_id.in_(project_ids))
    return [tuple(row) for row in session.execute(query)]


def category_options(session: Session, f: Filters) -> list[tuple[str, int]]:
    """Column F values present among ALL issues that match the other filters, most frequent first."""
    bucket = f_bucket()
    query = scoped([bucket, func.count(Issue.id)], ALL, f.without_categories()).group_by(bucket)
    return [(value, n) for value, n in session.execute(query.order_by(func.count(Issue.id).desc(), bucket))]


# ------------------------------------------------------------------ A1 pipeline (scope ALL)
def status_counts(session: Session, f: Filters) -> dict[str, int]:
    rows = session.execute(scoped([Issue.review_status, func.count(Issue.id)], ALL, f).group_by(Issue.review_status))
    return {status: n for status, n in rows}


# ------------------------------------------------------------------ A2 by project (CONFIRMED)
def confirmed_by_project(session: Session, f: Filters) -> list[tuple[UUID, str, int]]:
    query = (scoped([Project.id, Project.ten_du_an, func.count(Issue.id)], CONFIRMED, f)
             .join(Project, Project.id == Issue.project_id).group_by(Project.id, Project.ten_du_an)
             .order_by(func.count(Issue.id).desc(), Project.ten_du_an))
    return [(pid, name, n) for pid, name, n in session.execute(query)]


# ------------------------------------------------------------------ A3 / A9 coverage (CONFIRMED)
@dataclass(frozen=True)
class Coverage:
    total: int
    filled: dict[str, int]          # column letter -> issues with a value
    g_needs_check: int              # filled G values that come from legacy PDF batches and were not edited by BU
    sum_m: object                   # sum of M / P over filled rows (None when no value)
    sum_p: object


def legacy_g_needs_check():
    """Same condition as report_service.confirmed_rows: G came from a legacy `pdf-v1` batch and BU never edited it."""
    legacy_pdf = select(MappingRun.id).where(
        MappingRun.batch_id == Issue.batch_id, MappingRun.prompt_version == "pdf-v1", MappingRun.status == "completed").exists()
    edited = select(ReviewEvent.id).where(
        ReviewEvent.issue_id == Issue.id, ReviewEvent.changes.has_key("phan_loai_mang_viec")).exists()
    return and_(filled(Issue.phan_loai_mang_viec), legacy_pdf, ~edited)


def coverage(session: Session, f: Filters) -> Coverage:
    columns = [func.count(Issue.id)]
    for letter, (_, attribute, kind) in COVERAGE_COLUMNS.items():
        columns.append(func.count(Issue.id).filter(filled(getattr(Issue, attribute), kind)))
    columns += [func.count(Issue.id).filter(legacy_g_needs_check()), func.sum(Issue.chi_phi_xu_ly), func.sum(Issue.chi_phi_phat_sinh_5_nam)]
    row = session.execute(scoped(columns, CONFIRMED, f)).one()
    letters = list(COVERAGE_COLUMNS)
    return Coverage(row[0], {letter: row[1 + i] for i, letter in enumerate(letters)}, row[1 + len(letters)],
                    row[2 + len(letters)], row[3 + len(letters)])


def category_values(session: Session, f: Filters, limit: int = 10) -> list[tuple[str, int]]:
    """Filled values of column F among confirmed issues (the clean column; G is deliberately not tallied)."""
    bucket = f_bucket()
    query = (scoped([bucket, func.count(Issue.id)], CONFIRMED, f).where(bucket != NO_CATEGORY).group_by(bucket)
             .order_by(func.count(Issue.id).desc(), bucket).limit(limit))
    return [(value, n) for value, n in session.execute(query)]


# ------------------------------------------------------------------ A4 overdue and A5 date anomalies (CONFIRMED)
@dataclass(frozen=True)
class Overdue:
    total: int
    with_deadline: int
    without_deadline: int
    overdue: int                    # deadline before the reference date AND column N blank (existing BRD logic)
    with_result: int                # column N filled
    past_deadline_with_result: int

    @property
    def past_deadline(self) -> int:
        """Deadline (K) already before the reference date, whether or not column N is filled."""
        return self.overdue + self.past_deadline_with_result

    @property
    def not_yet_due(self) -> int:
        return self.with_deadline - self.past_deadline


def overdue(session: Session, f: Filters, today: date | None = None) -> Overdue:
    ref = reference_date(today)
    late = and_(Issue.han_xu_ly.is_not(None), Issue.han_xu_ly < ref)
    blank_result = ~filled(Issue.ket_qua_xu_ly, "raw")
    row = session.execute(scoped([
        func.count(Issue.id), func.count(Issue.id).filter(Issue.han_xu_ly.is_not(None)), func.count(Issue.id).filter(Issue.han_xu_ly.is_(None)),
        func.count(Issue.id).filter(and_(late, blank_result)), func.count(Issue.id).filter(filled(Issue.ket_qua_xu_ly, "raw")),
        func.count(Issue.id).filter(and_(late, filled(Issue.ket_qua_xu_ly, "raw"))),
    ], CONFIRMED, f)).one()
    return Overdue(*row)


@dataclass(frozen=True)
class DateAnomalies:
    total: int
    deadline_before_record: int
    record_in_future: int
    year_before_2000: int
    missing_record: int
    missing_deadline: int


def date_anomalies(session: Session, f: Filters, today: date | None = None) -> DateAnomalies:
    ref = reference_date(today)
    old = or_(func.extract("year", Issue.thoi_gian_ghi_nhan) < YEAR_MIN, func.extract("year", Issue.han_xu_ly) < YEAR_MIN)
    row = session.execute(scoped([
        func.count(Issue.id),
        func.count(Issue.id).filter(and_(Issue.han_xu_ly.is_not(None), Issue.thoi_gian_ghi_nhan.is_not(None), Issue.han_xu_ly < Issue.thoi_gian_ghi_nhan)),
        func.count(Issue.id).filter(Issue.thoi_gian_ghi_nhan > ref), func.count(Issue.id).filter(old),
        func.count(Issue.id).filter(Issue.thoi_gian_ghi_nhan.is_(None)), func.count(Issue.id).filter(Issue.han_xu_ly.is_(None)),
    ], CONFIRMED, f)).one()
    return DateAnomalies(*row)


@dataclass(frozen=True)
class AnomalyRow:
    issue_id: UUID
    stt: int | None
    project: str
    filename: str
    record: date | None
    deadline: date | None
    kinds: tuple[str, ...]


def anomaly_rows(session: Session, f: Filters, today: date | None = None, limit: int = 50) -> list[AnomalyRow]:
    ref = reference_date(today)
    old = or_(func.extract("year", Issue.thoi_gian_ghi_nhan) < YEAR_MIN, func.extract("year", Issue.han_xu_ly) < YEAR_MIN)
    before = and_(Issue.han_xu_ly.is_not(None), Issue.thoi_gian_ghi_nhan.is_not(None), Issue.han_xu_ly < Issue.thoi_gian_ghi_nhan)
    future = Issue.thoi_gian_ghi_nhan > ref
    query = (scoped([Issue.id, Issue.stt, Project.ten_du_an, UploadBatch.original_filename, Issue.thoi_gian_ghi_nhan, Issue.han_xu_ly,
                     before.label("before"), future.label("future"), old.label("old")], CONFIRMED, f)
             .join(Project, Project.id == Issue.project_id).where(or_(before, future, old))
             .order_by(UploadBatch.original_filename, Issue.stt.asc().nulls_last(), Issue.id).limit(limit))
    result = []
    for issue_id, stt, project, filename, record, deadline, is_before, is_future, is_old in session.execute(query):
        kinds = tuple(name for name, flag in (("Hạn trước ngày ghi nhận", is_before), ("Ngày ghi nhận ở tương lai", is_future),
                                              ("Năm trước 2000", is_old)) if flag)
        result.append(AnomalyRow(issue_id, stt, project, filename, record, deadline, kinds))
    return result


# ------------------------------------------------------------------ A7 repeat flags, A8 months (CONFIRMED)
@dataclass(frozen=True)
class RepeatFlags:
    total: int
    internal: int
    cross_project: int
    either: int


def repeat_flags(session: Session, f: Filters) -> RepeatFlags:
    row = session.execute(scoped([
        func.count(Issue.id), func.count(Issue.id).filter(Issue.canh_bao_loi_lap_noi_bo),
        func.count(Issue.id).filter(Issue.canh_bao_loi_lap_lien_du_an),
        func.count(Issue.id).filter(or_(Issue.canh_bao_loi_lap_noi_bo, Issue.canh_bao_loi_lap_lien_du_an))], CONFIRMED, f)).one()
    return RepeatFlags(*row)


def monthly(session: Session, f: Filters) -> tuple[list[tuple[date, int]], int]:
    """(month, issues) for months that have data, oldest first, and the number of issues without a record date."""
    month = cast(func.date_trunc("month", Issue.thoi_gian_ghi_nhan), Date)
    rows = session.execute(scoped([month, func.count(Issue.id)], CONFIRMED, f).where(Issue.thoi_gian_ghi_nhan.is_not(None))
                           .group_by(month).order_by(month)).all()
    missing = session.scalar(scoped([func.count(Issue.id)], CONFIRMED, f).where(Issue.thoi_gian_ghi_nhan.is_(None))) or 0
    return [(m, n) for m, n in rows], missing


# ------------------------------------------------------------------ rows for Python-side rules (quality, enrichment)
def issues(session: Session, scope: str, f: Filters) -> list[Issue]:
    query = scoped([Issue], scope, f).order_by(Issue.created_at, Issue.stt.asc().nulls_last(), Issue.id)
    return list(session.scalars(query))


def detail_rows(session: Session, f: Filters, limit: int, offset: int) -> tuple[int, list[tuple]]:
    """Confirmed issues for the cross-check table: (total, rows)."""
    total = count(session, CONFIRMED, f)
    query = (scoped([Issue.id, Issue.stt, Project.ten_du_an, UploadBatch.original_filename, Issue.thoi_gian_ghi_nhan, Issue.vi_tri_pham_vi,
                     Issue.mo_ta_van_de, f_bucket(), Issue.han_xu_ly, filled(Issue.ket_qua_xu_ly, "raw"), UploadBatch.id], CONFIRMED, f)
             .join(Project, Project.id == Issue.project_id)
             .order_by(UploadBatch.original_filename, Issue.stt.asc().nulls_last(), Issue.id).limit(limit).offset(offset))
    return total, [tuple(row) for row in session.execute(query)]


# ------------------------------------------------------------------ B10 enrichment cost
def enrichment_cost(session: Session, f: Filters):
    """(USD reported by the provider, calls). Only the project and document filters apply: a call has no record date or category."""
    query = select(func.coalesce(func.sum(CostEvent.cost_usd), 0), func.count(CostEvent.id)).where(CostEvent.task_type == ENRICHMENT_TASK)
    if f.project_ids or f.batch_ids:
        query = query.join(UploadBatch, UploadBatch.id == CostEvent.batch_id)
        if f.project_ids:
            query = query.where(UploadBatch.project_id.in_(f.project_ids))
        if f.batch_ids:
            query = query.where(UploadBatch.id.in_(f.batch_ids))
    total, calls = session.execute(query).one()
    return total, calls
