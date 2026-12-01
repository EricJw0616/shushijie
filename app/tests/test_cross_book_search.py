import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import assets_service
import store


class CrossBookSearchTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.library = self.root / 'library'
        self.library.mkdir()
        self.book = self.root / 'out' / 'Test01'
        self.book.mkdir(parents=True)
        app_row = {'code': 'Test01', 'book': '当前书名', 'author': '', 'publisher': '',
                   'prototype': '', 'prototype_name': ''}
        for change in (
                patch.object(store.E, 'OUT', str(self.book.parent)),
                patch.object(store.E, 'LIB', str(self.library)),
                patch.object(store, '_SEG_CACHE', {}),
                patch.object(store, '_TAG_CACHE', {}),
                patch.object(store, 'library_rows', return_value=[app_row]),
                patch.object(assets_service, 'list_assets', return_value={'items': [], 'total': 0})):
            change.start()
            self.addCleanup(change.stop)

    def write_jsonl(self, filename, *rows):
        filename.write_text(''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in rows),
                            encoding='utf-8')

    def test_searches_current_source_by_code_and_retains_consistent_scope_pagination(self):
        file = self.book / 'segments.jsonl'
        stale = {'码': 'Test01', 'id': 'p1', '篇': '历史前置', '文本': '旧汇总片段前言年是。'}
        self.write_jsonl(self.library / 'segments.jsonl', stale)
        self.write_jsonl(file, {'id': 'p1', '篇': '最新前言', '文本': '前言2023年是一个新的节点。'},
                         {'id': 'p2', '篇': '正文', '文本': '2023年是第二条可检索原文。'})
        result = store.search('2023年是', 'all', 1)
        self.assertEqual(result['totals']['segments'], 2)
        self.assertEqual(result['segments'], [{'code': 'Test01', 'book': '当前书名', 'anchor': 'p1',
                                              '篇': '最新前言', '原文': '前言2023年是一个新的节点。'}])
        second = store.search('2023年是', 'segments', 1, 1)
        self.assertEqual(second['totals']['segments'], 2)
        self.assertEqual(second['segments'][0]['anchor'], 'p2')
        self.assertEqual(store.search('旧汇总片段')['totals']['segments'], 0)
        self.write_jsonl(file, {'id': 'p1', '篇': '修正前言', '文本': '2026年是再次修正后保存的原文。'})
        self.assertEqual(store.search('2026年是')['segments'][0]['原文'], '2026年是再次修正后保存的原文。')
        self.assertEqual(store.search('2023年是')['totals']['segments'], 0)

    def test_cards_and_tags_keep_metadata_without_presenting_outdated_quotations(self):
        self.write_jsonl(self.book / 'segments.jsonl',
                         {'id': 'p1', '锚点': '旧锚写法', '文本': '新的日期是2023。'},
                         {'id': 'p2', '文本': '相邻段仍然有效。'})
        tags = [{'标签': '来源历史标签', '原文': '仅在旧证据出现', '锚点': 'p1'},
                {'标签': '新标签', '原文': '新的日期是2023。', '锚点': '旧锚写法'}]
        (self.library / 'tags.json').write_text(json.dumps({'书': [{'码': 'Test01', 'L4': tags}]}),
                                                encoding='utf-8')
        self.write_jsonl(self.book / 'cards.jsonl',
                         {'id': 'old-card', '类型': '卡片属性', '原文': '仅在旧证据出现', '锚点': 'p1'},
                         {'id': 'new-card', '类型': '跨段标题', '原文': '新的日期是2023。相邻段仍然有效。', '锚点': 'p1'})
        self.assertEqual(store.search('仅在旧证据出现')['totals'],
                         dict.fromkeys(('books', 'tags', 'cards', 'segments', 'assets'), 0))
        tag = store.search('来源历史标签', 'tags')['tags'][0]
        self.assertEqual((tag['anchor'], tag['原文']), ('', ''))
        card = store.search('卡片属性', 'cards')['cards'][0]
        self.assertEqual((card['book'], card['anchor'], card['原文']), ('当前书名', '', ''))
        result = store.search('2023')
        self.assertEqual([r['anchor'] for r in result['tags']], ['p1'])
        self.assertEqual([r['id'] for r in result['cards']], ['new-card'])

    def test_match_excerpt_has_leading_context_and_does_not_cut_a_number(self):
        text = '前言2023年是实施20周年。20年来，' + '新的道路' * 10 + '成长的烦恼。'
        self.assertTrue(store._search_excerpt(text, '成长的烦恼').startswith('前言2023年是'))
        later = '一' * 100 + '2023' + '二' * 79 + '命中'
        self.assertTrue(store._search_excerpt(later, '命中').startswith('…2023'))


if __name__ == '__main__':
    unittest.main()
