"""Verified values, safe drafts, and non-accepting status ghost text for empty A–T fields.

1. **extracted** (K, M, N, P; ghost text, Tab inserts): a value the extracted text really states, with the verbatim quote it
   comes from. Rules (this module, free, offline) first, then a stored AI answer that `verify_ai_candidate` re-checks against the
   issue text. A value that is not stated is never suggested; two different candidates give no suggestion and a conflict note.
2. **proposed** (H/N; ghost text, Tab inserts): an AI draft written from the defect context. N is always future-tense and never
   presented as a completed result. It is
   NOT in the PDF, so it is labelled "AI đề xuất — BU cần xác nhận" and `verify_proposal` refuses numbers, dates, money, claims
   that work is done and claims of meeting a standard. It never writes a fact into the row.
3. **status** (K/M/P; ghost text, Tab does not insert): a concise statement that the source has insufficient evidence.

Nothing here writes to the database or edits the issue. The BU accepts, edits or ignores; it is saved only when the BU saves or
approves the issue like any other edit.
"""
import re
from dataclasses import dataclass, field as dc_field
from datetime import date
from decimal import Decimal, InvalidOperation

@dataclass(frozen=True)
class FieldPolicy:
    letter: str
    mode: str


# Explicit policy for every business column. This prevents a new field from silently inheriting an unsafe AI behavior.
FIELD_POLICIES = {
    "stt": FieldPolicy("A", "system"),
    "du_an": FieldPolicy("B", "system"),
    "thoi_gian_ghi_nhan": FieldPolicy("C", "extract"),
    "vi_tri_pham_vi": FieldPolicy("D", "extract"),
    "mo_ta_van_de": FieldPolicy("E", "extract"),
    "phan_loai_hang_muc": FieldPolicy("F", "extract"),
    "phan_loai_mang_viec": FieldPolicy("G", "extract"),
    "phuong_an_xu_ly": FieldPolicy("H", "propose"),
    "canh_bao_loi_lap_noi_bo": FieldPolicy("I", "system"),
    "canh_bao_loi_lap_lien_du_an": FieldPolicy("J", "system"),
    "han_xu_ly": FieldPolicy("K", "strict"),
    "canh_bao_qua_han": FieldPolicy("L", "system"),
    "chi_phi_xu_ly": FieldPolicy("M", "strict"),
    "ket_qua_xu_ly": FieldPolicy("N", "propose"),
    "van_de_phat_sinh": FieldPolicy("O", "extract"),
    "chi_phi_phat_sinh_5_nam": FieldPolicy("P", "strict"),
    "danh_gia_muc_do": FieldPolicy("Q", "later"),
    "nguyen_nhan_goc_re": FieldPolicy("R", "manual"),
    "de_xuat_phuong_an": FieldPolicy("S", "later"),
    "giai_phap_ngan_chan": FieldPolicy("T", "manual"),
}


# Fields currently supported by the evidence validators and AI preparation payload.
SUGGESTIBLE = {"han_xu_ly": "K", "chi_phi_xu_ly": "M", "ket_qua_xu_ly": "N", "chi_phi_phat_sinh_5_nam": "P"}
PROPOSABLE = {"phuong_an_xu_ly": "H", "ket_qua_xu_ly": "N"}
SOURCES = (("phuong_an_xu_ly", "H"), ("mo_ta_van_de", "E"))      # where evidence is looked up, in this order
KINDS = ("extracted", "proposed", "status")
MAX_RESULT_CHARS = 300

_DATE = r"(\d{1,2})\s*[/.\-]\s*(\d{1,2})\s*[/.\-]\s*(\d{4})"
_DEADLINE = re.compile(
    r"(?:h[aạ]n(?:\s+(?:ho[aà]n\s+th[aà]nh|x[uử]\s+l[ýy]|chót))?|tr[uư][ớo]c\s+ng[aà]y|ho[aà]n\s+th[aà]nh\s+tr[uư][ớo]c|tr[uư][ớo]c)"
    rf"[^\d\n]{{0,25}}{_DATE}", re.IGNORECASE)
_AMOUNT = r"(\d[\d.,]*)\s*(tỷ|triệu|nghìn|ngàn|đồng|vnđ|vnd|đ)\b"
_COST = re.compile(r"chi\s+ph[ií](?!\s+ph[aá]t\s+sinh)(?:\s+(?:x[uử]\s+l[ýy]|d[uự]\s+ki[eế]n|kho[aả]ng))?[^\d\n.;]{0,25}" + _AMOUNT,
                   re.IGNORECASE)
_COST_5Y = re.compile(r"chi\s+ph[ií]\s+ph[aá]t\s+sinh(?:\s+trong)?(?:\s+5\s+n[aă]m)?[^\d\n;]{0,45}" + _AMOUNT, re.IGNORECASE)
_RESULT_LABEL = re.compile(r"k[eế]t\s+qu[aả](?:\s+x[uử]\s+l[ýy])?\s*[:\-–]\s*([^\n;]+)", re.IGNORECASE)
_RESULT_DONE = re.compile(
    r"\b[ĐD][aã]\s+(?:kh[aắ]c\s+ph[uụ]c|x[uử]\s+l[ýy]\s+xong|ho[aà]n\s+th[aà]nh|ho[aà]n\s+t[aấ]t|b[aà]n\s+giao|s[uử]a\s+xong)[^\n.;]*",
    re.IGNORECASE)
_UNIT = {"tỷ": Decimal(10) ** 9, "triệu": Decimal(10) ** 6, "nghìn": Decimal(10) ** 3, "ngàn": Decimal(10) ** 3}


METHOD_LABEL = {"rule": "Trích xuất theo quy tắc", "ai": "AI trích xuất từ tài liệu", "ai_mock": "AI trích xuất (mô phỏng, kiểm thử)"}
PROPOSAL_LABEL = {"ai": "AI đề xuất — BU cần xác nhận", "ai_mock": "AI đề xuất (mô phỏng, kiểm thử) — BU cần xác nhận"}
@dataclass(frozen=True)
class FieldSuggestion:
    """Ghost text for one empty field. `kind` "extracted" has a value the document states; "proposed" is an AI draft."""
    field: str
    letter: str
    text: str            # suggested_value: what the ghost shows and Tab inserts (K: dd/mm/yyyy; M, P: plain digits; N: the stated result)
    evidence: str        # source_text: verbatim quote from the extracted text
    source_letter: str   # source_field: column the quote comes from (H or E)
    method: str = "rule"             # "rule" | "ai" | "ai_mock"
    evidence_status: str = "verified"  # only verified suggestions are ever built
    reason: str = ""
    source_page: int | None = None
    kind: str = "extracted"          # "extracted" | "proposed" | "status"
    accept_enabled: bool = True

    @property
    def basis(self) -> str:
        page = f", trang {self.source_page}" if self.source_page else ""
        if self.kind == "proposed":
            return f"Dựa trên mô tả lỗi (cột {self.source_letter}{page}): “{self.evidence}”. Nội dung do AI soạn, không có trong PDF."
        return f"Căn cứ cột {self.source_letter}{page}: “{self.evidence}”"

    @property
    def badge(self) -> str:
        if self.kind == "proposed":
            return PROPOSAL_LABEL.get(self.method, PROPOSAL_LABEL["ai"])
        return METHOD_LABEL.get(self.method, METHOD_LABEL["rule"])


@dataclass(frozen=True)
class SuggestionSet:
    suggestions: dict[str, "FieldSuggestion"]     # by attribute name; ghost text, verified only
    conflicts: dict[str, tuple[str, ...]]         # the text states different candidates: nothing is suggested
    missing: tuple[str, ...]                      # letters of empty fields with no help of any kind
    statuses: dict[str, "FieldSuggestion"] = dc_field(default_factory=dict)


STATUS_TEXT = {
    "han_xu_ly": "Chưa đủ căn cứ xác định hạn xử lý",
    "chi_phi_xu_ly": "Chưa đủ căn cứ xác định chi phí",
    "chi_phi_phat_sinh_5_nam": "Chưa đủ căn cứ xác định chi phí phát sinh 5 năm",
}


def _blank(value) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _flat(text: str) -> str:
    return " ".join(text.split())


def _real_date(day: str, month: str, year: str) -> date | None:
    try:
        parsed = date(int(year), int(month), int(day))
    except ValueError:
        return None
    return parsed if 2000 <= parsed.year <= 2100 else None


def _amount(number: str, unit: str) -> Decimal | None:
    """`12.000.000` + đồng -> 12000000; `1,5` + triệu -> 1500000. Anything ambiguous returns None."""
    cleaned = number.strip(".,")
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+", cleaned):          # dots are thousands separators
        cleaned = cleaned.replace(".", "")
    elif re.fullmatch(r"\d{1,3}(?:,\d{3})+", cleaned):
        cleaned = cleaned.replace(",", "")
    elif re.fullmatch(r"\d+,\d{1,2}", cleaned):                 # comma is a decimal mark
        cleaned = cleaned.replace(",", ".")
    elif not re.fullmatch(r"\d+(?:\.\d{1,2})?", cleaned):
        return None
    try:
        value = Decimal(cleaned) * _UNIT.get(unit.lower(), Decimal(1))
    except InvalidOperation:
        return None
    return value if value > 0 and value == value.to_integral_value() else None


def _only(candidates: list[tuple[str, str, str]]) -> tuple[str, str, str] | None:
    """The single distinct candidate (value, quote, source letter), or None when there is none or they disagree."""
    values = {value for value, _, _ in candidates}
    return candidates[0] if len(values) == 1 else None


def _distinct(candidates: list[tuple[str, str, str]]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(value for value, _, _ in candidates))


def _scan(issue, pattern, convert):
    found = []
    for attribute, letter in SOURCES:
        text = getattr(issue, attribute, None) or ""
        for match in pattern.finditer(text):
            value = convert(match)
            if value is not None:
                found.append((value, _flat(match.group(0)), letter))
    return found


def _deadline(issue) -> list:
    def convert(match):
        parsed = _real_date(*match.groups())
        return f"{parsed:%d/%m/%Y}" if parsed else None
    return _scan(issue, _DEADLINE, convert)


def _cost(issue, pattern) -> list:
    def convert(match):
        amount = _amount(match.group(1), match.group(2))
        return str(int(amount)) if amount is not None else None
    return _scan(issue, pattern, convert)


def _result(issue) -> list:
    found = []
    for attribute, letter in SOURCES:
        text = getattr(issue, attribute, None) or ""
        for pattern, group in ((_RESULT_LABEL, 1), (_RESULT_DONE, 0)):
            for match in pattern.finditer(text):
                sentence = _flat(match.group(group)).strip(" .;:-–")
                # A negated or conditional statement is a plan or a complaint, not a result.
                if sentence and len(sentence) <= MAX_RESULT_CHARS and not re.search(r"\b(chưa|không|sau khi|khi)\b", sentence, re.IGNORECASE):
                    found.append((sentence, _flat(match.group(0)), letter))
    return found


RULES = {
    "han_xu_ly": _deadline, "ket_qua_xu_ly": _result,
    "chi_phi_xu_ly": lambda i: _cost(i, _COST),
    "chi_phi_phat_sinh_5_nam": lambda i: _cost(i, _COST_5Y),
}


def _page(issue) -> int | None:
    page = (getattr(issue, "source_locator", None) or {}).get("page")
    return page if type(page) is int and page >= 1 else None


def _first(items, kind: str, field_name: str):
    """First stored AI item of `kind` for the attribute, in stored order."""
    return next((item for item in items if item.get("kind", "extracted") == kind and item.get("field") == field_name), None)


def _method(candidate) -> str:
    return "ai_mock" if str(candidate.get("model", "")).startswith("mock") else "ai"


def analyse(issue, ai: list[dict] | None = None) -> SuggestionSet:
    """Everything the review screen may show for the empty fields of `issue`.

    `ai` is the list of stored AI items (`inline_ai.stored_candidates`):
    `{"kind", "field", "value", "source_field", "source_text", "reason", "model"}`.
    An item that does not pass its evidence/proposal verifier against the issue's current text is ignored.
    """
    ai = ai or []
    found, conflicts, statuses, missing = {}, {}, {}, []
    page = _page(issue)
    for attribute, letter in SUGGESTIBLE.items():
        if not _blank(getattr(issue, attribute, None)):
            continue
        candidates = RULES[attribute](issue)
        hit = _only(candidates)
        if hit:
            found[attribute] = FieldSuggestion(attribute, letter, hit[0], hit[1], hit[2], "rule", "verified", "", page)
            continue
        if len(_distinct(candidates)) > 1:
            conflicts[attribute] = _distinct(candidates)
            continue
        candidate = _first(ai, "extracted", attribute)
        if candidate:
            ok, value, _why = verify_ai_candidate(issue, attribute, candidate.get("value"), candidate.get("source_field"),
                                                  candidate.get("source_text"))
            if ok:
                found[attribute] = FieldSuggestion(attribute, letter, value, _flat(candidate["source_text"]), candidate["source_field"],
                                                   _method(candidate), "verified", str(candidate.get("reason") or "")[:300], page)
                continue
        if attribute in STATUS_TEXT:
            statuses[attribute] = FieldSuggestion(attribute, letter, STATUS_TEXT[attribute], "", "", kind="status",
                                                  accept_enabled=False)
    for attribute, letter in PROPOSABLE.items():
        if not _blank(getattr(issue, attribute, None)) or attribute in found:
            continue
        candidate = _first(ai, "proposed", attribute)
        ok, text, _why = (verify_proposal(issue, attribute, candidate.get("value"), candidate.get("source_field"), candidate.get("source_text"))
                          if candidate else (False, "", ""))
        if ok:
            found[attribute] = FieldSuggestion(attribute, letter, text, _flat(candidate["source_text"]), candidate["source_field"],
                                               _method(candidate), "verified", str(candidate.get("reason") or "")[:300], page, "proposed")
        else:
            missing.append(letter)
    return SuggestionSet(found, conflicts, tuple(missing), statuses)


def suggest_for_issue(issue) -> dict[str, FieldSuggestion]:
    """Rule suggestions for the empty suggestible fields of one issue, by attribute name. Fields without evidence are absent."""
    return analyse(issue).suggestions


def empty_without_evidence(issue, suggestions: dict[str, FieldSuggestion]) -> list[str]:
    """Letters of the suggestible fields that are empty and have no suggestion: the screen says 'not enough information'."""
    return [letter for field, letter in SUGGESTIBLE.items() if _blank(getattr(issue, field, None)) and field not in suggestions]


# ------------------------------------------------------------------ verification of an AI answer (never trusted as is)
_PLAN_WORDS = re.compile(r"\b(sẽ|dự kiến|đề xuất|đề nghị|kế hoạch|chưa|không|sau khi|khi|cần|yêu cầu|phối hợp|kiểm tra lại)\b", re.IGNORECASE)
_RESULT_CUE = re.compile(r"k[eế]t\s+qu[aả]|\b[ĐD][aã]\s+(?:kh[aắ]c\s+ph[uụ]c|x[uử]\s+l[ýy]|ho[aà]n\s+th[aà]nh|ho[aà]n\s+t[aấ]t|b[aà]n\s+giao|"
                         r"s[uử]a|thay|l[aắ]p\s+đ[aặ]t)", re.IGNORECASE)
_DEADLINE_CUE = re.compile(r"h[aạ]n|tr[uư][ớo]c|ch[aậ]m\s+nh[aấ]t|ho[aà]n\s+th[aà]nh|cu[ốo]i\s+c[uù]ng|k[eế]t\s+th[uú]c", re.IGNORECASE)
_RECORD_CUE = re.compile(r"ghi\s+nh[aậ]n|k[ýy]\s+ng[aà]y|l[aậ]p\s+ng[aà]y|bi[eê]n\s+b[aả]n|ki[eể]m\s+tra\s+ng[aà]y|ph[aá]t\s+hi[eệ]n", re.IGNORECASE)
_COST_CUE = r"(?:chi\s+ph[ií]|kinh\s+ph[ií]|ph[ií])"
_COST_AFTER_CUE = re.compile(_COST_CUE + r"[^\d\n;]{0,45}(?:\d\s*n[aă]m[^\d\n;]{0,30})?" + _AMOUNT, re.IGNORECASE)


def _squash(text) -> str:
    return " ".join(str(text or "").split())


def _field_text(issue, letter) -> str | None:
    attribute = dict((l, a) for a, l in SOURCES).get(letter)
    return _squash(getattr(issue, attribute, "") or "") if attribute else None


def verify_ai_candidate(issue, field: str, value, source_field, source_text) -> tuple[bool, str, str]:
    """(accepted, normalised value, why not). The quote must be verbatim in column E or H and must itself support the value."""
    reject = lambda why: (False, "", why)
    if field not in SUGGESTIBLE or not _blank(getattr(issue, field, None)):
        return reject("field_not_suggestible_or_not_empty")
    quote, value = _squash(source_text), _squash(value)
    haystack = _field_text(issue, source_field) if isinstance(source_field, str) else None
    if not value or not quote or not haystack or quote not in haystack:
        return reject("quote_not_verbatim")
    if field == "han_xu_ly":
        wanted = parse_date(value)
        if wanted is None:
            return reject("invalid_date")
        pattern = re.compile(rf"(?<!\d)0?{wanted.day}(?!\d)[^\d]{{0,12}}0?{wanted.month}(?!\d)[^\d]{{0,12}}{wanted.year}(?!\d)")
        match = pattern.search(quote)
        if not match:
            return reject("date_not_in_quote")
        window = quote[max(0, match.start() - 40):match.start()]
        if not _DEADLINE_CUE.search(window) or _RECORD_CUE.search(window):
            return reject("not_a_deadline")                       # a record or signing date is not a deadline
        if getattr(issue, "thoi_gian_ghi_nhan", None) == wanted and not _DEADLINE_CUE.search(window):
            return reject("record_date")
        return True, f"{wanted:%d/%m/%Y}", ""
    if field in ("chi_phi_xu_ly", "chi_phi_phat_sinh_5_nam"):
        if not re.fullmatch(r"\d{1,15}", value):
            return reject("invalid_amount")
        amounts = {str(int(a)) for m in _COST_AFTER_CUE.finditer(quote) if (a := _amount(m.group(1), m.group(2))) is not None}
        if len(amounts) != 1 or value not in amounts:
            return reject("amount_not_in_quote_or_ambiguous")
        five_years = bool(re.search(r"5\s*n[aă]m|n[aă]m\s*n[aă]m|ph[aá]t\s+sinh", quote, re.IGNORECASE))
        if (field == "chi_phi_phat_sinh_5_nam") != five_years:
            return reject("wrong_cost_column")
        return True, value, ""
    # ket_qua_xu_ly: the stated result itself, verbatim, never a plan or a complaint
    if len(value) > MAX_RESULT_CHARS or value not in quote or _PLAN_WORDS.search(value) or not _RESULT_CUE.search(quote):
        return reject("not_a_stated_result")
    return True, value, ""


# ------------------------------------------------------------------ verification of an AI draft
_TOKEN = re.compile(r"[^\W\d_]{2,}", re.UNICODE)
_STOP = frozenset("""và của các cho với là có được không này khi tại theo trong một những để đã sẽ cần đơn vị hoặc nhưng cũng
rất nên từ đến về còn như bị gây việc nội dung thực hiện hiện trạng vấn đề phương án xử lý khắc phục kiểm tra xác định thống nhất
phụ trách chưa các nào đó thì mà nếu tuy ở bởi do vì sau trước nên trên dưới ra vào lên xuống""".split())
_DONE_CLAIM = re.compile(
    r"\bđã\s+(?:được\s+)?(?:kh[aắ]c\s+ph[uụ]c|x[uử]\s+l[ýy]|ho[aà]n\s+th[aà]nh|ho[aà]n\s+t[aấ]t|b[aà]n\s+giao|s[uử]a|thay|l[aắ]p|"
    r"nghi[eệ]m\s+thu|gi[aả]i\s+quy[eế]t)|nghi[eệ]m\s+thu\s+(?:đ[aạ]t|xong)|đ[aạ]t\s+nghi[eệ]m\s+thu|ho[aà]n\s+th[aà]nh\s+xong",
    re.IGNORECASE)
_STANDARD_CLAIM = re.compile(
    r"(?:đ[aạ]t|đ[aáà]p\s+ứng|đ[aả]m\s+b[aả]o|tu[aâ]n\s+th[uủ]|ph[uù]\s+h[oợ]p)\s+(?:v[oớ]i\s+)?(?:c[aá]c\s+)?"
    r"(?:ti[eê]u\s+chu[aẩ]n|quy\s+chu[aẩ]n|tcvn|qcvn)|\b(?:tcvn|qcvn)\b", re.IGNORECASE)
_FUTURE_RESULT = re.compile(r"\b(?:dự\s+kiến|sẽ|sau\s+khi|khi\s+hoàn\s+tất|kiểm\s+tra\s+lại)\b", re.IGNORECASE)
PROPOSAL_MIN, PROPOSAL_MAX = 20, 500


def _content_tokens(text: str) -> set[str]:
    return {t for t in (w.lower() for w in _TOKEN.findall(text)) if t not in _STOP}


def verify_proposal(issue, field_name: str, value, source_field, source_text) -> tuple[bool, str, str]:
    """(accepted, normalised draft, why not) for an AI-written draft of a free-text field (column H).

    The draft is new text, so it is not matched against the PDF. It must (1) be about this defect: the quote it declares is
    verbatim in column E and the draft shares content words with E; (2) invent nothing that could pass for a fact: no digit that
    is not already in E, no money, no date; (3) not say work is done or that a standard is met.
    """
    reject = lambda why: (False, "", why)
    if field_name not in PROPOSABLE or not _blank(getattr(issue, field_name, None)):
        return reject("field_not_proposable_or_not_empty")
    text, quote = _squash(value), _squash(source_text)
    description = _squash(getattr(issue, "mo_ta_van_de", "") or "")
    action = _squash(getattr(issue, "phuong_an_xu_ly", "") or "")
    context = description if source_field == "E" else action if source_field == "H" else ""
    if not quote or quote not in context or field_name == "phuong_an_xu_ly" and source_field != "E":
        return reject("quote_not_verbatim")
    if not PROPOSAL_MIN <= len(text) <= PROPOSAL_MAX:
        return reject("length")
    if _DONE_CLAIM.search(text):
        return reject("claims_work_done")
    if _STANDARD_CLAIM.search(text):
        return reject("claims_standard")
    numbers = set(re.findall(r"\d+", text))
    if numbers - set(re.findall(r"\d+", description + " " + action)) or re.search(_AMOUNT, text, re.IGNORECASE) or re.search(_DATE, text):
        return reject("invented_number_or_date")
    if field_name == "ket_qua_xu_ly" and not _FUTURE_RESULT.search(text):
        return reject("not_a_future_draft")
    wanted = _content_tokens(description + " " + action)
    if len(_content_tokens(text) & wanted) < min(2, len(wanted)):
        return reject("unrelated_to_defect")
    return True, text, ""


def parse_date(text: str) -> date | None:
    """`17/09/2024`, `17-9-2024`, `2024-09-17` -> date, otherwise None."""
    text = text.strip()
    iso = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", text)
    if iso:
        return _real_date(iso.group(3), iso.group(2), iso.group(1))
    match = re.fullmatch(_DATE, text)
    return _real_date(*match.groups()) if match else None
