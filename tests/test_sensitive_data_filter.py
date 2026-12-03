import unittest
from unittest.mock import patch

from config.settings import ConfigurationError, Settings
from services.sensitive_data_filter import (
    MaskingSession,
    SensitiveDataError,
    redact_sensitive_text,
)
from services.pdf_extraction_agent import mask_mapping_payload, restore_mapping_content
from services.enrichment_service import mask_enrichment_payload, restore_enrichment_content
from services.inline_ai import document_chunks, mask_inline_payload, restore_inline_content


class MaskingSessionTest(unittest.TestCase):
    def test_masks_high_confidence_values_but_preserves_business_numbers(self):
        session = MaskingSession(("Bệnh viện Ánh Dương",))
        source = (
            "Người phụ trách: Nguyễn Văn An; email an.nguyen@example.com; "
            "điện thoại 0912 345 678; CCCD: 079203001234; "
            "Bệnh viện Ánh Dương; chi phí 1.500.000 VNĐ; ngày 25/11/2026; "
            "STT 12; thiết bị AHU-02, LT-02, SD-3.18."
        )

        masked = session.mask_text(source)

        for secret in ("Nguyễn Văn An", "an.nguyen@example.com", "0912 345 678",
                       "079203001234", "Bệnh viện Ánh Dương"):
            self.assertNotIn(secret, masked)
        for safe in ("1.500.000 VNĐ", "25/11/2026", "STT 12", "AHU-02", "LT-02", "SD-3.18"):
            self.assertIn(safe, masked)
        self.assertEqual(session.restore_text(masked), source)

    def test_placeholders_are_stable_across_chunks_and_mapping_is_not_in_payload(self):
        session = MaskingSession()
        first = session.protect({"messages": [{"content": "Email: a.person@example.com"}]})
        second = session.protect({"attachment": {"text": "Liên hệ a.person@example.com"}})

        self.assertIn("[HANDOVER_EMAIL_001]", str(first.body))
        self.assertIn("[HANDOVER_EMAIL_001]", str(second.body))
        self.assertNotIn("a.person@example.com", str(first.body) + str(second.body))
        session.assert_safe(first)
        session.assert_safe(second)

    def test_protect_masks_metadata_filename_and_nested_attachment(self):
        session = MaskingSession(("Dự án Mật",))
        protected = session.protect({
            "metadata": {"filename": "Dự án Mật - nguyen.van.a@example.com.pdf"},
            "messages": [{"content": "Nội dung kỹ thuật không đổi"}],
            "attachments": [{"text": "Người nghiệm thu: Trần Thị Bình"}],
        })

        wire = str(protected.body)
        for secret in ("Dự án Mật", "nguyen.van.a@example.com", "Trần Thị Bình"):
            self.assertNotIn(secret, wire)
        self.assertIn("Nội dung kỹ thuật không đổi", wire)
        session.assert_safe(protected)

    def test_unknown_or_malformed_placeholders_fail_closed(self):
        session = MaskingSession()
        session.mask_text("Email: a.person@example.com")

        for response in (
            "[HANDOVER_EMAIL_999]", "[HANDOVER_EMAIL_001", "[HANDOVER_OTHER_001]",
            "[handover_email_001]", "HANDOVER_EMAIL_001",
        ):
            with self.assertRaises(SensitiveDataError) as caught:
                session.restore_text(response)
            self.assertEqual(caught.exception.code, "sensitive_placeholder_unresolved")

    def test_gate_rejects_unprotected_or_tampered_payload(self):
        session = MaskingSession()
        with self.assertRaises(SensitiveDataError):
            session.assert_safe({"messages": [{"content": "a.person@example.com"}]})

        protected = session.protect({"messages": [{"content": "a.person@example.com"}]})
        protected.body["messages"][0]["content"] = "leaked@example.com"
        with self.assertRaises(SensitiveDataError) as caught:
            session.assert_safe(protected)
        self.assertEqual(caught.exception.code, "unsafe_outbound_payload")

    def test_log_redaction_never_exposes_detected_values(self):
        value = "Email a.person@example.com, điện thoại 0912 345 678, CCCD: 079203001234"
        redacted = redact_sensitive_text(value)
        self.assertNotIn("a.person@example.com", redacted)
        self.assertNotIn("0912 345 678", redacted)
        self.assertNotIn("079203001234", redacted)
        self.assertIn("[REDACTED_SENSITIVE]", redacted)


class SensitiveSettingsTest(unittest.TestCase):
    def test_default_is_enforce_and_terms_are_loaded_from_a_json_list(self):
        with patch.dict("os.environ", {
            "SENSITIVE_DATA_MODE": "enforce",
            "SENSITIVE_MASK_TERMS_JSON": '["Bệnh viện Ánh Dương", "Nhà thầu A"]',
        }, clear=False):
            settings = Settings.load()
        self.assertEqual(settings.sensitive_data_mode, "enforce")
        self.assertEqual(settings.sensitive_mask_terms, ("Bệnh viện Ánh Dương", "Nhà thầu A"))

    def test_invalid_mode_or_terms_fail_configuration(self):
        for env in (
            {"SENSITIVE_DATA_MODE": "optional"},
            {"SENSITIVE_DATA_MODE": "enforce", "SENSITIVE_MASK_TERMS_JSON": "not-json"},
            {"SENSITIVE_DATA_MODE": "enforce", "SENSITIVE_MASK_TERMS_JSON": '{"name": "x"}'},
        ):
            with self.subTest(env=env), patch.dict("os.environ", env, clear=False):
                with self.assertRaises(ConfigurationError):
                    Settings.load()


class MappingSafetyIntegrationTest(unittest.TestCase):
    def test_mapping_masks_before_send_and_restores_before_validator(self):
        session = MaskingSession()
        outbound = mask_mapping_payload(session, '{"rows": [["Email a.person@example.com"]]}')
        self.assertNotIn("a.person@example.com", outbound)
        self.assertIn("[HANDOVER_EMAIL_001]", outbound)

        response = '[{"source_row": 0, "fields": {"mo_ta_van_de": "Email [HANDOVER_EMAIL_001]"}}]'
        restored = restore_mapping_content(session, response)
        self.assertIn("a.person@example.com", restored)
        self.assertNotIn("[HANDOVER_", restored)

    def test_enrichment_and_inline_use_the_same_fail_closed_boundary(self):
        for mask_payload, restore_content in (
            (mask_enrichment_payload, restore_enrichment_content),
            (mask_inline_payload, restore_inline_content),
        ):
            with self.subTest(mask_payload=mask_payload.__name__):
                session = MaskingSession()
                outbound = mask_payload(session, '{"E": "Liên hệ a.person@example.com"}')
                self.assertNotIn("a.person@example.com", outbound)
                self.assertIn("[HANDOVER_EMAIL_001]", outbound)
                restored = restore_content(session, '{"value": "[HANDOVER_EMAIL_001]"}')
                self.assertIn("a.person@example.com", restored)

    def test_enrichment_and_inline_reject_unknown_response_placeholders(self):
        for restore_content in (restore_enrichment_content, restore_inline_content):
            with self.subTest(restore_content=restore_content.__name__):
                with self.assertRaises(SensitiveDataError):
                    restore_content(MaskingSession(), '{"value": "[HANDOVER_EMAIL_999]"}')

    def test_inline_chunks_never_mix_documents(self):
        first, second = object(), object()
        issues = [
            type("Issue", (), {"batch_id": first})(),
            type("Issue", (), {"batch_id": second})(),
            type("Issue", (), {"batch_id": first})(),
        ]
        chunks = document_chunks(issues, 10)
        self.assertEqual(len(chunks), 2)
        self.assertTrue(all(len({issue.batch_id for issue in chunk}) == 1 for chunk in chunks))


if __name__ == "__main__":
    unittest.main()
