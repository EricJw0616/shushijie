import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import legacy_chapters
import source_review
import store


class LegacyChapterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'source.txt'
        self.first = '晨光落在林间的露水上，守林人走过石桥寻找昨日遗失的钥匙。'
        self.second = '河岸有一辆停在枫树下的旧自行车，远处传来的钟声令客人记起故乡。'
        self.third = '傍晚之前，孩子把亲手做的纸船放进池塘，很多蝴蝶从草木之间飞过。'
        self.source.write_text(f'Chapter 01\n{self.first}\nChapter 02\n{self.second}\n'
                               f'Chapter 03\n{self.third}', encoding='utf-8')
        texts = [self.first, self.second + 'Chapter 03' + self.third, '这个孤立句子没有可靠对应。']
        self.rows = [dict(id=f'T01-00-P{i:02d}', 篇='前置', 篇序=0, 段=i, 文本=text,
                          字数=len(text), 锚点=f'T01·前置·P{i:02d}') for i, text in enumerate(texts, 1)]

    def test_unlocated_paragraphs_do_not_get_guesswork_labels(self):
        with self.assertRaisesRegex(ValueError, '不到九成'):
            legacy_chapters.build_plan(self.source, self.rows, [])

    def test_existing_source_anchor_is_identical_for_both_chapters(self):
        self.rows.pop()
        previous = self.rows[1]
        previous['source_review'] = {'id': 'sr-example', 'verified_fingerprint':
                                     source_review._verification_fingerprint(previous)}
        plan = legacy_chapters.build_plan(self.source, self.rows, [])
        self.assertEqual(plan['summary'], {'mapped': 2, 'crossing': 1, 'unmapped': 0})
        folder = self.root / 'T01'
        folder.mkdir()
        path = folder / 'segments.jsonl'
        original = ''.join(json.dumps(row, ensure_ascii=False)+'\n' for row in self.rows)
        path.write_text(original, encoding='utf-8')
        (folder / legacy_chapters.FILENAME).write_text(json.dumps(plan), encoding='utf-8')
        with patch.object(store.E, 'OUT', str(self.root)), patch.object(store, 'original_pdf', return_value=None):
            self.assertEqual([o['篇'] for o in store.get_outline('T01')],
                             ['Chapter 01', 'Chapter 02', 'Chapter 03'])
            for title in ['Chapter 02', 'Chapter 03']:
                self.assertEqual(store.get_segments('T01', chapter=title)['items'][0]['id'], previous['id'])
            result = store.get_segment_at('T01', previous['锚点'])
            self.assertEqual(result['chapter_status'], 'crossing')
            self.assertEqual([c['title'] for c in result['source_chapters']], ['Chapter 02', 'Chapter 03'])
            hit = next(row for row in result['items'] if row['hit'])
            self.assertEqual(hit['文本'], previous['文本'])
            self.assertTrue(source_review.valid_verification(store._seg_rows('T01')[0][1]))
        self.assertEqual(path.read_text(encoding='utf-8'), original)

    def test_overlay_expires_after_source_text_change(self):
        self.rows.pop()
        plan = legacy_chapters.build_plan(self.source, self.rows, [])
        self.rows[0]['source_page'] = 2
        self.assertEqual(legacy_chapters.apply_to_rows(self.rows, plan)[0]['篇'], 'Chapter 01')
        self.rows[0]['文本'] += '新增字符'
        self.assertIs(legacy_chapters.apply_to_rows(self.rows, plan), self.rows)
