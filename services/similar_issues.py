"""Rule-based "possibly similar" issues for the enrichment view (no LLM, no writes).

Candidates come only from the database (a pool of real rows), so no model can invent an issue id. Similarity is
word-set overlap of accent-folded text; it is shown as "có khả năng tương tự", never as "the same defect", and it
never touches the repeat-warning columns I/J. Use together with the duplicate detection of quality_service, which
has a much higher threshold and answers a different question ("possibly entered twice").
"""
from dataclasses import dataclass
from uuid import UUID

from services.quality_service import PoolRow, _words
from services.search_text import search_text

SIMILAR_AT = 0.6
MIN_WORDS = 4
DEFAULT_LIMIT = 5


@dataclass(frozen=True)
class SimilarCandidate:
    issue_id: UUID
    stt: int | None
    filename: str
    review_status: str
    similarity: float
    same_location: bool
    same_topic: bool | None            # None when either issue has no enrichment
    basis: tuple[str, ...]             # why it is listed, in plain words


def similar_candidates(issue, pool: list[PoolRow], topics: dict[UUID, str] | None = None, *,
                       threshold: float = SIMILAR_AT, limit: int = DEFAULT_LIMIT) -> list[SimilarCandidate]:
    """Best candidates from `pool` (rejected rows and the issue itself are skipped), strongest first."""
    words = _words(issue.mo_ta_van_de)
    if len(words) < MIN_WORDS:
        return []
    location = search_text(issue.vi_tri_pham_vi or "")
    own_topic = (topics or {}).get(issue.id)
    found = []
    for row in pool:
        if row.id == issue.id or row.review_status == "rejected":
            continue
        other = _words(row.description)
        if len(other) < MIN_WORDS:
            continue
        score = len(words & other) / len(words | other)
        if score < threshold:
            continue
        same_location = bool(location) and location == search_text(row.location or "")
        other_topic = (topics or {}).get(row.id)
        same_topic = None if own_topic is None or other_topic is None else own_topic == other_topic
        basis = [f"giống {round(score * 100)}% về từ ngữ"]
        if same_location:
            basis.append("cùng vị trí")
        if same_topic:
            basis.append("cùng chủ đề")
        found.append(SimilarCandidate(row.id, row.stt, row.filename, row.review_status, round(score, 3), same_location, same_topic, tuple(basis)))
    found.sort(key=lambda c: (not c.same_topic, -c.similarity, not c.same_location, c.filename, c.stt or 0))
    return found[:limit]
