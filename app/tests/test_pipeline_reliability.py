"""隔离回归：结构反例、稳定身份、失败保留与真实作业状态。
不调用模型，不写业务书库。
"""
import copy
import io
import json
import os
import pathlib
import sys
import tempfile
import unittest
import urllib.error
from contextlib import nullcontext
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'app'), str(ROOT / 'platform/engine')]
import cards
import paths
import structure
import tocclean
import understanding
import pipeline
import runner
import tag_all


class PDFCheckpointTests(unittest.TestCase):
    def test_old_unverified_pdf_cannot_be_restored_from_flat_text(self):
        job = {'trash_id': 'original-trash-entry'}
        trash = {'book': '待核对的原文件', 'record': {'source_format': 'pdf', 'source_note': '版面读取采用整页文字'}}
        with patch.object(runner.store, 'get_job', return_value=job), patch.object(runner.store, 'update_job'), \
                patch.object(runner.store, 'get_trash', return_value=trash), patch.object(runner.store, 'set_trash_flag'), \
                patch.object(runner.shutil, 'move') as move, patch.object(runner, '_run') as run, \
                patch.object(runner, '_fail') as fail, patch('traceback.print_exc'):
            runner.run_restore('recovery')
        move.assert_not_called()
        run.assert_not_called()
        self.assertIn('使用原 PDF 重新入库', fail.call_args.args[1])

    def test_pdf_retry_uses_only_a_checkpoint_with_verified_layout(self):
        current = runner.ingest.PDF_LAYOUT_VERSION
        for version in (None, current - 1, current):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as tmp:
                root = pathlib.Path(tmp)
                original = root / 'original.pdf'
                original.write_bytes(b'%PDF-1.4')
                retained = root / 'first'
                retained.mkdir()
                (retained / '测试书.txt').write_text('之前保留的文字。', encoding='utf-8')
                (retained / '测试书.layout.jsonl').write_text('{}\n', encoding='utf-8')
                job = {'title': '测试书', 'source_format': 'pdf', 'source_path': str(original),
                       'retry_of': 'first', 'source_layout_version': version}
                fresh = {'text': '重新校核后的正文。', 'layout': [{'page': 1, 'lines': []}], 'han': 10, 'ocr': {}}
                with patch.object(runner.E, 'RAW', tmp), patch.object(runner.store, 'FAILEDDIR', tmp), \
                        patch.object(runner.store, 'get_job', return_value=job), \
                        patch.object(runner.store, 'update_job'), patch.object(runner, '_set_step'), \
                        patch.object(runner, '_title_exists', return_value=False), \
                        patch.object(runner, '_run'), patch.object(runner, '_book_by_title', return_value=None), \
                        patch.object(runner, '_fail'), patch('traceback.print_exc'), \
                        patch.object(runner.ingest, 'extract', return_value=fresh) as extract:
                    runner.run_upload('second')
                if version == current:
                    extract.assert_not_called()
                    self.assertEqual((root / '测试书.txt').read_text(), '之前保留的文字。')
                else:
                    self.assertEqual(extract.call_args.args[:2], (str(original), 'pdf'))
                    self.assertEqual((root / '测试书.txt').read_text(), fresh['text'])


class StructureTests(unittest.TestCase):
    def test_person_profile_name_on_next_line_starts_new_chapter(self):
        text = ('<<<PAGE 5>>>\n姓名：张三\n生卒年：1900—1950\n正文甲。\n'
                '<<<PAGE 6>>>\n姓名：\n李四\n生卒年：1901—1951\n正文乙。\n'
                '<<<PAGE 7>>>\n姓名: 王五\n生卒年：1902—1952\n正文丙。')
        people = [{'name': name, 'page': page} for name, page in [('张三', 5), ('李四', 6), ('王五', 7)]]
        plan = pipeline._people_plan(text, people)
        self.assertEqual([(title, page) for title, _, page in structure.outline(text, plan)],
                         [('张三', 5), ('李四', 6), ('王五', 7)])

    def test_all_thirteen_sunzi_chapters(self):
        text = (ROOT / '孙子兵法_简体全文.txt').read_text()
        plan = structure.probe(text)
        heads = structure.outline(text, plan)
        self.assertEqual(len(heads), 13)
        self.assertIn('始计篇', heads[0][0])
        self.assertIn('用间篇', heads[-1][0])

    def test_numbered_sentence_is_not_a_chapter(self):
        text = '第一 今日看过这篇。\n第二 我们今天读第二篇。\n第三 先看完这章。'
        self.assertNotEqual(structure.probe(text).get('pattern'), 'pianlead')

    def test_known_directory_fragment_is_flagged(self):
        seg = {'id': 'B66-01-P01', '篇序': 1, '篇': '附录：个人·群体·社会——',
               '文本': '一生学术历程的自我思考', '锚点': 'B66-01-P01'}
        report = tocclean.audit([seg], [{'篇': seg['篇']}])
        self.assertTrue(report['异常'])
        self.assertEqual(report['异常短篇'][0]['汉字'], 11)

    def test_flat_is_review_not_no_headings_claim(self):
        report = tocclean.audit([{'文本': '孙子曰兵者国之大事', '篇序': 0}], [])
        self.assertTrue(report['结构待复核'])
        self.assertNotIn('无任何结构标记', pipeline._pname_quality([], 'flat')['说明'])


class IdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.patcher = patch.object(paths, 'OUT', self.temp.name)
        self.patcher.start()
        self.folder = pathlib.Path(self.temp.name) / 'B64'
        self.folder.mkdir()

    def tearDown(self):
        self.patcher.stop()
        self.temp.cleanup()

    def write_rows(self, rows):
        cards.save_identity_registry('B64', rows)
        (self.folder / 'cards.jsonl').write_text(''.join(json.dumps(x, ensure_ascii=False)+'\n' for x in rows))

    def test_reorder_and_retire_never_reuses_old_identity(self):
        rows = [{'id': 'B64-C001', '类型': '引书候选', '原文': '第一本书的引用材料', '字段': {'书名': '甲'}},
                {'id': 'B64-C002', '类型': '引书候选', '原文': '第二本书的引用材料', '字段': {'书名': '乙'}}]
        self.write_rows(rows)
        reordered = cards.stable_card_ids(copy.deepcopy(rows[::-1]), 'B64')
        self.assertEqual([x['id'] for x in reordered], ['B64-C002', 'B64-C001'])
        self.write_rows(reordered[:1])
        new = {'类型': '引书候选', '原文': '新加入的第三本书内容', '字段': {'书名': '丙'}}
        after = cards.stable_card_ids([copy.deepcopy(rows[1]), new], 'B64')
        self.assertEqual([x['id'] for x in after], ['B64-C002', 'B64-C003'])

    def test_legacy_card_ids_survive_reordered_extraction_without_registry(self):
        original = [
            {'id': 'B64-C004', '类型': '引书候选', '原文': '附录列出了参考书。', '字段': {'书名': '观察笔记'}},
            {'id': 'B64-C017', '类型': '概念候选', '原文': '水汽遇冷凝结。', '字段': {'词条': '凝结', '篇序': 1}},
            {'id': 'B64-C029', '类型': '规则候选', '原文': '必须在清晨记录读数。', '字段': {'强规范信号数': 1}},
        ]
        legacy_cards = self.folder / 'cards.jsonl'
        legacy_cards.write_text(''.join(json.dumps(row, ensure_ascii=False) + '\n' for row in original), encoding='utf-8')
        extracted = [dict(row, id=f'B64-C{index:03d}') for index, row in enumerate(reversed(original[1:]), 1)]
        extracted[1]['字段'] = dict(extracted[1]['字段'], 篇序=3)

        changed = cards.stable_card_ids(extracted, 'B64')

        self.assertEqual([row['id'] for row in changed], ['B64-C029', 'B64-C017'])


class LastGoodTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.patcher = patch.object(understanding, 'OUT', self.temp.name)
        self.patcher.start()
        self.folder = pathlib.Path(self.temp.name) / 'T01'
        self.folder.mkdir()
        self.old = {'code': 'T01', 'quotes': [{'quote': '已有核对通过的完整原文句子', 'seg': 'T01-01-P01'}],
                    'themes': [{'议题': '已有议题'}], 'summaries': [{'篇': '第一章', 'summary': '已有摘要'}]}
        (self.folder/'understanding.json').write_text(json.dumps(self.old, ensure_ascii=False))
        row = {'id': 'T01-01-P01', '篇': '第一章', '文本': '这是一段完整的原文证据用于检查模型失败时应该保留已经生成并核对过的内容。'}
        (self.folder/'segments.jsonl').write_text(json.dumps(row, ensure_ascii=False)+'\n')
        (self.folder/'outline.jsonl').write_text(json.dumps({'篇': '第一章'}, ensure_ascii=False)+'\n')

    def tearDown(self):
        self.patcher.stop()
        self.temp.cleanup()

    def test_model_failures_keep_previous_outputs(self):
        with patch.object(understanding.llm, 'chat', side_effect=RuntimeError('simulated failure')):
            for key in ('quotes', 'themes', 'summaries'):
                items, stats = getattr(understanding, key)('T01')
                self.assertEqual(items, self.old[key])
                self.assertGreater(stats['blocked'], 0)
        result = json.loads((self.folder/'understanding.json').read_text())
        for key in ('quotes', 'themes', 'summaries'):
            self.assertEqual(result[key], self.old[key])
            self.assertTrue(result['processing'][key]['retained_previous'])
            self.assertEqual(result['processing'][key]['status'], 'failed')

    def test_partial_retry_adds_verified_quotes_without_losing_prior_progress(self):
        (self.folder/'understanding.json').write_text('{}')
        rows = [
            {'id': 'T01-01-P01', '篇': '第一章', '文本': '调查从清晨开始，每隔一小时记录天气。'},
            {'id': 'T01-01-P02', '篇': '第一章', '文本': '调查人员沿河岸逐个核对旧地名的位置。'},
            {'id': 'T01-01-P03', '篇': '第一章', '文本': '旧版记录提到最后一站位于南岸的石桥。'},
        ]
        first = {'text': 'SENTENCE: 1\nWHY: 最早核对的理由'}
        later = {'text': 'SENTENCE: 1\nWHY: 新理由'}
        refusal = understanding.llm.SourceRefusedError('模型未接受这部分原文。')
        with patch.object(understanding.llm, 'chat', side_effect=[first, refusal, first]):
            available, attempt = understanding.quotes('T01', chunk=1, source=rows)
        self.assertEqual([item['seg'] for item in available], [rows[0]['id'], rows[2]['id']])
        self.assertEqual(attempt['blocked'], 1)
        with patch.object(understanding.llm, 'chat', side_effect=RuntimeError('临时请求失败')):
            retained, attempt = understanding.quotes('T01', chunk=1, source=rows, retain_prior=True)
        self.assertEqual(retained, available)
        self.assertEqual(attempt['blocked'], 3)

        current = rows[:2] + [dict(rows[2], source_layout_suspect=True)]
        with patch.object(understanding.llm, 'chat', side_effect=[later, later, refusal]):
            # Include a clean fourth batch which fails again during the retry.
            current.append({'id': 'T01-01-P04', '篇': '第一章', '文本': '同一天的下午仍有人在码头等候测量结果。'})
            available, attempt = understanding.quotes('T01', chunk=1, source=current, retain_prior=True)
        result = json.loads((self.folder/'understanding.json').read_text())
        self.assertEqual([item['seg'] for item in available], [rows[0]['id'], rows[1]['id']])
        self.assertEqual(available[0]['reason'], '最早核对的理由')
        self.assertEqual(result['quotes'], available)
        self.assertEqual(result['processing']['quotes']['status'], 'partial')
        self.assertEqual(attempt['blocked'], 1)

    def test_partial_retry_does_not_merge_into_a_previously_complete_result(self):
        understanding._save('T01', 'quotes', self.old['quotes'], {'kept': 1, 'blocked': 0})
        proposed = [{'quote': '这是一条新提出但本批处理未完全通过的摘录', 'seg': 'T01-01-P02'}]
        for _ in range(2):
            saved = understanding._save('T01', 'quotes', proposed, {'kept': 1, 'blocked': 1}, retain_prior=True)
            self.assertEqual(saved['quotes'], self.old['quotes'])
            self.assertTrue(saved['processing']['quotes']['retained_previous'])

    def test_missing_readable_source_is_neither_a_model_failure_nor_no_match(self):
        for rows in ([], [{'id': 'T01-01-P01', '文本': ' ', '篇': '第一章'}]):
            with self.subTest(rows=rows), patch.object(understanding.llm, 'chat') as model:
                items, stats = understanding.quotes('T01', source=rows)
            model.assert_not_called()
            self.assertEqual(items, self.old['quotes'])
            self.assertTrue(stats['source_stale'])
            self.assertIn('暂时找不到可核对的正文', stats['last_error'])

    def test_one_theme_request_emits_grounded_concepts_and_facts_from_its_numbered_source(self):
        definition = '热传导是热量在物体内部或不同物体之间的传递过程。'
        fact = '当室温达到25摄氏度时，第一次测量记录为18秒。'
        question = '在没有温度计的情况下，测量人员应该怎样判断？'
        rows = [{'id': 'T01-01-P01', '篇': '第一章', '文本': definition + fact + question + '在本次课堂活动的记录中提到了温度计。'}]
        given = {
            'themes': [{'sentence': 1, 'theme': '热量怎样传递', 'why': '原文解释了热量的传递过程。'}],
            'concepts': [{'sentence': 1, 'concept': '虚构术语'}, {'sentence': 4, 'concept': '温度计'},
                         {'sentence': 1, 'concept': '热传导'}],
            'facts': [{'sentence': 99}, {'sentence': 3}, {'sentence': 2, 'fact': '改写会弄丢条件。'}],
        }
        with patch.object(understanding.llm, 'chat', return_value={'text': json.dumps(given, ensure_ascii=False)}) as chat:
            themes, report = understanding.themes('T01', source=rows)
        chat.assert_called_once()
        saved = json.loads((self.folder/'understanding.json').read_text())
        self.assertEqual(themes[0]['quote'], definition)
        self.assertEqual(saved['concepts'], [{'concept': '热传导', 'definition': definition,
                                            'evidence': [{'seg': rows[0]['id'], 'quote': definition}]}])
        self.assertEqual(saved['facts'], [{'fact': fact, 'evidence': [{'seg': rows[0]['id'], 'quote': fact}]}])
        self.assertEqual(report['related']['concepts']['dropped'], 2)
        self.assertEqual(report['related']['facts']['dropped'], 2)
        self.assertTrue(all(saved['processing'][key]['status'] == 'done' for key in understanding.THEME_OUTPUTS))
        self.assertFalse((self.folder/'deep.json').exists())

    def test_rejected_concept_is_rechecked_once_against_numbered_evidence(self):
        rows = [{'id': 'T01-01-P01', '篇': '第一章',
                 '文本': '热传导是指热量在物体内部或不同物体之间的转移。测量人员使用了两个独立的温度计。'}]
        first = {'themes': [{'sentence': 1, 'theme': '热量传播'}],
                 'concepts': [{'sentence': 2, 'concept': '温度计'}],
                 'facts': [{'sentence': 2}]}
        for concepts, expected, count in (
                ([{'sentence': 1, 'concept': '热传导'}], 'done', 1),
                ([], 'done', 1),
                ([{'sentence': 2, 'concept': '温度计'}], 'done', 1)):
            with self.subTest(concepts=concepts):
                (self.folder/'understanding.json').write_text('{}')
                responses = [{'text': json.dumps(value)} for value in (first, {'concepts': concepts})]
                with patch.object(understanding.llm, 'chat', side_effect=responses) as chat:
                    _, report = understanding.themes('T01', source=rows)
                self.assertEqual(chat.call_count, 2)
                prompt = chat.call_args.args[0][1]['content']
                self.assertIn('"concepts"', prompt)
                self.assertNotIn('"themes"', prompt)
                self.assertNotIn('"facts"', prompt)
                result = json.loads((self.folder/'understanding.json').read_text())
                self.assertEqual(result['processing']['concepts']['status'], expected)
                self.assertEqual(len(result['concepts']), count)
                self.assertEqual(result['concepts'][0]['concept'], '热传导')
                self.assertEqual(len(result['facts']), 1)
                self.assertEqual(len(result['themes']), 1)
                self.assertEqual(bool(report['related']['concepts'].get('blocked')), expected == 'failed')

    def test_concepts_recover_short_dialogue_and_parenthetical_explanations(self):
        passage = '“仪式是什么？”孩子问。老人说：“它让某一天与其他日子不同。”'
        parenthetical = '书中提到一种称作“定向标记”（就是用来显示行进方向的标识）的图例。'
        rows = [{'id': 'T01-01-P01', '篇': '第一章', '文本': passage},
                {'id': 'T01-01-P02', '篇': '第一章', '文本': parenthetical}]
        with patch.object(understanding.llm, 'chat', return_value={'text': '{"concepts":[]}'}):
            understanding.themes('T01', source=rows, parts=('concepts',))
        saved = json.loads((self.folder/'understanding.json').read_text())
        self.assertEqual({x['concept']: x['definition'] for x in saved['concepts']},
                         {'仪式': passage, '定向标记': parenthetical})

    def test_contextual_concept_requires_two_different_passages_with_literal_term(self):
        sample = {'1': ('A', '空间产生于我们观看时花费的时间。'),
                  '2': ('B', '这一段只谈到了绘画材料。'),
                  '3': ('A', '空间在这些观点中十分重要。'),
                  '4': ('C', '眼睛会在不同时间看到不同印记，而空间也因此产生。')}
        selections = [{'sentence': 1, 'concept': '空间', 'context_sentence': n} for n in (2, 3, 4)]
        items, stats = understanding._reading_choices('concepts', selections, sample, {}, 5)
        self.assertEqual(stats['dropped'], 2)
        self.assertEqual(items[0]['basis'], 'contextual')
        self.assertNotIn('definition', items[0])
        self.assertEqual([e['seg'] for e in items[0]['evidence']], ['A', 'C'])

    def test_resuming_incomplete_concepts_does_not_rewrite_completed_outputs(self):
        row = {'id': 'T01-01-P01', '篇': '第一章', '文本': '热传导是指热量在物体内部或不同物体之间的转移。'}
        for key in ('quotes', 'themes', 'facts'):
            understanding._save('T01', key, self.old.get(key, []), {'kept': len(self.old.get(key, []))})
        understanding._save('T01', 'concepts', [], {'kept': 0, 'blocked': 1, 'reason': 'evidence_rejected'})
        before = json.loads((self.folder/'understanding.json').read_text())
        concept = {'concepts': [{'sentence': 1, 'concept': '热传导'}]}
        with patch.dict(os.environ, {'BOOKDISTILL_UNDERSTANDING': '1'}), \
             patch.object(runner.E, 'OUT', self.temp.name), \
             patch.object(runner.store, 'get_job', return_value={'retry_of': 'previous-job'}), \
             patch.object(runner.store, 'source_rows', return_value=[row]), \
             patch.object(runner, '_set_step'), \
             patch.object(understanding.llm, 'chat', return_value={'text': json.dumps(concept)}) as chat:
            self.assertEqual(runner._understanding('new-job', 'T01'), 'done')
        chat.assert_called_once()
        result = json.loads((self.folder/'understanding.json').read_text())
        for key in ('quotes', 'themes', 'facts'):
            self.assertEqual(result[key], before[key])
            self.assertEqual(result['processing'][key], before['processing'][key])
        self.assertTrue(all(row['complete'] for row in runner.reading_outcomes(result)))

    def test_truncated_grouped_reading_recovers_each_field_with_valid_numbered_evidence(self):
        row = {'id': 'T01-01-P01', '篇': '第一章',
               '文本': '热传导是指热量在物体内部或不同物体之间的转移。测量人员记录了两次独立的实验结果。'}
        responses = [
            {'text': '{"themes":[{"sentence":1,"theme":"热量转移"}],"concepts":['},
            {'text': '{"themes":[{"sentence":1,"theme":"热量转移"}]}'},
            {'text': '{"concepts":[{"sentence":1,"concept":"热传导"}]}'},
            {'text': '{"facts":[{"sentence":2}]}'},
        ]
        with patch.object(understanding.llm, 'chat', side_effect=responses) as chat:
            understanding.themes('T01', source=[row])
        self.assertEqual(chat.call_count, 4)
        for call, field in zip(chat.call_args_list[1:], understanding.THEME_OUTPUTS):
            prompt = call.args[0][1]['content']
            self.assertIn(f'"{field}"', prompt)
            self.assertFalse(any(f'"{other}"' in prompt for other in understanding.THEME_OUTPUTS if other != field))
            self.assertEqual(call.kwargs['retries'], 0)
        saved = json.loads((self.folder/'understanding.json').read_text())
        self.assertEqual(saved['quotes'], self.old['quotes'])
        self.assertTrue(all(saved['processing'][field]['status'] == 'done' for field in understanding.THEME_OUTPUTS))
        self.assertEqual(saved['concepts'][0]['evidence'][0]['seg'], row['id'])
        self.assertIn(saved['facts'][0]['fact'], row['文本'])

    def test_grouped_reading_retries_only_invalid_field_and_preserves_other_drafts(self):
        row = {'id': 'T01-01-P01', '篇': '第一章', '文本': '测量人员记录了两次独立的实验结果。'}
        responses = [{'text': '{"themes":[{"sentence":1,"theme":"实验记录"}],"concepts":false,"facts":[{"sentence":1}]}'},
                     {'text': '{"concepts":[]}' }]
        with patch.object(understanding.llm, 'chat', side_effect=responses) as chat:
            understanding.themes('T01', source=[row])
        self.assertEqual(chat.call_count, 2)
        focused = chat.call_args.args[0][1]['content']
        self.assertIn('"concepts"', focused)
        self.assertNotIn('"themes"', focused)
        self.assertNotIn('"facts"', focused)
        saved = json.loads((self.folder/'understanding.json').read_text())
        self.assertEqual(len(saved['themes']), 1)
        self.assertEqual(len(saved['facts']), 1)
        self.assertEqual(saved['concepts'], [])
        self.assertEqual(saved['processing']['concepts']['status'], 'done')

    def test_declined_reading_source_never_retries_or_clears_last_good_results(self):
        with patch.object(understanding.llm, 'chat', side_effect=understanding.llm.SourceRefusedError()) as chat:
            understanding.themes('T01')
        chat.assert_called_once()
        saved = json.loads((self.folder/'understanding.json').read_text())
        self.assertEqual(saved['themes'], self.old['themes'])
        self.assertTrue(saved['processing']['themes']['retained_previous'])
        outcomes = {row['key']: row for row in runner.reading_outcomes(saved)}
        for field in understanding.THEME_OUTPUTS:
            self.assertFalse(outcomes[field]['complete'])
            self.assertEqual(outcomes[field]['reason'], '模型服务未接受本次原文样本')

    def test_theme_fields_record_no_match_and_missing_response_independently(self):
        old = {'fact': '历史成果继续保留', 'evidence': [{'seg': 'T01-01-P01', 'quote': '历史成果继续保留'}]}
        understanding._save('T01', 'facts', [old], {'kept': 1})
        with patch.object(understanding.llm, 'chat', return_value={'text': '{"themes":[],"concepts":[]}'}):
            _, report = understanding.themes('T01')
        current = json.loads((self.folder/'understanding.json').read_text())
        self.assertEqual(current['concepts'], [])
        self.assertEqual(current['processing']['concepts']['status'], 'done')
        self.assertEqual(current['facts'], [old])
        self.assertEqual(current['processing']['facts']['status'], 'failed')
        self.assertEqual(report['related']['facts']['blocked'], 1)

        with patch.object(understanding.llm, 'chat', return_value={'text': 'SENTENCE: 1\nTHEME: 可读取旧协议'}):
            themes, report = understanding.themes('T01')
        self.assertEqual(themes[0]['议题'], '可读取旧协议')
        self.assertEqual(report['related']['concepts']['blocked'], 1)
        self.assertEqual(report['related']['facts']['blocked'], 1)

        with patch.object(understanding.llm, 'chat') as chat:
            understanding.themes('T01', source=[])
        chat.assert_not_called()
        current = json.loads((self.folder/'understanding.json').read_text())
        self.assertTrue(all(current['processing'][key]['source_stale'] for key in understanding.THEME_OUTPUTS))

    def test_key_facts_keep_applicable_conditions_and_exclude_speculation_and_metadata(self):
        sentences = [
            '我们很可以相信，以农为生的人，世代定居是常态，迁移是变态。',
            '我们可以说这是个“无法”的社会，假如我们把法律限于以国家权力所维持的规则。',
            '这书出版是在1947年，离今已有37年。',
            '假设样本的初始体积是10毫升，推算其浓度为0.1克每毫升。',
            '本书由编辑部于2014年正式出版。',
            '在标准大气压下，水的冰点为0℃，沸点为100℃。',
            '如果工作温度在20℃到30℃之间，传感器的标称误差不超过0.1℃。',
            '从三家村起可以到几千户的大村，乡土社区规模差异很大。',
            '图书编辑课程分为两个部分，第二部分介绍出版流程。',
        ]
        rows = [{'id': f'T01-01-P{i:02d}', '篇': '第一章', '文本': text} for i, text in enumerate(sentences, 1)]
        historical = {'fact': sentences[2], 'evidence': [{'seg': rows[2]['id'], 'quote': sentences[2]}]}
        understanding._save('T01', 'facts', [historical], {'kept': 1, 'blocked': 1})
        response = {'themes': [], 'concepts': [],
                    'facts': [{'sentence': i} for i in range(1, len(sentences) + 1)]}
        with patch.object(understanding.llm, 'chat', return_value={'text': json.dumps(response)}) as chat:
            _, report = understanding.themes('T01', source=rows, retain_prior=True)
        chat.assert_called_once()
        saved = json.loads((self.folder/'understanding.json').read_text())
        self.assertEqual([item['fact'] for item in saved['facts']], sentences[5:])
        self.assertEqual([item['evidence'][0]['quote'] for item in saved['facts']], sentences[5:])
        self.assertEqual(report['related']['facts']['dropped'], 5)
        self.assertEqual(saved['processing']['facts']['status'], 'done')

    def test_failed_refresh_does_not_clear_stale_source(self):
        before = copy.deepcopy(self.old)
        before['stale'] = True
        before['processing'] = {'themes': {'status': 'stale'}}
        (self.folder/'understanding.json').write_text(json.dumps(before))
        got = understanding._save('T01', 'themes', [], {'blocked': 1})
        self.assertTrue(got['stale'])
        self.assertTrue(got['processing']['themes']['source_stale'])

    def test_success_can_replace_with_genuine_empty_result(self):
        got = understanding._save('T01', 'quotes', [], {'blocked': 0, 'kept': 0})
        self.assertEqual(got['quotes'], [])
        self.assertEqual(got['processing']['quotes']['status'], 'done')

    def test_adapter_http_failure_keeps_previous_outputs_and_marks_failure(self):
        # Exercise the actual llm.chat error adapter, not just a mocked business exception.
        cfg = {'BOOKDISTILL_LLM_BASE': 'https://invalid.test/v1',
               'BOOKDISTILL_LLM_KEY': 'test-only', 'BOOKDISTILL_LLM_MODEL': 'test-model'}
        def denied(*args, **kwargs):
            raise urllib.error.HTTPError('https://invalid.test', 401, 'Unauthorized', {}, io.BytesIO(b'{"error":"denied"}'))
        with patch.object(understanding.llm, 'CFG', cfg), \
             patch.object(understanding.llm.urllib.request, 'urlopen', side_effect=denied) as call:
            for key in ('quotes', 'themes', 'summaries'):
                items, stats = getattr(understanding, key)('T01')
                self.assertEqual(items, self.old[key])
                self.assertGreater(stats['blocked'], 0)
                self.assertIn('HTTP 401', stats['last_error'])
            self.assertEqual(call.call_count, 3)

    def test_empty_api_response_does_not_erase_previous_outputs(self):
        cfg = {'BOOKDISTILL_LLM_BASE': 'https://invalid.test/v1',
               'BOOKDISTILL_LLM_KEY': 'test-only', 'BOOKDISTILL_LLM_MODEL': 'test-model'}
        def empty_response(*args, **kwargs):
            return io.BytesIO(json.dumps({'choices': [{'message': {'content': ''}}]}).encode())
        with patch.object(understanding.llm, 'CFG', cfg), \
             patch.object(understanding.llm.urllib.request, 'urlopen', side_effect=empty_response):
            for key in ('quotes', 'themes', 'summaries'):
                items, stats = getattr(understanding, key)('T01')
                self.assertEqual(items, self.old[key])
                self.assertGreater(stats['blocked'], 0)
        result = json.loads((self.folder/'understanding.json').read_text())
        self.assertTrue(all(result['processing'][k]['retained_previous'] for k in ('quotes', 'themes', 'summaries')))

    def test_explicit_empty_selection_is_success(self):
        with patch.object(understanding.llm, 'chat', return_value={'text': 'NONE', 'model': 'test-model'}):
            for key in ('quotes', 'themes'):
                items, stats = getattr(understanding, key)('T01')
                self.assertEqual(items, [])
                self.assertFalse(stats.get('blocked'))

    def test_unverifiable_model_quotes_are_not_a_successful_empty_result(self):
        text = 'SEG: T01-01-P01\nQUOTE: 这条引文完全不在任何原文段落里面。\nTHEME: 测试主题\nWHY: 无依据'
        with patch.object(understanding.llm, 'chat', return_value={'text': text, 'model': 'test-model'}):
            for key in ('quotes', 'themes'):
                items, stats = getattr(understanding, key)('T01')
                self.assertEqual(items, self.old[key])
                self.assertGreater(stats['blocked'], 0)

    def test_missing_and_empty_outline_block_summaries_without_calling_model(self):
        op = self.folder/'outline.jsonl'
        for absent in (True, False):
            if absent:
                op.unlink()
            else:
                op.write_text('')
            with patch.object(understanding.llm, 'chat') as call:
                items, stats = understanding.summaries('T01')
                call.assert_not_called()
            self.assertEqual(items, self.old['summaries'])
            self.assertGreater(stats['blocked'], 0)
            result = json.loads((self.folder/'understanding.json').read_text())
            self.assertTrue(result['processing']['summaries']['source_stale'])
            self.assertTrue(result['processing']['summaries']['retained_previous'])

    def test_partial_summary_attempt_preserves_previous_complete_set(self):
        row = {'id': 'T01-02-P01', '篇': '第二章', '文本': '另一篇的正文包含足够的信息并且篇章结构有效用于检验部分批次失败时的保存策略。'}
        with (self.folder/'segments.jsonl').open('a') as fp:
            fp.write(json.dumps(row, ensure_ascii=False)+'\n')
        with (self.folder/'outline.jsonl').open('a') as fp:
            fp.write(json.dumps({'篇': '第二章'}, ensure_ascii=False)+'\n')
        with patch.object(understanding.llm, 'chat', side_effect=[{'text': 'SUMMARY: 这次成功的摘要。'}, {'text': ''}]):
            items, stats = understanding.summaries('T01')
        self.assertEqual(items, self.old['summaries'])
        self.assertEqual(stats['kept'], 1)
        self.assertEqual(stats['blocked'], 1)
        attempt = json.loads((self.folder/'understanding.json').read_text())['processing']['summaries']
        self.assertEqual(attempt['status'], 'partial')
        self.assertTrue(attempt['retained_previous'])
        self.assertFalse(attempt.get('source_stale'))

    def test_successful_product_does_not_clear_other_legacy_stale_products(self):
        before = dict(self.old, stale=True)
        (self.folder/'understanding.json').write_text(json.dumps(before))
        got = understanding._save('T01', 'quotes', [], {'blocked': 0, 'kept': 0})
        self.assertEqual(got['processing']['quotes']['status'], 'done')
        self.assertNotIn('source_stale', got['processing']['quotes'])
        self.assertEqual(got['processing']['summaries']['status'], 'stale')
        self.assertTrue(got['stale'])

    def test_explicit_summaries_job_done_partial_and_failed(self):
        row = {'id': 'T01-02-P01', '篇': '第二章', '文本': '另一篇的正文包含足够的信息并且篇章结构有效用于检验部分批次失败时的保存策略。'}
        with (self.folder/'segments.jsonl').open('a') as fp:
            fp.write(json.dumps(row, ensure_ascii=False)+'\n')
        with (self.folder/'outline.jsonl').open('a') as fp:
            fp.write(json.dumps({'篇': '第二章'}, ensure_ascii=False)+'\n')
        good = {'text': 'SUMMARY: 有原文依据的测试摘要。'}
        bad = RuntimeError('test model unavailable')
        for expected, responses, kept in [('done', [good, good], 2),
                                           ('partial', [good, bad], 1),
                                           ('failed', [bad, bad], 0)]:
            with self.subTest(status=expected):
                (self.folder/'understanding.json').write_text(json.dumps(self.old, ensure_ascii=False))
                job = {'kind': 'summaries', 'book_code': 'T01', 'steps': [], 'warnings': []}
                with patch.object(runner.E, 'OUT', self.temp.name), \
                     patch.object(runner.E, 'book_json', return_value={'code': 'T01'}), \
                     patch.object(runner.store, 'get_job', side_effect=lambda _: copy.deepcopy(job)), \
                     patch.object(runner.store, 'update_job', side_effect=lambda _, **kw: job.update(kw)), \
                     patch.object(runner.store, 'append_job_log'), patch.object(runner.store, 'append_op'), \
                     patch.object(runner.store, 'upsert_book') as upsert, \
                     patch.object(understanding.llm, 'chat', side_effect=responses), \
                     patch.object(sys, 'argv', ['runner.py', 'test-summary-job']):
                    self.assertEqual(runner.main(), 0)
                self.assertEqual(job['status'], expected)
                self.assertEqual(job['progress'], 100)
                self.assertEqual(job['outputs']['summaries']['status'], expected)
                self.assertEqual(job['outputs']['summaries']['kept'], kept)
                saved = json.loads((self.folder/'understanding.json').read_text())
                if expected == 'done':
                    self.assertEqual(len(saved['summaries']), 2)
                    self.assertFalse(job['outputs']['summaries']['retained_previous'])
                else:
                    self.assertEqual(saved['summaries'], self.old['summaries'])
                    self.assertTrue(job['outputs']['summaries']['retained_previous'])
                upsert.assert_not_called()


class PipelineVersionTests(unittest.TestCase):
    def test_complete_pipeline_and_source_change_invalidation(self):
        with tempfile.TemporaryDirectory() as td:
            source = pathlib.Path(td) / '验收书.txt'
            text = (ROOT/'孙子兵法_简体全文.txt').read_text()
            source.write_text(text)
            out = pathlib.Path(td) / 'out'
            with patch.object(paths, 'OUT', str(out)), patch.object(pipeline, 'OUT', str(out)):
                first = pipeline.run_one(str(source), 'T01')
                self.assertEqual(first['篇数'], 13)
                folder = out/'T01'
                initial_cards = [json.loads(l) for l in (folder/'cards.jsonl').read_text().splitlines()]
                pipeline.run_one(str(source), 'T01')
                next_cards = [json.loads(l) for l in (folder/'cards.jsonl').read_text().splitlines()]
                self.assertEqual([r['id'] for r in initial_cards], [r['id'] for r in next_cards])
                previous = {'quotes': [{'quote': '旧引文'}], 'themes': []}
                (folder/'understanding.json').write_text(json.dumps(previous))
                source.write_text(text.replace('国之大事', '国之要事', 1))
                second = pipeline.run_one(str(source), 'T01')
                self.assertNotEqual(first['source_version'], second['source_version'])
                retained = json.loads((folder/'understanding.json').read_text())
                self.assertEqual(retained['quotes'], previous['quotes'])
                self.assertTrue(retained['stale'])
                self.assertEqual(retained['processing']['quotes']['status'], 'stale')
                self.assertTrue(list((folder/'.history').glob('*/understanding.json')))


class JobTests(unittest.TestCase):
    def test_upload_prepares_graph_by_default_without_forcing_a_rebuild(self):
        with patch.dict(os.environ, {}, clear=True), \
             patch.object(runner.KG, 'auto_build', return_value={'meta': {'form': '篇章 · 条目'}}) as build, \
             patch.object(runner, '_set_step') as step:
            runner._upload_graph('J', 'T01', 10)
        build.assert_called_once_with('T01')
        self.assertEqual(step.call_args_list[0].args, ('J', 'kg', 'running'))
        self.assertEqual(step.call_args.args[:3], ('J', 'kg', 'done'))
        self.assertIn('篇章 · 条目', step.call_args.args[-1])

    def test_upload_graph_skip_or_failure_preserves_the_job(self):
        with patch.dict(os.environ, {'BOOKDISTILL_AUTO_GRAPH': '0'}), \
             patch.object(runner.KG, 'auto_build') as build, patch.object(runner, '_set_step') as step:
            runner._upload_graph('J', 'T01', 10)
            build.assert_not_called()
            self.assertEqual(step.call_args.args[:3], ('J', 'kg', 'skipped'))
        with patch.dict(os.environ, {'BOOKDISTILL_AUTO_GRAPH': '1'}), \
             patch.object(runner.KG, 'auto_build', side_effect=SystemExit('没有 book.json')), \
             patch.object(runner, '_set_step') as step, patch.object(runner, '_log') as log:
            runner._upload_graph('J', 'T01', 10)
            self.assertEqual(step.call_args.args[:3], ('J', 'kg', 'partial'))
            log.assert_called_once()

    def test_running_batch_updates_step_details_and_progress(self):
        job = {'progress': 47, 'steps': runner._steps_with_status(runner.UPLOAD_STEPS)}
        with patch.object(runner.store, 'get_job', side_effect=lambda _: copy.deepcopy(job)), \
             patch.object(runner.store, 'update_job', side_effect=lambda _, **fields: job.update(fields)):
            report = runner._batch_progress('T', 'entities')
            report(12, 54)
            progress = job['progress']
            step = next(s for s in job['steps'] if s['key'] == 'entities')
            self.assertEqual(step['detail'], '正在检查第 13 批，共 54 批。')
            self.assertGreater(progress, 47)
            report(30, 54)
            self.assertGreater(job['progress'], progress)
            runner._set_step('T', 'entities', 'partial', '可继续处理。')
            self.assertEqual(job['progress'], 70)

    def test_running_upload_is_not_inferred_as_library_book(self):
        store = runner.store
        with patch.object(store, 'load_library', return_value={'books': {}}), \
             patch.object(store, 'list_jobs', return_value=[{'kind': 'upload', 'status': 'running', 'title': '新书'}]), \
             patch.object(store, '_lock', return_value=nullcontext()), \
             patch.object(runner.E, 'books_json', return_value=[{'code': 'T01', 'book': '新书'}]), \
             patch.object(store, 'save_library') as save:
            self.assertEqual(store.sync_library()['books'], {})
            save.assert_not_called()

    def test_refused_name_batch_keeps_other_labels_and_does_not_resend(self):
        import entities
        import llm
        with tempfile.TemporaryDirectory() as directory:
            folder = pathlib.Path(directory) / 'T01'
            folder.mkdir()
            source = [{'id': f'T01-01-P{i:02}', '文本': '浙江教育出版社出版这本书。'} for i in range(9)]
            (folder/'segments.jsonl').write_text('\n'.join(json.dumps(row) for row in source))
            good = {'text': 'SEG: T01-01-P08\nORG: 浙江教育出版社'}
            with patch.object(entities, 'ROOT', directory), patch.object(paths, 'OUT', directory), \
                 patch.object(llm, 'chat', side_effect=[llm.SourceRefusedError(), good]) as chat:
                for _ in range(2):
                    with self.assertRaises(tag_all.NamesNeedReview):
                        tag_all.build_entities('T01')
                self.assertEqual(chat.call_count, 2)
            self.assertIn('T01-01-P08', (folder/'entities.jsonl').read_text())
            status = json.loads((folder/'derivative_status.json').read_text())['entities']
            self.assertEqual((status['status'], status['refused_segments'], status['missing_segments']), ('blocked', 8, 0))

    def test_names_checkpoint_only_explicitly_answered_or_grounded_segments(self):
        import entities
        import llm
        with tempfile.TemporaryDirectory() as directory:
            folder = pathlib.Path(directory) / 'T01'
            folder.mkdir()
            source = [
                {'id': 'one', '文本': '江海大学出版社出版了这本书。'},
                {'id': 'two', '文本': '本段只用来说明处理规则。'},
                {'id': 'three', '文本': '这是选段内的内容。' * 45 + '这里才提到长桥研究所。'},
                {'id': 'four', '文本': '原文也可以明确没有专名。'},
            ]
            target = folder/'entities.jsonl'
            target.write_text('{"name":"旧成果","seg":"old"}\n')
            before = target.read_text()
            response = [{'text': 'SEG: one\nORG: 江海大学出版社\nSEG: two\nNONE\nSEG: three\nORG: 长桥研究所'},
                        {'text': 'SEG: three\nSEG: four\nNONE'},
                        {'text': 'SEG: three\nNONE'}]
            with patch.object(entities, 'ROOT', directory), patch.object(paths, 'OUT', directory), \
                 patch.object(llm, 'chat', side_effect=response) as chat:
                with self.assertRaisesRegex(RuntimeError, '还有1段未处理成功'):
                    tag_all.build_entities('T01', source=source)
                self.assertEqual(target.read_text(), before)
                self.assertEqual(set(json.loads((folder/'.entities_done.json').read_text())), {'one', 'two', 'four'})
                tag_all.build_entities('T01', source=source)
            self.assertEqual(chat.call_count, 3)
            self.assertIn('【段 three】', chat.call_args.args[0][1]['content'])
            self.assertNotIn('【段 one】', chat.call_args.args[0][1]['content'])
            self.assertIn('江海大学出版社', target.read_text())
            self.assertNotIn('长桥研究所', target.read_text())

    def test_unreadable_names_input_preserves_last_good_and_skips_provider(self):
        import entities
        import llm
        with tempfile.TemporaryDirectory() as directory:
            folder = pathlib.Path(directory) / 'T01'
            folder.mkdir()
            target = folder/'entities.jsonl'
            target.write_text('{"name":"旧标记","seg":"old"}\n')
            before = target.read_text()
            source = [{'id': 'one', '文本': '源段暂时读不清。', 'source_layout_suspect': True}]
            with patch.object(entities, 'ROOT', directory), patch.object(paths, 'OUT', directory), \
                 patch.object(llm, 'chat') as chat:
                with self.assertRaisesRegex(tag_all.NamesNeedReview, '没有可核对的正文'):
                    tag_all.build_entities('T01', source=source)
            chat.assert_not_called()
            self.assertEqual(target.read_text(), before)
            status = json.loads((folder/'derivative_status.json').read_text())['entities']
            self.assertTrue(status['retained_previous'])
            self.assertEqual(status['reason'], 'source_missing')

    def test_warning_finishes_as_partial(self):
        job = {'warnings': []}
        with patch.object(runner.store, 'get_job', side_effect=lambda _: copy.deepcopy(job)), \
             patch.object(runner.store, 'update_job', side_effect=lambda _, **kw: job.update(kw)), \
             patch.object(runner.store, 'append_job_log'):
            runner._log('T', '⚠ 结构待复核')
            runner._finish('T', result={'code': 'T01'})
        self.assertEqual(job['status'], 'partial')
        self.assertEqual(job['progress'], 100)
        self.assertEqual(job['warnings'], ['⚠ 结构待复核'])

    def test_marketing_failure_does_not_write_or_fail_book(self):
        import marketing
        job = {'book_code': 'T01', 'steps': []}
        with patch.object(runner.store, 'get_job', return_value=job), \
             patch.object(runner.store, 'update_job') as update, \
             patch.object(runner.store, 'append_job_log'), \
             patch.object(runner.E, 'book_json', return_value={'code': 'T01'}), \
             patch.object(marketing, 'build', side_effect=RuntimeError('offline')), \
             patch.object(marketing, 'write') as write, \
             patch.object(runner.store, 'upsert_book') as upsert:
            runner.run_marketing('T')
        write.assert_not_called()
        upsert.assert_not_called()
        self.assertTrue(any(x.kwargs.get('status') == 'failed' for x in update.call_args_list))

    def test_empty_marketing_categories_do_not_publish_or_overwrite_last_good(self):
        import marketing
        with tempfile.TemporaryDirectory() as td:
            folder = pathlib.Path(td)/'T01'
            folder.mkdir()
            (folder/'marketing.json').write_text('{"previous":"last-good"}')
            empty = {'code': 'T01', 'items': {key: {'value': None if key == 'summary' else [], 'evidence': []}
                                             for key in marketing.TAGS}, 'stats': {'items': 7}}
            with patch.object(paths, 'OUT', td), patch.object(marketing, 'build', return_value=empty), \
                 patch.object(marketing, 'write', wraps=marketing.write) as write:
                with self.assertRaisesRegex(RuntimeError, '原成果保留'):
                    tag_all.build_marketing('T01')
                write.assert_not_called()
            self.assertEqual(json.loads((folder/'marketing.json').read_text()), {'previous': 'last-good'})

    def test_quality_report_checks_current_books_invalid_anchor(self):
        with tempfile.TemporaryDirectory() as td:
            folder = pathlib.Path(td)/'T01'
            folder.mkdir()
            fixtures = {'segments.jsonl': {'id': 'T01-01-P01', '篇': '第一章', '篇序': 1, '文本': '正文包含足够的汉字供质量检查使用。本例故意把卡片的引用锚点设为不存在的位置。'},
                        'outline.jsonl': {'篇': '第一章'},
                        'cards.jsonl': {'id': 'T01-C001', '类型': '规则', '锚点': 'missing', '原文': '不存在的原文依据'},
                        'book.json': {'code': 'T01', 'book': '隔离质量测试'}}
            for name, value in fixtures.items():
                (folder/name).write_text(json.dumps(value, ensure_ascii=False)+'\n')
            with patch.object(runner.E, 'OUT', td), patch.object(runner, '_log') as log:
                report = runner._quality('test-job', 'T01')
            self.assertEqual(report['code'], 'T01')
            self.assertEqual(report['status'], 'needs_review')
            self.assertEqual(report['invalid_anchors'], 1)
            self.assertTrue((folder/'quality.json').exists())
            self.assertTrue(log.called)


if __name__ == '__main__':
    unittest.main()
