"""Taxonomy-independent building blocks of AI Data Enrichment (Phase 3B foundation).

Nothing here talks to a provider: it prepares the input, validates what a model returns, decides what is cached or
stale, and gates cost. The code that actually sends a request is deliberately not written yet (it waits for the
owner's taxonomy approval and for an approved trial), and `EnrichLimits.allow_send` stays off until then.

Rules enforced here, from the owner's requirements:
- only confirmed issues of completed batches are eligible;
- the model sees only location (D), description (E), action (H) and an OCR flag, under batch-local `ref` numbers;
  it can never create or return an issue id;
- topic codes must belong to the taxonomy; evidence must be a verbatim part of the source;
- keywords may be normalised (no verbatim requirement); a model-declared confidence is never read or stored;
- medical context and activity stage are filled only with evidence from the source (or the "TBYT" rule), else null.
"""
import json
import re
from dataclasses import dataclass, field
from decimal import Decimal
from hashlib import sha256
from math import ceil
from typing import Iterable, Sequence
from uuid import UUID

from config.settings import EnrichLimits
from services.taxonomy import Taxonomy

CLASSIFICATIONS = ("matched", "other", "undetermined")
MAX_SECONDARY = 2
MAX_KEYWORDS = 8
KEYWORD_LENGTH = (2, 40)
FUNCTION_HINT_MAX = 60
SUGGESTION_MAX = 80
MEDICAL_PREFIX = re.compile(r"^\s*TBYT\b[:\s-]*", re.IGNORECASE)


class EnrichmentError(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


# ---------------------------------------------------------------- eligibility and input
def ensure_eligible(issue, batch) -> None:
    """Only confirmed issues of completed batches may be enriched; checked in the service, not only in the UI."""
    if issue.review_status != "confirmed":
        raise EnrichmentError("not_confirmed")
    if batch is None or batch.status != "completed":
        raise EnrichmentError("batch_not_completed")


def _squash(value) -> str:
    return " ".join(str(value or "").split())


def source_payload(issue) -> dict:
    """The only issue content the model may see. Columns B, C, F, G, ids, file names and the PDF are never sent."""
    notes = (issue.source_locator or {}).get("review_notes") if isinstance(issue.source_locator, dict) else None
    ocr = isinstance(notes, list) and any((n.get("code") if isinstance(n, dict) else n) == "ocr_check_original" for n in notes)
    return {"location": _squash(issue.vi_tri_pham_vi), "description": _squash(issue.mo_ta_van_de),
            "action": _squash(issue.phuong_an_xu_ly), "ocr_source": bool(ocr)}


def source_text(payload: dict) -> str:
    return "\n".join(part for part in (payload["location"], payload["description"], payload["action"]) if part)


def input_hash(payload: dict) -> str:
    """Content version of what the model sees. Model, prompt and taxonomy versions are compared separately."""
    return sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def rule_medical_context(payload: dict) -> str | None:
    """Evidence text when column D starts with the "TBYT" prefix (deterministic; no model involved)."""
    match = MEDICAL_PREFIX.match(payload["location"])
    return match.group().strip(" :-") or "TBYT" if match else None


@dataclass(frozen=True)
class BatchItem:
    ref: int
    issue_id: UUID
    payload: dict


def make_batch(items: Sequence[tuple[UUID, dict]]) -> list[BatchItem]:
    """Number the issues 1..N for one provider call; the model only ever sees and returns these numbers."""
    return [BatchItem(number, issue_id, payload) for number, (issue_id, payload) in enumerate(items, 1)]


def model_view(batch: Sequence[BatchItem]) -> list[dict]:
    return [{"ref": item.ref, **item.payload} for item in batch]


def chunks(items: Sequence, size: int, limit: int | None = None) -> list[list]:
    """Split into provider calls of at most `size`, taking at most `limit` items in total."""
    items = list(items)[: limit if limit is not None else None]
    return [items[i:i + size] for i in range(0, len(items), size)]


# ---------------------------------------------------------------- output validation
def normalize_keywords(raw) -> list[str]:
    """Light normalisation only: lower case, whitespace, length, no duplicates, no numbers/codes/UUIDs."""
    if not isinstance(raw, list):
        return []
    found: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        word = _squash(item).lower()
        if not KEYWORD_LENGTH[0] <= len(word) <= KEYWORD_LENGTH[1] or re.fullmatch(r"[\d\W]+", word):
            continue
        if re.fullmatch(r"[a-z]{2,5}-\d{2}", word) or re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-", word):
            continue
        if word not in found:
            found.append(word)
    return found[:MAX_KEYWORDS]


def evidence_matches(quote, text: str) -> bool:
    """The quote must occur word for word (whitespace aside) in the source text."""
    return isinstance(quote, str) and bool(_squash(quote)) and _squash(quote) in _squash(text)


@dataclass(frozen=True)
class Enriched:
    ref: int
    topic_code: str
    classification: str
    secondary_codes: tuple[str, ...] = ()
    evidence_quote: str | None = None
    keywords: tuple[str, ...] = ()
    function_hint: str | None = None
    suggested_topic_text: str | None = None
    medical_context: str | None = None
    medical_evidence: str | None = None
    medical_source: str | None = None
    activity_stage: str | None = None
    activity_evidence: str | None = None
    warnings: tuple[str, ...] = ()


@dataclass
class ParsedBatch:
    ok: dict[int, Enriched] = field(default_factory=dict)
    failed: dict[int, str] = field(default_factory=dict)         # ref -> error code
    ignored_keys: set[str] = field(default_factory=set)          # e.g. confidence, issue_id: seen and dropped
    bad_refs: int = 0                                             # items whose ref is not in the batch


def _metadata(entry, allowed: dict | None, text: str, name: str, warnings: list[str]):
    """Optional {value, evidence_quote}: kept only with a verbatim quote; otherwise dropped with a warning."""
    if entry is None:
        return None, None
    if not isinstance(entry, dict) or entry.get("value") is None:
        return None, None
    value, quote = entry.get("value"), entry.get("evidence_quote")
    if (allowed is not None and value not in allowed) or not evidence_matches(quote, text):
        warnings.append(f"{name}_dropped")
        return None, None
    return value, _squash(quote)


def parse_response(raw: str, batch: Sequence[BatchItem], taxonomy: Taxonomy) -> ParsedBatch:
    """Validate a model answer for one batch. A bad item fails alone; a hopeless answer raises."""
    fenced = re.fullmatch(r"```(?:json)?[ \t]*\r?\n(.*?)\r?\n```", raw.strip(), re.IGNORECASE | re.DOTALL)
    try:
        data = json.loads(fenced[1] if fenced else raw)
    except ValueError:
        raise EnrichmentError("ai_json") from None
    entries = data.get("items") if isinstance(data, dict) else data
    if not isinstance(entries, list):
        raise EnrichmentError("ai_schema")
    by_ref = {item.ref: item for item in batch}
    result, seen = ParsedBatch(), set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        result.ignored_keys |= {key for key in entry if key in {"confidence", "issue_id", "id", "uuid"}}
        ref = entry.get("ref")
        if type(ref) is not int or ref not in by_ref:
            result.bad_refs += 1
            continue
        if ref in seen:
            result.failed[ref] = "duplicate_ref"
            result.ok.pop(ref, None)
            continue
        seen.add(ref)
        try:
            result.ok[ref] = _item(entry, by_ref[ref], taxonomy)
        except EnrichmentError as exc:
            result.failed[ref] = exc.code
    for ref in by_ref:
        if ref not in seen:
            result.failed[ref] = "missing_item"
    return result


def _item(entry: dict, item: BatchItem, taxonomy: Taxonomy) -> Enriched:
    text = source_text(item.payload)
    code, classification = entry.get("topic_code"), entry.get("classification")
    if classification not in CLASSIFICATIONS:
        raise EnrichmentError("schema")
    if code not in taxonomy.active_codes | taxonomy.special_codes:
        raise EnrichmentError("invalid_topic")
    expected = {taxonomy.other_code: "other", taxonomy.undetermined_code: "undetermined"}.get(code, "matched")
    if classification != expected:
        raise EnrichmentError("inconsistent_status")
    secondary = entry.get("secondary_codes", [])
    if not isinstance(secondary, list) or not all(isinstance(c, str) for c in secondary):
        raise EnrichmentError("schema")
    secondary = list(dict.fromkeys(secondary))
    if len(secondary) > MAX_SECONDARY or any(c not in taxonomy.active_codes or c == code for c in secondary):
        raise EnrichmentError("invalid_topic")
    if code in taxonomy.special_codes and secondary:
        raise EnrichmentError("invalid_topic")
    suggestion = entry.get("suggested_topic_text")
    if code == taxonomy.other_code and not (isinstance(suggestion, str) and 0 < len(_squash(suggestion)) <= SUGGESTION_MAX):
        raise EnrichmentError("inconsistent_status")
    quote = entry.get("evidence_quote")
    if code == taxonomy.undetermined_code:
        quote = _squash(quote) if evidence_matches(quote, text) else None
    elif not evidence_matches(quote, text):
        raise EnrichmentError("evidence_mismatch")
    else:
        quote = _squash(quote)
    hint = entry.get("function_hint")
    hint = _squash(hint)[:FUNCTION_HINT_MAX] or None if isinstance(hint, str) else None
    warnings: list[str] = []
    model_med, model_med_quote = _metadata(entry.get("medical_context"), {"yes": None}, text, "medical_context", warnings)
    rule_quote = rule_medical_context(item.payload)
    medical, med_evidence, med_source = ("yes", rule_quote, "rule") if rule_quote else \
        (("yes", model_med_quote, "model") if model_med else (None, None, None))
    stage, stage_quote = _metadata(entry.get("activity_stage"), dict(taxonomy.stages), text, "activity_stage", warnings)
    return Enriched(
        ref=item.ref, topic_code=code, classification=classification, secondary_codes=tuple(secondary), evidence_quote=quote,
        keywords=tuple(normalize_keywords(entry.get("keywords"))), function_hint=hint,
        suggested_topic_text=_squash(suggestion) if code == taxonomy.other_code else None,
        medical_context=medical, medical_evidence=med_evidence, medical_source=med_source,
        activity_stage=stage, activity_evidence=stage_quote, warnings=tuple(warnings))


# ---------------------------------------------------------------- cache and staleness
STALE_REASONS = ("data_changed", "prompt_changed", "taxonomy_changed", "model_changed", "failed_last")


def enrichment_state(rows: Iterable, *, input_hash: str, prompt_version: str, taxonomy_version: str, model_name: str) -> tuple[str, tuple[str, ...]]:
    """("none" | "current" | "stale", reasons) from an issue's rows, newest first. Never triggers a re-analysis."""
    rows = list(rows)
    ok_rows = [row for row in rows if row.status == "ok"]
    same = lambda row: (row.input_hash == input_hash and row.prompt_version == prompt_version
                        and row.taxonomy_version == taxonomy_version and row.model_name == model_name)
    if any(same(row) for row in ok_rows):
        return "current", ()
    if ok_rows:
        newest = ok_rows[0]
        reasons = tuple(reason for reason, differs in (
            ("data_changed", newest.input_hash != input_hash), ("prompt_changed", newest.prompt_version != prompt_version),
            ("taxonomy_changed", newest.taxonomy_version != taxonomy_version), ("model_changed", newest.model_name != model_name)) if differs)
        return "stale", reasons
    return ("stale", ("failed_last",)) if rows else ("none", ())


# ---------------------------------------------------------------- cost gate
@dataclass(frozen=True)
class GateDecision:
    allowed: bool
    worst_case_usd: Decimal
    remaining_usd: Decimal


@dataclass(frozen=True)
class CostGate:
    """Refuses a request whose worst-case cost, added to what was already spent, could exceed the budget.

    Worst case = attempts x (upper bound of prompt tokens x input price + output-token cap x output price). It is a bound
    only as long as the prices and the output cap hold: the provider reports the real cost after the call, hidden
    reasoning tokens are billed as output, and a cap that is too low can truncate the answer (still billed).
    """
    budget_usd: Decimal
    price_in_per_m: Decimal
    price_out_per_m: Decimal
    chars_per_token: Decimal
    max_output_tokens: int
    attempts: int = 1

    @classmethod
    def from_limits(cls, limits: EnrichLimits) -> "CostGate":
        return cls(limits.budget_usd, limits.price_in_per_m, limits.price_out_per_m, limits.chars_per_token,
                   limits.max_output_tokens, limits.max_attempts)

    def prompt_tokens_upper(self, prompt_chars: int) -> int:
        return ceil(Decimal(prompt_chars) / self.chars_per_token)

    def worst_case_usd(self, prompt_chars: int) -> Decimal:
        per_attempt = (self.prompt_tokens_upper(prompt_chars) * self.price_in_per_m + self.max_output_tokens * self.price_out_per_m) / Decimal(1_000_000)
        return per_attempt * self.attempts

    def check(self, spent_usd: Decimal, prompt_chars: int) -> GateDecision:
        worst = self.worst_case_usd(prompt_chars)
        remaining = self.budget_usd - spent_usd
        return GateDecision(worst <= remaining, worst, remaining)


# ---------------------------------------------------------------- expected cost (a heuristic, not a bound)
OBSERVED_CHARS_PER_TOKEN = Decimal("3.0")      # observed 2.95-3.10 on 8 real requests
VISIBLE_TOKENS_PER_ISSUE = 140                 # rough size of one visible JSON item
HIDDEN_OUTPUT_FACTOR = (Decimal("1.0"), Decimal("2.8"))   # billed / visible output tokens; 2.8 seen once, hidden reasoning


def expected_cost_range(prompt_chars: int, n_items: int, limits: EnrichLimits) -> tuple[Decimal, Decimal]:
    """Rough expected cost of ONE call. Unlike CostGate.worst_case_usd this can be wrong in either direction."""
    tokens_in = Decimal(prompt_chars) / OBSERVED_CHARS_PER_TOKEN
    visible = Decimal(VISIBLE_TOKENS_PER_ISSUE * n_items)
    base = tokens_in * limits.price_in_per_m / Decimal(1_000_000)
    low = base + visible * HIDDEN_OUTPUT_FACTOR[0] * limits.price_out_per_m / Decimal(1_000_000)
    high = base + visible * HIDDEN_OUTPUT_FACTOR[1] * limits.price_out_per_m / Decimal(1_000_000)
    return low, high
