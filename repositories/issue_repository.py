from uuid import UUID

from sqlalchemy import String, cast, func, literal_column, or_, select
from sqlalchemy.orm import Session

from models import Issue
from services.issue_fields import effective_overdue_expression
from services.search_text import search_text, stt_kind


def folded_column(column):
    """PostgreSQL UTF-8 normalization for Vietnamese, with no extension required."""
    decomposed = func.normalize(column, literal_column("NFD"))
    folded = func.regexp_replace(decomposed, "[\u0300-\u036f]", "", "g")
    folded = func.translate(folded, "Đđ", "Dd")
    return func.btrim(func.regexp_replace(func.lower(folded), "[[:space:]\u00a0]+", " ", "g"))


def review_page(
    session: Session, status: str, batch_id: UUID | None, page: int, page_size: int = 20,
    *, search: str = "",
) -> tuple[list, int]:
    filters = []
    if status:
        filters.append(Issue.review_status == status)
    if batch_id:
        filters.append(Issue.batch_id == batch_id)
    if search := search_text(search):
        kind = stt_kind(search)
        if kind == "report":
            # Cast to text for out-of-range input and strip any leading zeros.
            filters.append(cast(Issue.stt, String) == (search.lstrip("0") or "0"))
        elif kind == "source":
            filters.append(Issue.source_locator["source_stt"].astext == search)
        else:
            filters.append(or_(
                folded_column(Issue.mo_ta_van_de).contains(search, autoescape=True),
                folded_column(Issue.vi_tri_pham_vi).contains(search, autoescape=True),
            ))
    query = select(Issue, effective_overdue_expression().label("overdue")).where(*filters)
    total = session.scalar(select(func.count()).select_from(Issue).where(*filters))
    # One chunk is inserted in a single transaction, so created_at ties; STT keeps document order.
    rows = session.execute(query.order_by(Issue.created_at, Issue.stt.asc().nulls_last(), Issue.id)
                           .limit(page_size).offset(page * page_size)).all()
    return list(rows), total


def review_counts(session: Session, batch_id: UUID | None) -> dict[str, int]:
    query = select(Issue.review_status, func.count()).group_by(Issue.review_status)
    if batch_id:
        query = query.where(Issue.batch_id == batch_id)
    return dict(session.execute(query).tuples().all())
