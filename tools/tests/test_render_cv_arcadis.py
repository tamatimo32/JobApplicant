"""Regression tests for the big-companies (Arcadis-style) CV renderer."""
import copy
import json
import pathlib
import tempfile
import unittest

import pymupdf

from tools import render_cv_arcadis as R

ROOT = pathlib.Path(__file__).resolve().parents[2]
SAMPLE = ROOT / "applications" / "2026-11-life-sciences-data-analyst-powerbi" / "content.en.json"


class ArcadisRendererTest(unittest.TestCase):
    def test_sample_renders_on_one_page_with_photo_and_bold(self):
        content = json.loads(SAMPLE.read_text(encoding="utf-8"))
        content["experience"][1]["bullets"][0] = "Built **Power BI** dashboards for reporting."
        with tempfile.TemporaryDirectory() as tmp:
            out = pathlib.Path(tmp) / "cv.pdf"
            R.build(content, str(out))
            doc = pymupdf.open(str(out))
            self.assertEqual(doc.page_count, 1)
            self.assertGreaterEqual(len(doc[0].get_images()), 1)
            text = doc[0].get_text()
            self.assertIn("THOMAS CHACRA", text)
            self.assertIn("Summary", text)
            self.assertIn("Profiles", text)
            self.assertIn("Experience", text)
            spans = [s for b in doc[0].get_text("dict")["blocks"] for l in b.get("lines", [])
                     for s in l["spans"]]
            self.assertTrue(any("Bold" in s["font"] and "Power BI" in s["text"] for s in spans))

    def test_markup_escapes_and_bolds(self):
        self.assertEqual(R._md("Built **Power BI** & Excel <x>"),
                         "Built <b>Power BI</b> &amp; Excel &lt;x&gt;")

    def test_overflow_is_an_error_not_a_shrink(self):
        content = json.loads(SAMPLE.read_text(encoding="utf-8"))
        content = copy.deepcopy(content)
        content["experience"] = content["experience"] * 12
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(R.LayoutOverflow):
                R.build(content, str(pathlib.Path(tmp) / "long.pdf"))


if __name__ == "__main__":
    unittest.main()
