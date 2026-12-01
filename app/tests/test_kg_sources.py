"""A book with no special builder can publish relationships from its parsed text."""
import json
from pathlib import Path
import unittest

from app.tests.test_kg_scope import GraphFixture, KG


class GraphSourceTests(GraphFixture, unittest.TestCase):
    def write_rows(self, code, name, rows):
        path = Path(self.out) / code / name
        path.write_text(''.join(json.dumps(row, ensure_ascii=False) + '\n' for row in rows), encoding='utf-8')

    def set_source(self, code, text, **flags):
        self.write_rows(code, 'segments.jsonl', [
            {'id': code + '-P1', '篇': '地方实践', '篇序': 1, '段': 1,
             'source_page': 8, '文本': text, **flags},
        ])

    def test_new_book_build_reads_source_and_keeps_a_collectible_edge(self):
        code = 'B04'
        text = '东江市启动“乡村交通提升”工程。'
        self.set_source(code, text)
        graph = KG.auto_build(code)
        edge, = (e for e in graph['edges'] if e.get('automatic_relation'))
        self.assertEqual(graph['meta']['counts']['content_relations'], 1)
        self.assertEqual(graph['meta']['relation_inputs']['scanned_chapters'], 1)
        self.assertEqual(graph['meta']['relation_inputs']['automatic'], 1)
        view = KG.view_graph(code)
        public, = [e for e in view['edges'] if e.get('automatic_relation')]
        self.assertEqual(public['relation_basis'], 'explicit')
        self.assertEqual(public['asset_id'], KG.relation_asset_id(code, edge['id']))
        self.assertEqual(public['evidence']['anchor'], code + '-P1')
        self.assertIn('PDF 第 8 页', public['evidence']['label'])
        self.assertIn(public['evidence']['text'], text)
        self.assertEqual(KG.auto_build(code)['edges'], graph['edges'])
        path = Path(self.graph_dir) / (code + '.json')
        self.assertFalse(any(e.get('automatic_relation') for e in json.loads(path.read_text())['edges']))

    def test_existing_book_picks_up_verified_names_and_source_changes_without_overwrite(self):
        code = 'B01'
        path = Path(self.graph_dir) / (code + '.json')
        before = path.read_bytes()
        self.set_source(code, '林遥拜访周岚。')
        self.assertEqual(KG.view_graph(code)['meta']['books'][0]['relation_inputs']['automatic'], 0)
        self.write_rows(code, 'entities.jsonl', [
            {'name': '林遥', 'cat': 'person', 'seg': code + '-P1'},
            {'name': '周岚', 'cat': 'person', 'seg': code + '-P1'},
        ])
        active = KG.auto_build(code, force=True)
        edge, = (e for e in active['edges'] if e.get('automatic_relation'))
        self.assertEqual(edge['rel'], '拜访')
        self.assertIn('A-B', {e['id'] for e in active['edges']})
        self.assertEqual(path.read_bytes(), before)
        self.set_source(code, '林遥并未拜访周岚。')
        self.assertFalse(any(e.get('automatic_relation') for e in KG.load_graph(code)['edges']))
        self.set_source(code, '林遥拜访周岚。', source_layout_suspect=True)
        self.assertFalse(any(e.get('automatic_relation') for e in KG.load_graph(code)['edges']))
        self.assertEqual(path.read_bytes(), before)

    def test_duplicate_anchor_and_stale_material_do_not_count_as_current_evidence(self):
        code = 'B02'
        text = '东江市启动“乡村交通提升”工程。'
        self.set_source(code, text)
        note = {'quotes': [{'seg': code + '-P1', 'quote': text}], 'stale': True}
        self.write_json(str(Path(self.out) / code / 'understanding.json'), note)
        book = KG.view_graph(code)['meta']['books'][0]
        self.assertEqual(book['relation_inputs']['excerpts'], 0)
        rows = KG.load_jsonl(str(Path(self.out) / code / 'segments.jsonl'))
        self.write_rows(code, 'segments.jsonl', rows * 2)
        book = KG.view_graph(code)['meta']['books'][0]
        self.assertEqual(book['relation_inputs']['valid_segments'], 0)
        self.assertEqual(book['relation_inputs']['automatic'], 0)

    def test_prototype_does_not_choose_the_graph_or_lose_a_matching_card(self):
        code = 'B04'
        text = '这里列出书中第二节的名称。'
        self.set_source(code, text)
        self.write_json(str(Path(self.out) / code / 'book.json'), {'原型': 'P11'})
        self.write_rows(code, 'cards.jsonl', [
            {'id': 'item', '类型': '规则候选', '字段': {'中名': '第二节'}, '锚点': code + '-P1', '原文': text},
        ])
        pending, = KG.catalog([code])
        self.assertEqual(pending['form'], '篇章 · 条目')
        graph = KG.auto_build(code)
        self.assertEqual(graph['meta']['template'], 'structural')
        self.assertIn('I-item', {node['id'] for node in graph['nodes']})
        self.assertNotIn('物种', {node['type'] for node in graph['nodes']})

    def test_verified_species_augments_normal_cards_and_keeps_current_anchors(self):
        code = 'B04'
        evidence = '菊科蒲公英。'
        text = evidence + '本章记录当地植物。观察时应记录时间。'
        self.set_source(code, text)
        self.write_rows(code, 'cards.jsonl', [
            {'id': 'plant', '类型': '物种条目', '字段': {'中名': '蒲公英', '科名': '菊科', '来源': evidence},
             '锚点': code + '-P1', '原文': evidence + '后续内容跨段。'},
            {'id': 'wrong-family', '类型': '物种条目',
             '字段': {'中名': '蒲公英', '科名': '豆科', '来源': evidence, '性味功效': '卡片未确认的属性'},
             '锚点': code + '-P1', '原文': evidence},
            {'id': 'item', '类型': '规则候选', '字段': {}, '锚点': code + '-P1', '原文': '观察时应记录时间。'},
            {'id': 'wrong-plant', '类型': '物种条目', '字段': {'中名': '葡萄', '科名': '葡萄科'},
             '锚点': code + '-P1', '原文': '葡萄科葡萄。'},
        ])
        pending, = KG.catalog([code])
        self.assertEqual(pending['form'], '篇章 · 科 · 物种 · 条目')
        graph = KG.auto_build(code)
        self.assertEqual(graph['meta']['template'], 'illustrated')
        self.assertEqual({n['id'] for n in graph['nodes']},
                         {'S-plant', 'S-wrong-family', 'I-item', 'C-地方实践', 'F-菊科', 'F-未分科'})
        edges = {e.get('id'): e for e in KG.view_graph(code)['edges']}
        edge = edges['E-plant-F-菊科']
        self.assertEqual(edge['evidence']['anchor'], code + '-P1')
        self.assertEqual(edge['asset_id'], KG.relation_asset_id(code, edge['id']))
        self.assertNotIn('asset_id', edges['E-wrong-family-F-未分科'])
        self.assertEqual(KG.segment(code, edge['evidence']['anchor'])['text'], text)

    def test_automatic_graph_withdraws_card_when_current_source_is_blocked(self):
        code = 'B04'
        text = '东江市启动“乡村交通提升”工程。'
        self.set_source(code, text)
        self.write_rows(code, 'cards.jsonl', [
            {'id': 'item', '类型': '规则候选', '字段': {}, '锚点': code + '-P1', '原文': text},
        ])
        path = Path(self.graph_dir) / (code + '.json')
        KG.auto_build(code)
        before = path.read_bytes()
        self.set_source(code, text, source_ocr_status='failed')
        graph = KG.load_graph(code, include_inputs=True)
        self.assertEqual(graph['nodes'], [])
        self.assertEqual(graph['edges'], [])
        pending, = KG.catalog([code])
        self.assertEqual(pending['status'], '数据不足')
        with self.assertRaisesRegex(SystemExit, '没有可用于建图的正文'):
            KG.auto_build(code, force=True)
        self.assertEqual(path.read_bytes(), before)
