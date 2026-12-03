"""Data Quality Assessment: how fit the validated data is for reviewing the report, in direct counts (BRD v2.2 steps 5–8).

Five dimensions, each a count with its denominator and nothing more:

- Completeness  : how many valid issues have each optional field (K, N, M, P, F, G, record date). A blank optional field does NOT make an
                  issue invalid; it only keeps the issue out of the figures that need the field.
- Consistency   : how many valid issues the consistency rules flagged for the BU to verify (`services/consistency.py`).
- Validity      : how many stored issues passed validation and, for the others, the first rule they failed.
- Traceability  : how many valid issues point to a page of their source PDF, and whether the PDF file is still stored.
- Freshness     : when the BU last confirmed data (not when the file was uploaded) and the period the defects were recorded in.

There is deliberately no combined score. A single "quality 85/100" would need a formula and thresholds the business has not agreed,
so every dimension stays a plain, checkable number.
"""
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.orm import Session

from repositories import dashboard_repository as repo
from repositories.dashboard_repository import DashFilters
from services.consistency import Consistency
from services.team_data import Validation


@dataclass(frozen=True)
class DataQuality:
    examined: int
    valid: int
    invalid: int
    excluded: tuple[tuple[str, int], ...]          # (reason, issues) in rule order
    coverage: tuple[repo.FieldCoverage, ...]
    flagged: int                                   # valid issues with at least one consistency finding
    flagged_by_rule: tuple[tuple[str, str, int], ...]   # (rule id, title, issues)
    trace: repo.Traceability
    fresh: repo.Freshness
    future_dates: int
    implausible_deadlines: int

    def field(self, letter: str) -> repo.FieldCoverage:
        return next(c for c in self.coverage if c.letter == letter)


def assess(session: Session, f: DashFilters, validation: Validation, coverage: list[repo.FieldCoverage], consistency: Consistency,
           implausible_deadlines: int, future_dates: int, upload_dir: Path | str | None = None) -> DataQuality:
    from services.consistency import RULES
    return DataQuality(
        validation.examined, validation.included, sum(validation.excluded.values()), tuple(validation.excluded_rows()), tuple(coverage),
        consistency.flagged, tuple((rule_id, RULES[rule_id].title, n) for rule_id, n in consistency.by_rule().items()),
        repo.traceability(session, f, upload_dir), repo.freshness(session, f), future_dates, implausible_deadlines)
