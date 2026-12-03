"""Data Consistency Check: rule-based, read-only detection of values that do not fit together (BRD v2.2 §3.6 columns H, K, L, M, N, O, P).

It runs on the valid, BU-confirmed set and never changes data. Each finding is a *question for the BU*, not a conclusion:

- A phrase in the description (E) or the proposed solution (H) that talks about a result or a cost does not make that result or cost a
  fact. The check never fills N, M or P, never decides an issue is finished, and never turns an estimate into a recorded cost.
- The text rules look for common Vietnamese wordings and nothing else. They cannot read meaning, so "no finding" is not "no problem":
  the limits are listed in `LIMITS` and shown on the screen next to the results.

Every finding carries a rule id, the issue id, the lettered columns involved, the evidence (a quote or the values compared), what to
verify and what to ask for. Rules are plain functions over `IssueFacts`, so each one is tested without a database.
"""
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date
from uuid import UUID

from sqlalchemy.orm import Session

from repositories import dashboard_repository as repo
from repositories.dashboard_repository import DashFilters, IssueFacts

YEAR_MIN, YEAR_MAX = date(2000, 1, 1), date(2100, 12, 31)
SIMILAR_AT = 0.9           # word-set Jaccard of two descriptions of the same project
MIN_WORDS = 4
POOL_LIMIT = 1500          # descriptions compared per project; above it the similarity rule is skipped and says so
SNIPPET = 70               # characters of context kept on each side of a matched phrase

LIMITS = (
    "Các quy tắc chỉ nhận diện những cách diễn đạt tiếng Việt thường gặp trong cột E, H, N, O; không đọc hiểu nghĩa của văn bản.",
    "Không có phát hiện không có nghĩa là dữ liệu đúng; có phát hiện cũng chưa phải là dữ liệu sai, chỉ là điểm BU nên đối chiếu với PDF.",
    "Số tiền hoặc kết quả nhắc trong mô tả không bao giờ được hệ thống tự điền vào M, N hoặc P.",
    "Chưa có danh mục chuẩn của hạng mục (F) và mảng việc (G) trong hệ thống nên chưa kiểm được giá trị phân loại theo danh mục.",
)


@dataclass(frozen=True)
class Rule:
    id: str
    group: str                 # result | cost | deadline | project | classification | duplicate
    columns: str               # letters involved
    title: str
    to_verify: str             # what the BU should check
    action: str                # what to ask for


RULES: dict[str, Rule] = {rule.id: rule for rule in (
    Rule("HN-01", "result", "HN", "Mô tả có nêu kết quả thực hiện nhưng N còn trống",
         "Cột H hoặc E có câu nói việc đã được làm, trong khi cột Kết quả xử lý (N) chưa ghi.",
         "BU đối chiếu PDF: nếu đó là kết quả thực tế thì ghi vào N; nếu chỉ là mô tả phương án thì giữ nguyên."),
    Rule("HN-02", "result", "KLN", "N ghi nội dung dự kiến hoặc kế hoạch",
         "Cột N có cách diễn đạt về việc sẽ làm hoặc đang chờ, chưa rõ kết quả thực tế; vì N có nội dung nên cột L không cảnh báo quá hạn.",
         "BU xác nhận N là kết quả đã xảy ra. Nếu chỉ là kế hoạch, sửa N cho đúng hoặc điều chỉnh L kèm lý do."),
    Rule("HN-03", "result", "N", "N có nội dung nhưng không đủ rõ để hiểu kết quả",
         "Cột N chỉ có ký hiệu hoặc từ quá ngắn nên không xác định được kết quả xử lý.",
         "BU bổ sung kết quả xử lý cụ thể."),
    Rule("HM-01", "cost", "EHMP", "Mô tả có nhắc số tiền nhưng chi phí xử lý (M) chưa ghi",
         "Cột E, H hoặc N có số tiền, trong khi M còn trống. Số tiền đó có thể là dự kiến, đã chi hoặc thuộc P; hệ thống không tự xác định.",
         "BU đối chiếu PDF để xác định đây là chi phí dự kiến hay đã ghi nhận, rồi nhập vào M hoặc P nếu phù hợp."),
    Rule("HM-02", "cost", "OP", "Cột O có nhắc số tiền nhưng chi phí phát sinh 5 năm (P) chưa ghi",
         "Cột O (vấn đề phát sinh) có số tiền, trong khi P còn trống.",
         "BU đối chiếu PDF để xác định số tiền có thuộc chi phí phát sinh 5 năm không."),
    Rule("KL-01", "deadline", "KLN", "Cảnh báo quá hạn (L) đã được BU điều chỉnh",
         "L không còn là kết quả của quy tắc K và N mà do BU quyết định kèm lý do.",
         "Người rà soát đọc lý do và đối chiếu căn cứ trong PDF trước khi dùng con số quá hạn."),
    Rule("KL-02", "deadline", "CK", "Hạn xử lý (K) nằm trước ngày ghi nhận (C)",
         "K sớm hơn C nên có thể gõ hoặc đọc sai một trong hai ngày; cột L tính theo K đang lưu.",
         "BU đối chiếu hai ngày với PDF. Không tự sửa."),
    Rule("KL-03", "deadline", "KL", "Hạn xử lý (K) ngoài khoảng năm hợp lý",
         "K có năm ngoài 2000–2100 nên khả năng cao là lỗi nhập hoặc đọc; cột L tính theo K đang lưu.",
         "BU đối chiếu ngày với PDF và sửa K nếu sai."),
    Rule("PR-01", "project", "B", "Dự án của lỗi khác dự án chọn khi tải PDF",
         "Dự án gắn với lỗi khác dự án của lượt tải mà không có ghi nhận BU đã đổi.",
         "BU xác nhận dự án đúng cho lỗi này."),
    Rule("PR-02", "project", "B", "Tên dự án ghi ở cột B không khớp dự án đã liên kết",
         "Báo cáo hiển thị tên ở cột B còn thống kê theo dự án đã liên kết nên hai nơi có thể ra hai dự án khác nhau.",
         "BU chọn lại dự án ở màn Duyệt dữ liệu."),
    Rule("PR-03", "project", "BDE", "Nội dung lỗi nhắc tên một dự án khác",
         "Cột D hoặc E có tên đầy đủ của dự án khác dự án đang gắn với lỗi.",
         "BU xác nhận lỗi thuộc đúng dự án."),
    Rule("FG-01", "classification", "G", "Mảng việc (G) đọc từ PDF cũ, chưa BU rà soát",
         "Giá trị G do bộ đọc PDF cũ tạo ra và chưa được BU sửa hoặc xác nhận nên không được coi là phân loại.",
         "BU rà soát và nhập lại G nếu cần."),
    Rule("FG-02", "classification", "FG", "Giá trị phân loại có dạng bất thường",
         "F hoặc G rất dài hoặc không có chữ, thường là văn bản đọc nhầm vào ô phân loại.",
         "BU kiểm tra lại F và G."),
    Rule("DU-01", "duplicate", "E", "Hai lỗi cùng dự án có mô tả gần như giống nhau",
         "Hai lỗi chưa bị coi là trùng (khác STT, vị trí hoặc ngày) nhưng mô tả gần như trùng từ ngữ.",
         "BU xem đây là hai lỗi khác nhau hay cùng một lỗi nhập hai lần."),
)}

GROUPS = {"result": "Kết quả xử lý (H, N)", "cost": "Chi phí (E, H, M, O, P)", "deadline": "Hạn xử lý và cảnh báo (K, L)",
          "project": "Dự án (B)", "classification": "Phân loại (F, G)", "duplicate": "Nội dung gần giống"}

_AMOUNT = re.compile(r"\d[\d.,]*\s*(?:triệu|tr\b|tỷ|tỉ|nghìn|ngàn|k\b|đồng|vnđ|vnd|đ\b)", re.IGNORECASE)
_PLANNED = re.compile(r"dự kiến|khoảng|ước tính|dự toán|ước\b|tạm tính|đề xuất", re.IGNORECASE)
_SPENT = re.compile(r"đã (?:chi|thanh toán|trả|hết)|thực chi|quyết toán", re.IGNORECASE)
_DONE = re.compile(r"kết quả (?:thực hiện|xử lý)\s*:|đã (?:thay|sửa|khắc phục|hoàn thành|xử lý|lắp|nghiệm thu|bàn giao|thực hiện)\b", re.IGNORECASE)
_PLAN_ONLY = re.compile(r"\b(?:sẽ|dự kiến|kế hoạch|đang (?:triển khai|thực hiện|xử lý|chờ)|chờ|sắp|cần)\b", re.IGNORECASE)
_WORDS = re.compile(r"\w+", re.UNICODE)
_LETTERS = re.compile(r"[^\W\d_]{3,}")


@dataclass(frozen=True)
class Check:
    rule_id: str
    issue_id: UUID
    project_id: UUID
    stt: int | None
    filename: str
    fields: str                # letters involved
    evidence: str              # the quote or the values compared, as found

    @property
    def rule(self) -> Rule:
        return RULES[self.rule_id]


def _blank(value) -> bool:
    return value is None or not str(value).strip()


def _snippet(text: str, start: int, end: int) -> str:
    lo, hi = max(0, start - SNIPPET), min(len(text), end + SNIPPET)
    return ("…" if lo else "") + " ".join(text[lo:hi].split()) + ("…" if hi < len(text) else "")


def _norm(text: str | None) -> str:
    return " ".join((text or "").split()).casefold()


def _same_project(written: str, linked: str) -> bool:
    """The text of column B and the linked project name agree when one contains the other ("Bệnh viện Sample Hospital Miền Nam" names the project
    "Sample Hospital Miền Nam"); otherwise they name different places."""
    a, b = _norm(written), _norm(linked)
    return bool(a) and bool(b) and (a in b or b in a)


def _amount_nature(window: str) -> str:
    if _SPENT.search(window):
        return "có vẻ là số đã chi"
    if _PLANNED.search(window):
        return "có vẻ là số dự kiến"
    return "chưa rõ dự kiến hay đã chi"


def check_issue(facts: IssueFacts) -> list[Check]:
    """All text and value rules for one issue (the similarity rule needs the other issues: `similar_pairs`)."""
    out: list[Check] = []

    def add(rule_id: str, evidence: str, fields: str | None = None) -> None:
        out.append(Check(rule_id, facts.issue_id, facts.project_id, facts.stt, facts.filename, fields or RULES[rule_id].columns, evidence))

    # --- H / E and N
    if _blank(facts.result):
        for letter, text in (("H", facts.plan), ("E", facts.description)):
            if text and (match := _DONE.search(text)):
                add("HN-01", f"Cột {letter}: “{_snippet(text, match.start(), match.end())}” · cột N: trống", f"{letter}N")
                break
    else:
        result = facts.result.strip()
        if not _LETTERS.search(result):
            add("HN-03", f"Cột N: “{result[:80]}”")
        elif _PLAN_ONLY.search(result) and not _DONE.search(result):
            match = _PLAN_ONLY.search(result)
            add("HN-02", f"Cột N: “{_snippet(result, match.start(), match.end())}”" + (
                f" · K {facts.deadline:%d/%m/%Y} đã qua nhưng L không cảnh báo vì N có nội dung" if facts.deadline and facts.deadline < date.today() else ""))
    # --- cost mentions
    if facts.cost_m is None or facts.cost_m < 0:
        for letter, text in (("E", facts.description), ("H", facts.plan), ("N", facts.result)):
            if text and (match := _AMOUNT.search(text)):
                window = text[max(0, match.start() - 40):match.end() + 25]
                add("HM-01", f"Cột {letter}: “{_snippet(text, match.start(), match.end())}” ({_amount_nature(window)}) · cột M: "
                             + ("trống" if facts.cost_m is None else "giá trị âm, không dùng"), f"{letter}M")
                break
    if facts.cost_p is None or facts.cost_p < 0:
        if facts.problem and (match := _AMOUNT.search(facts.problem)):
            add("HM-02", f"Cột O: “{_snippet(facts.problem, match.start(), match.end())}” · cột P: trống")
    # --- K and L
    if facts.override:
        verdict = lambda value: "có quá hạn" if value else "không quá hạn"
        add("KL-01", f"Quy tắc cho: {verdict(facts.override.get('system'))} · BU đặt: {verdict(facts.override.get('override'))} · "
                     f"Lý do: {facts.override.get('reason') or '(không ghi)'}")
    if facts.deadline:
        if facts.record_date and facts.deadline < facts.record_date:
            add("KL-02", f"K {facts.deadline:%d/%m/%Y} sớm hơn C {facts.record_date:%d/%m/%Y}")
        if not YEAR_MIN <= facts.deadline <= YEAR_MAX:
            add("KL-03", f"K {facts.deadline:%d/%m/%Y}")
    # --- project
    if facts.upload_project_id and facts.upload_project_id != facts.project_id and not facts.project_changed_by_bu:
        add("PR-01", f"Dự án gắn với lỗi: {facts.project_name} · lượt tải chọn dự án khác, không có ghi nhận BU đổi")
    if facts.stored_project_text and not _same_project(facts.stored_project_text, facts.project_name):
        add("PR-02", f"Cột B ghi “{facts.stored_project_text}” · dự án đã liên kết: {facts.project_name}")
    named = next(((other, letter, text) for other in facts.other_projects if len(other) >= 6
                  for letter, text in (("D", facts.location), ("E", facts.description)) if text and _norm(other) in _norm(text)), None)
    if named:
        other, letter, _ = named
        add("PR-03", f"Cột {letter} nhắc “{other}” · dự án đã liên kết: {facts.project_name}", f"{letter}B")
    # --- classification
    if facts.legacy_g:
        add("FG-01", f"G: “{(facts.work_area or '')[:60]}”")
    for letter, value in (("F", facts.category), ("G", facts.work_area)):
        if not _blank(value) and not (letter == "G" and facts.legacy_g) and (len(value.strip()) > 80 or not _LETTERS.search(value)):
            add("FG-02", f"Cột {letter}: “{value.strip()[:60]}{'…' if len(value.strip()) > 60 else ''}”", letter)
    return out


def similar_pairs(facts: list[IssueFacts]) -> tuple[list[Check], list[str]]:
    """DU-01: two issues of one project whose descriptions share ≥ 90% of their words but are not the same row. Returns the checks (one per
    issue of a pair) and notes about projects too large to compare."""
    by_project: dict[UUID, list[tuple[IssueFacts, frozenset[str]]]] = defaultdict(list)
    for item in facts:
        words = frozenset(_WORDS.findall(item.description.casefold()))
        if len(words) >= MIN_WORDS:
            by_project[item.project_id].append((item, words))
    checks, notes = [], []
    for pool in by_project.values():
        if len(pool) > POOL_LIMIT:
            notes.append(f"Dự án {pool[0][0].project_name}: {len(pool):,} lỗi, vượt giới hạn so sánh {POOL_LIMIT:,}; bỏ qua kiểm tra mô tả gần giống.")
            continue
        for i, (a, wa) in enumerate(pool):
            for b, wb in pool[i + 1:]:
                if len(wa & wb) / len(wa | wb) >= SIMILAR_AT:
                    for me, other in ((a, b), (b, a)):
                        checks.append(Check("DU-01", me.issue_id, me.project_id, me.stt, me.filename, "E",
                                            f"Giống lỗi STT {other.stt if other.stt is not None else '—'} của tài liệu {other.filename}"))
    return checks, notes


@dataclass(frozen=True)
class Consistency:
    examined: int
    checks: tuple[Check, ...]
    notes: tuple[str, ...] = ()
    limits: tuple[str, ...] = LIMITS

    @property
    def flagged_issue_ids(self) -> tuple[UUID, ...]:
        return tuple(dict.fromkeys(check.issue_id for check in self.checks))

    @property
    def flagged(self) -> int:
        return len(self.flagged_issue_ids)

    def by_rule(self) -> dict[str, int]:
        """Issues per rule, only rules that occurred, in registry order."""
        counts = Counter(rule_id for rule_id, _ in {(c.rule_id, c.issue_id) for c in self.checks})
        return {rule_id: counts[rule_id] for rule_id in RULES if counts.get(rule_id)}

    def issue_ids(self, *rule_ids: str, group: str | None = None) -> tuple[UUID, ...]:
        wanted = set(rule_ids) | {r for r, rule in RULES.items() if group and rule.group == group}
        return tuple(dict.fromkeys(c.issue_id for c in self.checks if c.rule_id in wanted))

    def for_issue(self, issue_id: UUID) -> list[Check]:
        return [c for c in self.checks if c.issue_id == issue_id]

    def by_project(self) -> dict[UUID, int]:
        """Distinct flagged issues per project."""
        return dict(Counter(project for project, _ in {(c.project_id, c.issue_id) for c in self.checks}))


def run(session: Session, f: DashFilters) -> Consistency:
    facts = repo.consistency_facts(session, f)
    checks = [check for item in facts for check in check_issue(item)]
    pairs, notes = similar_pairs(facts)
    return Consistency(len(facts), tuple(checks + pairs), tuple(notes))
