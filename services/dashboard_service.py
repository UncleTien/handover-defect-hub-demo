"""Figures, findings and readiness of the "Phân tích dữ liệu" Executive Dashboard.

Pipeline of one run (BRD v2.2 steps 5–8), read-only and in the background of the page:

    BU-confirmed issues -> validation (`team_data`) -> consistency check (`consistency`) -> quality assessment (`data_quality`)
    -> aggregation (this module over `dashboard_repository`) -> decision analysis (`decision_analysis`) -> the dashboard

Every headline figure is a `Kpi` that carries its denominator, coverage, filter, computation time and the ids of the issues behind it.
Every finding is a fixed rule over database counts with its evidence, issue ids, implication, action, limits and calculation rule. No
model writes text here and no cause, quality verdict, trend, severity of an acceptance defect or report sign-off is claimed.
"""
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from uuid import UUID

from sqlalchemy import or_
from sqlalchemy.orm import Session

from models import Issue
from repositories import dashboard_repository as repo
from repositories.analytics_repository import NO_CATEGORY
from repositories.dashboard_repository import DashFilters
from services import consistency as consistency_checks
from services import data_quality, decision_analysis
from services.issue_fields import effective_overdue_expression
from services.project_alias import display_project_name
from services.team_data import Kpi, ReportLink, Validation, validate
from services.text_format import money, money_short, percent, with_share

SMALL_SAMPLE = 10         # below this many issues in a denominator the screen adds a caution; nothing is ever hidden because of it
MIN_MONTHS = 2            # a month chart needs at least two months with data to say anything about distribution over time

__all__ = ["Dashboard", "CostSummary", "ReportLink", "build", "describe_filters", "money", "money_short", "percent", "with_share",
           "display_project_name"]


@dataclass(frozen=True)
class CostSummary:
    m_issues: int                   # issues with M usable (>= 0)
    m_total: Decimal
    m_zero: int
    m_invalid: int
    p_issues: int
    p_total: Decimal
    p_zero: int
    p_invalid: int
    valid: int

    @property
    def m_partial(self) -> bool:
        return self.valid > 0 and self.m_issues < self.valid

    @property
    def p_partial(self) -> bool:
        return self.valid > 0 and self.p_issues < self.valid


@dataclass(frozen=True)
class Dashboard:
    today: date
    computed_at: datetime
    scope: repo.Scope
    validation: Validation
    coverage: list[repo.FieldCoverage]
    projects: list[repo.ProjectRow]
    months: list[tuple[date, UUID, str, int]]
    months_missing: int
    overdue_total: int                      # column L as reported: the BRD rule, or the BU's adjustment where one applies
    overdue_with_deadline: int
    results: repo.ResultCoverage
    implausible_deadlines: int
    future_record_dates: int
    costs: CostSummary
    category: repo.Classification
    work_area: repo.Classification
    overdue_rule_total: int = 0             # overdue by the BRD rule alone
    adjusted_total: int = 0                 # issues whose L is a BU adjustment
    aging: list[tuple[str, int]] = field(default_factory=list)
    coverage_by_project: dict = field(default_factory=dict)
    consistency: consistency_checks.Consistency = consistency_checks.Consistency(0, ())
    quality: data_quality.DataQuality | None = None
    attention: list[decision_analysis.ProjectAttention] = field(default_factory=list)
    findings: list[decision_analysis.Finding] = field(default_factory=list)
    readiness: decision_analysis.Readiness | None = None
    kpis: dict[str, Kpi] = field(default_factory=dict)
    issue_ids: dict = field(default_factory=dict, repr=False)

    @property
    def month_count(self) -> int:
        return len({month for month, *_ in self.months})

    @property
    def enough_months(self) -> bool:
        return self.month_count >= MIN_MONTHS


def cost_summary(projects: list[repo.ProjectRow], valid: int) -> CostSummary:
    m = [p.cost_m for p in projects]
    q = [p.cost_p for p in projects]
    return CostSummary(sum(c.usable for c in m), sum((c.total for c in m), Decimal(0)), sum(c.zero for c in m), sum(c.invalid for c in m),
                       sum(c.usable for c in q), sum((c.total for c in q), Decimal(0)), sum(c.zero for c in q), sum(c.invalid for c in q), valid)


def describe_filters(f: DashFilters) -> str:
    parts = []
    if f.project_ids:
        parts.append(f"{len(f.project_ids)} dự án đã chọn")
    if f.batch_ids:
        parts.append(f"{len(f.batch_ids)} tài liệu đã chọn")
    if f.record_from or f.record_to:
        parts.append("ghi nhận " + (f"từ {f.record_from:%d/%m/%Y} " if f.record_from else "") + (f"đến {f.record_to:%d/%m/%Y}" if f.record_to else ""))
    if f.categories:
        parts.append("hạng mục: " + ", ".join("(chưa phân loại)" if c == NO_CATEGORY else c for c in f.categories))
    if f.work_areas:
        parts.append("mảng việc: " + ", ".join(f.work_areas))
    return "; ".join(parts) or "không lọc (mọi lỗi hợp lệ)"


def _missing_cost(column):
    return or_(column.is_(None), column < 0)


def build(session: Session, f: DashFilters, upload_dir: Path | str | None = None) -> Dashboard:
    now = datetime.now(timezone.utc)
    today = repo.database_today(session)
    scope = repo.scope(session, f)
    projects = repo.by_project(session, f)
    months, missing = repo.monthly_by_project(session, f)
    results = repo.result_coverage(session, f)
    coverage = repo.completeness(session, f)
    costs = cost_summary(projects, scope.valid)
    category, work_area = repo.classification(session, f, "F"), repo.classification(session, f, "G")
    validation = validate(session, f, scope.valid)
    implausible, future = sum(p.implausible_deadline for p in projects), repo.future_record_dates(session, f)
    consistency = consistency_checks.run(session, f)
    board = Dashboard(today, now, scope, validation, coverage, projects, months, missing,
                      sum(p.overdue for p in projects), sum(p.with_deadline for p in projects), results, implausible, future,
                      costs, category, work_area, overdue_rule_total=sum(p.overdue_rule for p in projects),
                      adjusted_total=sum(p.adjusted for p in projects), aging=repo.overdue_aging(session, f),
                      coverage_by_project=repo.project_coverage(session, f), consistency=consistency)
    ids = _issue_ids(session, f)
    project_of = repo.project_map(session, f)
    board = _replace(board, quality=data_quality.assess(session, f, validation, coverage, consistency, implausible, future, upload_dir),
                     attention=decision_analysis.project_attention(board, ids, project_of), issue_ids=ids)
    findings = decision_analysis.analyse(board, ids, project_of, display_project_name)
    return _replace(board, kpis=_kpis(board, f, ids, now), findings=findings, readiness=decision_analysis.readiness(board, findings))


def _replace(board: Dashboard, **changes) -> Dashboard:
    return Dashboard(**{**board.__dict__, **changes})


def _issue_ids(session: Session, f: DashFilters) -> dict[str, tuple[UUID, ...]]:
    """Ids behind each figure, fetched once per run (a few hundred rows: one small query each)."""
    pick = lambda *conditions: repo.issue_ids(session, f, *conditions)
    return {
        "valid": pick(),
        "overdue": pick(effective_overdue_expression()),
        "no_deadline": pick(Issue.han_xu_ly.is_(None)),
        "cost_m": pick(Issue.chi_phi_xu_ly.is_not(None), Issue.chi_phi_xu_ly >= 0),
        "no_cost_m": pick(_missing_cost(Issue.chi_phi_xu_ly)),
        "cost_p": pick(Issue.chi_phi_phat_sinh_5_nam.is_not(None), Issue.chi_phi_phat_sinh_5_nam >= 0),
        "category": pick(repo.f_bucket() != NO_CATEGORY),
        "no_category": pick(repo.f_bucket() == NO_CATEGORY),
        "work_area": pick(repo.g_bucket() != repo.NO_G, ~repo.legacy_g_needs_check()),
        "unclassified": pick(or_(repo.f_bucket() == NO_CATEGORY, repo.g_bucket() == repo.NO_G, repo.legacy_g_needs_check())),
    }


def _kpis(board: Dashboard, f: DashFilters, ids: dict[str, tuple[UUID, ...]], now: datetime) -> dict[str, Kpi]:
    n, c, text = board.scope.valid, board.costs, describe_filters(f)
    make = lambda key, label, value, unit, denominator, basis, with_data, issue_ids=(): Kpi(
        key, label, value, unit, denominator, basis, n, with_data, text, now, issue_ids)
    cat, work = board.category, board.work_area
    return {
        "valid_issues": make("valid_issues", "Lỗi đã xác nhận hợp lệ", n, "lỗi", n, "lỗi hợp lệ trong phạm vi", n, ids["valid"]),
        "overdue": make("overdue", "Lỗi có cảnh báo quá hạn (cột L)", board.overdue_total, "lỗi", board.overdue_with_deadline,
                        "lỗi có hạn xử lý (K)", board.overdue_with_deadline, ids["overdue"]),
        "cost_m": make("cost_m", "Chi phí xử lý đã ghi nhận (M)", c.m_total if c.m_issues else None, "VNĐ", n, "lỗi hợp lệ",
                       c.m_issues, ids["cost_m"]),
        "cost_p": make("cost_p", "Chi phí phát sinh 5 năm đã ghi nhận (P)", c.p_total if c.p_issues else None, "VNĐ", n, "lỗi hợp lệ",
                       c.p_issues, ids["cost_p"]),
        "projects": make("projects", "Dự án có dữ liệu hợp lệ", board.scope.projects, "dự án", board.scope.projects, "dự án", n),
        "category": make("category", "Đã phân loại hạng mục (F)", cat.classified, "lỗi", cat.classified, "lỗi đã phân loại ở cột F",
                         cat.classified, ids["category"]),
        "work_area": make("work_area", "Đã phân loại mảng việc (G)", work.classified, "lỗi", work.classified, "lỗi đã phân loại ở cột G",
                          work.classified, ids["work_area"]),
        "flagged": make("flagged", "Lỗi có điểm cần BU đối chiếu", board.consistency.flagged, "lỗi", n, "lỗi hợp lệ", n,
                        board.consistency.flagged_issue_ids),
    }
