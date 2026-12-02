# -*- coding: utf-8 -*-
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import store


class BookReportPageTests(unittest.TestCase):
    def report(self, record, original=None):
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(store.E, 'OUT', directory), \
             patch.object(store.E, 'book_json', return_value={}), \
             patch.object(store, 'get_record', return_value=record), \
             patch.object(store, 'get_entities', return_value={'counts': {}}), \
             patch.object(store, 'original_pdf', return_value=original):
            return store.book_report('T01')

    def test_legacy_record_has_unknown_page_coverage_not_zero_issues(self):
        report = self.report({'book': '旧书', 'source_pages': 25})
        self.assertNotIn('source_page_issues', report)
        self.assertEqual(report['source_pages'], 25)
        self.assertFalse(report['has_original_pdf'])

    def test_completed_parse_preserves_empty_page_issue_list(self):
        report = self.report({'source_page_issues': {}, 'source_pages': 12}, '/temporary/original.pdf')
        self.assertEqual(report['source_page_issues'], {})
        self.assertTrue(report['has_original_pdf'])

    def test_report_keeps_physical_page_numbers_and_all_supported_reasons(self):
        record = {'source_pages': 30, 'source_page_issues': {
            'blank': [30, 2, 2, 0, -1, True, '3', None, 4.5],
            'no_text': [11], 'review': [9, 8], 'failed': [18],
            'unavailable': [19], 'layout_review': [8], 'non_body': [28],
            'unsupported': [27],
        }}
        report = self.report(record)
        self.assertEqual(report['source_page_issues'], {
            'blank': [2, 30], 'no_text': [11], 'review': [8, 9],
            'failed': [18], 'unavailable': [19], 'layout_review': [8], 'non_body': [28],
        })
        self.assertEqual(record['source_page_issues']['review'], [9, 8])

    def test_malformed_coverage_does_not_turn_into_a_clean_report(self):
        for issues in (None, [], 'unknown'):
            with self.subTest(issues=issues):
                report = self.report({'source_page_issues': issues, 'source_pages': True})
                self.assertNotIn('source_page_issues', report)
                self.assertNotIn('source_pages', report)

    def test_report_preserves_located_evidence_and_distinguishes_unresolved_states(self):
        publication = {'rule_version': 'publication-v2', 'items': {
            'editor_in_charge': {'name': '责任编辑', 'status': 'found', 'value': '某编辑',
                                 'evidence': [{'page': 2, 'quote': '责任编辑 某编辑'}]},
            'translator': {'name': '译者', 'status': 'found', 'method': 'import', 'value': '档案值'},
            'pages': {'name': '印刷页数', 'status': 'unreadable', 'note': '版权页局部模糊。'},
            'binding': {'name': '装帧形式', 'status': 'not_checked'},
            'isbn': {'name': '书号', 'status': 'needs_review', 'note': '校验位不通过，需人工核对',
                     'value': '9780000000000', 'evidence': [{'page': 2, 'quote': 'ISBN 9780000000000'}]},
        }}
        roles = {'roles': [{'role': 'postscript', 'name': '后记', 'status': 'not_found',
                            'note': '原书没有这个结构'},
                           {'role': 'index', 'name': '索引', 'status': 'found',
                            'evidence': [{'page': 81, 'quote': '索引'}]},
                           {'role': 'title_page', 'name': '书名页', 'status': 'needs_review',
                            'evidence': [{'page': 1, 'quote': '样本'}]}]}
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(store.E, 'OUT', directory), \
             patch.object(store.E, 'book_json', return_value={}), \
             patch.object(store, 'get_record', return_value={'book': '样本'}), \
             patch.object(store, 'get_entities', return_value={'counts': {}}), \
             patch.object(store, 'original_pdf', return_value=None):
            store.write_json(Path(directory) / 'T01' / 'publication.json', publication)
            store.write_json(Path(directory) / 'T01' / 'page_roles.json', roles)
            report = store.book_report('T01')
        identity = {row['key']: row for row in report['identity']['checks']}
        self.assertEqual(identity['editor_in_charge']['evidence'], [{'page': 2, 'quote': '责任编辑 某编辑'}])
        self.assertEqual(identity['translator']['status'], 'registered')
        self.assertEqual(identity['pages']['status'], 'unreadable')
        self.assertEqual(identity['binding']['status'], 'not_checked')
        self.assertEqual(identity['isbn']['note'], '校验位不通过。')
        self.assertEqual(identity['isbn']['status'], 'needs_review')
        self.assertEqual(identity['isbn']['evidence'], [{'page': 2, 'quote': 'ISBN 9780000000000'}])
        self.assertEqual(report['structure']['found'], ['索引'])
        self.assertEqual(report['structure']['checks'][0]['note'], '在本次可读取的材料中未定位到。')
        self.assertEqual(report['structure']['checks'][2]['note'], '当前证据不足，候选信息仅供参考。')
        self.assertFalse(report['review_queue']['items'])


if __name__ == '__main__':
    unittest.main()
