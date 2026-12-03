"""Team Data backend: which issues are valid for analysis, and why the others are not (BRD v2.2 §4, steps 5–8).

This is a read-only processing layer that runs when the dashboard is opened or its filters change. It has no screen of its own, no
button, no cache and no AI: BU-confirmed data goes in, a validated, de-duplicated data set and the figures computed from it come out,
so an issue the BU confirms appears on the next run. An AI suggestion the BU did not accept is never in the `issues` table, so it can
never be counted.

- Validation  : `validate()` counts the issues of a scope that are valid and, for each rule they fail first, how many are excluded;
                `explain()` answers "why is this issue (not) in the analysis". The rules and their order live in
                `repositories/dashboard_repository.py` (`_first_failed_rule`), the single place both the counting and the explaining use.
- Standardising: figures use the project id (the display alias never enters a calculation), real DATE / NUMERIC columns, NULL kept apart
                from 0, the issue id and document id of every figure (STT is never an identity), the source locator untouched.
- Consistency : `services/consistency.py` asks "do these values fit together" with fixed rules (a result or an amount mentioned in the
                description but not recorded, a deadline before the record date, a project that does not match...). It never edits data.
- Quality     : `services/data_quality.py` counts completeness, consistency, validity, traceability and freshness, with no combined score.
- Aggregation : `services/dashboard_service.py` computes each figure from the validated set under one filter and wraps it in a `Kpi`
                that carries its denominator, coverage, filter text, time of computation and the ids of the issues behind it.
- Decision    : `services/decision_analysis.py` turns those results into findings (evidence, issue ids, implication, action, limits,
                calculation rule) and a readiness label for reviewing the report. Rules only, no AI, no severity, no sign-off.
"""
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy.orm import Session

from repositories import dashboard_repository as repo
from repositories.dashboard_repository import REASONS, DashFilters

__all__ = ["REASONS", "Explanation", "Kpi", "ReportLink", "Validation", "explain", "validate"]


@dataclass(frozen=True)
class Validation:
    included: int                         # valid issues in scope
    excluded: dict[str, int]              # reason code -> issues left out

    @property
    def examined(self) -> int:
        return self.included + sum(self.excluded.values())

    def excluded_rows(self) -> list[tuple[str, int]]:
        """(Vietnamese reason, count) in rule order, only reasons that occurred."""
        return [(REASONS[code], self.excluded[code]) for code in REASONS if self.excluded.get(code)]


def validate(session: Session, f: DashFilters, included: int | None = None) -> Validation:
    if included is None:
        included = repo.scope(session, f).valid
    return Validation(included, repo.reasons(session, f))


@dataclass(frozen=True)
class Explanation:
    valid: bool
    code: str | None
    reason: str

    def __bool__(self) -> bool:
        return self.valid


def explain(session: Session, issue_id: UUID) -> Explanation:
    valid, code = repo.explain(session, issue_id)
    return Explanation(valid, code, "Hợp lệ: đã được BU xác nhận và đạt mọi quy tắc kiểm tra." if valid else REASONS[code])


@dataclass(frozen=True)
class ReportLink:
    """The exact issues behind a figure or a finding, to be shown on the Báo cáo page (by issue id, never by STT)."""
    issue_ids: tuple[UUID, ...] = ()
    label: str = ""
    project_ids: tuple[UUID, ...] = ()


@dataclass(frozen=True)
class Kpi:
    """One figure plus everything needed to check it. Not all of this is shown on the screen."""
    key: str
    label: str
    value: int | Decimal | None           # None: nothing to compute from (no record had the data)
    unit: str
    denominator: int                       # what the figure is a share of / counted over (its own meaning, see `basis`)
    basis: str                             # what the denominator is
    valid_records: int                     # valid issues in scope
    with_data: int                         # of those, issues that have the data this figure needs
    filters: str                           # the filter, in words
    computed_at: datetime
    issue_ids: tuple[UUID, ...] = field(default=(), repr=False)

    @property
    def missing(self) -> int:
        return self.valid_records - self.with_data

    @property
    def coverage(self) -> float | None:
        return self.with_data / self.valid_records if self.valid_records else None

    def as_dict(self) -> dict:
        return {"key": self.key, "label": self.label, "value": self.value, "unit": self.unit, "denominator": self.denominator,
                "basis": self.basis, "valid_records": self.valid_records, "with_data": self.with_data, "missing": self.missing,
                "filters": self.filters, "computed_at": self.computed_at.isoformat(timespec="seconds"),
                "issue_ids": [str(i) for i in self.issue_ids]}
