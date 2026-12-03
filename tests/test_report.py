from datetime import date
from decimal import Decimal
from io import BytesIO
import unittest

from openpyxl import load_workbook

from services.export_headers import EXPORT_HEADERS
from services.report_service import REPORT_FIELDS, export_excel


class ReportTest(unittest.TestCase):
    def test_column_order_types_and_literal_values(self):
        result = export_excel([{
            "stt": 3, "han_xu_ly": date(2025, 1, 1), "canh_bao_qua_han": True,
            "chi_phi_xu_ly": Decimal("120.50"), "mo_ta_van_de": "=1+1",
        }])
        sheet = load_workbook(BytesIO(result)).active
        self.assertEqual(sheet.max_column, 20)
        self.assertEqual(sheet["A2"].value, 1)
        self.assertEqual(sheet["L1"].value, "Cảnh báo quá hạn xử lý")
        self.assertTrue(sheet["L2"].value)
        self.assertEqual(sheet["M2"].value, 120.5)
        self.assertEqual(sheet["K2"].value.date(), date(2025, 1, 1))
        self.assertEqual(sheet["E2"].data_type, "s")


DANGEROUS = ["=1+1", '=HYPERLINK("http://example.invalid","x")', "@SUM(1+1)", "+cmd|' /C calc'!A0", "-2+3", "\t=cmd", "=EVIL()"]
ERROR_LITERALS = ["#DIV/0!", "#REF!", "#N/A", "#NAME?", "#VALUE!"]
TEXT_FIELDS = ("du_an", "vi_tri_pham_vi", "mo_ta_van_de", "phan_loai_hang_muc", "phan_loai_mang_viec", "phuong_an_xu_ly", "ket_qua_xu_ly",
               "van_de_phat_sinh", "danh_gia_muc_do", "nguyen_nhan_goc_re", "de_xuat_phuong_an", "giai_phap_ngan_chan")


def book(rows, status_rows=None):
    return load_workbook(BytesIO(export_excel(rows, status_rows)))


class ExcelSafetyTest(unittest.TestCase):
    """The A–T export must keep text as text, keep empty as empty and keep the approved 20-column contract.

    Safety rules moved here from the removed handoff-package tests: they protect `export_excel`, the file the Báo cáo page offers.
    """

    def test_header_row_sheet_name_and_running_number_follow_the_contract(self):
        sheet = book([{"stt": None}, {"stt": 7}, {"stt": 7}, {"stt": 2}]).active
        self.assertEqual(sheet.title, "HANDOVER")
        self.assertEqual([c.value for c in sheet[1]], list(EXPORT_HEADERS))
        self.assertEqual((sheet.max_column, sheet.max_row), (20, 5))
        self.assertEqual(len(REPORT_FIELDS), 20)
        self.assertEqual([sheet.cell(r, 1).value for r in range(2, 6)], [1, 2, 3, 4])      # column A is the running number, whatever the source STT is

    def test_text_that_could_become_a_formula_stays_text_in_every_text_column(self):
        rows = [{field: DANGEROUS[(n + i) % len(DANGEROUS)] for i, field in enumerate(TEXT_FIELDS)} for n in range(len(DANGEROUS))]
        workbook = book(rows)
        sheet = workbook.active
        for number, row in enumerate(rows, 2):
            for field in TEXT_FIELDS:
                cell = sheet.cell(number, REPORT_FIELDS.index(field) + 1)
                self.assertEqual((cell.data_type, cell.value), ("s", row[field]), (field, row[field]))        # verbatim and typed as text
        self.assertEqual([c.coordinate for ws in workbook for r in ws.iter_rows() for c in r if c.data_type in {"f", "e"}], [])

    def test_text_that_looks_like_an_error_value_stays_text(self):
        sheet = book([{"mo_ta_van_de": value, "ket_qua_xu_ly": value} for value in ERROR_LITERALS]).active
        for number, value in enumerate(ERROR_LITERALS, 2):
            for column in ("E", "N"):
                self.assertEqual((sheet[f"{column}{number}"].data_type, sheet[f"{column}{number}"].value), ("s", value))

    def test_empty_stays_empty_zero_stays_zero_and_nothing_becomes_the_word_none(self):
        sheet = book([{"stt": 1, "mo_ta_van_de": "Có nội dung"}, {"stt": 2, "mo_ta_van_de": "Chi phí 0", "chi_phi_xu_ly": Decimal("0"),
                                                                 "canh_bao_loi_lap_noi_bo": False, "canh_bao_qua_han": False}]).active
        for column in "CFGHKMNOPQRST":
            self.assertIsNone(sheet[f"{column}2"].value, column)                       # a missing value is an empty cell, not 0, "" or "None"
        self.assertEqual(sheet["M3"].value, 0)                                         # a recorded 0 is a value
        self.assertIsNone(sheet["M2"].value)
        self.assertIs(sheet["I3"].value, False)
        self.assertIs(sheet["L3"].value, False)
        self.assertIsNone(sheet["L2"].value)                                           # no flag was given: nothing is invented
        self.assertFalse([c.value for row in sheet.iter_rows(min_row=2) for c in row if c.value in ("None", "nan", "NaT")])

    def test_the_status_sheet_is_text_safe_and_leaves_the_a_t_sheet_unchanged(self):
        rows = [{"_issue_id": "i1", "stt": 5, "du_an": "=EVIL()", "mo_ta_van_de": "@SUM(1+1)", "_status": "confirmed", "_reviewer": "=cmd", "_filename": "+x.pdf"},
                {"_issue_id": "i2", "stt": 6, "du_an": "Dự án", "mo_ta_van_de": "Lỗi", "_status": "rejected", "_reject_reason": '=HYPERLINK("http://x")',
                 "_reviewer": "-1+1", "_filename": "y.pdf"}]
        plain, with_status = book(rows[:1]).active, book(rows[:1], rows)
        self.assertEqual([[c.value for c in r] for r in plain.iter_rows()], [[c.value for c in r] for r in with_status["HANDOVER"].iter_rows()])
        status = with_status["Trạng thái duyệt"]
        self.assertEqual(status.max_row, 3)
        for row in status.iter_rows(min_row=2):
            for cell in row:
                if isinstance(cell.value, str):
                    self.assertEqual(cell.data_type, "s", (cell.coordinate, cell.value))
        self.assertEqual(status["F3"].value, '=HYPERLINK("http://x")')
        self.assertEqual([c.coordinate for ws in with_status for r in ws.iter_rows() for c in r if c.data_type in {"f", "e"}], [])

    def test_text_beyond_the_excel_cell_limit_does_not_break_the_export(self):
        cell = book([{"mo_ta_van_de": "x" * 40000}]).active["E2"]
        self.assertEqual(len(cell.value), 32767)                                       # Excel's own limit: the tail is cut, the file is still produced

    def test_control_characters_from_a_pdf_do_not_break_the_export(self):
        # Regression (2026-11-19): openpyxl refuses \x01-\x08, \x0b, \x0c, \x0e-\x1f; one such character used to make the whole export raise
        # IllegalCharacterError. The export copy now replaces them and keeps everything else.
        for char in ("\x0b", "\x0c", "\x07", "\x1f", "\x01", "\x08", "\x0e"):
            self.assertIn("Lỗi", book([{"mo_ta_van_de": f"Lỗi{char}xuống dòng"}]).active["E2"].value, repr(char))

    def test_control_characters_are_replaced_and_valid_text_is_kept(self):
        source = "Đường ống nước ưu tiên:\tcột A\nxuống dòng\r\nvà ký tự lạ\x0bdòng\x0ctrang\x1fchữ\x07\x01\x08\x0e"
        expected = "Đường ống nước ưu tiên:\tcột A\nxuống dòng\r\nvà ký tự lạ\ndòng\ntrang chữ"
        row = {"mo_ta_van_de": source, "du_an": "Dự án\x01 Một", "vi_tri_pham_vi": "Tầng\x0b2", "phuong_an_xu_ly": "=SUM(1)\x07"}
        sheet = book([row]).active
        self.assertEqual(sheet["E2"].value, expected)                                  # Vietnamese, tab, LF and CRLF survive
        self.assertEqual((sheet["B2"].value, sheet["D2"].value), ("Dự án Một", "Tầng\n2"))
        self.assertEqual((sheet["H2"].value, sheet["H2"].data_type), ("=SUM(1)", "s"))  # cleaned first, still text and never a formula
        self.assertEqual(row["mo_ta_van_de"], source)                                  # the caller's row (the stored issue) is not modified

    def test_the_contract_is_unchanged_when_a_row_has_control_characters(self):
        dirty = [{"stt": 1, "mo_ta_van_de": "a\x0bb", "du_an": "P"}, {"stt": 2, "mo_ta_van_de": "clean", "du_an": "P"}]
        status = [{"_issue_id": "i1", "stt": 1, "du_an": "P\x01", "mo_ta_van_de": "a\x0bb", "_status": "rejected", "_reject_reason": "lý\x1fdo",
                   "_reviewer": "An\x07", "_filename": "f\x08.pdf"}]
        workbook = book(dirty, status)
        sheet = workbook["HANDOVER"]
        self.assertEqual(workbook.sheetnames, ["HANDOVER", "Trạng thái duyệt"])
        self.assertEqual([c.value for c in sheet[1]], list(EXPORT_HEADERS))            # 20 approved headers, same order
        self.assertEqual((sheet.max_column, sheet.max_row), (20, 3))
        self.assertEqual([sheet["A2"].value, sheet["A3"].value], [1, 2])
        self.assertEqual(sheet["E2"].value, "a\nb")
        row = [c.value for c in workbook["Trạng thái duyệt"][2]]
        self.assertEqual(row[1:8], ["P", "f.pdf", "a\nb", "Đã từ chối", "lý do", None, "An"])     # no review time: an empty cell, not a text
        self.assertEqual(workbook["Trạng thái duyệt"].max_column, 9)                   # STT nguồn … Dòng trong sheet HANDOVER

if __name__ == "__main__":
    unittest.main()
