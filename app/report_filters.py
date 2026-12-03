"""Search and filter confirmed rows for the report UI."""

from services.issue_fields import MISSING_DESCRIPTION
from services.search_text import display_text, search_text, stt_kind


SEARCH_FIELDS = (
    "stt", "du_an", "vi_tri_pham_vi", "mo_ta_van_de", "phan_loai_hang_muc",
    "phan_loai_mang_viec", "phuong_an_xu_ly", "ket_qua_xu_ly", "van_de_phat_sinh",
    "danh_gia_muc_do", "nguyen_nhan_goc_re", "de_xuat_phuong_an", "giai_phap_ngan_chan",
    "_reject_reason",
)
ADVANCED_FILTERS = {
    "phan_loai_hang_muc": "Hạng mục",
    "phan_loai_mang_viec": "Mảng việc",
    "danh_gia_muc_do": "Mức độ ảnh hưởng",
}
QUICK_FILTERS = ("Quá hạn", "Có cảnh báo lỗi lặp lại", "Thiếu thông tin")
STATUS_FILTERS = {"confirmed": "Đã xác nhận", "rejected": "Đã từ chối", "pending_review": "Chờ duyệt"}


CATEGORY_TO_REVIEW = "Dữ liệu PDF cũ · Cần đối chiếu"


def category_value(row: dict, field: str) -> str | None:
    label = display_text(row.get(field) or "")
    if label and field == "phan_loai_mang_viec" and row.get("_legacy_pdf_g"):
        return None
    return label


def category_label(value: str | None) -> str:
    return CATEGORY_TO_REVIEW if value is None else value


def category_options(rows: list[dict], field: str) -> list[str | None]:
    labels = {category_value(row, field) for row in rows} - {""}
    return sorted(labels, key=lambda label: (
        label is None, search_text(category_label(label)), category_label(label)))


def filter_report(rows: list[dict], query: str, quick: list[str],
                  categories: dict[str, list[str | None]], statuses: list[str] | tuple[str, ...] = ()) -> list[dict]:
    """`statuses` are review-status codes; empty means every status. Rows without `_status` count as confirmed."""
    query = search_text(query)
    kind = stt_kind(query)
    categories = {key: set(values) for key, values in categories.items()}
    matches = []
    statuses = set(statuses)
    for row in rows:
        if statuses and row.get("_status", "confirmed") not in statuses:
            continue
        if "Quá hạn" in quick and not row["canh_bao_qua_han"]:
            continue
        if "Có cảnh báo lỗi lặp lại" in quick and not (
            row["canh_bao_loi_lap_noi_bo"] or row["canh_bao_loi_lap_lien_du_an"]
        ):
            continue
        if "Thiếu thông tin" in quick and not any(
            row.get(key) in (None, "", MISSING_DESCRIPTION)
            for key in ("stt", "du_an", "thoi_gian_ghi_nhan", "vi_tri_pham_vi", "mo_ta_van_de")
        ):
            continue
        if any(values and category_value(row, key) not in values
               for key, values in categories.items()):
            continue
        if not query:
            matches.append((0, row))
            continue
        if kind == "report":
            if str(row.get("stt")) == (query.lstrip("0") or "0"):
                matches.append((0, row))
            continue
        values = [search_text(row[key]) for key in SEARCH_FIELDS if row.get(key) is not None]
        if any(query in value for value in values):
            matches.append((0 if query in values else 1, row))
    return [row for _, row in sorted(matches, key=lambda match: match[0])]
