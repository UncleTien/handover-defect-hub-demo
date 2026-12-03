"""Readable form of the Validator's per-issue `review_notes`.

`validate_output` (services/pdf_extraction_agent.py) records a code for every value it could not
verify against the PDF cells. The codes live in `issues.source_locator["review_notes"]`; this module
only translates them for the BU, it never decides anything new. Fields use the A–T letters.
"""
from dataclasses import dataclass

from services.report_service import REPORT_FIELDS


def letter(field: str) -> str:
    return chr(ord("A") + REPORT_FIELDS.index(field))


# code -> (message, A–T columns the note refers to)
NOTE_TEXT: dict[str, tuple[str, tuple[str, ...]]] = {
    "ocr_check_original": ("Dữ liệu có đọc bằng OCR, cần đối chiếu PDF gốc (lỗi hay gặp: dấu, ký tự).",
                           ("D", "E", "H")),
    "project_unresolved": ("Chưa xác định được dự án từ tiêu đề biên bản.", ("B",)),
    "project_differs_from_upload": ("Dự án ghi trong biên bản khác dự án đã chọn khi tải lên.", ("B",)),
    "signed_date_unverified": ("Chưa xác minh được ngày ký biên bản nên chưa có ngày ghi nhận.", ("C",)),
    "invalid_thoi_gian_ghi_nhan": ("Ngày ghi nhận không hợp lệ nên đã để trống.", ("C",)),
    "location_unverified": ("Vị trí/phạm vi không có trong nguồn nên đã bỏ.", ("D",)),
    "description_restored_from_source": (
        "Mô tả do AI trả về không khớp nguyên văn; hệ thống đã khôi phục từ ô nguồn.", ("E",)),
    "phan_loai_hang_muc_unverified": (
        "Phân loại theo hạng mục do AI đề xuất không có trong nguồn nên không được dùng.", ("F",)),
    "phan_loai_mang_viec_unverified": (
        "Phân loại theo mảng việc do AI đề xuất không có trong nguồn nên không được dùng.", ("G",)),
    "action_unverified": ("Phương án xử lý do AI đề xuất không có trong nguồn nên đã bỏ.", ("H",)),
    "deadline_unverified": ("Hạn xử lý không xác định được thành một ngày cụ thể từ nguồn.", ("K",)),
    "invalid_han_xu_ly": ("Ngày hạn xử lý không hợp lệ nên đã để trống.", ("K",)),
    "chi_phi_xu_ly_unverified": ("Chi phí xử lý không có số tiền kèm đơn vị trong nguồn nên đã bỏ.", ("M",)),
    "ket_qua_xu_ly_unverified": ("Kết quả xử lý không có trong nguồn nên đã bỏ.", ("N",)),
    "van_de_phat_sinh_unverified": ("Vấn đề phát sinh không có trong nguồn nên đã bỏ.", ("O",)),
    "chi_phi_phat_sinh_5_nam_unverified": (
        "Chi phí phát sinh 5 năm không có số tiền kèm đơn vị trong nguồn nên đã bỏ.", ("P",)),
    # E1 STT recovery (off by default): the printed STT could not be read and was inferred from the two neighbouring rows.
    "stt_inferred": ("STT in trên PDF của dòng này không đọc được và được suy ra từ hai dòng liền kề; cần đối chiếu PDF gốc (không phải giá trị đọc được). Cột A vẫn do hệ thống đánh số.", ("A",)),
}


@dataclass(frozen=True)
class ValidatorNote:
    code: str
    message: str
    fields: tuple[str, ...]


def validator_notes(source_locator: dict | None) -> list[ValidatorNote]:
    """Notes of one issue in stored order, without duplicates. Unknown codes stay generic."""
    raw = (source_locator or {}).get("review_notes")
    if not isinstance(raw, list):
        return []
    notes: list[ValidatorNote] = []
    for item in raw:
        code = item.get("code") if isinstance(item, dict) else item
        if not isinstance(code, str) or any(note.code == code for note in notes):
            continue
        message, fields = NOTE_TEXT.get(code, ("Cảnh báo kiểm tra dữ liệu chưa có mô tả; hãy đối chiếu PDF gốc.", ()))
        notes.append(ValidatorNote(code, message, fields))
    return notes
