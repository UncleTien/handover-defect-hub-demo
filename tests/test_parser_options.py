"""Parser mode flag (legacy / v2): configuration, ContextVar behaviour, thread isolation. No PDF, no OCR, no database."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import os
import threading
import unittest
from unittest import mock

from config.settings import ConfigurationError, Settings
from parsers import options as po
from parsers import pdf_parser


def settings(**kw):
    return Settings(upload_dir=Path("."), max_file_size=1, model_id="m", api_key="k", timeout=1, chunk_rows=50, cost_report=Path("c.md"), **kw)


class OptionsTest(unittest.TestCase):
    def test_default_is_legacy_with_stt_recovery_off(self):
        self.assertEqual(po.current(), po.ParserOptions("legacy", False))
        self.assertFalse(po.current().is_v2)

    def test_parse_mode_missing_or_blank_is_legacy(self):
        for value in (None, "", "   ", "\t"):
            self.assertEqual(po.parse_mode(value), "legacy")

    def test_parse_mode_accepts_both_modes_case_and_space_insensitively(self):
        self.assertEqual(po.parse_mode(" V2 "), "v2")
        self.assertEqual(po.parse_mode("Legacy"), "legacy")

    def test_unknown_values_are_errors_not_defaults(self):
        for value in ("v3", "true", "1", "on", "legacy,v2", "v 2", "none"):
            with self.assertRaises(po.ParserOptionError, msg=value):
                po.parse_mode(value)
        with self.assertRaises(po.ParserOptionError):
            po.ParserOptions(mode="fast")
        with self.assertRaises(po.ParserOptionError):
            po.ParserOptions(stt_recovery="yes")

    def test_version_strings_keep_the_legacy_one_unchanged(self):
        self.assertEqual(po.parser_version(None, "pdf-parser-v8"), "pdf-parser-v8")
        self.assertEqual(po.parser_version(po.ParserOptions("v2"), "pdf-parser-v8"), "pdf-parser-v8+grid-v2+ocr-scale")
        self.assertEqual(po.parser_version(po.ParserOptions("v2", True), "pdf-parser-v8"), "pdf-parser-v8+grid-v2+ocr-scale+stt-recovery")


class SettingsFlagTest(unittest.TestCase):
    def load(self, value):
        env = {k: v for k, v in os.environ.items() if k != "PDF_PARSER_MODE"}
        if value is not None:
            env["PDF_PARSER_MODE"] = value
        with mock.patch.dict(os.environ, env, clear=True), mock.patch("config.settings.load_dotenv"):
            return Settings.load()

    def test_missing_or_blank_configuration_is_legacy(self):
        for value in (None, "", "  "):
            self.assertEqual(self.load(value).pdf_parser_mode, "legacy")
            self.assertEqual(self.load(value).parser_options(), po.ParserOptions("legacy", False))

    def test_v2_is_selectable(self):
        self.assertEqual(self.load("v2").parser_options().mode, "v2")

    def test_invalid_configuration_is_a_clear_error(self):
        with self.assertRaises(ConfigurationError) as caught:
            self.load("v3")
        self.assertIn("PDF_PARSER_MODE", str(caught.exception))

    def test_a_settings_object_built_by_hand_with_a_bad_mode_also_fails_loudly(self):
        with self.assertRaises(ConfigurationError):
            settings(pdf_parser_mode="v9").parser_options()

    def test_settings_default_and_positional_construction_still_work(self):
        self.assertEqual(settings().pdf_parser_mode, "legacy")
        positional = Settings(Path("."), 1, "m", "k", 1, 50, Path("c.md"))        # the shape used by existing tests
        self.assertEqual(positional.parser_options().mode, "legacy")

    def test_the_pipeline_can_never_enable_stt_recovery_from_settings(self):
        self.assertFalse(settings(pdf_parser_mode="v2").parser_options().stt_recovery)
        self.assertFalse(hasattr(Settings, "pdf_stt_recovery"))


class ThreadIsolationTest(unittest.TestCase):
    def test_two_documents_in_different_modes_at_the_same_time_do_not_see_each_other(self):
        barrier = threading.Barrier(2)
        # patch.object is process-wide, so one shared stand-in records what each thread sees, under the thread's own label
        seen = {"A": [], "B": []}

        def shared(path, name, **kwargs):
            mine = threading.current_thread().name
            before = po.current()
            barrier.wait(timeout=5)
            after = po.current()
            seen[mine].append((before.mode, after.mode))
            return po.current().mode

        with mock.patch.object(pdf_parser, "_parse_pdf", shared), ThreadPoolExecutor(max_workers=2, thread_name_prefix="x") as pool:
            def task(label, options):
                threading.current_thread().name = label
                return pdf_parser.parse_pdf(Path("x.pdf"), "x.pdf", options=options)
            a = pool.submit(task, "A", po.ParserOptions("v2"))
            b = pool.submit(task, "B", po.ParserOptions("legacy"))
            self.assertEqual((a.result(timeout=10), b.result(timeout=10)), ("v2", "legacy"))
        self.assertEqual(seen["A"], [("v2", "v2")])
        self.assertEqual(seen["B"], [("legacy", "legacy")])

    def test_many_alternating_documents_on_a_small_pool_keep_their_own_mode(self):
        def shared(path, name, **kwargs):
            return po.current().mode
        with mock.patch.object(pdf_parser, "_parse_pdf", shared), ThreadPoolExecutor(max_workers=3) as pool:
            wanted = ["v2" if i % 3 == 0 else "legacy" for i in range(60)]
            futures = [pool.submit(pdf_parser.parse_pdf, Path("x.pdf"), "x.pdf", options=po.ParserOptions(mode)) for mode in wanted]
            self.assertEqual([f.result(timeout=10) for f in futures], wanted)

    def test_the_mode_does_not_survive_the_call_in_a_reused_worker_thread(self):
        with ThreadPoolExecutor(max_workers=1) as pool:
            with mock.patch.object(pdf_parser, "_parse_pdf", lambda *a, **k: po.current().mode):
                self.assertEqual(pool.submit(pdf_parser.parse_pdf, Path("x"), "x", options=po.ParserOptions("v2")).result(), "v2")
            self.assertEqual(pool.submit(po.current).result(), po.ParserOptions("legacy", False))      # same thread, afterwards
            with mock.patch.object(pdf_parser, "_parse_pdf", lambda *a, **k: po.current().mode):
                self.assertEqual(pool.submit(pdf_parser.parse_pdf, Path("x"), "x").result(), "legacy")  # options=None is legacy, not "whatever was there"

    def test_an_exception_in_the_parser_still_restores_the_mode(self):
        def failing(*a, **k):
            raise RuntimeError("boom")
        with ThreadPoolExecutor(max_workers=1) as pool, mock.patch.object(pdf_parser, "_parse_pdf", failing):
            with self.assertRaises(RuntimeError):
                pool.submit(pdf_parser.parse_pdf, Path("x"), "x", options=po.ParserOptions("v2")).result()
            self.assertEqual(pool.submit(po.current).result(), po.ParserOptions("legacy", False))

    def test_a_pdf_error_from_the_real_parser_restores_the_mode(self):
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(pdf_parser.parse_pdf, Path("/nonexistent/none.pdf"), "none.pdf", options=po.ParserOptions("v2"))
            with self.assertRaises(Exception):
                future.result()
            self.assertEqual(pool.submit(po.current).result().mode, "legacy")

    def test_use_restores_on_exit_and_on_error_in_the_calling_thread(self):
        with po.use(po.ParserOptions("v2")):
            self.assertEqual(po.current().mode, "v2")
            with po.use(po.ParserOptions("legacy")):
                self.assertEqual(po.current().mode, "legacy")
            self.assertEqual(po.current().mode, "v2")
        self.assertEqual(po.current().mode, "legacy")
        with self.assertRaises(KeyError):
            with po.use(po.ParserOptions("v2")):
                raise KeyError("x")
        self.assertEqual(po.current().mode, "legacy")

    def test_use_none_means_legacy(self):
        with po.use(po.ParserOptions("v2")):
            with po.use(None):
                self.assertEqual(po.current().mode, "legacy")

    def test_a_new_thread_starts_in_legacy_even_while_the_caller_is_in_v2(self):
        seen = []
        with po.use(po.ParserOptions("v2")):
            t = threading.Thread(target=lambda: seen.append(po.current().mode))
            t.start()
            t.join()
        self.assertEqual(seen, ["legacy"])


class GridSelectionTest(unittest.TestCase):
    def test_detect_grid_follows_the_current_mode_and_an_explicit_argument_wins(self):
        from parsers import ocr_grid
        image = object()
        with mock.patch.object(ocr_grid, "detect_grid_at_threshold", return_value="legacy-grid") as old, \
             mock.patch.object(ocr_grid, "detect_grid_at_threshold_v2", return_value="v2-grid") as new:
            self.assertEqual(ocr_grid.detect_grid(image), "legacy-grid")
            with po.use(po.ParserOptions("v2")):
                self.assertEqual(ocr_grid.detect_grid(image), "v2-grid")
                self.assertEqual(ocr_grid.detect_grid(image, v2=False), "legacy-grid")
            self.assertEqual(ocr_grid.detect_grid(image, v2=True), "v2-grid")
            self.assertEqual(ocr_grid.detect_grid(image), "legacy-grid")
        self.assertTrue(old.called and new.called)

    def test_extract_scan_grid_tries_the_continuation_only_in_v2(self):
        from unittest.mock import MagicMock
        page = MagicMock()
        page.to_image.return_value.original.__enter__.return_value = None
        for mode, expected in (("legacy", 0), ("v2", 1)):
            calls = []
            fake_image = pdf_parser.Image.new("RGB", (10, 10))
            page.to_image.return_value.original.__enter__.return_value = fake_image
            with po.use(po.ParserOptions(mode)), mock.patch.object(pdf_parser, "detect_grid", return_value=None), \
                 mock.patch.object(pdf_parser, "inherited_grid", side_effect=lambda *a: calls.append(1)):
                self.assertIsNone(pdf_parser.extract_scan_grid(page, "vie+eng", None))
            self.assertEqual(len(calls), expected, mode)


class PipelineWiringTest(unittest.TestCase):
    def run_batch(self, mode):
        from services import pdf_extraction_agent as agent
        project = mock.MagicMock(id="p1", ten_du_an="Dự án", ma_du_an=None)
        sessions = mock.MagicMock()
        session = sessions.return_value.__enter__.return_value
        session.scalars.return_value = [project]
        batch = mock.MagicMock(id="b1", project_id="p1", storage_path="x.pdf", original_filename="x.pdf")
        captured = {}

        def fake_parse(path, name, **kwargs):
            captured.update(kwargs)
            raise agent.PdfParseError("stop here")
        notes = []
        with mock.patch.object(agent, "parse_pdf", fake_parse), mock.patch.object(agent, "resolve_upload", return_value=Path("x.pdf")), \
             mock.patch.object(agent, "record_batch_note", lambda *a, **k: notes.append(k)), mock.patch.object(agent, "finish_batch"):
            status = agent.run_claimed_batch(sessions, settings(pdf_parser_mode=mode), batch, None)
        return status, captured, notes

    def test_the_pipeline_passes_the_configured_mode_to_the_parser(self):
        for mode in ("legacy", "v2"):
            status, captured, _ = self.run_batch(mode)
            self.assertEqual(status, "failed")
            self.assertEqual(captured["options"], po.ParserOptions(mode, False))

    def test_an_invalid_mode_stops_the_batch_loudly_instead_of_choosing_one(self):
        with self.assertRaises(ConfigurationError):
            self.run_batch("v9")


if __name__ == "__main__":
    unittest.main()
