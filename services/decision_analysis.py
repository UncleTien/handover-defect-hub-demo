"""Decision Analysis: turns the validated, checked and aggregated data into things a reviewer can act on (BRD v2.2 steps 6–8).

The reader is the person who reviews and signs off the acceptance report. For each thing worth their attention a `Finding` says what the
data shows (with the numbers), which issues and projects it concerns, why it matters, what to ask the BU for, what the data cannot say and
the rule that produced it. Everything is a fixed rule over database counts: no model writes any sentence, no cause or severity of an
acceptance defect is claimed, no project is ranked "good" or "bad", and nothing here signs a report off.

A finding exists only when there is evidence for it; the dashboard shows nothing for a category with none. `readiness()` summarises how
far the data can support conclusions, using plain descriptive labels (never "ready to sign off").
"""
from dataclasses import dataclass
from uuid import UUID

from services.consistency import RULES, Consistency
from services.team_data import ReportLink
from services.text_format import money_short, with_share

CATEGORIES = {
    "result": "Cần xác minh kết quả xử lý",
    "cost": "Cần bổ sung chi phí",
    "consistency": "Cần kiểm tra dữ liệu không nhất quán",
    "classification": "Cần bổ sung phân loại F/G",
    "project_review": "Dự án cần rà soát thêm",
}
MAX_FINDINGS = len(CATEGORIES)
READINESS_VERIFY = "Có dữ liệu cần xác minh"
READINESS_INCOMPLETE = "Có trường thông tin chưa đầy đủ"
READINESS_CLEAR = "Không phát hiện vấn đề theo các quy tắc đã kiểm tra"
READINESS_NOTE = ("Các nhãn này chỉ mô tả kết quả của những quy tắc đã chạy. Không có nhãn nào bảo đảm dữ liệu hoàn toàn chính xác "
                  "và hệ thống không tự chốt báo cáo; việc chốt thuộc người có thẩm quyền (BRD bước 8).")


@dataclass(frozen=True)
class Finding:
    finding_id: str
    category: str
    title: str
    description: str                    # what the data shows, with figures
    evidence: str                       # the counts the description rests on, to check
    affected_issue_ids: tuple[UUID, ...]
    affected_project_ids: tuple[UUID, ...]
    business_implication: str           # what this does and does not allow to conclude
    recommended_action: str             # what to ask for
    data_limitations: str               # what the data cannot say
    calculation_rule: str               # how the finding was produced
    links: tuple[tuple[str, ReportLink], ...] = ()


@dataclass(frozen=True)
class ProjectAttention:
    """One project's row of the comparison: counts with their own denominators, never a score or a rank."""
    project_id: UUID
    name: str                           # stored name; the screen applies the display alias
    issues: int
    with_deadline: int
    overdue: int
    adjusted: int                       # of those counted in `overdue`, how many are the BU's adjustment of L
    flagged: int                        # issues with at least one consistency finding
    cost_issues: int                    # issues with a usable M
    cost_total: object
    with_category: int
    with_work_area: int
    unclassified: int
    actions: tuple[str, ...]
    overdue_ids: tuple[UUID, ...]
    flagged_ids: tuple[UUID, ...]
    attention_ids: tuple[UUID, ...]     # overdue or flagged, each issue once

    @property
    def overdue_share(self) -> float | None:
        return self.overdue / self.with_deadline if self.with_deadline else None

    @property
    def cost_missing(self) -> int:
        return self.issues - self.cost_issues


@dataclass(frozen=True)
class Readiness:
    label: str
    level: str                          # verify | incomplete | clear
    summary: str
    reasons: tuple[str, ...]
    can_conclude: tuple[str, ...]
    cannot_conclude: tuple[str, ...]
    note: str = READINESS_NOTE


def _projects(project_of: dict[UUID, UUID], issue_ids) -> tuple[UUID, ...]:
    return tuple(dict.fromkeys(project_of[i] for i in issue_ids if i in project_of))


def _union(*groups) -> tuple[UUID, ...]:
    return tuple(dict.fromkeys(i for group in groups for i in group))


def project_attention(board, ids: dict, project_of: dict[UUID, UUID]) -> list[ProjectAttention]:
    """Per project, in the order of `board.projects` (most issues first). Needs `board.projects`, `.coverage_by_project`, `.consistency`."""
    out = []
    flagged_by_project: dict[UUID, list[UUID]] = {}
    for issue_id in board.consistency.flagged_issue_ids:
        if issue_id in project_of:
            flagged_by_project.setdefault(project_of[issue_id], []).append(issue_id)
    overdue_by_project: dict[UUID, list[UUID]] = {}
    for issue_id in ids["overdue"]:
        overdue_by_project.setdefault(project_of[issue_id], []).append(issue_id)
    unclassified: dict[UUID, int] = {}
    for issue_id in ids["unclassified"]:
        unclassified[project_of[issue_id]] = unclassified.get(project_of[issue_id], 0) + 1
    for row in board.projects:
        cover = board.coverage_by_project.get(row.project_id)
        overdue_ids = tuple(overdue_by_project.get(row.project_id, ()))
        flagged_ids = tuple(flagged_by_project.get(row.project_id, ()))
        missing_class = unclassified.get(row.project_id, 0)
        actions = []
        if overdue_ids:
            actions.append(f"Cập nhật kết quả của {len(overdue_ids):,} lỗi quá hạn")
        if flagged_ids:
            actions.append(f"Xác minh {len(flagged_ids):,} lỗi chưa nhất quán")
        if row.issues - row.cost_m.usable:
            actions.append(f"Bổ sung chi phí cho {row.issues - row.cost_m.usable:,} lỗi")
        if missing_class:
            actions.append(f"Bổ sung phân loại cho {missing_class:,} lỗi")
        out.append(ProjectAttention(
            row.project_id, row.name, row.issues, row.with_deadline, row.overdue, row.adjusted, len(flagged_ids), row.cost_m.usable,
            row.cost_m.total, cover.with_category if cover else 0, cover.with_work_area if cover else 0, missing_class,
            tuple(actions[:2]) or ("Không phát hiện việc cần bổ sung theo các quy tắc đã kiểm tra",),
            overdue_ids, flagged_ids, _union(overdue_ids, flagged_ids)))
    return out


def analyse(board, ids: dict, project_of: dict[UUID, UUID], name) -> list[Finding]:
    """The findings of one run, in a fixed reading order (not a severity order); a category without evidence is left out.
    `name` maps a stored project name to the name shown on screen."""
    n = board.scope.valid
    if not n:
        return []
    cons: Consistency = board.consistency
    by_rule = cons.by_rule()
    out: list[Finding] = []

    def count(*rule_ids, group=None) -> int:
        return len(cons.issue_ids(*rule_ids, group=group))

    # 1. result of the processing --------------------------------------------------------------------------------------------------
    result_ids = _union(ids["overdue"], cons.issue_ids("HN-01", "HN-02", "HN-03", "KL-01"))
    if result_ids:
        parts, evidence = [], []
        if ids["overdue"]:
            share = with_share(board.overdue_total, board.overdue_with_deadline)
            parts.append(f"{share} lỗi có hạn xử lý đã qua mà cột Kết quả xử lý (N) chưa ghi nhận"
                         + (f" (theo quy tắc là {board.overdue_rule_total:,} lỗi; BU điều chỉnh cột L ở {board.adjusted_total:,} lỗi)"
                            if board.adjusted_total else ""))
            evidence.append(f"quá hạn {board.overdue_total}/{board.overdue_with_deadline} lỗi có K")
        for rule_id, text in (("HN-01", "lỗi có mô tả nêu việc đã làm nhưng N còn trống"), ("HN-02", "lỗi có N ghi kế hoạch hoặc dự kiến"),
                              ("HN-03", "lỗi có N không đủ rõ"), ("KL-01", "lỗi có cột L do BU điều chỉnh")):
            if by_rule.get(rule_id):
                parts.append(f"{by_rule[rule_id]:,} {text}")
                evidence.append(f"{rule_id}: {by_rule[rule_id]}")
        projects = board.attention
        top = max((p for p in projects if p.overdue), key=lambda p: (p.overdue, p.issues, p.name), default=None)
        links = []
        if top:
            links.append((f"Xem {top.overdue:,} lỗi quá hạn của {name(top.name)}",
                          ReportLink(top.overdue_ids, f"Quá hạn · {name(top.name)}", (top.project_id,))))
        if len(result_ids) > (top.overdue if top else 0):
            links.append((f"Xem cả {len(result_ids):,} lỗi cần xác minh kết quả", ReportLink(result_ids, "Lỗi cần xác minh kết quả xử lý")))
        no_deadline = n - board.overdue_with_deadline
        out.append(Finding(
            "DA-RESULT", "result", CATEGORIES["result"], "; ".join(parts) + ".", "; ".join(evidence),
            result_ids, _projects(project_of, result_ids),
            "Chưa đủ căn cứ để kết luận tình trạng khắc phục thực tế của các lỗi này.",
            "Yêu cầu BU đối chiếu PDF, ghi kết quả thực tế vào cột N hoặc xác nhận lại cảnh báo quá hạn.",
            f"N có nội dung chưa chắc là kết quả thực tế. {no_deadline:,} lỗi chưa có hạn xử lý (K) nên không được xét quá hạn." if no_deadline
            else "N có nội dung chưa chắc là kết quả thực tế.",
            f"Quá hạn = K trước ngày {board.today:%d/%m/%Y} và N trống (BRD §3.6 cột L), hoặc điều chỉnh của BU còn áp dụng; "
            "HN-01/02/03 và KL-01 là quy tắc nhất quán (services/consistency.py).", tuple(links)))

    # 2. cost -------------------------------------------------------------------------------------------------------------------------
    c = board.costs
    mention_ids = cons.issue_ids("HM-01", "HM-02")
    if c.m_issues < n or mention_ids:
        none_m = [name(p.name) for p in board.projects if p.cost_m.usable == 0]
        desc = (f"Chi phí xử lý (M) mới có ở {with_share(c.m_issues, n)} lỗi" + (f"; chi phí phát sinh 5 năm (P) có ở {c.p_issues:,}/{n:,} lỗi" if c.p_issues < n else "")
                + (f". Tổng đã ghi nhận: {money_short(c.m_total)}." if c.m_issues else ". Chưa có chi phí xử lý nào được ghi nhận."))
        if by_rule.get("HM-01") or by_rule.get("HM-02"):
            desc += f" {len(mention_ids):,} lỗi có mô tả nhắc số tiền nhưng ô chi phí tương ứng chưa ghi."
        affected = _union(ids["no_cost_m"], mention_ids)
        out.append(Finding(
            "DA-COST", "cost", CATEGORIES["cost"], desc,
            f"M: {c.m_issues}/{n} lỗi; P: {c.p_issues}/{n} lỗi; nhắc số tiền chưa ghi: {len(mention_ids)}"
            + (f"; dự án chưa có M nào: {', '.join(none_m)}" if none_m else ""),
            affected, _projects(project_of, affected),
            "Tổng này chỉ gồm các lỗi đã có giá trị, không phải tổng chi phí của toàn bộ lỗi." if c.m_issues
            else "Chưa có số liệu để nói về chi phí; ô trống không có nghĩa là chi phí bằng 0.",
            "Yêu cầu BU bổ sung chi phí nếu biên bản có ghi, và xác định số tiền nhắc trong mô tả là dự kiến hay đã chi.",
            "Hệ thống không chuyển số tiền trong mô tả thành chi phí. 0 khác với trống; giá trị âm bị loại"
            + (f" ({c.m_invalid} ở M, {c.p_invalid} ở P)." if c.m_invalid or c.p_invalid else "."),
            "Độ bao phủ = số lỗi hợp lệ có M (hoặc P) ≥ 0 trên số lỗi hợp lệ; HM-01/02 dò số tiền trong E, H, N, O khi ô chi phí trống.",
            ((f"Xem {len(affected):,} lỗi chưa đủ thông tin chi phí", ReportLink(affected, "Lỗi chưa đủ thông tin chi phí")),)))

    # 3. consistency not already counted above -------------------------------------------------------------------------------------
    other_rules = [r for r in by_rule if r not in {"HN-01", "HN-02", "HN-03", "KL-01", "HM-01", "HM-02", "FG-01"}]
    other_ids = cons.issue_ids(*other_rules)
    if other_ids:
        parts = [f"{by_rule[r]:,} lỗi: {RULES[r].title[0].lower()}{RULES[r].title[1:]}" for r in other_rules]
        out.append(Finding(
            "DA-CONSISTENCY", "consistency", CATEGORIES["consistency"], "; ".join(parts) + ".",
            "; ".join(f"{r}: {by_rule[r]}" for r in other_rules), other_ids, _projects(project_of, other_ids),
            "Đây là điểm BU nên đối chiếu với PDF; chưa phải kết luận dữ liệu sai.",
            "Yêu cầu BU đối chiếu từng lỗi với PDF nguồn và chỉnh khi cần.",
            "Quy tắc chỉ dò dấu hiệu rõ ràng; hệ thống không tự sửa dữ liệu BU đã xác nhận.",
            "Quy tắc KL-02/03 (ngày), PR-01/02/03 (dự án), FG-02 (giá trị phân loại), DU-01 (mô tả gần giống): services/consistency.py.",
            ((f"Xem {len(other_ids):,} lỗi cần kiểm tra", ReportLink(other_ids, "Lỗi có dữ liệu cần kiểm tra")),)))

    # 4. classification ---------------------------------------------------------------------------------------------------------------
    cat, work = board.category, board.work_area
    if cat.classified < n or work.classified < n or by_rule.get("FG-01"):
        affected = _union(ids["unclassified"], cons.issue_ids("FG-01"))
        extra = f" {by_rule['FG-01']:,} lỗi có mảng việc đọc từ PDF cũ chưa được BU rà soát nên không tính là đã phân loại." if by_rule.get("FG-01") else ""
        out.append(Finding(
            "DA-CLASS", "classification", CATEGORIES["classification"],
            f"Hạng mục (F) có ở {with_share(cat.classified, n)} lỗi; mảng việc (G) có ở {with_share(work.classified, n)} lỗi.{extra}",
            f"F: {cat.classified}/{n}; G: {work.classified}/{n}", affected, _projects(project_of, affected),
            "Cơ cấu theo F/G chỉ mô tả các lỗi đã được phân loại, chưa đại diện cho toàn bộ lỗi.",
            "Yêu cầu BU bổ sung phân loại nếu có căn cứ; hệ thống không tự phân loại.",
            "Chưa có danh mục chuẩn của F và G trong hệ thống nên chưa kiểm được giá trị theo danh mục.",
            "Đã phân loại = F (hoặc G) không trống; G đọc từ PDF cũ chưa BU rà soát không tính.",
            ((f"Xem {len(affected):,} lỗi chưa phân loại đủ", ReportLink(affected, "Lỗi chưa phân loại đủ")),)))

    # 5. project to look at more ---------------------------------------------------------------------------------------------------
    if len(board.attention) > 1:
        top = max(board.attention, key=lambda p: (len(p.attention_ids), p.issues, p.name))
        if top.attention_ids:
            with_items = sum(1 for p in board.attention if p.attention_ids)
            out.append(Finding(
                "DA-PROJECT", "project_review", CATEGORIES["project_review"],
                f"{name(top.name)} có {with_share(len(top.attention_ids), top.issues)} lỗi cần BU xác minh (quá hạn chưa có kết quả hoặc dữ liệu chưa nhất quán); "
                f"{with_items}/{len(board.attention)} dự án có ít nhất một lỗi như vậy.",
                f"{len(top.attention_ids)}/{top.issues} lỗi của dự án; quá hạn {len(top.overdue_ids)}, nhất quán {len(top.flagged_ids)}",
                top.attention_ids, (top.project_id,),
                "Đây là số việc BU còn phải xác minh theo các quy tắc đã chạy, chưa chuẩn hóa theo quy mô dự án và không dùng để xếp hạng chất lượng dự án.",
                "Rà soát danh sách lỗi của dự án này cùng BU phụ trách trước.",
                "Thiếu dữ liệu về quy mô, mức độ nghiêm trọng và điều kiện nghiệm thu nên không so sánh được chất lượng giữa các dự án.",
                "Lỗi hợp lệ có cảnh báo quá hạn hoặc có phát hiện nhất quán (mỗi lỗi một lần) trên số lỗi hợp lệ của dự án.",
                ((f"Xem {len(top.attention_ids):,} lỗi của {name(top.name)}", ReportLink(top.attention_ids, f"Cần xác minh · {name(top.name)}", (top.project_id,))),)))
    return out[:MAX_FINDINGS]


def readiness(board, findings: list[Finding]) -> Readiness:
    """How far the data supports conclusions about results and cost. Descriptive only: see the module docstring."""
    n = board.scope.valid
    cons, c = board.consistency, board.costs
    cov = {item.letter: item for item in board.coverage}
    reasons, cannot = [], []
    verify = bool(board.overdue_total or board.adjusted_total or cons.flagged)
    if board.overdue_total:
        reasons.append(f"{board.overdue_total:,} lỗi có cảnh báo quá hạn chưa có kết quả xử lý")
        cannot.append(f"Tình trạng khắc phục của {board.overdue_total:,} lỗi đã quá hạn (cột N chưa ghi).")
    if cons.flagged:
        reasons.append(f"{cons.flagged:,} lỗi có điểm cần BU đối chiếu")
    incomplete = []
    if c.m_issues < n:
        incomplete.append("chi phí xử lý (M)")
        cannot.append(f"Tổng chi phí xử lý của toàn bộ lỗi (M có ở {with_share(c.m_issues, n)} lỗi).")
    if c.p_issues < n:
        incomplete.append("chi phí phát sinh 5 năm (P)")
        cannot.append(f"Chi phí phát sinh 5 năm của toàn bộ lỗi (P có ở {with_share(c.p_issues, n)} lỗi).")
    if cov["K"].missing:
        incomplete.append("hạn xử lý (K)")
        cannot.append(f"Cảnh báo quá hạn của {cov['K'].missing:,} lỗi chưa có hạn xử lý.")
    if board.category.classified < n or board.work_area.classified < n:
        incomplete.append("phân loại (F/G)")
        cannot.append("Cơ cấu đầy đủ theo hạng mục và mảng việc (còn lỗi chưa phân loại).")
    if cov["C"].missing:
        incomplete.append("ngày ghi nhận (C)")
        cannot.append(f"Phân bố theo thời gian của {cov['C'].missing:,} lỗi chưa có ngày ghi nhận.")
    if not board.enough_months and board.months:
        cannot.append(f"Xu hướng theo thời gian (chỉ có {board.month_count} tháng có dữ liệu).")
    if incomplete:
        reasons.append("chưa đầy đủ: " + ", ".join(incomplete))
    level = "verify" if verify else "incomplete" if incomplete else "clear"
    label = {"verify": READINESS_VERIFY, "incomplete": READINESS_INCOMPLETE, "clear": READINESS_CLEAR}[level]
    summary = {
        "verify": "Dữ liệu còn điểm cần xác minh trước khi dùng để kết luận về kết quả xử lý và chi phí: " + "; ".join(reasons) + ".",
        "incomplete": "Dữ liệu chưa đầy đủ ở một số trường: " + "; ".join(reasons) + ". Các kết luận cần ghi rõ phạm vi lỗi có dữ liệu.",
        "clear": "Các quy tắc kiểm tra hiện có không phát hiện vấn đề trong tập dữ liệu hợp lệ này.",
    }[level]
    can = [f"Số lỗi đã được BU xác nhận và hợp lệ: {n:,}" + (f" (đã loại {board.validation.examined - n:,} bản ghi không đạt kiểm tra)" if board.validation.examined > n else "") + ".",
           "Phân bố số lỗi theo dự án."]
    if not cov["C"].missing and board.enough_months:
        can.append("Phân bố số lỗi theo tháng ghi nhận.")
    if board.overdue_with_deadline:
        can.append(f"Số lỗi đã qua hạn xử lý trong {board.overdue_with_deadline:,} lỗi có hạn (không gồm lỗi chưa có hạn).")
    if c.m_issues:
        can.append(f"Chi phí xử lý đã ghi nhận ở {c.m_issues:,} lỗi (không phải chi phí của toàn bộ lỗi).")
    return Readiness(label, level, summary, tuple(reasons), tuple(can), tuple(cannot))
