import unittest

from services.upload_service import UploadError, validate_pdf


class UploadTest(unittest.TestCase):
    def test_rejects_unsupported_files(self):
        for name, content in [("test.xlsx", b"%PDF-1.7\n"), ("a.pdf", b"image"), ("a.pdf", b"")]:
            with self.subTest(name=name), self.assertRaises(UploadError):
                validate_pdf(name, content, 100)

    def test_path_is_reduced_to_basename(self):
        self.assertEqual(validate_pdf("../a.pdf", b"%PDF-1.7\n", 100), "a.pdf")
