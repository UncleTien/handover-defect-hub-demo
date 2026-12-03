"""Read-only SQL of the Team Data analysis behind "Phân tích dữ liệu" (BRD v2.2 §3.6, §3.7 and the 8-step process, steps 5–8).

Validation. Every issue gets exactly one verdict from `_classified()`: either valid (no reason) or the FIRST rule it fails, in this order:
  pending_review / rejected / not_confirmed  only BU-confirmed rows count; an AI suggestion the BU did not accept is not in the table at all
  document_not_completed                     the source document must have finished processing
  no_project                                 the issue must link to an existing project (`issues.project_id`, the document's project)
  no_description                             a row without a description cannot be read as an issue
  duplicate / superseded                     the same row uploaded again (same project, STT, description, location, record date) is
                                             counted once, in the copy the BU confirmed LAST (BRD step 4: a BU corrects a document by
                                             fixing the file and uploading it again, so the newest confirmation is the authoritative one).
                                             An older copy with identical content is a `duplicate`; one whose values differ from the kept
                                             copy was replaced by the BU's correction (`superseded`). Nothing is deleted. Two different
                                             rows that merely read alike are never excluded here (see `services/consistency.py`).
`valid_ids()` is `reason IS NULL`, so what is counted and what is explained can never drift apart (`reasons`, `explain`). An optional
field that is blank (K, M, N, P, F, G, record date) never makes an issue invalid: it only keeps the issue out of the figures that need
that field (`completeness`).

Every query goes through `scoped()`, so every figure follows the same filter. Nothing here writes.
"""
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import Date, String, and_, case, cast, func, literal, or_, select
from sqlalchemy.orm import Session, aliased

from models import Issue, Project, ReviewEvent, UploadBatch
from repositories.analytics_repository import NO_CATEGORY, f_bucket, filled, legacy_g_needs_check
from services.issue_fields import MISSING_DESCRIPTION, effective_overdue_expression, overdue_expression, overridden_expression
from services.search_text import display_text

YEAR_MIN, YEAR_MAX = date(2000, 1, 1), date(2100, 12, 31)    # same plausibility floor as the quality rules
NO_G = NO_CATEGORY


@dataclass(frozen=True)
class DashFilters:
    project_ids: tuple[UUID, ...] = ()
    batch_ids: tuple[UUID, ...] = ()
    record_from: date | None = None
    record_to: date | None = None
    categories: tuple[str, ...] = ()        # column F values; NO_CATEGORY = chưa phân loại
    work_areas: tuple[str, ...] = ()        # column G values (display text); NO_G = chưa phân loại

    @property
    def date_active(self) -> bool:
        return self.record_from is not None or self.record_to is not None


# ------------------------------------------------------------------ the valid set
REASONS = {
    "pending_review": "Chưa được BU xác nhận (chờ duyệt)",
    "rejected": "BU đã từ chối",
    "not_confirmed": "Chưa ở trạng thái đã xác nhận",
    "document_not_completed": "Tài liệu nguồn chưa xử lý xong",
    "no_project": "Chưa liên kết dự án hợp lệ",
    "no_description": "Không có mô tả lỗi",
    "duplicate": "Trùng do upload lại (nội dung giống bản BU xác nhận mới nhất)",
    "superseded": "Bản cũ đã được thay bằng bản BU xác nhận mới hơn (upload lại có sửa)",
}


def _first_failed_rule():
    """The first validation rule an issue fails, as a code from REASONS; NULL when it passes all of them except the duplicate check."""
    return case(
        (Issue.review_status == "pending_review", "pending_review"),
        (Issue.review_status == "rejected", "rejected"),
        (Issue.review_status != "confirmed", "not_confirmed"),
        (UploadBatch.status != "completed", "document_not_completed"),
        (Project.id.is_(None), "no_project"),
        (or_(func.btrim(Issue.mo_ta_van_de) == "", Issue.mo_ta_van_de == MISSING_DESCRIPTION), "no_description"),
        else_=None)


def _duplicate_key():
    return (Issue.project_id, func.coalesce(Issue.stt, -1), func.lower(func.btrim(Issue.mo_ta_van_de)),
            func.coalesce(func.lower(func.btrim(Issue.vi_tri_pham_vi)), ""), func.coalesce(cast(Issue.thoi_gian_ghi_nhan, String), ""))


# Fields whose values tell "the same row again" from "the row as the BU corrected it" once the identifying key matches.
CONTENT_COLUMNS = ("phan_loai_hang_muc", "phan_loai_mang_viec", "phuong_an_xu_ly", "canh_bao_loi_lap_noi_bo", "canh_bao_loi_lap_lien_du_an",
                   "han_xu_ly", "chi_phi_xu_ly", "ket_qua_xu_ly", "van_de_phat_sinh", "chi_phi_phat_sinh_5_nam", "danh_gia_muc_do",
                   "nguyen_nhan_goc_re", "de_xuat_phuong_an", "giai_phap_ngan_chan")


def _content_hash():
    return func.md5(func.concat_ws("\x1f", *[func.coalesce(cast(getattr(Issue, name), String), "\u2205") for name in CONTENT_COLUMNS]))


def confirmed_at():
    """When the BU last confirmed (or confirmed with edits) the issue; NULL for a row that never went through the review."""
    event = aliased(ReviewEvent)
    return (select(func.max(event.created_at)).where(event.issue_id == Issue.id, event.action.in_(("confirmed", "edited")))
            .correlate(Issue).scalar_subquery())


def _classified():
    """Subquery (id, reason): reason is NULL for a valid issue, else the rule it fails first."""
    rule = _first_failed_rule()
    inner = (select(Issue.id.label("id"), rule.label("rule"), Issue.created_at.label("created_at"), confirmed_at().label("confirmed_at"),
                    _content_hash().label("content"), *[column.label(f"k{n}") for n, column in enumerate(_duplicate_key())])
             .select_from(Issue).join(UploadBatch, UploadBatch.id == Issue.batch_id).outerjoin(Project, Project.id == Issue.project_id).subquery())
    keys = [inner.c[f"k{n}"] for n in range(len(_duplicate_key()))]
    # Copies are ranked only among rows that pass the other rules, so a pending or rejected copy never turns the confirmed one into a duplicate.
    window = dict(partition_by=(*keys, inner.c.rule.is_(None)),
                  order_by=(func.coalesce(inner.c.confirmed_at, inner.c.created_at).desc(), inner.c.created_at.desc(), inner.c.id.desc()))
    base = select(inner.c.id, inner.c.rule, inner.c.content, func.row_number().over(**window).label("rank"),
                  func.first_value(inner.c.content).over(**window).label("kept")).subquery()
    reason = case((base.c.rule.is_not(None), base.c.rule),
                  (base.c.rank > 1, case((base.c.content == base.c.kept, "duplicate"), else_="superseded")), else_=None)
    return select(base.c.id.label("id"), reason.label("reason")).subquery()


def valid_ids():
    """Ids of the issues the dashboard may use (see the module docstring)."""
    classified = _classified()
    return select(classified.c.id).where(classified.c.reason.is_(None))


def g_bucket():
    """Column G with blanks as NO_G. Values are compared as display text (NFC, single spaces) like the Báo cáo filter."""
    return func.coalesce(func.nullif(func.btrim(Issue.phan_loai_mang_viec), ""), NO_G)


def _filters(query, f: DashFilters):
    if f.project_ids:
        query = query.where(Issue.project_id.in_(f.project_ids))
    if f.batch_ids:
        query = query.where(Issue.batch_id.in_(f.batch_ids))
    if f.record_from:
        query = query.where(Issue.thoi_gian_ghi_nhan >= f.record_from)
    if f.record_to:
        query = query.where(Issue.thoi_gian_ghi_nhan <= f.record_to)
    return query


def scoped(columns, f: DashFilters, *, with_g_filter: bool = True, with_f_filter: bool = True):
    query = (select(*columns).select_from(Issue).join(UploadBatch, UploadBatch.id == Issue.batch_id).where(Issue.id.in_(valid_ids())))
    query = _filters(query, f)
    if with_f_filter and f.categories:
        query = query.where(f_bucket().in_(f.categories))
    if with_g_filter and f.work_areas:
        # G is compared as stored; the screen offers display text, which differs only by whitespace/normalisation
        query = query.where(g_bucket().in_(f.work_areas))
    return query


def database_today(session: Session) -> date:
    return session.scalar(select(func.current_date()))


# ------------------------------------------------------------------ scope and validation
@dataclass(frozen=True)
class Scope:
    valid: int
    confirmed_before_dedupe: int   # valid + duplicates_excluded: what the Báo cáo page counts as confirmed issues of finished documents
    duplicates_excluded: int
    projects: int
    documents: int
    record_min: date | None
    record_max: date | None
    without_record_date: int
    excluded_by_date: int       # valid issues that no record date can place, left out only because a date filter is active
    superseded: int = 0         # of `duplicates_excluded`: older copies whose values the BU corrected in a later upload


def scope(session: Session, f: DashFilters) -> Scope:
    n, projects, documents, first, last, no_date = session.execute(scoped([
        func.count(Issue.id), func.count(func.distinct(Issue.project_id)), func.count(func.distinct(Issue.batch_id)),
        func.min(Issue.thoi_gian_ghi_nhan), func.max(Issue.thoi_gian_ghi_nhan),
        func.count(Issue.id).filter(Issue.thoi_gian_ghi_nhan.is_(None))], f)).one()
    why = reasons(session, f)
    superseded = why.get("superseded", 0)
    duplicates = why.get("duplicate", 0) + superseded
    skipped = 0
    if f.date_active:
        undated = DashFilters(f.project_ids, f.batch_ids, None, None, f.categories, f.work_areas)
        skipped = session.scalar(scoped([func.count(Issue.id)], undated).where(Issue.thoi_gian_ghi_nhan.is_(None))) or 0
    return Scope(n, n + duplicates, duplicates, projects, documents, first, last, no_date, skipped, superseded)


def reasons(session: Session, f: DashFilters) -> dict[str, int]:
    """Issues of the project / document / record-date scope that are NOT valid, by the first rule they fail. F and G filters do not
    apply (they describe what the BU classified, which an excluded issue never reaches). A date filter leaves out issues without a date."""
    classified = _classified()
    query = (select(classified.c.reason, func.count(Issue.id)).select_from(Issue).join(UploadBatch, UploadBatch.id == Issue.batch_id)
             .join(classified, classified.c.id == Issue.id).where(classified.c.reason.is_not(None)).group_by(classified.c.reason))
    return {reason: n for reason, n in session.execute(_filters(query, f))}


def explain(session: Session, issue_id: UUID) -> tuple[bool, str | None]:
    """(valid, reason code) of one issue, for answering "why is this not in the analysis". Reason is None when valid."""
    classified = _classified()
    row = session.execute(select(classified.c.reason).where(classified.c.id == issue_id)).first()
    if row is None:
        raise LookupError(str(issue_id))
    return row[0] is None, row[0]


@dataclass(frozen=True)
class FieldCoverage:
    key: str
    letter: str
    label: str
    filled: int
    valid: int

    @property
    def missing(self) -> int:
        return self.valid - self.filled


def completeness(session: Session, f: DashFilters) -> list[FieldCoverage]:
    """How many valid issues in scope have each optional field (VALID_WITH_MISSING_OPTIONAL_FIELDS): blank never invalidates, it only
    keeps the issue out of the figures that need the field. A cost of 0 counts as filled; a negative one does not."""
    checks = (("record_date", "C", "Ngày ghi nhận", Issue.thoi_gian_ghi_nhan.is_not(None)),
              ("deadline", "K", "Hạn xử lý", Issue.han_xu_ly.is_not(None)),
              ("result", "N", "Kết quả xử lý", filled(Issue.ket_qua_xu_ly, "raw")),
              ("cost_m", "M", "Chi phí xử lý", and_(Issue.chi_phi_xu_ly.is_not(None), Issue.chi_phi_xu_ly >= 0)),
              ("cost_p", "P", "Chi phí phát sinh 5 năm", and_(Issue.chi_phi_phat_sinh_5_nam.is_not(None), Issue.chi_phi_phat_sinh_5_nam >= 0)),
              ("category", "F", "Hạng mục", f_bucket() != NO_CATEGORY),
              ("work_area", "G", "Mảng việc", and_(g_bucket() != NO_G, ~legacy_g_needs_check())))
    row = session.execute(scoped([func.count(Issue.id), *[func.count(Issue.id).filter(cond) for *_, cond in checks]], f)).one()
    return [FieldCoverage(key, letter, label, row[number + 1], row[0]) for number, (key, letter, label, _) in enumerate(checks)]


def future_record_dates(session: Session, f: DashFilters) -> int:
    """Record dates after today: possible but unusual; reported as a data note, never excluded."""
    return session.scalar(scoped([func.count(Issue.id)], f).where(Issue.thoi_gian_ghi_nhan > func.current_date())) or 0


def issue_ids(session: Session, f: DashFilters, *conditions, limit: int = 5000) -> tuple[UUID, ...]:
    """Ids of the valid issues in scope that meet every extra condition, in document order (for drill-down to the Báo cáo page)."""
    query = scoped([Issue.id], f).where(*conditions).order_by(Issue.created_at, Issue.stt.asc().nulls_last(), Issue.id).limit(limit)
    return tuple(row[0] for row in session.execute(query))


# ------------------------------------------------------------------ filter options
def project_options(session: Session) -> list[tuple[UUID, str, int]]:
    rows = session.execute(select(Project.id, Project.ten_du_an, func.count(Issue.id)).join(Issue, Issue.project_id == Project.id)
                           .where(Issue.id.in_(valid_ids())).group_by(Project.id, Project.ten_du_an).order_by(Project.ten_du_an)).all()
    return [(project_id, name, n) for project_id, name, n in rows]


def batch_options(session: Session, project_ids: tuple[UUID, ...] = ()) -> list[tuple[UUID, str, int]]:
    query = (select(UploadBatch.id, UploadBatch.original_filename, func.count(Issue.id)).join(Issue, Issue.batch_id == UploadBatch.id)
             .where(Issue.id.in_(valid_ids())).group_by(UploadBatch.id, UploadBatch.original_filename)
             .order_by(UploadBatch.original_filename, UploadBatch.id))
    if project_ids:
        query = query.where(Issue.project_id.in_(project_ids))      # the project of the issue (a BU may have moved one issue of a document)
    return [(batch_id, name, n) for batch_id, name, n in session.execute(query)]


def category_options(session: Session, f: DashFilters) -> list[tuple[str, int]]:
    bucket = f_bucket()
    query = scoped([bucket, func.count(Issue.id)], f, with_f_filter=False).group_by(bucket)
    return [(value, n) for value, n in session.execute(query.order_by(func.count(Issue.id).desc(), bucket))]


def work_area_options(session: Session, f: DashFilters) -> list[tuple[str, int]]:
    """G values the BU can filter by: only values that are not unreviewed legacy-PDF text (see `classification`)."""
    bucket = g_bucket()
    query = (scoped([bucket, func.count(Issue.id)], f, with_g_filter=False).where(or_(bucket == NO_G, ~legacy_g_needs_check())).group_by(bucket))
    counts: dict[str, int] = {}
    for value, n in session.execute(query):
        key = NO_G if value == NO_G else display_text(value)
        counts[key] = counts.get(key, 0) + n
    return sorted(counts.items(), key=lambda item: (-item[1], item[0]))


# ------------------------------------------------------------------ by project, costs, overdue
@dataclass(frozen=True)
class CostColumn:
    filled: int            # a value is present (0 counts)
    zero: int              # explicitly 0
    invalid: int           # negative: left out of every total
    total: Decimal         # sum of the valid values

    @property
    def usable(self) -> int:
        return self.filled - self.invalid


@dataclass(frozen=True)
class ProjectRow:
    project_id: UUID
    name: str
    issues: int
    with_deadline: int
    overdue: int
    implausible_deadline: int
    cost_m: CostColumn
    cost_p: CostColumn
    overdue_rule: int = 0       # overdue by the BRD rule alone; `overdue` is what the report shows (rule, or the BU's adjustment)
    adjusted: int = 0           # issues whose column L is a BU adjustment


def _cost_columns(column):
    return [func.count(Issue.id).filter(column.is_not(None)), func.count(Issue.id).filter(column == 0),
            func.count(Issue.id).filter(column < 0), func.coalesce(func.sum(column).filter(column >= 0), 0)]


def by_project(session: Session, f: DashFilters) -> list[ProjectRow]:
    implausible = and_(Issue.han_xu_ly.is_not(None), or_(Issue.han_xu_ly < YEAR_MIN, Issue.han_xu_ly > YEAR_MAX))
    query = (scoped([Project.id, Project.ten_du_an, func.count(Issue.id), func.count(Issue.id).filter(Issue.han_xu_ly.is_not(None)),
                     func.count(Issue.id).filter(effective_overdue_expression()), func.count(Issue.id).filter(implausible),
                     *_cost_columns(Issue.chi_phi_xu_ly), *_cost_columns(Issue.chi_phi_phat_sinh_5_nam),
                     func.count(Issue.id).filter(overdue_expression()), func.count(Issue.id).filter(overridden_expression())], f)
             .join(Project, Project.id == Issue.project_id).group_by(Project.id, Project.ten_du_an)
             .order_by(func.count(Issue.id).desc(), Project.ten_du_an))
    rows = []
    for pid, name, n, deadline, overdue, bad, *cost in session.execute(query):
        rows.append(ProjectRow(pid, name, n, deadline, overdue, bad, CostColumn(*cost[:4]), CostColumn(*cost[4:8]), cost[8], cost[9]))
    return rows


def monthly_by_project(session: Session, f: DashFilters) -> tuple[list[tuple[date, UUID, str, int]], int]:
    """(month, project id, project name, issues) for months that have data, and the issues without a record date."""
    month = cast(func.date_trunc("month", Issue.thoi_gian_ghi_nhan), Date)
    rows = session.execute(scoped([month, Project.id, Project.ten_du_an, func.count(Issue.id)], f).join(Project, Project.id == Issue.project_id)
                           .where(Issue.thoi_gian_ghi_nhan.is_not(None)).group_by(month, Project.id, Project.ten_du_an)
                           .order_by(month, Project.ten_du_an)).all()
    missing = session.scalar(scoped([func.count(Issue.id)], f).where(Issue.thoi_gian_ghi_nhan.is_(None))) or 0
    return [tuple(row) for row in rows], missing


@dataclass(frozen=True)
class SourceRow:
    """One issue behind a figure: enough to find it on the Báo cáo and Duyệt dữ liệu pages."""
    issue_id: UUID
    batch_id: UUID
    project_id: UUID
    project: str
    filename: str
    stt: int | None
    record: date | None
    deadline: date | None
    description: str
    days_late: int | None


def overdue_rows(session: Session, f: DashFilters, limit: int = 300) -> list[SourceRow]:
    """Issues column L marks overdue (the BRD rule, or the BU's adjustment), the longest overdue first. `days_late` is None when K has
    not passed (a BU adjustment can mark an issue overdue before its deadline)."""
    days = case((Issue.han_xu_ly < func.current_date(), func.current_date() - Issue.han_xu_ly), else_=None)
    query = (scoped([Issue.id, Issue.batch_id, Project.id, Project.ten_du_an, UploadBatch.original_filename, Issue.stt,
                     Issue.thoi_gian_ghi_nhan, Issue.han_xu_ly, Issue.mo_ta_van_de, days], f)
             .join(Project, Project.id == Issue.project_id).where(effective_overdue_expression())
             .order_by(Issue.han_xu_ly.asc().nulls_last(), UploadBatch.original_filename, Issue.stt.asc().nulls_last(), Issue.id).limit(limit))
    return [SourceRow(*row) for row in session.execute(query)]


def overdue_days(session: Session, f: DashFilters) -> tuple[int | None, float | None]:
    """(longest, median) days past the deadline over the overdue issues in scope whose K has passed; (None, None) when there is none."""
    days = func.current_date() - Issue.han_xu_ly
    longest, median = session.execute(scoped([func.max(days), func.percentile_cont(0.5).within_group(days)], f)
                                      .where(effective_overdue_expression(), Issue.han_xu_ly < func.current_date())).one()
    return longest, (float(median) if median is not None else None)


# Plain time bins (no severity is implied): days between K and today
AGING_BINS = ((30, "Đến 30 ngày"), (90, "31–90 ngày"), (180, "91–180 ngày"), (365, "181–365 ngày"), (None, "Trên 365 ngày"))


def overdue_aging(session: Session, f: DashFilters) -> list[tuple[str, int]]:
    """Overdue issues (K passed) by how long ago the deadline was; every bin is listed, empty ones with 0."""
    days = func.current_date() - Issue.han_xu_ly
    branches = [(days <= high if high is not None else literal(True), label) for high, label in AGING_BINS]
    bucket = case(*branches)
    counts = dict(session.execute(scoped([bucket, func.count(Issue.id)], f)
                                  .where(effective_overdue_expression(), Issue.han_xu_ly < func.current_date()).group_by(bucket)).all())
    return [(label, counts.get(label, 0)) for _, label in AGING_BINS]


@dataclass(frozen=True)
class ProjectCoverage:
    issues: int
    with_deadline: int
    with_result: int
    with_category: int
    with_work_area: int
    with_record_date: int


def project_coverage(session: Session, f: DashFilters) -> dict[UUID, ProjectCoverage]:
    rows = session.execute(scoped([Issue.project_id, func.count(Issue.id), func.count(Issue.id).filter(Issue.han_xu_ly.is_not(None)),
                                   func.count(Issue.id).filter(filled(Issue.ket_qua_xu_ly, "raw")),
                                   func.count(Issue.id).filter(f_bucket() != NO_CATEGORY),
                                   func.count(Issue.id).filter(and_(g_bucket() != NO_G, ~legacy_g_needs_check())),
                                   func.count(Issue.id).filter(Issue.thoi_gian_ghi_nhan.is_not(None))], f).group_by(Issue.project_id)).all()
    return {pid: ProjectCoverage(*rest) for pid, *rest in rows}


def project_map(session: Session, f: DashFilters) -> dict[UUID, UUID]:
    """{issue id: project id} for every valid issue in scope (to tell which projects a set of issue ids touches)."""
    return {issue_id: project_id for issue_id, project_id in session.execute(scoped([Issue.id, Issue.project_id], f))}


@dataclass(frozen=True)
class ResultCoverage:
    with_deadline: int
    with_result: int          # column N filled: only these can say a deadline was met


def result_coverage(session: Session, f: DashFilters) -> ResultCoverage:
    return ResultCoverage(*session.execute(scoped([func.count(Issue.id).filter(Issue.han_xu_ly.is_not(None)),
                                                   func.count(Issue.id).filter(filled(Issue.ket_qua_xu_ly, "raw"))], f)).one())


# ------------------------------------------------------------------ F / G structure
@dataclass(frozen=True)
class Classification:
    column: str                      # "F" or "G"
    valid: int                       # valid issues in scope
    classified: int                  # denominator of the shares (BRD §3.7: total issues already classified)
    rows: tuple[tuple[str, int], ...]
    unclassified: int
    unreviewed_legacy: int = 0       # G only: text read from an old PDF run that no BU edited, not counted as a classification


def classification(session: Session, f: DashFilters, column: str) -> Classification:
    """Issues per value of F or G among the issues of the scope. The filter on the column itself is not applied to its own chart."""
    if column == "F":
        bucket, blank = f_bucket(), NO_CATEGORY
        query = scoped([bucket, func.count(Issue.id), literal(0)], f, with_f_filter=False)
    else:
        bucket, blank = g_bucket(), NO_G
        query = scoped([bucket, func.count(Issue.id), func.count(Issue.id).filter(legacy_g_needs_check())], f, with_g_filter=False)
    counts: dict[str, int] = {}
    valid = unclassified = legacy = 0
    for value, n, legacy_n in session.execute(query.group_by(bucket)):
        valid += n
        if value == blank:
            unclassified += n
            continue
        legacy += legacy_n
        if column == "G" and legacy_n:
            # a value group mixes reviewed and unreviewed legacy rows only when BU edited some: count the reviewed ones
            reviewed = n - legacy_n
            if reviewed <= 0:
                continue
            n = reviewed
        key = display_text(value)
        counts[key] = counts.get(key, 0) + n
    classified = sum(counts.values())
    rows = tuple(sorted(counts.items(), key=lambda item: (-item[1], item[0])))
    return Classification(column, valid, classified, rows, unclassified, legacy)


# ------------------------------------------------------------------ facts for the consistency check, traceability, freshness
@dataclass(frozen=True)
class IssueFacts:
    """Everything the consistency rules read about one valid issue. Plain values: the rules are pure functions over this."""
    issue_id: UUID
    batch_id: UUID
    project_id: UUID
    project_name: str                 # the stored (real) name, never the display alias
    other_projects: tuple[str, ...]   # stored names of every other project, for "names another project" (empty when none)
    upload_project_id: UUID | None    # project chosen at upload (upload_batches.project_id)
    filename: str
    stt: int | None
    record_date: date | None
    location: str | None              # D
    description: str                  # E
    plan: str | None                  # H
    deadline: date | None             # K
    cost_m: Decimal | None
    result: str | None                # N
    problem: str | None               # O
    cost_p: Decimal | None
    category: str | None              # F
    work_area: str | None             # G
    legacy_g: bool                    # G read from an old PDF run that no BU reviewed
    stored_project_text: str | None   # issues.du_an (what Excel shows when set)
    override: dict | None             # BU adjustment of L that still applies to the current K and N
    project_changed_by_bu: bool


def consistency_facts(session: Session, f: DashFilters, limit: int = 20000) -> list[IssueFacts]:
    from services.issue_fields import OVERDUE_KEY, override_value_expression
    names = dict(session.execute(select(Project.id, Project.ten_du_an)).all())
    rows = session.execute(scoped([Issue, Project.ten_du_an, UploadBatch.project_id, UploadBatch.original_filename, legacy_g_needs_check(),
                                   override_value_expression()], f).join(Project, Project.id == Issue.project_id)
                           .order_by(Issue.created_at, Issue.stt.asc().nulls_last(), Issue.id).limit(limit)).all()
    ids = [row[0].id for row in rows]
    entries: dict[UUID, dict] = {}
    changed: set[UUID] = set()
    if ids:
        for issue_id, key_entry, has_project in session.execute(
                select(ReviewEvent.issue_id, ReviewEvent.changes[OVERDUE_KEY], ReviewEvent.changes.has_key("project_id"))
                .where(ReviewEvent.issue_id.in_(ids)).order_by(ReviewEvent.created_at, ReviewEvent.id)):
            if key_entry is not None:
                entries[issue_id] = key_entry
            if has_project:
                changed.add(issue_id)
    others = {pid: tuple(name for other_id, name in names.items() if other_id != pid) for pid in names}
    out = []
    for issue, project_name, upload_project, filename, legacy, override_value in rows:
        other = others[issue.project_id]
        out.append(IssueFacts(issue.id, issue.batch_id, issue.project_id, project_name, other, upload_project, filename, issue.stt,
                              issue.thoi_gian_ghi_nhan, issue.vi_tri_pham_vi, issue.mo_ta_van_de, issue.phuong_an_xu_ly, issue.han_xu_ly,
                              issue.chi_phi_xu_ly, issue.ket_qua_xu_ly, issue.van_de_phat_sinh, issue.chi_phi_phat_sinh_5_nam,
                              issue.phan_loai_hang_muc, issue.phan_loai_mang_viec, bool(legacy), issue.du_an,
                              entries.get(issue.id) if override_value is not None else None, issue.id in changed))
    return out


@dataclass(frozen=True)
class Traceability:
    valid: int
    with_page: int            # source_locator has a page
    with_bbox: int            # and the position of the row on that page
    documents: int
    documents_missing_file: int
    issues_in_missing_file: int


def traceability(session: Session, f: DashFilters, upload_dir=None) -> Traceability:
    """How many valid issues can be traced back to a page of their source PDF; with `upload_dir`, whether the PDF file is still stored."""
    from pathlib import Path
    locator = Issue.source_locator
    valid, page, bbox = session.execute(scoped([func.count(Issue.id), func.count(Issue.id).filter(locator["page"].astext.is_not(None)),
                                                func.count(Issue.id).filter(locator.has_key("bbox"))], f)).one()
    batches = session.execute(scoped([UploadBatch.id, UploadBatch.storage_path, func.count(Issue.id)], f)
                              .group_by(UploadBatch.id, UploadBatch.storage_path)).all()
    missing_docs = missing_issues = 0
    if upload_dir is not None:
        root = Path(upload_dir)
        for _, relative, n in batches:
            try:
                present = (root / relative).is_file()
            except (OSError, ValueError):
                present = False
            if not present:
                missing_docs += 1
                missing_issues += n
    return Traceability(valid, page, bbox, len(batches), missing_docs, missing_issues)


@dataclass(frozen=True)
class Freshness:
    first_confirmed: datetime | None
    last_confirmed: datetime | None     # the most recent BU confirmation among the valid issues: when the data was last changed
    record_min: date | None             # when the defects arose (column C), not when the file was uploaded
    record_max: date | None
    last_upload: datetime | None


def freshness(session: Session, f: DashFilters) -> Freshness:
    confirmed = confirmed_at()
    first, last, record_min, record_max, upload = session.execute(scoped([
        func.min(confirmed), func.max(confirmed), func.min(Issue.thoi_gian_ghi_nhan), func.max(Issue.thoi_gian_ghi_nhan),
        func.max(UploadBatch.created_at)], f)).one()
    return Freshness(first, last, record_min, record_max, upload)
