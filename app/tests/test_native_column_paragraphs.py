"""A double-column book should keep the original paragraphs and section locations."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import engine_bridge
import ingest
import atlas
import pdf_column_verify as verify
import structure
import wash


class NativeColumnParagraphTests(unittest.TestCase):
    def make_pdf(self, *, narrow=False, row_order=False, right_heading='3.2　训练安排'):
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont
        from reportlab.pdfgen.canvas import Canvas

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'book.pdf'
        pdfmetrics.registerFont(UnicodeCIDFont('STSong-Light'))
        pdf = Canvas(str(path), pagesize=(600, 800))

        def draw(x, y, size, text):
            pdf.setFont('STSong-Light', size)
            pdf.drawString(x, y, text)

        draw(70, 735, 12, '模块三')
        draw(70, 703, 20, '训练与恢复')
        draw(70, 679, 10, '本模块介绍训练计划中安排恢复及评估练习效果的方法，并附有可供教练使用的')
        draw(70, 663, 10, '训练记录。')
        draw(70, 645, 14, '3.1　训练原则')
        left = [
            '肌肉骨骼系统损伤后的康复对于青少年回归训',
            '练、比赛以及预防二次损伤至关重要。这里整理',
            '体能训练中需要关注的基本条件与评估内容。',
            '教练员结合运动员的实际表现，逐步安排练习',
            '并记录每个周期需要调整的动作与练习过程。',
            '训练课程中要记录运动员在不同负荷下的变化，',
            '同时关注他们的运动经历和发育状况。力量与',
            '柔韧性不足',
        ]
        right = [
            '与一些运动损伤有一定关系。持续的练习能够',
            '带来身体控制能力和运动表现的变化。',
            right_heading,
            '安排课程时应了解每位运动员当前的身体情况。',
            '训练量可以逐步增加，以适应不同阶段的需要。',
            '每组动作后要安排足够的时间来恢复体力。',
            '可以按实际情况改变练习的持续时间。',
            '本次训练结束后请完成记录，并核对评估结果。',
        ]
        if narrow:
            for i in (2, 5):
                left[i] = left[i].removesuffix('。').ljust(22, '等') + '。'
        right_x = 316 if narrow else 345
        left_rows = [(90 if i in (0, 3) else 70, 620 - 21*i, 10, text) for i, text in enumerate(left)]
        right_rows = [(right_x + (20 if i == 3 else 0), 620 - 21*i, 14 if i == 2 else 10, text)
                      for i, text in enumerate(right)]
        for row in ([item for pair in zip(left_rows, right_rows) for item in pair]
                    if row_order else left_rows + right_rows):
            draw(*row)
        pdf.save()
        return path

    def test_normal_columns_with_a_word_wrap_and_a_cross_column_paragraph(self):
        path = self.make_pdf()
        historical = verify.verify_pages(path, [1])[1]
        self.assertTrue(historical['full_coverage'])
        self.assertFalse(historical.get('native_flow'))  # keep historical paragraph IDs
        flow = verify.verify_pages(path, [1], prefer_paragraphs=True)[1]
        self.assertTrue(flow['native_flow'])
        self.assertTrue(any('柔韧性不足与一些运动损伤' in ''.join(block) for block in flow['bands']))
        self.assertTrue(any('可供教练使用的训练记录。' in ''.join(block) for block in flow['bands']))
        self.check_upload(path)

    def test_narrow_gutter_and_full_width_intro_use_the_same_proof_on_old_and_new_uploads(self):
        path = self.make_pdf(narrow=True)
        proof = verify.verify_pages(path, [1])[1]
        self.assertTrue(proof['native_flow'])
        self.assertTrue(proof['full_coverage'])
        self.assertFalse((proof['prior'] or {}).get('full_coverage'))
        self.check_upload(path)

    def check_upload(self, path):
        sheet = atlas.layout_pdf(path)[0]
        verify.apply_reading_order(path, [sheet])
        self.assertEqual(sheet.get('column_order'), 'verified')
        text = ingest._normalize(atlas.pages_to_text([sheet], mark_pages=True))
        layout = path.with_suffix('.jsonl')
        layout.write_text(json.dumps(sheet), encoding='utf-8')
        outline = structure.with_native_flow_sections(text, [], layout)
        self.assertEqual([title for title, _, _ in outline],
                         ['模块三 训练与恢复', '3.1　训练原则', '3.2　训练安排'])
        segs, _ = wash.build(text, 'T1', [(title, i) for title, i, _ in outline], layout)
        section = [r for r in segs if r.get('source_heading') == '3.1　训练原则']
        self.assertTrue(any('青少年回归训练、比赛' in s['文本'] for s in section))
        self.assertTrue(any('柔韧性不足与一些运动损伤有一定关系' in s['文本'] for s in section))
        self.assertFalse(any('3.2' in s['文本'] for s in section))
        self.assertTrue(any(s.get('source_heading') == '3.2　训练安排' and '安排课程' in s['文本'] for s in segs))

    def test_aligned_spaces_in_citations_do_not_quarantine_full_width_prose(self):
        def line(text, x0, x1, top):
            return dict(t=text, k='body', x0=x0, x1=x1, top=top, bottom=top+10, col=0)
        lines = [line('这是跨过页面中线的连续正文。',50,460,100+i*20) for i in range(5)]
        for i, mark in enumerate('①②③④'):
            y = 500 + i*20
            first, rest = line(mark+'作者：《一部作品',65,175,y), line('续在空格之后的副标题》。',192,420,y)
            lines.append(dict(line(first['t']+' '+rest['t'],65,420,y), _gutter_parts=[first,rest]))
        self.assertIsNotNone(verify.gutter([p for r in lines for p in r.get('_gutter_parts',())],500))
        self.assertIsNone(verify._glyph_gutter(lines,500))

    def test_isolated_pair_in_one_column_book_does_not_block_the_rest_of_the_page(self):
        from unittest.mock import patch
        lines = [dict(t='单栏叙述包含多行上下连贯的正文。',x0=35,x1=465,top=20+18*i,k='body',col=0)
                 for i in range(5)]
        lines.extend(dict(t=t,x0=x,x1=x+175,top=170,k='body',col=0)
                     for x,t in [(35,'产品经理与责任编辑'),(260,'印刷与制作工作人员')])
        sheet = dict(page=1,w=500,h=780,lines=lines)
        self.assertTrue(verify.interleaved_runs(sheet,min_pairs=1))
        with patch.object(verify, '_check', return_value={}), patch.object(verify,'_stamp',return_value=()):
            verify.apply_reading_order('test.pdf',[sheet])
        self.assertNotIn('column_order',sheet)
        self.assertTrue(all(r['k']=='body' for r in lines))

    def test_two_column_contents_keeps_each_printed_page_number_with_its_column(self):
        import pages
        def directory(number, title=False):
            rows = [dict(t='目 录', k='body', top=50, x0=50, x1=80)] if title else []
            for i in range(5):
                for x, name, base in [(70, '左', 20), (310, '右', 60)]:
                    rows.extend([dict(t=f'1.{i+1} {name}栏条目', k='body', top=130+i*20, x0=x, x1=x+135),
                                 dict(t=str(base+i), k='body', top=130+i*20, x0=x+155, x1=x+170)])
            return dict(page=number, w=600, h=800, lines=rows)

        first, second, independent = directory(2, True), directory(3), directory(8)
        pages.arrange_printed_contents([first, second, independent])
        self.assertEqual([s.get('non_body') for s in (first, second, independent)], ['printed_toc', 'printed_toc', None])
        self.assertEqual([r['t'] for r in first['lines']][9:13], ['1.5 左栏条目', '24', '1.1 右栏条目', '60'])
        self.assertEqual(ingest._pdf_page_issues([first, second]), {'printed_toc': [2, 3]})
        self.assertFalse(atlas.pages_to_text([first, second]))

    def test_wrapped_instruction_remains_in_body_when_repetition_guesses_a_heading(self):
        path = self.make_pdf()
        sheet = atlas.layout_pdf(path)[0]
        verify.apply_reading_order(path, [sheet])
        text = atlas.pages_to_text([sheet], mark_pages=True)
        layout = path.with_suffix('.jsonl')
        layout.write_text(json.dumps(sheet), encoding='utf-8')
        phrase = '肌肉骨骼系统损伤后的康复对于青少年回归训'
        idx = next(i for i, (_, line, _) in enumerate(structure.source_lines(text)) if line == phrase)
        guessed = [(phrase, idx, 1)]
        outline = structure.with_native_flow_sections(text, guessed, layout, inferred_from_repetition=True)
        self.assertNotIn(guessed[0], outline)
        self.assertIn(guessed[0], structure.with_native_flow_sections(text, guessed, layout))
        rows, _ = wash.build(text, 'T1', [(title, i) for title, i, _ in outline], layout)
        self.assertTrue(any(phrase + '练、比赛' in row['文本'] for row in rows))

    def test_independent_numbered_sections_recover_a_row_painted_book(self):
        path = self.make_pdf(narrow=True, row_order=True)
        self.check_upload(path)

    def test_row_painted_parallel_sections_with_the_same_number_are_not_promoted(self):
        path = self.make_pdf(narrow=True, row_order=True, right_heading='3.1　训练安排')
        proof = verify.verify_pages(path, [1]).get(1, {})
        self.assertFalse(proof.get('native_flow'))
        sheet = atlas.layout_pdf(path)[0]
        verify.apply_reading_order(path, [sheet])
        self.assertNotEqual(sheet.get('column_order'), 'verified')

    def test_every_body_row_is_fused_by_the_first_reader(self):
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont
        from reportlab.pdfgen.canvas import Canvas

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / 'narrow.pdf'
        pdfmetrics.registerFont(UnicodeCIDFont('STSong-Light'))
        pdf = Canvas(str(path), pagesize=(600, 800))
        pdf.setFont('STSong-Light', 10)
        pdf.drawString(70, 705, '本节说明体能训练时应该注意的事项，并举例说明专项训练原理。')
        left = [('左栏原文' + number).ljust(22, '甲') + '。' for number in '一二三四五']
        left[-1] = left[-1][:-3] + '运动员'
        right = ['练习时应该注意' + number + '项要求。' for number in '一二三四五']
        for x, column in [(70, left), (312, right)]:  # 12pt between glyph runs
            for i, line in enumerate(column):
                pdf.drawString(x, 610 - 18 * i, line)
        pdf.save()
        sheet = atlas.layout_pdf(path)[0]
        self.assertEqual(sum(bool(r.get('_gutter_parts')) for r in sheet['lines']), 5)
        self.assertIsNone(verify._candidate(sheet))
        self.assertIsNone(verify.interleaved_runs(sheet))
        proof = verify.verify_pages(path, [1])[1]
        self.assertTrue(proof['native_flow'])
        self.assertEqual([text for band in proof['bands'] for text in band][1:], left + right)
        verify.apply_reading_order(path, [sheet])
        self.assertEqual(sheet['column_order'], 'verified')
        self.assertIn('运动员\n练习时应该注意', atlas.pages_to_text([sheet], True))
