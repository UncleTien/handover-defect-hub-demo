"""Analytics (Phase 4): metric definitions, display rules and aggregation. No LLM, no writes, no network.

Two layers are kept apart on purpose:

* Business layer (tab "BU đã xác nhận"): only issues with review_status = 'confirmed' in completed batches. The one
  exception is the optional quality scope "Toàn bộ trích xuất", which relabels itself, and the pipeline strip (A1).
* AI layer (tab "AI đề xuất, chưa BU xác nhận"): the same eligible population, with the *current* enrichment of each
  issue (same input hash, prompt, taxonomy and model as the Enrichment screen), counted once per issue.

Every metric is described by a `MetricDefinition`; the page shows it and the tests execute its `sql`.
"""
from collections import Counter
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from models import Issue, IssueEnrichment, Project, UploadBatch
from repositories import analytics_repository as repo
from repositories.analytics_repository import ALL, CONFIRMED, Filters
from services import enrichment_service
from services.quality_service import (ATTENTION, DIMENSIONS, GOOD, STATUS_LABEL, VERIFY, assess_issue, duplicate_matches,
                                      load_pool, parser_page_notes)
from services.similar_issues import similar_candidates
from services.taxonomy import Taxonomy

# ------------------------------------------------------------------ display rules (presentation thresholds, not statistics)
MIN_CHART_N = 10          # a composition chart needs at least this many issues ...
MIN_CHART_GROUPS = 2      # ... in at least this many groups
MIN_MONTHS = 3           # a time chart needs at least this many months with data
MIN_PERCENT_DENOMINATOR = 10
MIN_COVERAGE = 0.5        # a column is tallied by value / summed only when at least this share is filled
SIMILAR_MAX_ISSUES = 400  # similar-issue search is quadratic in the issues of a project; above this, narrow the filters


@dataclass(frozen=True)
class Display:
    kind: str       # "chart" | "table" | "empty"
    reason: str = ""


def composition_display(counts: list[int]) -> Display:
    counts = [c for c in counts if c > 0]
    total = sum(counts)
    if not total:
        return Display("empty", "Không có dữ liệu trong phạm vi lọc.")
    if total < MIN_CHART_N:
        return Display("table", f"Chưa đủ dữ liệu để vẽ biểu đồ cơ cấu (n = {total}, cần từ {MIN_CHART_N}).")
    if len(counts) < MIN_CHART_GROUPS:
        return Display("table", f"Chỉ có {len(counts)} nhóm nên không vẽ biểu đồ cơ cấu (cần từ {MIN_CHART_GROUPS} nhóm).")
    return Display("chart")


def time_display(months_with_data: int, total: int) -> Display:
    if not total:
        return Display("empty", "Không có ngày ghi nhận trong phạm vi lọc.")
    if months_with_data < MIN_MONTHS:
        return Display("table", f"Mới có {months_with_data} tháng có dữ liệu (cần từ {MIN_MONTHS}) nên chỉ hiển thị bảng.")
    return Display("chart")


def percent(numerator: int, denominator: int) -> str | None:
    """"12%" only when the denominator is big enough to be read as a share; otherwise None (show the counts)."""
    if denominator < MIN_PERCENT_DENOMINATOR:
        return None
    return f"{numerator / denominator:.0%}"


def coverage_ratio(filled: int, total: int) -> float | None:
    return filled / total if total else None


def enough_coverage(filled: int, total: int) -> bool:
    return bool(total) and filled / total >= MIN_COVERAGE


# ------------------------------------------------------------------ metric definitions
FILTER_SQL = """(CAST(:projects AS uuid[]) IS NULL OR i.project_id = ANY(CAST(:projects AS uuid[])))
  AND (CAST(:batches AS uuid[]) IS NULL OR i.batch_id = ANY(CAST(:batches AS uuid[])))
  AND (CAST(:from_date AS date) IS NULL OR i.thoi_gian_ghi_nhan >= CAST(:from_date AS date))
  AND (CAST(:to_date AS date) IS NULL OR i.thoi_gian_ghi_nhan <= CAST(:to_date AS date))
  AND (CAST(:cats AS text[]) IS NULL OR COALESCE(NULLIF(btrim(i.phan_loai_hang_muc), ''), '') = ANY(CAST(:cats AS text[])))"""
FROM_SQL = "FROM issues i JOIN upload_batches b ON b.id = i.batch_id"
CONFIRMED_SQL = "i.review_status = 'confirmed' AND b.status = 'completed'"
FILLED = "NULLIF(btrim({c}), '') IS NOT NULL"


def sql_params(f: Filters, today: date | None = None) -> dict:
    """Bind values for a metric's `sql` (None means 'no filter')."""
    return {"projects": [str(p) for p in f.project_ids] or None, "batches": [str(b) for b in f.batch_ids] or None,
            "from_date": f.record_from, "to_date": f.record_to, "cats": list(f.categories) or None, "today": today}


@dataclass(frozen=True)
class MetricDefinition:
    id: str
    name: str
    meaning: str
    source: str
    numerator: str
    denominator: str
    scope: str               # "confirmed" | "all" | "eligible" | "n/a"
    filters: str             # which filters apply, and which do not
    null_rule: str
    sql: str | None          # runnable in psql with the :named parameters above (None = Python rule, see `check`)
    check: str               # how the figure is verified independently
    limitation: str


def _sql(select_list: str, scope: str = CONFIRMED_SQL, tail: str = "", joins: str = "") -> str:
    where = f"{scope} AND " if scope else ""
    return f"SELECT {select_list}\n{FROM_SQL}{joins}\nWHERE {where}{FILTER_SQL}{(chr(10) + tail) if tail else ''}"


A = {m.id: m for m in (
    MetricDefinition(
        "A1", "Tiến độ trích xuất", "Số issue đã trích xuất theo trạng thái duyệt; cho biết còn bao nhiêu việc chờ BU, không phải số liệu BU đã xác nhận.",
        "issues (review_status), upload_batches", "issue của từng trạng thái (đã xác nhận, chờ duyệt, từ chối)", "tổng issue trong phạm vi lọc (mọi trạng thái)",
        "all", "Dự án, tài liệu, ngày ghi nhận, hạng mục.", "Ngày ghi nhận NULL bị loại khi bật bộ lọc ngày; trạng thái luôn có giá trị.",
        _sql("i.review_status AS status, count(*) AS n", scope="", tail="GROUP BY 1 ORDER BY 1"),
        "Test: SQL thô, cộng ba trạng thái = tổng, bản tính lại bằng Python trên dòng ORM.",
        "Dùng cả issue chưa được BU xác nhận nên KHÔNG nằm trong nhãn 'BU đã xác nhận'."),
    MetricDefinition(
        "A2", "Issue đã xác nhận theo dự án", "Phân bổ issue đã xác nhận theo dự án.", "issues, upload_batches, projects",
        "issue đã xác nhận của dự án", "tổng issue đã xác nhận trong phạm vi lọc", "confirmed",
        "Dự án, tài liệu, ngày ghi nhận, hạng mục.", "project_id luôn có (khóa ngoại bắt buộc).",
        _sql("p.ten_du_an AS project, count(*) AS n", tail="GROUP BY 1 ORDER BY 2 DESC, 1", joins="\nJOIN projects p ON p.id = i.project_id"),
        "Test: SQL thô và Python; tổng các dự án = tổng đã xác nhận.", "Dự án có ít issue (n < 10) chỉ nên đọc như số đếm."),
    MetricDefinition(
        "A3", "Độ phủ phân loại F và G", "Bao nhiêu issue đã xác nhận có phân loại hạng mục (F) và mảng việc (G); G còn cho biết bao nhiêu giá trị đến từ lô PDF cũ cần đối chiếu.",
        "issues (F, G), mapping_runs, review_events", "issue có giá trị ở cột đó", "tổng issue đã xác nhận trong phạm vi lọc", "confirmed",
        "Dự án, tài liệu, ngày ghi nhận, hạng mục.", "NULL hoặc chuỗi rỗng/khoảng trắng = chưa phân loại.",
        _sql("count(*) AS denominator,\n  count(*) FILTER (WHERE " + FILLED.format(c="i.phan_loai_hang_muc") + ") AS f_filled,\n  count(*) FILTER (WHERE "
             + FILLED.format(c="i.phan_loai_mang_viec") + ") AS g_filled,\n  count(*) FILTER (WHERE " + FILLED.format(c="i.phan_loai_mang_viec")
             + "\n    AND EXISTS (SELECT 1 FROM mapping_runs m WHERE m.batch_id = i.batch_id AND m.prompt_version = 'pdf-v1' AND m.status = 'completed')"
             + "\n    AND NOT EXISTS (SELECT 1 FROM review_events e WHERE e.issue_id = i.id AND jsonb_exists(e.changes, 'phan_loai_mang_viec'))) AS g_needs_check"),
        "Test: SQL thô; g_needs_check bằng số dòng `_legacy_pdf_g` của `report_service.confirmed_rows`.",
        "KHÔNG thống kê theo giá trị G (nhiều giá trị là chuỗi OCR lỗi). Độ phủ thấp nghĩa là nguồn không điền, không phải lỗi không có phân loại."),
    MetricDefinition(
        "A4", "Quá hạn theo logic BRD hiện hành", "Số issue đã xác nhận có hạn xử lý (K) trước ngày tham chiếu và cột kết quả xử lý (N) trống, đúng điều kiện của trang Báo cáo.",
        "issues (K, N)", "K < ngày tham chiếu và (N NULL hoặc N = '')", "issue đã xác nhận có hạn xử lý (K không NULL)", "confirmed",
        "Dự án, tài liệu, ngày ghi nhận, hạng mục.", "K NULL: không xét quá hạn, đếm riêng là 'không có hạn'. N: chỉ NULL hoặc '' là trống (không trim), như `overdue_expression()`.",
        _sql("count(*) AS total,\n  count(*) FILTER (WHERE i.han_xu_ly IS NOT NULL) AS with_deadline,\n  count(*) FILTER (WHERE i.han_xu_ly IS NULL) AS without_deadline,\n"
             "  count(*) FILTER (WHERE i.han_xu_ly < CAST(:today AS date) AND (i.ket_qua_xu_ly IS NULL OR i.ket_qua_xu_ly = '')) AS overdue,\n"
             "  count(*) FILTER (WHERE i.ket_qua_xu_ly IS NOT NULL AND i.ket_qua_xu_ly <> '') AS with_result"),
        "Test: SQL thô; cùng số với `overdue_expression()` / `confirmed_rows` khi lấy ngày hôm nay; nhóm K đã qua + K chưa đến = có hạn.",
        "Ngày tham chiếu là ngày hiện tại của CSDL nên số đổi theo ngày. Cột N trống chỉ cho biết nguồn không ghi kết quả; KHÔNG chứng minh issue chưa được khắc phục. "
        "Ngày hết hạn (K) khác ngày ghi nhận (C): C không tham gia điều kiện; K trước C là bất thường dữ liệu (A5), không phải quá hạn."),
    MetricDefinition(
        "A5", "Bất thường ngày tháng", "Các dòng có ngày cần kiểm tra: hạn xử lý trước ngày ghi nhận, ngày ghi nhận ở tương lai, năm trước 2000, thiếu ngày.",
        "issues (C, K)", "issue có từng loại bất thường", "tổng issue đã xác nhận trong phạm vi lọc", "confirmed",
        "Dự án, tài liệu, ngày ghi nhận, hạng mục.", "So sánh có NULL không tính là bất thường; thiếu ngày được đếm riêng.",
        _sql("count(*) AS total,\n  count(*) FILTER (WHERE i.han_xu_ly < i.thoi_gian_ghi_nhan) AS deadline_before_record,\n"
             "  count(*) FILTER (WHERE i.thoi_gian_ghi_nhan > CAST(:today AS date)) AS record_in_future,\n"
             "  count(*) FILTER (WHERE extract(year FROM i.thoi_gian_ghi_nhan) < 2000 OR extract(year FROM i.han_xu_ly) < 2000) AS year_before_2000,\n"
             "  count(*) FILTER (WHERE i.thoi_gian_ghi_nhan IS NULL) AS missing_record,\n  count(*) FILTER (WHERE i.han_xu_ly IS NULL) AS missing_deadline"),
        "Test: SQL thô và Python.", "Là dấu hiệu cần đối chiếu nguồn, không phải kết luận quá hạn hay sai dữ liệu."),
    MetricDefinition(
        "A6", "Chất lượng dữ liệu", "Số issue Tốt / Cần lưu ý / Cần đối chiếu theo quy tắc của `quality_service`, kèm chiều và lý do hàng đầu.",
        "issues, mapping_runs (ghi chú parser)", "issue ở từng trạng thái chất lượng", "issue trong phạm vi chất lượng đã chọn", "confirmed hoặc all (công tắc)",
        "Dự án, tài liệu, ngày ghi nhận, hạng mục.", "Mỗi issue đúng một trạng thái (mức cao nhất trong các phát hiện). Không kiểm tra tệp PDF nên không có phát hiện về PDF thiếu.",
        _sql("count(*) AS denominator"),
        "Test: tổng ba trạng thái = mẫu số (SQL thô); phát hiện tính lại từ `assess_issue` trên dòng ORM.",
        "Quy tắc tất định, không dùng AI. Là chỉ số KHÁC với khung chất lượng của Quản lý lượt tải: ở phạm vi 'đã xác nhận' so trùng chỉ với issue đã xác nhận (Quản lý lượt tải so với mọi issue chưa bị từ chối và kiểm tra tệp PDF). "
        "Cần lưu ý chiếm đa số nên đọc theo lý do, không theo nhãn tổng."),
    MetricDefinition(
        "A7", "Cảnh báo lỗi lặp lại (cột I/J)", "Số issue có cờ lặp nội bộ (I) hoặc liên dự án (J) ghi trong dữ liệu.", "issues (I, J)",
        "issue có cờ", "tổng issue đã xác nhận trong phạm vi lọc", "confirmed", "Dự án, tài liệu, ngày ghi nhận, hạng mục.", "Cờ là boolean, không NULL.",
        _sql("count(*) AS total,\n  count(*) FILTER (WHERE i.canh_bao_loi_lap_noi_bo) AS internal,\n  count(*) FILTER (WHERE i.canh_bao_loi_lap_lien_du_an) AS cross_project,\n"
             "  count(*) FILTER (WHERE i.canh_bao_loi_lap_noi_bo OR i.canh_bao_loi_lap_lien_du_an) AS either"),
        "Test: SQL thô và Python.", "Số cờ lấy nguyên từ dữ liệu, không tính lại; không đồng nghĩa với 'có khả năng tương tự' của AI."),
    MetricDefinition(
        "A8", "Số issue theo tháng ghi nhận", "Số issue đã xác nhận theo tháng của ngày ghi nhận (C).", "issues (C)",
        "issue trong tháng", "tổng issue đã xác nhận có ngày ghi nhận trong phạm vi lọc", "confirmed",
        "Dự án, tài liệu, ngày ghi nhận, hạng mục.", "C NULL không thuộc tháng nào; số đó được báo riêng.",
        _sql("CAST(date_trunc('month', i.thoi_gian_ghi_nhan) AS date) AS month, count(*) AS n", tail="AND i.thoi_gian_ghi_nhan IS NOT NULL\nGROUP BY 1 ORDER BY 1"),
        "Test: SQL thô và Python.", "Chỉ các tháng có dữ liệu; khoảng trống giữa các tháng không phải số 0 đã quan sát. Chỉ vẽ biểu đồ khi có từ 3 tháng."),
    MetricDefinition(
        "A9", "Độ phủ chi phí và cột phân tích", "Mức độ điền của M, P, Q, R, S, T (và các cột khác) trong issue đã xác nhận; chỉ cộng tiền khi độ phủ đủ.",
        "issues (M, P, Q, R, S, T...)", "issue có giá trị", "tổng issue đã xác nhận trong phạm vi lọc", "confirmed",
        "Dự án, tài liệu, ngày ghi nhận, hạng mục.", "Số: không NULL là có giá trị. Văn bản: không NULL và không rỗng sau khi trim.",
        _sql("count(*) AS denominator,\n  count(*) FILTER (WHERE i.chi_phi_xu_ly IS NOT NULL) AS m_filled,\n  count(*) FILTER (WHERE i.chi_phi_phat_sinh_5_nam IS NOT NULL) AS p_filled,\n  count(*) FILTER (WHERE "
             + FILLED.format(c="i.danh_gia_muc_do") + ") AS q_filled,\n  count(*) FILTER (WHERE " + FILLED.format(c="i.nguyen_nhan_goc_re") + ") AS r_filled,\n  count(*) FILTER (WHERE "
             + FILLED.format(c="i.giai_phap_ngan_chan") + ") AS t_filled"),
        "Test: SQL thô và Python.", "Tổng tiền chỉ hiện khi độ phủ ≥ 50% và không đại diện cho các issue còn thiếu giá trị."),
)}

B = {m.id: m for m in (
    MetricDefinition(
        "B1", "Issue đủ điều kiện làm giàu", "Issue đã xác nhận thuộc tài liệu đã xử lý xong: đúng điều kiện được phép phân tích chủ đề.", "issues, upload_batches",
        "issue đủ điều kiện", "—", "confirmed", "Dự án, tài liệu, ngày ghi nhận, hạng mục (giống tab A).", "Không có NULL.",
        _sql("count(*) AS eligible"), "Test: bằng số issue đã xác nhận của tab A với cùng bộ lọc; SQL thô.",
        "Số này luôn bằng 'issue đã xác nhận' của tab A; hai tab dùng chung một hàm lọc."),
    MetricDefinition(
        "B2", "Trạng thái làm giàu của issue đủ điều kiện", "Mỗi issue đúng một trạng thái: có kết quả hiện hành, chưa phân tích, cũ (kèm lý do), lỗi lần gần nhất.",
        "issue_enrichments", "issue ở từng trạng thái", "B1", "eligible", "Như B1; bộ lọc nhóm taxonomy không áp dụng (issue chưa có chủ đề).",
        "Issue chưa có dòng nào = chưa phân tích.",
        _sql("count(DISTINCT e.issue_id) AS issues_with_ok_row", joins="\nJOIN issue_enrichments e ON e.issue_id = i.id", tail="AND e.status = 'ok'"),
        "Hiện hành = có dòng ok cùng input_hash (tính lại từ D/E/H), prompt, taxonomy, model. Hash tính bằng Python nên SQL chỉ cho cận trên (số issue có ít nhất một dòng ok); "
        "test dùng bản cài đặt độc lập thứ hai.", "Bốn trạng thái cộng đúng bằng B1. Không phản ánh chất lượng chủ đề."),
    MetricDefinition(
        "B3", "Độ phủ làm giàu", "Tỷ lệ issue đủ điều kiện đã có kết quả hiện hành.", "như B2", "issue hiện hành", "B1", "eligible", "Như B1.", "Mẫu số 0: không tính tỷ lệ.",
        None, "Tính từ B2.", "Chỉ là độ phủ của phân tích, không phải độ chính xác."),
    MetricDefinition(
        "B4", "Phân bố chủ đề chính", "Số issue hiện hành theo chủ đề chính trong 29 chủ đề của taxonomy-v1. KHAC và CXD là nhãn đặc biệt, không phải chủ đề, và được tính riêng ở B6.", "issue_enrichments (topic_code)", "issue hiện hành của chủ đề", "issue hiện hành có chủ đề thuộc taxonomy (không gồm KHAC, CXD)",
        "eligible", "Như B1, thêm bộ lọc nhóm taxonomy.", "Chỉ lấy dòng ok hiện hành; mỗi issue một dòng.", None,
        "Test: bản tính lại độc lập từ SQL thô + hash; tổng chủ đề + KHAC + CXD = số issue hiện hành.", "Chủ đề do AI đề xuất, chưa BU xác nhận; dữ liệu Demo không phản ánh dự án thật."),
    MetricDefinition(
        "B5", "Phân bố theo nhóm taxonomy", "Gộp B4 theo đúng 10 nhóm của taxonomy-v1. KHAC và CXD không thuộc nhóm nào nên không phải là một nhóm.", "như B4", "issue hiện hành của nhóm",
        "issue hiện hành có chủ đề thuộc taxonomy (không gồm KHAC, CXD)", "eligible", "Như B4.", "Như B4.", None,
        "Tổng các nhóm = tổng chủ đề; tổng các nhóm + KHAC + CXD = số issue hiện hành; số nhóm không bao giờ vượt 10.", "Như B4."),
    MetricDefinition(
        "B6", "Nhãn đặc biệt KHAC và CXD", "Số issue AI xếp 'Khác' (KHAC) hoặc 'Chưa xác định' (CXD): nhãn đặc biệt nằm ngoài các nhóm và chủ đề.", "issue_enrichments (classification)", "issue hiện hành KHAC hoặc CXD", "issue hiện hành", "eligible",
        "Như B4.", "Như B4.", None, "Như B4.", "CXD là kết quả đúng khi dữ liệu không đủ, không phải lỗi."),
    MetricDefinition(
        "B7", "Metadata y tế và giai đoạn", "Số issue hiện hành có bối cảnh y tế (tách nguồn quy tắc 'TBYT' và nguồn mô hình) và theo giai đoạn hoạt động.",
        "issue_enrichments (medical_context, activity_stage)", "issue hiện hành có metadata", "issue hiện hành", "eligible", "Như B4.",
        "NULL = nguồn không nêu; KHÔNG có nghĩa là 'không phải y tế' hay 'không có giai đoạn'.", None, "Như B4.",
        "Phạm vi 'khu y tế' còn là vấn đề mở của Phase 3B nên số 'y tế' chưa phải kết luận nghiệp vụ."),
    MetricDefinition(
        "B8", "Chủ đề phụ", "Số issue hiện hành có chủ đề phụ và các cặp chính + phụ.", "issue_enrichments (secondary_codes)", "issue hiện hành có phụ", "issue hiện hành",
        "eligible", "Như B4.", "Danh sách rỗng = không có phụ.", None, "Như B4.",
        "Chủ đề phụ chưa có evidence riêng (vấn đề mở của Phase 3B); chỉ là đề xuất."),
    MetricDefinition(
        "B9", "Issue có khả năng tương tự", "Cặp issue đã xác nhận cùng dự án có từ ngữ giống nhau (≥ 60% tập từ).", "issues (D, E), issue_enrichments (chủ đề, nếu có)",
        "issue có ít nhất một issue tương tự", "issue đã xác nhận được so sánh", "confirmed", "Như B1.", "Mô tả quá ngắn (dưới 4 từ) không được so sánh.", None,
        "Test: bản tính độc lập tập từ và Jaccard.", "Chỉ khi bấm yêu cầu; quy tắc từ ngữ, không dùng AI; 'có khả năng tương tự' không có nghĩa là trùng và không đổi cột I/J."),
    MetricDefinition(
        "B10", "Chi phí AI Enrichment đã ghi nhận", "Tổng chi phí nhà cung cấp báo cáo cho các lần gọi làm giàu.", "cost_events (task_type = ai_enrichment)",
        "tổng cost_usd", "—", "n/a", "Chỉ dự án và tài liệu; KHÔNG áp dụng ngày ghi nhận và hạng mục (một lần gọi không thuộc ngày hay hạng mục nào).",
        "cost_usd NULL tính là 0.",
        "SELECT COALESCE(sum(c.cost_usd), 0) AS cost_usd, count(*) AS calls\nFROM cost_events c JOIN upload_batches b ON b.id = c.batch_id\n"
        "WHERE c.task_type = 'ai_enrichment'\n  AND (CAST(:projects AS uuid[]) IS NULL OR b.project_id = ANY(CAST(:projects AS uuid[])))\n"
        "  AND (CAST(:batches AS uuid[]) IS NULL OR b.id = ANY(CAST(:batches AS uuid[])))",
        "Test: SQL thô; khớp tổng chi phí các dòng enrichment.", "Chi phí thực tế, không phải dự toán."),
)}
METRICS = {**A, **B}


# ------------------------------------------------------------------ business layer
# Findings whose message names a specific issue, date or page get one neutral label per code in the aggregate table.
CODE_LABELS = {
    "implausible_record_date": "Ngày ghi nhận ở tương lai hoặc quá xa biên bản",
    "implausible_deadline": "Hạn xử lý có năm bất thường",
    "deadline_before_record": "Hạn xử lý sớm hơn ngày ghi nhận (cần xác minh với PDF)",
    "project_name_differs": "Tên dự án ở cột B khác dự án gắn với lượt tải",
    "text_artifacts": "Văn bản có dấu hiệu bị lỗi (có thể do OCR)",
    "page_region_unreadable": "Parser/OCR không đọc được một phần trang nguồn",
    "duplicate_same_location": "Có khả năng trùng lặp: mô tả giống và cùng vị trí",
    "duplicate_other_location": "Mô tả giống issue khác nhưng vị trí khác hoặc chưa rõ",
}


@dataclass(frozen=True)
class QualitySummary:
    scope: str
    total: int
    counts: dict[str, int]
    by_dimension: dict[str, dict[str, int]]
    top_codes: tuple[tuple[str, str, str, str, int], ...]     # (code, dimension, level, message, issues)
    duplicates_skipped: bool


PROJECT_POOL, SCOPE_POOL = "project", "scope"


def _assessed(session: Session, f: Filters, scope: str, today: date, pool_basis: str):
    """(issue, QualityReport) for every issue of `scope`.

    pool_basis SCOPE_POOL: duplicates are looked up only among rows allowed in that scope (the confirmed scope never uses a
    pending issue as evidence). PROJECT_POOL: against every non-rejected issue of the project, which is what the per-document
    quality panel of "Quản lý lượt tải" and the Review screen do. Neither checks the PDF file (pdf_available=None).
    """
    rows = repo.issues(session, scope, f)
    names = {p.id: p.ten_du_an for p in session.scalars(select(Project))}
    pools: dict[UUID, list | None] = {}
    notes: dict[UUID, dict] = {}
    skipped = False
    result = []
    for issue in rows:
        if issue.project_id not in pools:
            pools[issue.project_id] = load_pool(session, issue.project_id)
            skipped = skipped or pools[issue.project_id] is None
        pool = pools[issue.project_id] or []
        if scope == CONFIRMED and pool_basis == SCOPE_POOL:
            pool = [row for row in pool if row.review_status == "confirmed"]
        if issue.batch_id not in notes:
            notes[issue.batch_id] = parser_page_notes(session, issue.batch_id)
        report = assess_issue(issue, project_name=names.get(issue.project_id), pdf_available=None,
                              duplicates=duplicate_matches(issue, pool), page_notes=notes[issue.batch_id], today=today)
        result.append((issue, report))
    return result, skipped


def quality_summary(session: Session, f: Filters, scope: str, today: date) -> QualitySummary:
    """Rule-based quality of the issues in `scope` (duplicates compared inside the scope; see `_assessed`)."""
    assessed, skipped = _assessed(session, f, scope, today, SCOPE_POOL)
    counts = {GOOD: 0, ATTENTION: 0, VERIFY: 0}
    dims = {key: {ATTENTION: 0, VERIFY: 0} for key in DIMENSIONS}
    codes: Counter = Counter()
    sample: dict[str, tuple[str, str, str]] = {}
    for _, report in assessed:
        counts[report.status] += 1
        for dimension, level in {(finding.dimension, finding.level) for finding in report.findings}:
            dims[dimension][level] += 1
        for finding in {finding.code: finding for finding in report.findings}.values():
            codes[finding.code] += 1
            sample.setdefault(finding.code, (finding.dimension, finding.level, CODE_LABELS.get(finding.code, finding.message)))
    top = tuple((code, *sample[code], n) for code, n in sorted(codes.items(), key=lambda item: (-item[1], item[0])))
    return QualitySummary(scope, len(assessed), counts, dims, top, skipped)


@dataclass(frozen=True)
class QualityComparison:
    """The confirmed issues assessed twice: duplicates among confirmed issues only (this page) and against every
    non-rejected issue of the project (per-document panel). Only duplicate findings can differ."""
    total: int
    scope_counts: dict[str, int]
    project_counts: dict[str, int]
    transitions: dict[tuple[str, str], int]       # (level with the project pool, level with the confirmed pool) -> issues
    changed: int
    dropped_codes: dict[str, int]                 # findings that exist only with the project pool, by code
    other_differences: int                        # findings that differ for any other reason (expected 0)


def quality_comparison(session: Session, f: Filters, today: date) -> QualityComparison:
    narrow, _ = _assessed(session, f, CONFIRMED, today, SCOPE_POOL)
    wide, _ = _assessed(session, f, CONFIRMED, today, PROJECT_POOL)
    wide_by_id = {issue.id: report for issue, report in wide}
    transitions: Counter = Counter()
    dropped: Counter = Counter()
    other = 0
    for issue, report in narrow:
        before = wide_by_id[issue.id]
        transitions[(before.status, report.status)] += 1
        before_codes, after_codes = Counter(x.code for x in before.findings), Counter(x.code for x in report.findings)
        for code, n in (before_codes - after_codes).items():
            if code.startswith("duplicate_"):
                dropped[code] += n
            else:
                other += n
        other += sum((after_codes - before_codes).values())
    count = lambda reports: {status: sum(1 for r in reports if r.status == status) for status in (GOOD, ATTENTION, VERIFY)}
    return QualityComparison(len(narrow), count([r for _, r in narrow]), count(list(wide_by_id.values())), dict(transitions),
                             sum(n for (a, b), n in transitions.items() if a != b), dict(dropped), other)


@dataclass(frozen=True)
class BusinessReport:
    today: date
    confirmed: int
    excluded_by_date: int
    by_project: list
    coverage: repo.Coverage
    category_values: list
    overdue: repo.Overdue
    anomalies: repo.DateAnomalies
    anomaly_rows: list
    flags: repo.RepeatFlags
    months: list
    months_missing: int
    quality: QualitySummary
    quality_scope: str


def pipeline(session: Session, f: Filters) -> dict[str, int]:
    return repo.status_counts(session, f)


def business_report(session: Session, f: Filters, *, quality_scope: str = CONFIRMED, today: date | None = None) -> BusinessReport:
    today = today or repo.database_today(session)
    months, missing = repo.monthly(session, f)
    return BusinessReport(
        today, repo.count(session, CONFIRMED, f), repo.excluded_by_date(session, CONFIRMED, f), repo.confirmed_by_project(session, f),
        repo.coverage(session, f), repo.category_values(session, f), repo.overdue(session, f, today), repo.date_anomalies(session, f, today),
        repo.anomaly_rows(session, f, today), repo.repeat_flags(session, f), months, missing,
        quality_summary(session, f, quality_scope, today), quality_scope)


# ------------------------------------------------------------------ AI layer
STATE_LABEL = {"current": "Hiện hành", "never": "Chưa phân tích", "stale": "Cần phân tích lại", "failed": "Lỗi lần gần nhất"}
STALE_REASON_LABEL = {"data_changed": "dữ liệu nguồn đã đổi", "prompt_changed": "prompt đã đổi", "taxonomy_changed": "taxonomy đã đổi",
                      "model_changed": "mô hình đã đổi"}
MEDICAL_SOURCE_LABEL = {"rule": "quy tắc 'TBYT'", "model": "mô hình trích dẫn"}


@dataclass(frozen=True)
class AiRow:
    issue_id: UUID
    stt: int | None
    project: str
    batch_id: UUID
    filename: str
    state: str                       # current | never | stale | failed
    reasons: tuple[str, ...]
    topic_code: str | None           # only for state == "current"
    topic_label: str | None
    group: str | None                # taxonomy group code (KT, CUA, ...); None for the special labels KHAC and CXD
    special: str | None              # "KHAC" or "CXD" when the model used a special label, which is not a taxonomy group
    classification: str | None
    secondary: tuple[str, ...]
    medical: str | None
    medical_source: str | None
    stage: str | None
    evidence: str | None
    enrichment_id: UUID | None = None      # provenance of the current result (None unless state == "current")
    prompt_version: str | None = None
    taxonomy_version: str | None = None
    model_name: str | None = None
    input_hash: str | None = None


@dataclass(frozen=True)
class AiReport:
    eligible: int
    current: int
    never: int
    failed: int
    stale: int
    stale_reasons: dict[str, int]
    any_enrichment: bool             # at least one stored enrichment row (any status) for an eligible issue
    rows: tuple[AiRow, ...]          # one row per eligible issue
    topic_counts: Counter            # the 29 taxonomy topics only
    group_counts: Counter            # the 10 taxonomy groups only (sum equals the sum of topic_counts)
    special_counts: Counter          # KHAC and CXD, kept apart from groups and topics (topic + special = current)
    medical_yes: int
    medical_by_source: Counter
    stage_counts: Counter
    secondary_issues: int
    secondary_pairs: Counter
    cost_usd: Decimal
    cost_calls: int
    model: str
    prompt_version: str
    taxonomy_version: str

    @property
    def coverage(self) -> str | None:
        return percent(self.current, self.eligible)

    def distribution_rows(self, groups: tuple[str, ...] = ()) -> list[AiRow]:
        """Current rows, optionally limited to taxonomy groups and/or the special labels (filter tokens: group code, "KHAC", "CXD")."""
        rows = [row for row in self.rows if row.state == "current"]
        return [row for row in rows if row.group in groups or row.special in groups] if groups else rows


def special_of(code: str, taxonomy: Taxonomy) -> str | None:
    return code if code in (taxonomy.other_code, taxonomy.undetermined_code) else None


def group_of(code: str, taxonomy: Taxonomy) -> str | None:
    """Taxonomy group of a topic; None for KHAC and CXD, which are special labels and not part of any group."""
    return None if special_of(code, taxonomy) else taxonomy.topics[code].group


def group_label(code: str, taxonomy: Taxonomy) -> str:
    """Label for a filter token: a taxonomy group, or a special label marked as not being a group."""
    if code == taxonomy.other_code:
        return "Nhãn đặc biệt · Khác (KHAC)"
    if code == taxonomy.undetermined_code:
        return "Nhãn đặc biệt · Chưa xác định (CXD)"
    return f"{code} · {taxonomy.groups[code]}"


def topic_label(code: str, taxonomy: Taxonomy) -> str:
    if code == taxonomy.other_code:
        return "Khác"
    if code == taxonomy.undetermined_code:
        return "Chưa xác định"
    return taxonomy.topics[code].label if code in taxonomy.topics else code


def ai_report(session: Session, f: Filters, taxonomy: Taxonomy, model_name: str, *,
              prompt_version: str = enrichment_service.PROMPT_VERSION) -> AiReport:
    """Current enrichment of each eligible issue, reusing the Enrichment screen's own definition (`enrichment_service.overview`)."""
    ids_by_batch: dict[UUID, set[UUID]] = {}
    for issue in repo.issues(session, CONFIRMED, f):
        ids_by_batch.setdefault(issue.batch_id, set()).add(issue.id)
    projects = {p.id: p.ten_du_an for p in session.scalars(select(Project))}
    rows: list[AiRow] = []
    for batch_id, wanted in ids_by_batch.items():
        view = enrichment_service.overview(session, batch_id, taxonomy, model_name, prompt_version)
        for item in view.items:
            if item.issue.id not in wanted:
                continue
            # enrichment_core states are none | current | stale; failed-last is a stale reason shown as its own state here.
            state = "failed" if item.state == "stale" and "failed_last" in item.reasons else "never" if item.state == "none" else item.state
            row = item.current if item.state == "current" else None
            code = row.topic_code if row else None
            rows.append(AiRow(
                item.issue.id, item.issue.stt, projects.get(item.issue.project_id, ""), batch_id, item.filename, state, item.reasons,
                code, topic_label(code, taxonomy) if code else None, group_of(code, taxonomy) if code else None,
                special_of(code, taxonomy) if code else None, row.classification if row else None, tuple(row.secondary_codes or ()) if row else (), row.medical_context if row else None,
                row.medical_source if row else None, row.activity_stage if row else None, row.evidence_quote if row else None,
                row.id if row else None, row.prompt_version if row else None, row.taxonomy_version if row else None, row.model_name if row else None,
                row.input_hash if row else None))
    rows.sort(key=lambda r: (r.filename, r.stt is None, r.stt or 0, str(r.issue_id)))
    current = [r for r in rows if r.state == "current"]
    stale = [r for r in rows if r.state == "stale"]
    any_row = bool(rows) and session.scalar(
        select(IssueEnrichment.id).where(IssueEnrichment.issue_id.in_([r.issue_id for r in rows])).limit(1)) is not None
    cost, calls = repo.enrichment_cost(session, f)
    return AiReport(
        len(rows), len(current), sum(r.state == "never" for r in rows), sum(r.state == "failed" for r in rows), len(stale),
        dict(Counter(reason for r in stale for reason in r.reasons)), any_row, tuple(rows),
        Counter(r.topic_code for r in current if not r.special), Counter(r.group for r in current if r.group),
        Counter(r.special for r in current if r.special),
        sum(r.medical == "yes" for r in current), Counter(r.medical_source for r in current if r.medical == "yes"),
        Counter(r.stage for r in current if r.stage), sum(bool(r.secondary) for r in current),
        Counter((r.topic_code, code) for r in current for code in r.secondary), Decimal(cost), int(calls), model_name, prompt_version, taxonomy.version)


# ------------------------------------------------------------------ B9 similar issues (on request only)
@dataclass(frozen=True)
class SimilarPair:
    first: UUID
    second: UUID
    first_label: str
    second_label: str
    similarity: float
    same_location: bool
    same_topic: bool | None


@dataclass(frozen=True)
class SimilarReport:
    compared: int
    with_similar: int
    pairs: tuple[SimilarPair, ...]
    skipped: str | None = None


def _label(issue_stt, filename) -> str:
    return f"{filename} · STT {issue_stt if issue_stt is not None else '—'}"


def similar_report(session: Session, f: Filters, topics: dict[UUID, str] | None = None, limit_pairs: int = 200) -> SimilarReport:
    """Rule-based word-set similarity among confirmed issues of the same project. Runs only when the user asks."""
    rows = repo.issues(session, CONFIRMED, f)
    if len(rows) > SIMILAR_MAX_ISSUES:
        return SimilarReport(len(rows), 0, (), f"Có {len(rows)} issue trong phạm vi (tối đa {SIMILAR_MAX_ISSUES}); hãy thu hẹp bộ lọc trước khi tìm.")
    filenames = {b.id: b.original_filename for b in session.scalars(select(UploadBatch))}
    pools: dict[UUID, list] = {}
    seen: dict[frozenset, SimilarPair] = {}
    with_similar: set[UUID] = set()
    for issue in rows:
        if issue.project_id not in pools:
            pools[issue.project_id] = [r for r in (load_pool(session, issue.project_id) or []) if r.review_status == "confirmed"]
        for candidate in similar_candidates(issue, pools[issue.project_id], topics, limit=1000):
            with_similar.add(issue.id)
            key = frozenset((issue.id, candidate.issue_id))
            if key not in seen:
                seen[key] = SimilarPair(issue.id, candidate.issue_id, _label(issue.stt, filenames.get(issue.batch_id, "")),
                                        _label(candidate.stt, candidate.filename), candidate.similarity, candidate.same_location, candidate.same_topic)
    pairs = sorted(seen.values(), key=lambda p: (-p.similarity, p.first_label, p.second_label))[:limit_pairs]
    return SimilarReport(len(rows), len(with_similar), tuple(pairs))
