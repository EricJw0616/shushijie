from contextlib import ExitStack
import json
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import content_inventory as inventory
import inventory_decisions
import label_coverage
import store


def write_rows(path, rows):
    pathlib.Path(path).write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf8")


class InventoryTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        temp = stack.enter_context(tempfile.TemporaryDirectory())
        stack.enter_context(patch.object(store.E, 'OUT', temp))
        stack.enter_context(patch.object(store, 'DATA', temp))
        stack.enter_context(patch.object(store, 'original_pdf', return_value=None))
        self.assert_all = stack.enter_context(patch.object(store, 'get_entities', return_value={'items': [
            {'cat': 'concept', 'name': '湿地', 'count': 3, 'seg': 'T01-01-P01'},
            {'cat': 'plant', 'name': '藻', 'count': 1, 'seg': 'T01-01-P01'}]}))
        self.folder = pathlib.Path(temp) / 'T01'
        self.folder.mkdir()
        self.text = '湿地是长期潮湿的自然生境。'
        self.anchor = 'T01-01-P01'
        write_rows(str(self.folder / 'segments.jsonl'), [
            {'id': self.anchor, '锚点': '导读·1', '文本': self.text, '篇': '导读', 'source_page': 3}])
        self.card = {'id': 'T01-C1', '类型': '概念候选', '字段': {'词条': '湿地', '定义': '自然生境'},
                     '锚点': '导读·1', '原文': self.text}
        write_rows(str(self.folder / 'cards.jsonl'), [self.card])
        self.tag = {'标签': '湿地', '类': '术语', '原文': self.text, '锚点': self.anchor, '状态': '待核对'}
        self.detail = {'book': {}, 'row': {'book': '样书'}, 'tags': {'L4': [self.tag]}}
        self.detail['tag_coverage'] = label_coverage.for_book(self.detail)
        self.assets = []
        stack.enter_context(patch.object(store, 'get_book_detail', return_value=self.detail))
        stack.enter_context(patch.object(inventory.assets_service, 'all_assets', return_value=self.assets))

    def item(self, result, label):
        return next(i for group in result['checks'] for i in group['items'] if i['label'] == label)

    def test_older_book_recovers_entries_and_uses_same_evidence_in_three_views(self):
        result = inventory.for_book('T01')
        candidate = result['candidates'][0]['items'][0]
        self.assertEqual(candidate['page'], 3)
        self.assertEqual(candidate['anchor'], self.anchor)
        self.assertTrue(candidate['decision']['can_confirm'])
        self.assertEqual(self.item(result, '定义')['records'], [candidate])
        self.assertEqual(result['tags'][0]['items'][0]['decision'], candidate['decision'])
        self.assertEqual(inventory.find_decision('T01', 'card:T01-C1'), candidate['decision'])
        self.assertEqual(sum(len(g['items']) for g in result['checks']), 73)
        self.assertEqual(self.item(result, '植物')['count'], 1)
        self.assertEqual(sum(len(g['items']) for g in result['indexes']), 2)
        self.assert_all.assert_called_with('T01', limit=None)
        self.assertNotIn('checks', inventory.for_book('T01', 'materials'))
        self.assertNotIn('indexes', inventory.for_book('T01', 'checks'))

    def test_ignore_restore_and_new_source_share_state_across_entries(self):
        entry = inventory.find_decision('T01', 'card:T01-C1')
        body = {'code': 'T01', 'key': entry['key'], 'revision': entry['revision'], 'action': 'ignored',
                'reason': '保留作查找线索'}
        ignored = inventory_decisions.save(body)
        result = inventory.for_book('T01')
        self.assertEqual(self.item(result, '定义')['status'], 'available')
        tag = result['tags'][0]['items'][0]['decision']
        self.assertEqual(tag['state'], 'ignored')
        self.assertEqual(tag['reason'], body['reason'])
        inventory_decisions.save({**body, 'revision': ignored['revision'], 'action': 'open'})
        self.assertEqual(inventory.find_decision('T01', entry['key'])['state'], 'open')
        write_rows(str(self.folder / 'cards.jsonl'), [{**self.card, '原文': '其他文字'}])
        changed = inventory.find_decision('T01', entry['key'])
        self.assertFalse(changed['can_confirm'])
        self.assertNotEqual(changed['revision'], entry['revision'])

    def test_checks_prior_counts_and_unverifiable_templates_do_not_force_review(self):
        self.detail['book']['内容检查'] = {'规则': {'status': 'extracted', 'count': 3}}
        self.detail['tag_coverage'] = label_coverage.for_book(self.detail)
        self.detail['tags']['L7'] = [{'标签': '勇气', '性质': '今用', '锚点': self.anchor, '原文': self.text}]
        result = inventory.for_book('T01')
        rules = self.item(result, '规则')
        self.assertEqual((rules['status'], rules['count'], rules['records']), ('blocked', 3, []))
        tag = next(g for g in result['tags'] if g['name'] == '议题标签')['items'][0]
        self.assertFalse(tag['decision']['can_confirm'])
        self.assertEqual(tag['origin'], '关键词匹配')
        summary = inventory.check_summary('T01', self.detail)
        self.assertEqual(summary['total'], 73)
        self.assertEqual(next(i for g in summary['groups'] for i in g['items'] if i['label'] == '规则'),
                         {k: v for k, v in rules.items() if k != 'records'})

    def test_ignored_material_and_source_problem_propagate_to_checks_and_tags(self):
        self.assets.append({'id': 'T01:theme:1', 'kind': 'theme', 'status': 'review', 'title': '湿地', 'text': '湿地保护',
                            'origin': '模型归纳', 'evidence': [{'anchor': self.anchor, 'quote': self.text}],
                            'reminder_ignored': True, 'reminder_reason': '暂缓', 'evidence_valid': True,
                            'needs_structure_review': True, 'quality_note': '疑似串栏。'})
        self.detail['tags']['L7'] = [{**self.tag, '类': '阅读议题'}]
        result = inventory.for_book('T01')
        topic = self.item(result, '议题')
        tag = next(g for g in result['tags'] if g['name'] == '议题标签')['items'][0]
        for item in (tag, topic['records'][0]):
            self.assertTrue(item['reminder_ignored'])
            self.assertEqual(item['reason'], '疑似串栏。')
            self.assertEqual(item['reminder_reason'], '暂缓')
            self.assertNotIn('decision', item)
        self.assertEqual(topic['status'], 'available')

    def test_automatically_checked_card_and_model_evidence_keep_distinct_status(self):
        card = {**self.card, '自动核对': True, '可回查': True}
        write_rows(self.folder / 'cards.jsonl', [card])
        self.detail['tags']['L4'] = [{**self.tag, '卡片': card['id'], '状态': '已核对'}]
        record = {'fact': self.text, 'evidence': [{'seg': self.anchor, 'quote': self.text}]}
        self.detail['understanding'] = {'facts': [record], 'processing': {'facts': {'status': 'done'},
                                                                         'concepts': {'status': 'failed'}}}
        self.detail['tag_coverage'] = label_coverage.for_book(self.detail)
        result = inventory.for_book('T01')
        definition = self.item(result, '定义')
        self.assertEqual(definition['status'], 'available')
        self.assertNotIn('decision', definition['records'][0])
        self.assertTrue(result['tags'][0]['items'][0]['source_auto_verified'])
        fact = self.item(result, '关键事实')
        self.assertEqual(fact['status'], 'review')
        self.assertEqual(fact['records'][0]['anchor'], self.anchor)
        self.assertEqual(self.item(result, '核心概念')['status'], 'blocked')

    def test_contextual_concept_uses_both_live_anchors_in_checks_tags_and_confirmation(self):
        first = {'id': self.anchor, '篇': '第一章', 'source_page': 4,
                 '文本': '潮汐变化会影响湿地的盐度和物种分布。'}
        second = {'id': 'T01-02-P03', '篇': '第二章', 'source_page': 8,
                  '文本': '湿地的保护范围取决于季节性的水位变化。'}
        evidence = [{'seg': row['id'], 'quote': row['文本']} for row in (first, second)]
        record = {'concept': '湿地', 'basis': 'contextual', 'evidence': evidence}
        self.detail['understanding'] = {'concepts': [record], 'processing': {'concepts': {'status': 'done'}}}
        self.detail['tag_coverage'] = label_coverage.for_book(self.detail)
        self.detail['tags']['L7'] = [{'标签': '湿地', '类': '核心概念',
                                     '锚点': first['id'], '原文': first['文本']}]
        path = self.folder / 'segments.jsonl'
        write_rows(path, [first, second])
        result = inventory.for_book('T01')
        check = self.item(result, '核心概念')
        self.assertEqual((check['count'], check['status']), (1, 'review'))
        item = check['records'][0]
        self.assertEqual(item['reason'], '书中多处论述')
        self.assertEqual(item['text'], '')
        self.assertEqual([(proof['anchor'], proof['page']) for proof in item['evidence']],
                         [(first['id'], 4), (second['id'], 8)])
        self.assertTrue(item['decision']['can_confirm'])
        tag = next(g for g in result['tags'] if g['name'] == '核心概念与关键事实')['items'][0]
        self.assertEqual(tag['evidence'], item['evidence'])
        self.assertEqual(tag['reason'], item['reason'])
        self.assertEqual(tag['decision'], item['decision'])

        write_rows(path, [first, {**second, '文本': second['文本'] + '这是书中下一句。'}])
        current = inventory.find_decision('T01', item['decision']['key'])
        self.assertNotEqual(current['revision'], item['decision']['revision'])
        self.assertTrue(current['can_confirm'])

        write_rows(path, [first, {**second, 'source_layout_suspect': True}])
        blocked = inventory.for_book('T01')
        check = self.item(blocked, '核心概念')
        self.assertEqual((check['count'], check['status'], check['records']), (0, 'blocked', []))
        self.assertNotIn('核心概念与关键事实', [g['name'] for g in blocked['tags']])
        self.assertIsNone(inventory.find_decision('T01', item['decision']['key']))

    def test_book_mentions_do_not_upgrade_to_confirmed_references(self):
        cards = [{**self.card, '类型': '引书候选', '字段': {'书名': '《湿地》', '提及次数': 2},
                  '抽取项': '引书', '可回查': True}]
        write_rows(self.folder / 'cards.jsonl', cards)
        self.detail['book']['内容检查'] = {'引书': {'status': 'needs_review', 'count': 1}}
        self.detail['tag_coverage'] = label_coverage.for_book(self.detail)
        result = self.item(inventory.for_book('T01'), '引书')
        self.assertEqual(result['status'], 'review')
        self.assertFalse(result['records'][0].get('source_auto_verified'))


if __name__ == '__main__':
    unittest.main()
