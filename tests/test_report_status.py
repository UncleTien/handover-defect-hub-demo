"""Báo cáo: newest review activity first, review status and rejection reason, Excel sheet with the status, A–T contract kept.

Needs HANDOVER_TEST_POSTGRES=1 and a disposable database at alembic head.
"""
import os
import time
import unittest
from datetime import timedelta, timezone
from io import BytesIO
from uuid import uuid4

from openpyxl import load_workbook
from sqlalchemy import select

from models import Issue, Project, ReviewEvent, UploadBatch
from repositories.session import create_sessions
from services.export_headers import EXPORT_HEADERS
from services.issue_review_service import review_issues
from services.report_service import (STATUS_COLUMNS, confirmed_rows, document_order, export_excel, reject_reason, report_rows,
                                     status_cells)

POSTGRES = unittest.skipUnless(os.getenv("HANDOVER_TEST_POSTGRES") == "1", "Requires disposable PostgreSQL")
TZ = timezone(timedelta(hours=7))


@POSTGRES
class ReportStatusTest(unittest.TestCase):
    def setUp(self):
        self.sessions = create_sessions()
        self.project = uuid4()
        self.batch = uuid4()
        self.ids = {n: uuid4() for n in range(1, 6)}
        with self.sessions.begin() as session:
            session.add(Project(id=self.project, ten_du_an=f"Sample Hospital Report {self.project}"))
            session.flush()
            session.add(UploadBatch(id=self.batch, project_id=self.project, original_filename="bao-cao.pdf", storage_path="x/bao-cao.pdf",
                                    media_type="application/pdf", file_size_bytes=1, status="completed", uploaded_by="t"))
            session.flush()
            for n, issue_id in self.ids.items():
                session.add(Issue(id=issue_id, batch_id=self.batch, project_id=self.project, stt=n, du_an=f"Sample Hospital Report {self.project}",
                                  mo_ta_van_de=f"Lỗi số {n}", source_locator={"page": 1}))

    def rows(self):
        with self.sessions() as session:
            return report_rows(session, [self.project])

    def test_untouched_issues_keep_document_order_and_are_pending(self):
        rows = self.rows()
        self.assertEqual([r["stt"] for r in rows], [1, 2, 3, 4, 5])
        self.assertEqual({r["_status"] for r in rows}, {"pending_review"})
        self.assertEqual({status_cells(r, TZ)[0] for r in rows}, {"Chờ duyệt"})

    def test_the_latest_review_action_moves_to_the_top_whatever_its_stt(self):
        review_issues(self.sessions, [self.ids[4]], "An", "confirmed")
        time.sleep(0.02)
        review_issues(self.sessions, [self.ids[2]], "Bình", "rejected", reason="Trùng với dòng 7")
        time.sleep(0.02)
        review_issues(self.sessions, [self.ids[5]], "An", "confirmed")
        rows = self.rows()
        self.assertEqual([r["stt"] for r in rows[:3]], [5, 2, 4])                 # newest action first, not STT order
        self.assertEqual([r["stt"] for r in rows[3:]], [1, 3])                    # then the untouched ones in document order
        rejected = rows[1]
        self.assertEqual((rejected["_status"], rejected["_reject_reason"], rejected["_reviewer"]), ("rejected", "Trùng với dòng 7", "Bình"))
        label, reason, at, reviewer = status_cells(rejected, TZ)
        self.assertEqual((label, reason, reviewer), ("Đã từ chối", "Trùng với dòng 7", "Bình"))
        self.assertRegex(at, r"^\d{2}/\d{2}/\d{4} \d{2}:\d{2}$")
        self.assertEqual(rows[0]["_reject_reason"], "")                            # only a rejection carries a reason

    def test_one_event_per_review_and_the_reason_is_not_lost_or_duplicated(self):
        review_issues(self.sessions, [self.ids[1]], "An", "rejected", reason="  Sai dự án  ")
        with self.sessions() as session:
            events = list(session.scalars(select(ReviewEvent).where(ReviewEvent.issue_id == self.ids[1])))
        self.assertEqual([(e.action, e.actor, reject_reason(e.changes)) for e in events], [("rejected", "An", "Sai dự án")])
        self.assertEqual(sum(1 for r in self.rows() if r["_issue_id"] == self.ids[1]), 1)
        with self.assertRaises(ValueError):                                         # a decided issue cannot be decided twice
            review_issues(self.sessions, [self.ids[1]], "An", "rejected", reason="lần hai")

    def test_a_rejection_without_a_reason_is_shown_as_missing_not_invented(self):
        review_issues(self.sessions, [self.ids[3]], "An", "rejected")
        row = next(r for r in self.rows() if r["stt"] == 3)
        self.assertEqual(status_cells(row, TZ)[1], "Chưa ghi lý do")

    def test_reason_rules(self):
        with self.assertRaises(ValueError):
            review_issues(self.sessions, [self.ids[1]], "An", "confirmed", reason="không hợp lệ khi xác nhận")
        with self.assertRaises(ValueError):
            review_issues(self.sessions, [self.ids[1]], "An", "rejected", reason="x" * 501)
        with self.assertRaises(ValueError):
            review_issues(self.sessions, [self.ids[1]], "An", "rejected", reason="a\x00b")
        self.assertEqual({r["_status"] for r in self.rows()}, {"pending_review"})   # nothing was written by the refused calls

    def test_totals_and_the_a_t_sheet_use_confirmed_issues_only(self):
        review_issues(self.sessions, [self.ids[1]], "An", "confirmed")
        review_issues(self.sessions, [self.ids[2]], "An", "rejected", reason="Sai")
        with self.sessions() as session:
            confirmed = confirmed_rows(session, [self.project])
        self.assertEqual([r["stt"] for r in confirmed], [1])
        rows = self.rows()
        at_rows = document_order([r for r in rows if r["_status"] == "confirmed"])
        book = load_workbook(BytesIO(export_excel(at_rows, rows, TZ)))
        self.assertEqual(book.sheetnames, ["HANDOVER", "Trạng thái duyệt"])
        sheet = book["HANDOVER"]
        self.assertEqual([c.value for c in sheet[1]], list(EXPORT_HEADERS))        # the A–T contract is untouched
        self.assertEqual(sheet.max_row, 2)
        status = book["Trạng thái duyệt"]
        header = [c.value for c in status[1]]
        self.assertTrue(set(STATUS_COLUMNS) <= set(header))
        by_stt = {row[0].value: [c.value for c in row] for row in status.iter_rows(min_row=2)}
        self.assertEqual(len(by_stt), 5)
        self.assertEqual(by_stt[2][header.index("Trạng thái duyệt")], "Đã từ chối")
        self.assertEqual(by_stt[2][header.index("Lý do từ chối")], "Sai")
        self.assertEqual(by_stt[1][header.index("Dòng trong sheet HANDOVER")], 1)
        self.assertIsNone(by_stt[3][header.index("Dòng trong sheet HANDOVER")])

    def test_without_status_rows_the_workbook_is_the_original_single_sheet(self):
        review_issues(self.sessions, [self.ids[1]], "An", "confirmed")
        with self.sessions() as session:
            rows = confirmed_rows(session, [self.project])
        self.assertEqual(load_workbook(BytesIO(export_excel(rows))).sheetnames, ["HANDOVER"])

    def test_legacy_null_project_name_is_derived_for_review_report_and_excel(self):
        with self.sessions.begin() as session:
            issue = session.get(Issue, self.ids[1])
            issue.du_an = None
            issue.review_status = "confirmed"
            expected = session.get(Project, self.project).ten_du_an
        with self.sessions() as session:
            confirmed = confirmed_rows(session, [self.project])
            listed = report_rows(session, [self.project])
        self.assertEqual(confirmed[0]["du_an"], expected)
        self.assertEqual(next(row for row in listed if row["stt"] == 1)["du_an"], expected)
        sheet = load_workbook(BytesIO(export_excel(confirmed))).active
        self.assertEqual(sheet["B2"].value, expected)

    def test_confirming_a_legacy_null_project_name_persists_the_authoritative_project(self):
        with self.sessions.begin() as session:
            session.get(Issue, self.ids[1]).du_an = None
            expected = session.get(Project, self.project).ten_du_an
        review_issues(self.sessions, [self.ids[1]], "An", "confirmed")
        with self.sessions() as session:
            issue = session.get(Issue, self.ids[1])
            event = session.scalar(select(ReviewEvent).where(ReviewEvent.issue_id == self.ids[1]))
        self.assertEqual(issue.du_an, expected)
        self.assertEqual(event.changes["du_an"], {"old": None, "new": expected})

    def test_a_reason_that_looks_like_a_formula_is_stored_as_text(self):
        review_issues(self.sessions, [self.ids[1]], "An", "rejected", reason="=HYPERLINK(\"http://x\")")
        rows = self.rows()
        book = load_workbook(BytesIO(export_excel([], rows, TZ)))
        cells = [c for row in book["Trạng thái duyệt"].iter_rows(min_row=2) for c in row if c.value and str(c.value).startswith("=")]
        self.assertTrue(cells)
        self.assertTrue(all(c.data_type == "s" for c in cells))

    def test_document_order_is_independent_of_the_screen_order(self):
        review_issues(self.sessions, [self.ids[5]], "An", "confirmed")
        review_issues(self.sessions, [self.ids[1]], "An", "confirmed")
        confirmed = [r for r in self.rows() if r["_status"] == "confirmed"]
        self.assertEqual([r["stt"] for r in confirmed], [1, 5])
        self.assertEqual([r["stt"] for r in document_order(list(reversed(confirmed)))], [1, 5])

    def test_the_pending_batch_filter_hides_unfinished_documents(self):
        with self.sessions.begin() as session:
            session.get(UploadBatch, self.batch).status = "processing"
        self.assertEqual(self.rows(), [])


if __name__ == "__main__":
    unittest.main()
