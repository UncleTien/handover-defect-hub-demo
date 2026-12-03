import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from services.project_alias import ProjectNames, display_project_name


class AliasTest(unittest.TestCase):
    def setUp(self):
        patcher = patch.dict(os.environ, {}, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("HANDOVER_PROJECT_ALIAS", None)
        os.environ.pop("PROJECT_ALIAS_SOURCE", None)
        os.environ.pop("PROJECT_ALIAS_DISPLAY", None)

    def test_the_four_catalogue_names_get_the_demo_brand(self):
        names = {"Sample Hospital Miền Nam": "Demo Hospital Miền Nam", "Sample Hospital Beta": "Demo Hospital Beta",
                 "Sample Hospital Gamma": "Demo Hospital Gamma", "Sample Hospital Alpha": "Demo Hospital Alpha"}
        for real, shown in names.items():
            self.assertEqual(display_project_name(real), shown)

    def test_other_text_and_empty_values_pass_through(self):
        self.assertEqual(display_project_name("Bệnh viện Sample Hospital Miền Nam"), "Bệnh viện Demo Hospital Miền Nam")
        self.assertEqual(display_project_name("Bệnh viện HIHI"), "Bệnh viện HIHI")
        self.assertIsNone(display_project_name(None))
        self.assertEqual(display_project_name(""), "")
        with patch.dict(os.environ, {"PROJECT_ALIAS_SOURCE": "Example Health", "PROJECT_ALIAS_DISPLAY": "Demo"}):
            self.assertEqual(display_project_name("example health Campus"), "Demo Campus")
            self.assertEqual(display_project_name("Sample Hospital Campus"), "Sample Hospital Campus")

    def test_it_can_be_switched_off(self):
        os.environ["HANDOVER_PROJECT_ALIAS"] = "off"
        self.assertEqual(display_project_name("Sample Hospital Miền Nam"), "Sample Hospital Miền Nam")

    def test_project_names_keeps_ids_and_remembers_the_real_names(self):
        first, second = uuid4(), uuid4()
        names = ProjectNames({first: "Sample Hospital Miền Nam", second: "Khác"})
        self.assertEqual(names[first], "Demo Hospital Miền Nam")
        self.assertEqual(names.raw[first], "Sample Hospital Miền Nam")       # rules that compare with stored data use the real name
        self.assertEqual(list(names), [first, second])


if __name__ == "__main__":
    unittest.main()
