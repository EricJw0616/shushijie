from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'platform' / 'engine'))
import cards


def paragraph(index, text, **source):
    return {'id': f'BK-01-P{index:02d}', '篇序': 1, '篇': '技术与材料', '段': index,
            '书': '材料观察', '文本': text, **source}


class EvidencedEnumsAndCitations(unittest.TestCase):
    def test_counted_colon_list_does_not_depend_on_the_word_respectively(self):
        text = '运动员成材过程划分为3个阶段：初级选材阶段、中级选材阶段、高级选材阶段。'
        bad = text.replace('3个阶段', '4个阶段')
        rows = cards._enum_candidates([paragraph(1, text), paragraph(2, bad)], 'BK')
        self.assertEqual(len(rows), 1)
        self.assertEqual([item['项'] for item in rows[0]['字段']['名单']],
                         ['初级选材阶段', '中级选材阶段', '高级选材阶段'])
        self.assertIn(rows[0]['原文'], text)

    def test_counted_enumeration_reuses_exact_items_and_keeps_ancient_enumeration(self):
        ancient = paragraph(1, '一曰养德，二曰修身，三曰循礼，皆本也。')
        modern = paragraph(2, '上图是材料分拣机测量方法包括三项，依次为测量长度、记录尺寸和观察颜色。')
        wrong_count = paragraph(3, '方法包括四项，依次为测量长度、记录尺寸和观察颜色。')
        vague = paragraph(4, '方法包括两项，分别是剪裁和拼接等。')
        repeated = paragraph(5, '方法包括两项，分别是记录尺寸、记录尺寸。')
        rows = cards._enum_candidates([ancient, modern, wrong_count, vague, repeated], 'BK')
        old, new = rows
        self.assertFalse(old.get('自动核对'))
        self.assertTrue(new['自动核对'])
        self.assertEqual((new['锚点'], new['原文']),
                         (modern['id'], '包括三项，依次为测量长度、记录尺寸和观察颜色。'))
        self.assertEqual(new['字段']['项数'], 3)
        self.assertEqual([item['项'] for item in new['字段']['名单']], ['测量长度', '记录尺寸', '观察颜色'])
        verified, dropped, _ = cards.verify(rows, [ancient, modern, wrong_count, vague, repeated], strict_anchors=True)
        self.assertIn(new, verified)
        self.assertEqual(dropped, 0)

    def test_citations_count_actual_cues_and_keep_plain_mentions_as_separate_clues(self):
        paragraphs = [
            paragraph(1, '过程可参见：《实践读本》。提到了《观测图例》以及《案例整理》。'),
            paragraph(2, '这里引自《实践读本》，也再次列出《观测图例》。'),
            paragraph(3, '仅提到《实践读本》，数据《附录合集》。并非引自《另一本书》。'),
            paragraph(4, '参见《错读材料》。', source_layout_suspect=True),
            paragraph(5, '引自《自学读本》。', source_kind='front_matter'),
        ]
        rows = cards._quote_candidates(paragraphs, 'BK')
        cited, mentioned = rows
        self.assertTrue(cited['自动核对'])
        self.assertEqual(cited['字段'], {'书名': '《实践读本》', '引用次数': 2, '提及次数': 1})
        self.assertEqual(cited['原文'], '参见：《实践读本》')
        self.assertEqual(cited['锚点'], paragraphs[0]['id'])
        self.assertFalse(mentioned.get('自动核对'))
        self.assertEqual(mentioned['字段'], {'书名': '《观测图例》', '提及次数': 2})

    def test_one_literal_citation_is_enough_and_can_coexist_with_legacy_form(self):
        source = paragraph(1, '另见《长编图册》。据明太祖實錄所載，旧式印信需要另行考查。')
        rows = {row['字段']['书名']: row for row in cards._quote_candidates([source], 'BK')}
        self.assertEqual(set(rows), {'《长编图册》', '《明太祖實錄》'})
        for row in rows.values():
            self.assertEqual(row['字段']['引用次数'], 1)
            self.assertIn(row['原文'], source['文本'])


if __name__ == '__main__':
    unittest.main()
