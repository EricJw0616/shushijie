"""Native two-column reading order; synthetic coordinates, no OCR or model calls."""
import collections
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'platform' / 'engine'))
import atlas


def glyph_line(text, x, top, advance=11):
    return [{'text': char, 'x0': x + i * advance, 'x1': x + i * advance + 10,
             'top': top, 'bottom': top + 10} for i, char in enumerate(text)]


def two_columns(top=300, count=12):
    chars = []
    for i in range(count):
        chars += glyph_line('左' + '正文' * 9 + '。', 70, top + i * 19)
        chars += glyph_line('右' + '内容' * 9 + '。', 315, top + i * 19)
    return chars


def group_text(groups):
    return ['\n'.join(line['t'] for line in atlas._split_lines(chars)) for chars in groups.values()]


class PortraitColumnTests(unittest.TestCase):
    def test_fullwidth_heading_and_footer_remain_whole_outside_two_columns(self):
        heading = '通栏标题先于左右两栏正文出现'
        footer = '通栏结束语排在左右两栏正文之后'
        chars = glyph_line(heading, 230, 270) + two_columns()
        chars += glyph_line(footer, 225, 560)
        before = '\n'.join(line['t'] for line in atlas._split_lines(chars))
        self.assertLess(before.index('右'), before.rindex('左'))
        groups = atlas._reading_columns(chars, 612, 825)
        texts = group_text(groups)
        self.assertEqual(texts[0], heading)
        self.assertEqual(texts[-1], footer)
        self.assertEqual(len(texts), 4)
        self.assertNotIn('右', texts[1])
        self.assertNotIn('左', texts[2])
        self.assertEqual(collections.Counter(id(c) for c in chars),
                         collections.Counter(id(c) for group in groups.values() for c in group))

    def test_narrower_gap_on_some_rows_does_not_make_false_fullwidth_barriers(self):
        chars = two_columns()
        for char in chars:
            if char['x0'] == 279 and char['top'] in (300, 338, 376, 414):
                char['x1'] = 298  # 17 pt gap: the old line grouper merges this row.
        texts = group_text(atlas._reading_columns(chars, 612, 825))
        self.assertEqual(len(texts), 2)
        self.assertNotIn('右', texts[0])
        self.assertNotIn('左', texts[1])

    def test_real_single_column_prose_is_unchanged(self):
        chars = []
        for i in range(15):
            chars += glyph_line('这是完整单栏正文内容' * 4, 70, 280 + i * 20)
        groups = atlas._reading_columns(chars, 612, 825)
        self.assertEqual(groups, {0: chars})

    def test_short_side_by_side_labels_are_not_body_columns(self):
        chars = []
        for i in range(15):
            chars += glyph_line('左边标签', 70, 280 + i * 20)
            chars += glyph_line('右边标签', 315, 280 + i * 20)
        self.assertEqual(atlas._reading_columns(chars, 612, 825), {0: chars})
        compact = two_columns(top=300, count=6)
        self.assertIsNone(atlas._portrait_columns(compact, 612, 825))

    def test_old_spread_gutter_stays_on_its_original_path(self):
        chars = glyph_line('左' * 24, 45, 100) + glyph_line('右' * 24, 427, 100)
        gutter = atlas._detect_gutter(chars, 743, 612)
        self.assertTrue(310 < gutter < 427)
        with patch.object(atlas, '_portrait_columns', side_effect=AssertionError('must not run')):
            texts = group_text(atlas._reading_columns(chars, 743, 612))
        self.assertEqual(texts, ['左' * 24, '右' * 24])

    def test_layout_keeps_native_table_and_outputs_each_body_column_together(self):
        chars = two_columns()
        caption = '表一两种训练内容的区别说明'
        chars += glyph_line(caption, 220, 110)
        table_chars = glyph_line('表格文字不可混入两栏正文', 70, 200)
        chars += table_chars
        table = {'bounds': [60, 170, 550, 250], 'rows': [['甲', '乙']] * 3}
        page = SimpleNamespace(width=612, height=825, chars=chars, images=[],
                               bbox=(0, 0, 612, 825), cropbox=(0, 0, 612, 825), flush_cache=lambda: None)
        doc = SimpleNamespace(pages=[page])
        with patch('pdfplumber.open') as opened, patch.object(atlas, '_pdf_bookmarks', return_value={}), \
                patch.object(atlas, '_page_tables', return_value=[table]):
            opened.return_value.__enter__.return_value = doc
            result = atlas.layout_pdf('synthetic.pdf')[0]
        self.assertEqual(result['tables'], [table])
        text = atlas.pages_to_text([result], mark_pages=True)
        self.assertIn(caption, text)
        self.assertNotIn('表格文字', text)
        self.assertLess(text.rindex('左'), text.index('右'))
        self.assertEqual(text.count('<<<PAGE 1>>>'), 3)


if __name__ == '__main__':
    unittest.main()
