"""AI tier of the review-screen help for empty fields (optional, off by default, never called from the review screen).

The rules in `inline_suggest.py` understand only a few phrasings and cannot write anything new. For the empty fields of an issue a
model reads the extracted text (columns E and H, plus the record date) and may give three kinds of item, each re-checked by code
before it is stored and again before it is shown:

- `extracted` (K, M, N, P): a value the text states in other words. The quote must be verbatim in E or H and must itself contain the
  value (`verify_ai_candidate`): a record date is not a deadline, a plan is not a result, nothing is calculated.
- `proposed` (H/N): a draft handling plan or a clearly future-tense result-check draft. It is new text, so it is labelled as an AI proposal
  and checked for being about this defect and for inventing nothing (`verify_proposal`: no numbers, dates, money, "already done",
  "meets the standard").
A rejected item is recorded as rejected and never shown. Answers are stored in `ai_suggestions` (prompt `inline-v3`, keyed by the
hash of the text and model), so a second run sends nothing. Sending needs AI_INLINE_ALLOW_SEND=1 *and* credentials, is limited per
run (issues, batch size, budget, one attempt, timeout) and is started on purpose by scripts/generate_inline_suggestions.py: typing,
scrolling or opening an issue never reaches a provider.
"""
import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from decimal import Decimal
from hashlib import sha256
from uuid import UUID

import httpx
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from config.settings import InlineLimits, Settings
from models import AiSuggestion, Issue, UploadBatch
from services.cost_tracker import record_cost, usage_numbers
from services.inline_suggest import (PROPOSABLE, SUGGESTIBLE, _blank, _flat, _page, analyse, verify_ai_candidate,
                                     verify_proposal)
from services.llm_client import ExtractionError, extract
from services.sensitive_data_filter import MaskingSession, SensitiveDataError, session_for

LOGGER = logging.getLogger(__name__)
PROMPT_VERSION = "inline-v3"
TASK_TYPE = "ai_review_assist"      # cost_events.task_type has a CHECK list; the inline tier is the review-screen AI help, so no migration
LETTER_FIELD = {letter: attribute for attribute, letter in {**SUGGESTIBLE, **PROPOSABLE}.items()}

SYSTEM_PROMPT = """You help a Vietnamese acceptance-inspection reviewer complete EMPTY fields of one table row. Input JSON: {"issues": [...]}.
Each issue has "ref", "record_date" (the date the defect was recorded, or null), "E" (defect description), "H" (proposed handling text,
possibly empty) and "empty": the letters of the empty fields. Fields: K = handling deadline (a date), M = handling cost (VND),
N = result of the handling (what was ALREADY done), P = extra cost over 5 years after handover (VND), H = proposed handling.
Answer in Vietnamese. Give items of two kinds. "ref" is copied from the issue and "field" is one of its "empty" letters.

1. kind "extracted" (K, M, N, P): a value E or H STATES explicitly, possibly in other words. Never use outside knowledge, never calculate or
   estimate. If it is not stated, or the text states two different candidates, give no extracted item for that field.
   - K must be a deadline for finishing the work (hạn, trước ngày, chậm nhất). The record_date, a signing date or an inspection date is NOT a deadline.
   - N must be a result already achieved (đã khắc phục, kết quả: ...). A proposal, plan, request, condition or complaint is NOT a result.
   - M and P must be an amount written next to chi phí or kinh phí. M is the handling cost; P only if tied to 5 years or to later costs.
   - "source_text" is copied EXACTLY (character for character) from E or H and contains the evidence. Formats: K dd/mm/yyyy;
     M and P digits only (VND, no separators); N the stated result copied from the text.
2. kind "proposed" (only H or N when that letter is in empty):
   - H: a DRAFT of 1-2 sentences proposing how to handle the defect described in E.
   - N: a DRAFT of the future verification/acceptance step after remediation. It MUST begin with or clearly use future/conditional wording
     such as "Dự kiến", "sẽ", or "sau khi" and MUST NOT imply that remediation or acceptance already happened.
   It is a suggestion for a human to review.
   Do NOT write numbers, dates, money, quantities, product names or standards; do NOT say anything is done, fixed or accepted; do NOT
   say a standard is met. "source_text" is copied EXACTLY from E or H (the sentence the draft responds to).
Output JSON only: {"items": [{"ref": "...", "kind": "extracted|proposed", "field": "K|M|N|P|H", "value": "...",
"source_field": "E|H", "source_text": "...", "reason": "<=25 words"}]}.
If nothing qualifies output {"items": []}."""


def mask_inline_payload(masking: MaskingSession | None, payload: str) -> str:
    return masking.mask_text(payload) if masking is not None else payload


def restore_inline_content(masking: MaskingSession | None, content: str) -> str:
    return masking.restore_text(content) if masking is not None else content


class InlineBlocked(RuntimeError):
    """A run was refused before anything was sent; `.reason` says why (shown to the owner)."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


# ------------------------------------------------------------------ payload, hash, plan
def empty_letters(issue) -> list[str]:
    """Letters the AI is asked about: empty K/M/N/P the rules could not settle (no rule hit, no conflict), and H when it is empty."""
    found = analyse(issue)
    letters = [letter for field_name, letter in SUGGESTIBLE.items()
               if _blank(getattr(issue, field_name, None)) and field_name not in found.suggestions and field_name not in found.conflicts]
    if _blank(issue.phuong_an_xu_ly) and not _blank(issue.mo_ta_van_de):
        letters.append("H")                                   # a handling draft needs the description to respond to
    return letters


def source_payload(issue) -> dict:
    return {"record_date": issue.thoi_gian_ghi_nhan.isoformat() if issue.thoi_gian_ghi_nhan else None,
            "E": _flat(issue.mo_ta_van_de or ""), "H": _flat(issue.phuong_an_xu_ly or ""), "empty": empty_letters(issue)}


def input_hash(issue, model_name: str) -> str:
    return sha256(json.dumps({"prompt": PROMPT_VERSION, "model": model_name, **source_payload(issue)},
                             sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def request_payload(issues: list[Issue]) -> tuple[str, dict[str, Issue]]:
    refs = {f"i{number}": issue for number, issue in enumerate(issues, 1)}
    body = {"issues": [{"ref": ref, **source_payload(issue)} for ref, issue in refs.items()]}
    return json.dumps(body, ensure_ascii=False), refs


def document_chunks(issues: list[Issue], batch_size: int) -> list[list[Issue]]:
    """Build provider batches without ever mixing two source documents."""
    by_document: dict[UUID, list[Issue]] = {}
    for issue in issues:
        by_document.setdefault(issue.batch_id, []).append(issue)
    return [items[start:start + batch_size]
            for items in by_document.values()
            for start in range(0, len(items), batch_size)]


@dataclass(frozen=True)
class Plan:
    issues: tuple[Issue, ...]          # issues that would be sent
    requests: int
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal
    already_stored: int
    nothing_to_ask: int
    over_limit: int
    blocked_reason: str | None         # why a live run would be refused right now (None: it could run)

    @property
    def can_send(self) -> bool:
        return self.blocked_reason is None and bool(self.issues)


def _estimate(issues: list[Issue], limits: InlineLimits) -> tuple[int, int, Decimal, int]:
    batches = document_chunks(issues, limits.batch_size)
    requests = len(batches)
    chars = sum(len(request_payload(batch)[0]) for batch in batches)
    tokens_in = int((Decimal(chars + len(SYSTEM_PROMPT) * requests) / limits.chars_per_token).to_integral_value()) if issues else 0
    tokens_out = 220 * len(issues) + 20 * requests         # per issue: drafts plus any short extracted values
    cost = (Decimal(tokens_in) * limits.price_in_per_m + Decimal(tokens_out) * limits.price_out_per_m) / Decimal(1_000_000)
    return requests, tokens_in, cost, tokens_out


def blocked_reason(settings: Settings, limits: InlineLimits, cost: Decimal | None = None) -> str | None:
    if not limits.allow_send:
        return "AI_INLINE_ALLOW_SEND chưa bật (mặc định tắt); chưa có yêu cầu nào được gửi."
    if not settings.api_key or not settings.model_id:
        return "Chưa cấu hình OPENROUTER_API_KEY và MODEL_ID."
    if cost is not None and cost > limits.budget_usd:
        return f"Chi phí ước tính {cost:.4f} USD vượt trần {limits.budget_usd} USD của một lần chạy; hãy giảm số lỗi."
    return None


def stored_row(session: Session, issue: Issue, model_name: str) -> AiSuggestion | None:
    return session.scalar(select(AiSuggestion).where(
        AiSuggestion.issue_id == issue.id, AiSuggestion.input_hash == input_hash(issue, model_name),
        AiSuggestion.model_name == model_name,
        AiSuggestion.prompt_version == PROMPT_VERSION, AiSuggestion.status == "ok",
    ).order_by(AiSuggestion.created_at.desc(), AiSuggestion.id).limit(1))


def stored_candidates(session: Session, issue: Issue, model_name: str) -> list[dict]:
    """Stored AI items for the issue's current text (not yet verified: `analyse` verifies them again), each with its `kind`
    and the model name. Never calls a provider. Returns [] when the table or a row is not there."""
    try:
        row = stored_row(session, issue, model_name)
    except SQLAlchemyError:
        return []
    if row is None or not isinstance(row.result, dict):
        return []
    found = []
    for item in row.result.get("items") or []:
        if isinstance(item, dict) and item.get("kind") in ("extracted", "proposed") and isinstance(item.get("field"), str):
            found.append({**{key: item.get(key) for key in ("kind", "field", "value", "source_field", "source_text", "reason")},
                          "model": row.model_name})
    return found


def plan(session: Session, settings: Settings, limits: InlineLimits, issues: list[Issue]) -> Plan:
    """What a run would send. Reads only. Issues with a stored answer or with nothing left to ask are skipped."""
    todo, stored, nothing = [], 0, 0
    for issue in issues:
        if not empty_letters(issue):
            nothing += 1
        elif stored_row(session, issue, settings.model_id) is not None:
            stored += 1
        else:
            todo.append(issue)
    over = max(0, len(todo) - limits.max_issues_per_run)
    todo = todo[:limits.max_issues_per_run]
    requests, tokens_in, cost, tokens_out = _estimate(todo, limits)
    return Plan(tuple(todo), requests, tokens_in, tokens_out, cost, stored, nothing, over, blocked_reason(settings, limits, cost))


# ------------------------------------------------------------------ answer parsing
def parse_response(content: str, refs: dict[str, Issue]) -> tuple[dict[str, list[dict]], dict[str, list[dict]]]:
    """({ref: accepted items}, {ref: rejected items with the reason}). Raises ValueError for a malformed answer.

    Every accepted item passed the verifier of its kind; rejected items only leave a reason in `rejected`."""
    text = content.strip()
    fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, re.DOTALL)
    data = json.loads(fenced.group(1) if fenced else text)
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise ValueError("ai_schema")
    accepted: dict[str, list[dict]] = {ref: [] for ref in refs}
    rejected: dict[str, list[dict]] = {ref: [] for ref in refs}
    seen: dict[tuple[str, str, str], set[str]] = {}
    for item in items:
        if not isinstance(item, dict) or item.get("ref") not in refs or item.get("field") not in LETTER_FIELD:
            continue
        kind = item.get("kind") or "extracted"
        if kind not in ("extracted", "proposed"):
            continue
        ref, attribute = item["ref"], LETTER_FIELD[item["field"]]
        issue = refs[ref]
        seen.setdefault((ref, attribute, kind), set()).add(_flat(str(item.get("value", ""))))
        if kind == "extracted":
            ok, value, why = verify_ai_candidate(issue, attribute, item.get("value"), item.get("source_field"), item.get("source_text"))
        elif kind == "proposed":
            ok, value, why = verify_proposal(issue, attribute, item.get("value"), item.get("source_field"), item.get("source_text"))
        if item["field"] not in empty_letters(issue):
            ok, why = False, "field_not_requested"
        if not ok:
            rejected[ref].append({"kind": kind, "field": attribute, "why": why})
            continue
        accepted[ref].append({"kind": kind, "field": attribute, "letter": item["field"], "value": value,
                              "source_field": item.get("source_field"),
                              "source_text": _flat(item.get("source_text") or ""),
                              "source_page": _page(issue), "reason": str(item.get("reason") or "")[:300]})
    for (ref, attribute, kind), values in seen.items():
        if len(values) > 1:                                  # the model contradicted itself: nothing is shown for that field
            accepted[ref] = [s for s in accepted[ref] if not (s["field"] == attribute and s["kind"] == kind)]
            rejected[ref].append({"kind": kind, "field": attribute, "why": "conflicting_answers"})
    return accepted, rejected


# ------------------------------------------------------------------ run
@dataclass
class RunReport:
    requests: int = 0
    issues_sent: int = 0
    stored: int = 0
    suggestions: int = 0       # extracted values
    proposals: int = 0         # drafts for H/N
    guidance: int = 0          # retained for report compatibility; inline-v3 never creates guidance rows
    rejected: int = 0
    failed_requests: int = 0
    cost_usd: Decimal = Decimal(0)
    errors: list[str] = field(default_factory=list)


def run(sessions: sessionmaker[Session], settings: Settings, limits: InlineLimits, issue_ids: list[UUID], actor: str | None = None,
        *, transport: httpx.AsyncBaseTransport | None = None) -> RunReport:
    """Send the planned issues in batches. Raises InlineBlocked before sending anything when the gate is closed. One attempt per
    request, no automatic retry; a failed request stores nothing and is simply asked again by a later run."""
    with sessions() as session:
        issues = list(session.scalars(select(Issue).where(Issue.id.in_(issue_ids)).order_by(Issue.created_at, Issue.stt.asc().nulls_last(), Issue.id)))
        for issue in issues:
            session.expunge(issue)
        planned = plan(session, settings, limits, issues)
    if planned.blocked_reason:
        raise InlineBlocked(planned.blocked_reason)
    report = RunReport()
    masking_by_document: dict[UUID, MaskingSession | None] = {}
    for batch in document_chunks(list(planned.issues), limits.batch_size):
        document_id = batch[0].batch_id
        if document_id not in masking_by_document:
            masking_by_document[document_id] = session_for(settings)
        masking = masking_by_document[document_id]
        payload, refs = request_payload(batch)
        payload = mask_inline_payload(masking, payload)
        report.requests += 1
        report.issues_sent += len(batch)
        response = accepted = rejected = None
        try:
            response = asyncio.run(extract(
                settings, SYSTEM_PROMPT, payload, transport, max_attempts=1,
                timeout=limits.timeout, max_tokens=limits.max_output_tokens,
                safety_session=masking,
            ))
            content = restore_inline_content(
                masking, response["choices"][0]["message"]["content"]
            )
            accepted, rejected = parse_response(content, refs)
            code = None
        except ExtractionError as exc:
            code = str(exc)
        except SensitiveDataError as exc:
            code = exc.code
        except (ValueError, KeyError, IndexError, TypeError):
            code = "ai_response"
        usage = response.get("usage") if isinstance(response, dict) else None
        tokens_in, tokens_out, cost = usage_numbers(usage)
        if response is not None:
            record_cost(sessions, settings.cost_report, batch[0].batch_id, settings.model_id, usage, "inline-suggestions", TASK_TYPE)
            report.cost_usd += cost or Decimal(0)
        if code is not None:
            report.failed_requests += 1
            report.errors.append(code)
            continue                                        # nothing stored: a failed answer must not look like "no evidence"
        try:
            with sessions.begin() as session:
                for number, (ref, issue) in enumerate(refs.items()):
                    session.add(AiSuggestion(
                        issue_id=issue.id, input_hash=input_hash(issue, settings.model_id), model_name=settings.model_id,
                        prompt_version=PROMPT_VERSION, status="ok",
                        result={"items": accepted[ref], "rejected": rejected[ref]}, input_tokens=tokens_in if number == 0 else None,
                        output_tokens=tokens_out if number == 0 else None, cost_usd=cost if number == 0 else None,
                        requested_by=(actor or "").strip() or None))
                    report.stored += 1
                    report.suggestions += sum(1 for i in accepted[ref] if i["kind"] == "extracted")
                    report.proposals += sum(1 for i in accepted[ref] if i["kind"] == "proposed")
                    report.rejected += len(rejected[ref])
        except SQLAlchemyError:
            report.errors.append("db_write")
            LOGGER.warning("inline_suggestions_write_failed")
    return report
