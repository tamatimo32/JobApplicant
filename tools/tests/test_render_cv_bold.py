"""Regression tests for bold job keywords in the master CV."""
import copy
import json
import pathlib
import tempfile
import unittest

import pymupdf

from tools import render_cv

ROOT = pathlib.Path(__file__).resolve().parents[2]


class BoldKeywordsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        render_cv.register_fonts()

    def test_markup_and_wrapping_preserve_punctuation_and_fonts(self):
        lines = render_cv.wrap_bold('Worked on **carbon footprints**, and **Power BI**.', 10, 100)
        self.assertEqual(' '.join(''.join(t for t, _ in line) for line in lines),
                         'Worked on carbon footprints, and Power BI.')
        flat = [run for line in lines for run in line]
        self.assertIn(('carbon', 'Aptos-Bold'), flat)
        self.assertIn((',', 'Aptos'), flat)
        for line in lines:
            self.assertLessEqual(sum(render_cv.tw(t, f, 10) for t, f in line), 100)

    def test_invalid_markup_fails(self):
        for text in ('unclosed **keyword', 'empty **** marker'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                render_cv.bold_runs(text)

    def test_pdf_contains_real_bold_for_summary_bullets_and_sidebar(self):
        data = json.loads((ROOT / 'tools/fixtures/master_content.json').read_text())
        data = copy.deepcopy(data)
        data['summary'] = 'Environmental Bioengineer with **carbon accounting** experience.'
        data['experience'][0]['bullets'][0] = 'Structured **environmental data**, for reporting.'
        data['sidebar'][0]['paras'] = ['Climate : Experience with **GHG Protocol**.']
        data['sidebar'][1]['lines'] = ['**Power BI**, Excel']
        data['sidebar'][2]['items'] = ['**Analytical** mindset']
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / 'cv.pdf'
            render_cv.build(data, str(path))
            doc = pymupdf.open(path)
            spans = [span for block in doc[0].get_text('dict')['blocks'] if block['type'] == 0
                     for line in block['lines'] for span in line['spans']]
            for keyword in ('carbon', 'environmental', 'GHG', 'Power', 'Analytical'):
                self.assertTrue(any(keyword in s['text'] and 'Bold' in s['font'] for s in spans), keyword)
            self.assertNotIn('**', doc[0].get_text())
            self.assertIn('environmental data,', doc[0].get_text())
            doc.close()


if __name__ == '__main__':
    unittest.main()
