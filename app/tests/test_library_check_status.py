import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import engine_bridge as E
import clc
import page_review
import server
import source_review
import store


class LibraryCheckStatusTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.code = 'EX11'
        self.book_dir = root / 'out' / self.code
        self.book_dir.mkdir(parents=True)
        self.job_dir = root / 'jobs'
        self.job_dir.mkdir()
        self.id = '20260201-140000-ab1234'
        self.record = {'code': self.code, 'book': '训练用书', 'status': 'pending', 'confirmed': False,
                       'source_format': 'pdf', 'original_job': self.id, 'last_job': self.id,
                       'source_page_issues': {'no_text': [2], 'layout_review': [2]}, 'source_pages': 3}
        for m in [patch.object(E, 'OUT', str(root / 'out')), patch.object(E, 'LIB', str(root)),
                  patch.object(E, 'RAW', str(root)), patch.object(store, 'DATA', str(root)),
                  patch.object(store, 'JOBDIR', str(self.job_dir)), patch.object(store, 'original_pdf', return_value=None),
                  patch.object(store, 'sync_library', return_value={'books': {self.code: self.record}})]:
            m.start()
            self.addCleanup(m.stop)
        self.reason = '有 1 段公式或特殊字符需对照原书核对'
        self.anchor = self.code + '-01-P01'
        self.book = {'book': self.record['book'], '置信': '高', '原型': 'P2', '段数': 1}
        self.report = {'structure': {'异常': True, '公式或字符待核对段': [self.anchor], '说明': self.reason},
                       'issues': [self.reason]}
        self.write('book.json', self.book)
        self.write('quality.json', self.report)
        self.write('segments.jsonl', {'id': self.anchor, '篇序': 1, '篇': '示例章', '文本': '训练。',
                                     'source_layout_issue': 'formula_or_encoding', 'source_page': 2}, line=True)
        self.job = {'id': self.id, 'book_code': self.code, 'kind': 'upload', 'status': 'partial',
                    'title': self.record['book'], 'outputs': {'entities': 'done'},
                    'steps': [{'key': 'audit', 'status': 'partial', 'detail': self.reason}],
                    'warnings': ['⚠ 本书质量待复核：' + self.reason]}
        store.write_json(self.job_dir / (self.id + '.json'), self.job)

    def write(self, name, value, line=False):
        if line:
            import json
            (self.book_dir / name).write_text(json.dumps(value, ensure_ascii=False) + '\n', encoding='utf-8')
        else:
            store.write_json(self.book_dir / name, value)

    def check_views(self, expected, *, queue=()):
        row = store.library_rows()[0]
        detail = store.get_book_detail(self.code)
        report = store.book_report(self.code)
        trust = report['trust']
        self.assertEqual([a['kind'] for a in row['review_actions']], expected)
        self.assertEqual(detail['row']['review_actions'], row['review_actions'])
        self.assertEqual(trust['review_actions'], row['review_actions'])
        self.assertEqual([a['kind'] for a in row['review_queue']['items']], list(queue))
        self.assertEqual(detail['review_queue'], row['review_queue'])
        self.assertEqual(report['review_queue'], row['review_queue'])
        self.assertEqual(row['status'], 'pending' if queue else 'ready')
        self.assertEqual(trust['pending'], bool(queue))
        self.assertEqual(store.global_stats([row])['pending'], int(bool(queue)))

    def page(self, action):
        item = page_review.get(self.code, 2)
        page_review.save({'code': self.code, 'page': 2, 'revision': item['revision'], 'action': action})

    def test_handled_reopened_and_concurrent_reasons_agree(self):
        self.check_views(['pages', 'text'])
        item = source_review.quality_review(self.code)['items'][0]
        source_review.save_quality_review({'code': self.code, 'revision': item['revision'], 'anchor': self.anchor,
                                           'action': 'ignored'})
        self.check_views(['pages'])
        self.page('ignored')
        self.check_views([])
        job = store.list_jobs(live_reviews=True)[0]
        self.assertTrue(job['review_handled'])
        self.assertEqual(job['status'], 'partial')
        self.assertEqual(store.get_job(self.id)['status'], 'partial')
        self.assertEqual((self.record['status'], self.record['confirmed']), ('pending', False))
        self.page('pending')
        self.check_views(['pages'])
        self.assertFalse(store.list_jobs(live_reviews=True)[0]['review_handled'])
        self.book['置信'] = '低'
        self.write('book.json', self.book)
        self.check_views(['classification', 'pages'])
        self.book['依据'] = ['正文含规范性说明。']
        self.write('book.json', self.book)
        self.check_views(['classification', 'pages'], queue=('classification',))
        self.record['confirmed'] = True
        self.check_views(['pages'])
        self.record['status'] = 'failed'
        self.assertEqual(store.library_rows()[0]['status'], 'failed')

    def test_column_review_owns_its_pages_across_views_and_preserves_parser_records(self):
        summary = {'resolved': [1], 'partial': [2], 'unresolved': [3], 'anchors': {3: self.anchor}}
        with patch('column_evidence.review_summary', return_value=summary) as check:
            self.check_views(['columns', 'text'])
            detail = store.get_book_detail(self.code)
            report = store.book_report(self.code)
            self.assertEqual(detail['column_review'], report['column_review'])
            self.assertEqual(detail['column_review']['anchors'][3], self.anchor)
            self.assertEqual(report['source_page_issues'], self.record['source_page_issues'])
            self.assertIn({'kind': 'columns', 'label': '2 页分栏待核对'}, report['trust']['review_actions'])
            check.assert_called_with(self.code, self.record['book'], None)
            check.return_value = {'resolved': [1, 2, 3], 'partial': [], 'unresolved': [], 'anchors': {}}
            self.check_views(['pages', 'text'])

    def test_confirmable_page_has_one_direct_action_shared_by_job_and_report(self):
        original = self.book_dir / 'original.pdf'
        original.write_bytes(b'PDF fixture')
        evidence = {2: {'can_confirm_body': True, 'source_patch': {'anchor': self.anchor, 'before': '〔待核字〕'}}}
        with (patch.object(store, 'original_pdf', return_value=str(original)),
              patch.object(page_review, 'project_source', return_value=([], evidence)),
              patch.object(source_review, '_pdf', return_value=None)):
            self.check_views(['pages', 'text'], queue=('page',))
            queue = store.get_book_detail(self.code)['review_queue']
            item = queue['items'][0]
            self.assertEqual((item['page'], item['anchor'], item['title']), (2, self.anchor, '核对标出的原字'))
            self.assertEqual(item['href'], f'#/report/{self.code}?review=1&page=2')
            self.assertEqual(server._public_job(self.job)['review_queue'], queue)
            self.page('ignored')
            self.check_views(['text'])
            self.page('pending')
            self.assertEqual(store.book_report(self.code)['review_queue'], queue)

    def test_verified_divider_is_report_evidence_instead_of_manual_work(self):
        self.record['source_page_issues'] = {'no_text': [2]}
        pdf = self.book_dir / 'original.pdf'
        pdf.write_bytes(b'PDF fixture')
        with (patch.object(store, 'original_pdf', return_value=str(pdf)),
              patch.object(page_review, '_verified_dividers', return_value={2: '通识理论篇'})):
            detail = store.book_report(self.code)
        self.assertEqual(detail['source_page_reviews']['2']['status'], 'resolved')
        self.assertEqual(detail['source_page_reviews']['2']['verified_title'], '通识理论篇')
        self.assertEqual(detail['review_queue']['items'], [])

    def test_image_coverage_is_read_only_and_reports_verified_page_numbers(self):
        self.record['source_page_issues'] = {}
        images = {'异常': True, '结构待复核': False, '图片为主正文页': [3, 2, 2, 0, 99],
                  '说明': '有 2 个正文页面以图片为主，只能读到少量文字'}
        self.write('quality.json', {'structure': images, 'issues': [images['说明']]})
        (self.book_dir / 'segments.jsonl').unlink()
        report = store.book_report(self.code)
        self.assertFalse(report['has_original_pdf'])
        self.assertEqual(report['review_queue'], {'items': [], 'diagnostics_count': 1})
        self.assertEqual(report['source_reading'], {'segments': 1, 'image_pages': [2, 3],
                                                    'structure_unconfirmed': False})

    def test_only_located_formula_from_column_checks_becomes_an_unsaved_action(self):
        formula = {'id': 'verified-formula', 'source_page': 3, 'source_formula_box': [.1, .2, .3, .4],
                   'source_layout_issue': 'mixed_columns', 'source_layout_suspect': True, '文本': '待核对公式'}
        summary = {'partial': [3], 'unresolved': [2], 'anchors': {3: formula['id'], 2: self.anchor},
                   '_formula_work': {3: [formula]}}
        raw = (self.book_dir / 'segments.jsonl').read_bytes()
        valid_pdf = {'pages': 5, 'stamp': [1, 2], 'path': str(self.book_dir / 'original.pdf')}
        with (patch('column_evidence.review_summary', return_value=summary),
              patch.object(source_review, '_pdf', return_value=valid_pdf),
              patch.object(source_review, 'quality_review', return_value={'items': [], 'pending': 0})):
            report = store.book_report(self.code)
        self.assertEqual([x['kind'] for x in report['review_queue']['items']], ['column'])
        item = report['review_queue']['items'][0]
        self.assertEqual((item['anchor'], item['page'], item['title']), (formula['id'], 3, '核对标出的公式'))
        self.assertNotIn('_formula_work', report['column_review'])
        self.assertNotIn(formula['文本'], str(report['review_queue']))
        self.assertGreater(report['review_queue']['diagnostics_count'], 0)
        self.assertEqual((self.book_dir / 'segments.jsonl').read_bytes(), raw)
        self.assertFalse((Path(store.DATA) / 'source_reviews').exists())

    def test_queue_hides_source_mutation_links_for_accounts_without_source_rights(self):
        queue = {'items': [{'kind': 'column'}, {'kind': 'classification'}], 'diagnostics_count': 1}
        handler = object.__new__(server.Handler)
        with (patch.object(handler, '_scoped', return_value=True),
              patch.object(handler, '_can', side_effect=lambda capability: capability in ('books.manage', 'assets.view'))):
            visible = handler._visible_review_queue(queue)
        self.assertEqual(visible, {'items': [{'kind': 'classification'}], 'diagnostics_count': 1})
        self.assertEqual(len(queue['items']), 2)

    def test_ignoring_a_structural_reminder_preserves_source_restrictions_and_is_versioned(self):
        self.report['issues'].append('另有 2 段章节归属待检查')
        self.write('quality.json', self.report)
        def decide(action, revision):
            source_review.save_structure_reminder({'code': self.code, 'revision': revision, 'action': action})
        first = store.get_book_detail(self.code)['structure_reminder']
        decide('ignored', first['revision'])
        self.check_views(['pages', 'text'])
        second = store.get_book_detail(self.code)['structure_reminder']
        self.assertEqual(second['status'], 'ignored')
        self.assertEqual(store.read_json(self.book_dir / 'quality.json'), self.report)
        with self.assertRaises(source_review.SourceChanged):
            decide('pending', first['revision'])
        decide('pending', second['revision'])
        self.check_views(['pages', 'text', 'structure'])
        decide('ignored', store.get_book_detail(self.code)['structure_reminder']['revision'])
        self.report['issues'].append('新发现遗漏标题')
        self.write('quality.json', self.report)
        self.check_views(['pages', 'text', 'structure'])

    def test_other_job_failures_and_different_sources_retain_history(self):
        checks = {'actions': [], 'pages': {}, 'review': {'items': [{'status': 'ignored'}]}}
        self.assertTrue(source_review.handled_upload_reminders(self.job, checks, self.record))
        for job in [dict(self.job, original_job='another-version'), dict(self.job, warnings=['另一个失败']),
                    dict(self.job, outputs={'understanding': 'partial'}), dict(self.job, error='失败'),
                    dict(self.job, steps=[{'key': 'kg', 'status': 'partial'}])]:
            self.assertFalse(source_review.handled_upload_reminders(job, checks, self.record))


class ClassificationSuggestionTests(unittest.TestCase):
    def test_refresh_only_revises_machine_suggestions_based_on_generic_material(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(clc, 'OUT', directory), \
                patch.object(clc, 'OVERRIDES', os.path.join(directory, 'manual.json')), \
                patch.object(clc, '_tag_words', return_value=[]):
            legacy = {'代码': 'T', '名称': '工业技术', '依据': ['标题含「材料」'], '来源': '规则建议', '置信': '高'}
            books = {'SP': legacy, 'MA': dict(legacy, 来源='人工'), 'CIP': dict(legacy, 来源='版权页'),
                     'ENG': dict(legacy, 依据=['标题含「材料」', '标题含「机械」'])}
            for code, field in books.items():
                store.write_json(os.path.join(directory, code, 'book.json'),
                                 {'book': '青少年足球训练材料', 'CLC': field})
            self.assertEqual([row[0] for row in clc.refresh_material_suggestions()], ['SP'])
            path = os.path.join(directory, 'SP', 'book.json')
            self.assertEqual(store.read_json(path)['CLC'], legacy)
            clc.refresh_material_suggestions(apply=True)
            current = store.read_json(path)['CLC']
            self.assertEqual((current['代码'], current['来源']), ('G', '规则建议'))
            self.assertIn('标题含「足球」', current['依据'])
            self.assertEqual(clc.refresh_material_suggestions(apply=True), [])
            for code in ('MA', 'CIP', 'ENG'):
                self.assertEqual(store.read_json(os.path.join(directory, code, 'book.json'))['CLC'], books[code])
        self.assertEqual(clc.suggest('复合材料导论')['代码'], 'T')
