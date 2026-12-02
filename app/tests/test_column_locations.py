"""Highlights must describe the current physical PDF and exact old text ranges."""
from pathlib import Path
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import column_evidence as columns
import column_locations as locations


class ColumnLocationTests(unittest.TestCase):
    def fixture(self, rotation=0, crop=False, duplicate=False):
        from reportlab.pdfbase.pdfmetrics import stringWidth
        from reportlab.pdfgen import canvas
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pdf = Path(tmp.name) / 'original.pdf'
        layout = pdf.with_suffix('.layout.jsonl')
        paper = canvas.Canvas(str(pdf), pagesize=(600, 800))
        paper.setPageRotation(rotation)
        if crop:
            paper.setCropBox((45, 60, 595, 790))
        lines = []
        for i in range(7):
            y = 690 - i * 22
            pair = []
            for side, x in [('Left', 66), ('Right', 335)]:
                value = f'{side} original text on line {i}'
                if i == 1 and duplicate:
                    value = 'Repeated anywhere on the page'
                paper.drawString(x, y, value)
                pair.append({'t': value, 'x0': x, 'x1': x + stringWidth(value, 'Helvetica', 12),
                             'top': 800 - y - 10, 'k': 'body', 'col': 0})
            if i == 2:
                # The legacy layout combined both columns into one long box.
                lines.append(dict(pair[0], t=''.join(row['t'] for row in pair), x1=pair[1]['x1']))
            else:
                lines.extend(pair)
        paper.save()
        layout.write_text(json.dumps({'page': 1, 'w': 600, 'h': 800, 'lines': lines}) + '\n')
        return pdf, layout

    def get(self, pdf, layout, text):
        seg = {'original_text': text, 'text': 'Edited by the operator'}
        stamps = columns._pdf_stamp(pdf), columns._pdf_stamp(layout)
        locations.attach(str(pdf), str(layout), stamps, 1, [seg])
        return seg['locations']

    def test_splits_archived_full_width_row_into_two_real_marks_and_clips_endpoint_glyphs(self):
        pdf, layout = self.fixture()
        old = 'text on line 1Left original text on line 2Right original text on line 2Left original'
        marks = self.get(pdf, layout, old)
        self.assertEqual([m['side'] for m in marks], ['right', 'left', 'right', 'left'])
        self.assertEqual(''.join(m['text'] for m in marks), old)
        for mark in marks:
            self.assertEqual(mark['text'], old[mark['start']:mark['end']])
            a, b, c, d = mark['box']
            self.assertTrue(0 < a < c < 1 and 0 < b < d < 1)
            self.assertTrue(c < .5 if mark['side'] == 'left' else a > .5)
        self.assertGreater(marks[0]['box'][0], marks[2]['box'][0])
        self.assertLess(marks[-1]['box'][2], marks[1]['box'][2])

    def test_duplicate_newer_original_crop_or_rotation_never_use_stale_boxes(self):
        pdf, layout = self.fixture(duplicate=True)
        self.assertEqual(self.get(pdf, layout, 'Repeated anywhere on the page'), [])
        text = 'Left original text on line 3'
        self.assertTrue(self.get(pdf, layout, text))
        future = layout.stat().st_mtime_ns + 1_000_000
        os.utime(pdf, ns=(future, future))
        self.assertEqual(self.get(pdf, layout, text), [])
        for kwargs in ({'rotation': 90}, {'rotation': 180}, {'crop': True}):
            with self.subTest(kwargs=kwargs):
                pdf, layout = self.fixture(**kwargs)
                self.assertEqual(self.get(pdf, layout, text), [])

    def test_normalized_matches_return_original_unicode_offsets_and_leave_gaps(self):
        text = '𠮷 另\n外 原文 位置信息已失'
        boxes = [(10 + i, 10, 11 + i, 13) for i in range(6)]
        located = [(0, '𠮷另外原文', boxes[:5])]
        result = locations._locations(text, '𠮷另外原文位置信息已失', located, 100, 100, 50)
        self.assertEqual([(r['start'], r['end'], r['text']) for r in result], [(0, 8, text[:8])])
        self.assertEqual(result[0]['box'], [.1, .1, .15, .13])

    def test_inexact_legacy_paragraph_can_only_use_long_unique_native_lines(self):
        pdf, layout = self.fixture()
        old = 'missing at beginning / Right original text on line 3 / unknown at end'
        marks = self.get(pdf, layout, old)
        self.assertEqual([m['text'] for m in marks], ['Right original text on line 3'])
        self.assertEqual(self.get(pdf, layout, 'right original text on line (wrong)'), [])


if __name__ == '__main__':
    unittest.main()
