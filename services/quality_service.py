"""Rule-based data quality for extracted issues (Phase 2 of the AI data-intelligence plan).

Read-only and computed on demand, so a result can never be stale and nothing is written: it never
touches A–T, `review_status` or the I/J repeat-warning columns. No LLM and no self-reported confidence:
every finding comes from a stored fact (an empty column, a Validator note, a parser OCR note, a date
comparison, a missing source location, a similar description) and names the A–T columns it concerns.

Using OCR is never by itself "Cần đối chiếu": it is a source flag (attention). The level rises only on evidence: damaged
text, an unreadable parser region, or values the Validator could not verify on OCR text. No OCR confidence is stored by
the parser, so none is used or invented.

Status of an issue: "Cần đối chiếu" if any finding is level `verify`, else "Cần lưu ý" if any is
`attention`, else "Tốt". The level of every rule lives in this file (`NOTE_LEVELS`, the `Finding`
constructors) so the owner can tune it in one place.
"""
from dataclasses import dataclass, field
from datetime import date
from math import isfinite
from uuid import UUID
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from models import Issue, MappingRun, UploadBatch
from services.issue_fields import MISSING_DESCRIPTION
from services.pdf_extraction_agent import project_key
from services.search_text import search_text
from services.validator_notes import NOTE_TEXT, validator_notes

GOOD, ATTENTION, VERIFY = "good", "attention", "verify"
STATUS_LABEL = {GOOD: "Tốt", ATTENTION: "Cần lưu ý", VERIFY: "Cần đối chiếu"}
DIMENSIONS = {
    "completeness": "Đầy đủ", "validity": "Hợp lệ", "consistency": "Nhất quán",
    "duplicate": "Trùng lặp", "traceability": "Truy xuất nguồn", "confidence": "Độ tin cậy",
}

# Duplicate thresholds: Jaccard similarity of folded word sets, and a minimum size so that very short
# descriptions ("Đèn hỏng") are not called similar by accident.
SIMILAR_AT = 0.9
MIN_WORDS = 4
POOL_LIMIT = 3000        # issues compared per project; above this duplicates are skipped and said so
MAX_SHOWN_MATCHES = 3
YEAR_MIN = 2000

# Validator note code -> (dimension, level). Messages and A–T columns come from validator_notes.NOTE_TEXT.
NOTE_LEVELS: dict[str, tuple[str, str]] = {
    # OCR is a *source* flag, not a measured quality: it only asks for a look. Evidence of bad reading (artifacts,
    # unreadable regions, values the Validator could not verify) is a separate finding below and raises the level.
    "ocr_check_original": ("confidence", ATTENTION),
    "project_unresolved": ("consistency", ATTENTION),
    "project_differs_from_upload": ("consistency", ATTENTION),
    "signed_date_unverified": ("confidence", ATTENTION),
    "invalid_thoi_gian_ghi_nhan": ("validity", ATTENTION),
    "invalid_han_xu_ly": ("validity", ATTENTION),
    "location_unverified": ("confidence", ATTENTION),
    "description_restored_from_source": ("confidence", ATTENTION),
    "phan_loai_hang_muc_unverified": ("confidence", ATTENTION),
    "phan_loai_mang_viec_unverified": ("confidence", ATTENTION),
    "action_unverified": ("confidence", ATTENTION),
    "deadline_unverified": ("confidence", ATTENTION),
    "chi_phi_xu_ly_unverified": ("confidence", ATTENTION),
    "ket_qua_xu_ly_unverified": ("confidence", ATTENTION),
    "van_de_phat_sinh_unverified": ("confidence", ATTENTION),
    "chi_phi_phat_sinh_5_nam_unverified": ("confidence", ATTENTION),
    "stt_inferred": ("confidence", VERIFY),
}
UNKNOWN_NOTE = ("confidence", ATTENTION)
# Columns left empty on purpose because a Validator note already explains why: no second "missing" finding.
EXPLAINED_EMPTY = {"project_unresolved": "B", "signed_date_unverified": "C", "location_unverified": "D"}
# Validator notes meaning "the value the AI returned is not in the source cells". On OCR text that is evidence of a misread.
UNVERIFIED_NOTES = {code for code in NOTE_TEXT if code.endswith("_unverified")} | {"description_restored_from_source"}
# Columns that carry the extracted free text where OCR damage shows.
OCR_TEXT_COLUMNS = (("D", "vi_tri_pham_vi"), ("E", "mo_ta_van_de"), ("H", "phuong_an_xu_ly"))
CONTROL_OR_REPLACEMENT = re.compile("[\ufffd\x00-\x08\x0b\x0c\x0e-\x1f]")
STRAY_SYMBOLS = re.compile(r"[|¦~^]|_{2,}")
LETTER_DIGIT_WORD = re.compile(r"[^\W\d_]+\d+[^\W\d_]{2,}")
# Parser note codes that mean part of a source page could not be read (OCR "check original" is not one of them).
UNREADABLE_PAGE_CODES = {"ocr_region_failed", "ocr_region_unreadable", "ocr_page_unreadable", "page_failed"}


@dataclass(frozen=True)
class DuplicateRef:
    issue_id: UUID
    stt: int | None
    filename: str
    review_status: str
    same_location: bool
    similarity: float
    same_batch: bool


@dataclass(frozen=True)
class Finding:
    code: str
    dimension: str
    level: str
    message: str
    fields: tuple[str, ...]
    related: tuple[DuplicateRef, ...] = ()


@dataclass(frozen=True)
class QualityReport:
    status: str
    findings: tuple[Finding, ...] = ()

    @property
    def label(self) -> str:
        return STATUS_LABEL[self.status]


@dataclass(frozen=True)
class PoolRow:
    """Lightweight comparison row for duplicate detection."""
    id: UUID
    stt: int | None
    batch_id: UUID
    filename: str
    review_status: str
    description: str
    location: str | None


def status_of(findings) -> str:
    levels = {finding.level for finding in findings}
    return VERIFY if VERIFY in levels else ATTENTION if ATTENTION in levels else GOOD


def _words(text: str | None) -> frozenset[str]:
    return frozenset(re.findall(r"\w+", search_text(text or "")))


def _blank(value) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def duplicate_matches(issue, pool: list[PoolRow]) -> list[DuplicateRef]:
    """Pool rows whose description equals or closely resembles `issue`'s; strongest first."""
    words = _words(issue.mo_ta_van_de)
    if len(words) < MIN_WORDS:
        return []
    own_location = search_text(issue.vi_tri_pham_vi or "")
    matches = []
    for row in pool:
        if row.id == issue.id or row.review_status == "rejected":
            continue
        other = _words(row.description)
        if len(other) < MIN_WORDS:
            continue
        similarity = len(words & other) / len(words | other)
        if similarity < SIMILAR_AT:
            continue
        # An empty location proves nothing, so it never counts as "same".
        same_location = bool(own_location) and own_location == search_text(row.location or "")
        matches.append(DuplicateRef(row.id, row.stt, row.filename, row.review_status, same_location,
                                    round(similarity, 3), row.batch_id == issue.batch_id))
    return sorted(matches, key=lambda m: (not m.same_location, -m.similarity, m.filename, m.stt or 0))


REVIEW_STATUS_LABEL = {"pending_review": "Chờ duyệt", "confirmed": "Đã xác nhận", "rejected": "Đã từ chối"}


def _describe(matches: list[DuplicateRef]) -> str:
    text = "; ".join(f"STT {m.stt if m.stt is not None else '—'} · {m.filename} · {REVIEW_STATUS_LABEL[m.review_status]}"
                     for m in matches[:MAX_SHOWN_MATCHES])
    return text + (f" (và {len(matches) - MAX_SHOWN_MATCHES} dòng khác)" if len(matches) > MAX_SHOWN_MATCHES else "")


def _project_keys(name: str) -> set[str]:
    # Same tolerance as the extraction Validator: case, accents, punctuation and a leading "Bệnh viện".
    return {project_key(name), project_key(re.sub(r"^\s*bệnh viện\s+", "", name, flags=re.IGNORECASE))}


def _same_project(first: str, second: str) -> bool:
    return bool(_project_keys(first) & _project_keys(second))


def text_artifacts(text: str | None) -> list[str]:
    """Objective signs of damaged text: replacement/control characters, stray table symbols, lowercase words with
    a digit inside ("t4ng"). Misspelt but well-formed words (a wrong accent) cannot be detected without a dictionary."""
    if not text:
        return []
    found = []
    if CONTROL_OR_REPLACEMENT.search(text):
        found.append("ký tự lỗi")
    if STRAY_SYMBOLS.search(text):
        found.append("ký hiệu lạ")
    if any(LETTER_DIGIT_WORD.fullmatch(word) and word.islower() for word in re.findall(r"\w+", text)):
        found.append("chữ lẫn số")
    return found


def _valid_bbox(value) -> bool:
    try:
        x0, top, x1, bottom = map(float, value)
    except (TypeError, ValueError):
        return False
    return all(map(isfinite, (x0, top, x1, bottom))) and x1 > x0 and bottom > top


def _duplicate_findings(matches: list[DuplicateRef]) -> list[Finding]:
    findings = []
    strong = [m for m in matches if m.same_location]
    weak = [m for m in matches if not m.same_location]
    if strong:
        findings.append(Finding(
            "duplicate_same_location", "duplicate", VERIFY,
            "Có khả năng trùng lặp: mô tả giống và cùng vị trí với " + _describe(strong)
            + ". Chỉ là gợi ý, BU quyết định; không tự thay đổi cột I/J.",
            ("D", "E"), tuple(strong[:MAX_SHOWN_MATCHES])))
    if weak:
        findings.append(Finding(
            "duplicate_other_location", "duplicate", ATTENTION,
            "Mô tả giống " + _describe(weak) + " nhưng vị trí khác hoặc chưa rõ; có thể là cùng một lỗi lặp ở nhiều "
            "nơi hoặc ghi trùng. Chỉ là gợi ý.", ("E",), tuple(weak[:MAX_SHOWN_MATCHES])))
    return findings


def assess_issue(
    issue, *, project_name: str | None = None, pdf_available: bool | None = None,
    duplicates: list[DuplicateRef] | tuple = (), page_notes: dict[int, list[str]] | None = None,
    today: date | None = None,
) -> QualityReport:
    """Quality of one issue. `issue` is anything with the Issue attributes (ORM row or test stub).

    `pdf_available` is None when the caller did not check the source file; `page_notes` maps a source page
    to the parser's note codes for that page; `duplicates` come from `duplicate_matches`.
    """
    today = today or date.today()
    findings: list[Finding] = []
    locator = issue.source_locator if isinstance(issue.source_locator, dict) else {}
    notes = validator_notes(locator)
    explained = {EXPLAINED_EMPTY[n.code] for n in notes if n.code in EXPLAINED_EMPTY}

    def add(code, dimension, level, message, fields):
        findings.append(Finding(code, dimension, level, message, tuple(fields)))

    # Completeness: the same "missing information" definition as the report filter, plus the action column.
    if _blank(issue.mo_ta_van_de) or issue.mo_ta_van_de.strip() == MISSING_DESCRIPTION:
        add("missing_description", "completeness", VERIFY,
            "Chưa có mô tả vấn đề (cột bắt buộc); cần bổ sung từ PDF gốc trước khi xác nhận.", "E")
    for letter, field, label, code in (
        ("B", "du_an", "dự án", "missing_project"), ("C", "thoi_gian_ghi_nhan", "ngày ghi nhận", "missing_signed_date"),
        ("D", "vi_tri_pham_vi", "vị trí / phạm vi", "missing_location"),
        ("H", "phuong_an_xu_ly", "phương án xử lý", "missing_action"),
    ):
        if _blank(getattr(issue, field)) and letter not in explained:
            add(code, "completeness", ATTENTION, f"Chưa có {label}.", letter)
    if issue.stt is None:
        add("missing_stt", "completeness", ATTENTION, "Chưa có STT trong báo cáo.", "A")

    # Validity: values that cannot be right on their own.
    record, deadline = issue.thoi_gian_ghi_nhan, issue.han_xu_ly
    if record and (record > today or record.year < YEAR_MIN):
        add("implausible_record_date", "validity", VERIFY,
            f"Ngày ghi nhận {record:%d/%m/%Y} " + ("nằm trong tương lai." if record > today else "quá xa so với biên bản nghiệm thu."), "C")
    if deadline and not YEAR_MIN <= deadline.year <= today.year + 10:
        add("implausible_deadline", "validity", ATTENTION, f"Hạn xử lý {deadline:%d/%m/%Y} có năm bất thường.", "K")
    for letter, field, label in (("M", "chi_phi_xu_ly", "Chi phí xử lý"), ("P", "chi_phi_phat_sinh_5_nam", "Chi phí phát sinh 5 năm")):
        value = getattr(issue, field)
        if value is not None and value < 0:
            add(f"negative_{field}", "validity", VERIFY, f"{label} là số âm.", letter)

    # Consistency: two columns that disagree.
    if record and deadline and deadline < record:
        # An anomaly to verify, not proof of an error (an old backlog item can legitimately predate the minutes) and not
        # a verdict on "quá hạn": that flag is computed elsewhere from the deadline and the result column only.
        add("deadline_before_record", "consistency", ATTENTION,
            f"Hạn xử lý {deadline:%d/%m/%Y} sớm hơn ngày ghi nhận {record:%d/%m/%Y}: bất thường cần xác minh với PDF "
            "(có thể hợp lệ, ví dụ việc tồn đọng từ trước).", "CK")
    if (project_name and not _blank(issue.du_an) and not _same_project(issue.du_an, project_name)
            and not any(n.code == "project_differs_from_upload" for n in notes)):
        add("project_name_differs", "consistency", ATTENTION,
            "Tên dự án ở cột B khác tên dự án gắn với lượt tải.", "B")

    # Source traceability: can the BU land on the right place in the PDF?
    if pdf_available is False:
        add("pdf_unavailable", "traceability", VERIFY,
            "Không mở được tệp PDF nguồn của dòng này nên chưa đối chiếu được.", "E")
    page = locator.get("page")
    if type(page) is not int or page < 1:
        add("no_source_page", "traceability", VERIFY, "Dòng chưa có số trang nguồn nên không mở đúng trang PDF.", "E")
    elif not _valid_bbox(locator.get("bbox")):
        add("no_source_bbox", "traceability", ATTENTION,
            "Có trang nguồn nhưng chưa có vị trí để highlight; cần tự tìm dòng trên trang.", "E")

    # Low confidence: only measurable signals (Validator notes, parser OCR notes), never LLM-declared confidence.
    for note in notes:
        dimension, level = NOTE_LEVELS.get(note.code, UNKNOWN_NOTE)
        add(note.code, dimension, level, note.message, note.fields)
    ocr_source = any(note.code == "ocr_check_original" for note in notes)
    unverified = [note for note in notes if note.code in UNVERIFIED_NOTES]
    if ocr_source and unverified:
        fields = sorted({letter for note in unverified for letter in note.fields})
        add("ocr_unverified_values", "confidence", VERIFY,
            "Dữ liệu đọc bằng OCR và Validator không xác minh được giá trị với ô nguồn; có thể OCR đọc sai, "
            "cần đối chiếu PDF gốc.", fields)
    damaged = {letter: text_artifacts(getattr(issue, field)) for letter, field in OCR_TEXT_COLUMNS}
    damaged = {letter: kinds for letter, kinds in damaged.items() if kinds}
    if damaged:
        kinds = ", ".join(dict.fromkeys(kind for found in damaged.values() for kind in found))
        add("text_artifacts", "confidence", VERIFY,
            f"Văn bản có dấu hiệu bị lỗi ({kinds}); cần đối chiếu PDF gốc.", sorted(damaged))
    if type(page) is int and any(code in UNREADABLE_PAGE_CODES for code in (page_notes or {}).get(page, ())):
        add("page_region_unreadable", "confidence", VERIFY,
            f"Parser/OCR không đọc được một phần trang nguồn {page}; dữ liệu của dòng này có thể thiếu hoặc sai.", "DEH")

    findings.extend(_duplicate_findings(list(duplicates)))
    return QualityReport(status_of(findings), tuple(findings))


def load_pool(session: Session, project_id: UUID) -> list[PoolRow] | None:
    """Non-rejected issues of one project: the comparison set for duplicates; None above POOL_LIMIT."""
    rows = session.execute(
        select(Issue.id, Issue.stt, Issue.batch_id, UploadBatch.original_filename, Issue.review_status,
               Issue.mo_ta_van_de, Issue.vi_tri_pham_vi)
        .join(UploadBatch, UploadBatch.id == Issue.batch_id)
        .where(Issue.project_id == project_id, Issue.review_status != "rejected")
        .order_by(Issue.created_at.desc(), Issue.id).limit(POOL_LIMIT + 1)).all()
    return [PoolRow(*row) for row in rows] if len(rows) <= POOL_LIMIT else None


def parser_page_notes(session: Session, batch_id: UUID) -> dict[int, list[str]]:
    """Parser note codes per page, from the `parser_review` diagnostic the extraction stored."""
    notes: dict[int, list[str]] = {}
    for (result,) in session.execute(select(MappingRun.mapping_result).where(MappingRun.batch_id == batch_id)):
        if isinstance(result, dict) and result.get("diagnostic") == "parser_review":
            for page in result.get("pages") or []:
                codes = [n.get("code") for n in page.get("notes") or [] if isinstance(n, dict)]
                notes.setdefault(page.get("page"), []).extend(code for code in codes if code)
    return notes


def assess_review_issue(
    session: Session, issue, *, project_name: str | None = None, pdf_available: bool | None = None,
    today: date | None = None,
) -> QualityReport:
    """Quality of the issue on screen: loads the duplicate pool and the parser notes of its document."""
    pool = load_pool(session, issue.project_id)
    return assess_issue(
        issue, project_name=project_name, pdf_available=pdf_available,
        duplicates=duplicate_matches(issue, pool or []), page_notes=parser_page_notes(session, issue.batch_id), today=today)


@dataclass(frozen=True)
class IssueQuality:
    issue_id: UUID
    stt: int | None
    review_status: str
    report: QualityReport


@dataclass(frozen=True)
class DocumentFinding:
    code: str
    dimension: str
    level: str
    message: str


@dataclass(frozen=True)
class BatchQuality:
    batch_id: UUID
    issues: tuple[IssueQuality, ...]
    document_findings: tuple[DocumentFinding, ...] = ()
    duplicates_skipped: bool = False

    @property
    def counts(self) -> dict[str, int]:
        counts = {GOOD: 0, ATTENTION: 0, VERIFY: 0}
        for item in self.issues:
            counts[item.report.status] += 1
        return counts

    @property
    def by_dimension(self) -> dict[str, dict[str, int]]:
        """Per dimension: how many issues have at least one finding of each level."""
        table = {key: {ATTENTION: 0, VERIFY: 0} for key in DIMENSIONS}
        for item in self.issues:
            seen = {(f.dimension, f.level) for f in item.report.findings}
            for dimension, level in seen:
                table[dimension][level] += 1
        return table


def batch_quality(
    session: Session, batch_id: UUID, *, project_names: dict[UUID, str] | None = None,
    pdf_available: bool | None = None, today: date | None = None,
) -> BatchQuality:
    """Quality of every issue of a document plus document-level signals from the extraction diagnostics."""
    issues = list(session.scalars(select(Issue).where(Issue.batch_id == batch_id)
                                  .order_by(Issue.created_at, Issue.stt.asc().nulls_last(), Issue.id)))
    notes = parser_page_notes(session, batch_id)
    pools: dict[UUID, list[PoolRow] | None] = {}
    skipped = False
    results = []
    for issue in issues:
        if issue.project_id not in pools:
            pools[issue.project_id] = load_pool(session, issue.project_id)
            skipped = skipped or pools[issue.project_id] is None
        report = assess_issue(
            issue, project_name=(project_names or {}).get(issue.project_id), pdf_available=pdf_available,
            duplicates=duplicate_matches(issue, pools[issue.project_id] or []), page_notes=notes, today=today)
        results.append(IssueQuality(issue.id, issue.stt, issue.review_status, report))
    batch = session.get(UploadBatch, batch_id)
    return BatchQuality(batch_id, tuple(results),
                        tuple(_document_findings(session, batch_id, batch.status if batch else None, notes)), skipped)


def _document_findings(session: Session, batch_id: UUID, batch_status: str | None,
                       page_notes: dict[int, list[str]]) -> list[DocumentFinding]:
    findings = []
    unreadable = sorted(page for page, codes in page_notes.items()
                        if page and any(code in UNREADABLE_PAGE_CODES for code in codes))
    if unreadable:
        findings.append(DocumentFinding(
            "pages_unreadable", "confidence", VERIFY,
            "Parser/OCR không đọc được một phần các trang: " + ", ".join(map(str, unreadable)) + "."))
    runs = session.execute(select(MappingRun.status, MappingRun.mapping_result)
                           .where(MappingRun.batch_id == batch_id)
                           .order_by(MappingRun.created_at, MappingRun.id)).all()
    # A retry deletes the completed runs but keeps old failures, so only failures after the last plan count,
    # and only for a document whose final status is failed (a completed document had no failed chunk).
    last_plan = max((i for i, (_, result) in enumerate(runs)
                     if isinstance(result, dict) and result.get("diagnostic") == "progress_plan"), default=-1)
    failed = sum(1 for status, result in runs[last_plan + 1:]
                 if status == "failed" and isinstance(result, dict) and "chunk_index" in result)
    unreturned = sum(len(result.get("unreturned_source_rows") or []) for status, result in runs
                     if status == "completed" and isinstance(result, dict) and "chunk_index" in result)
    if failed and batch_status == "failed":
        findings.append(DocumentFinding(
            "chunks_failed", "completeness", VERIFY,
            f"{failed} nhóm dòng chưa được AI trích xuất thành công nên tài liệu có thể thiếu dòng."))
    if unreturned:
        findings.append(DocumentFinding(
            "rows_not_returned", "completeness", ATTENTION,
            f"{unreturned} dòng nguồn có STT và mô tả nhưng AI không trả về; hãy đối chiếu số dòng với PDF gốc."))
    return findings
