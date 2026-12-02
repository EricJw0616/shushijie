import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'platform' / 'engine'))
import delivery
import pages
import publication
import publication_results as results


class PublicationResultsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.out = self.root / 'out'
        self.folder = self.out / 'T01'
        self.folder.mkdir(parents=True)
        self.raw = self.root / 'raw'
        self.raw.mkdir()
        self.book = {'book': '示例学术书', 'source_version': 'original-source'}
        self.record = {'book': self.book['book'], 'source_format': 'pdf', 'source_pages': 1,
                       'original_job': '20260101-123456-e12345'}
        self.original = self.root / 'app' / 'data' / 'uploads' / self.record['original_job'] / 'original.pdf'
        self.original.parent.mkdir(parents=True)
        self.original.write_bytes(b'original fixture')
        self.layout = self.raw / (self.book['book'] + '.layout.jsonl')
        self.write_layout('张明')
        self.write_data('book.json', self.book)
        for key, value in (('ROOT', self.root), ('RAW', self.raw), ('OUT', self.out)):
            mock = patch.object(results.P, key, str(value))
            mock.start()
            self.addCleanup(mock.stop)

    def write_layout(self, editor):
        lines = [self.book['book'], '出版发行　浙江科学技术出版社', '版次　2025年8月第1版',
                 '书号 ISBN　978-7-5739-1846-8', '定价　17.45元', '责任编辑　' + editor]
        self.layout.write_text(json.dumps({'page': 1, 'lines': [{'k': 'body', 't': line} for line in lines]},
                                          ensure_ascii=False), encoding='utf-8')

    def write_data(self, file, data):
        (self.folder / file).write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')

    def read_results(self):
        return results.read_results('T01', self.record, self.book)

    def test_legacy_report_is_recalculated_from_current_layout_without_writes(self):
        self.write_data('publication.json', {'items': {'editor_in_charge': {'status': 'not_found'}}})
        self.write_data('page_roles.json', {'roles': [{'role': 'copyright', 'name': '版权页',
                                                     'status': 'not_found', 'spans': []}]})
        before = {p.name: p.read_bytes() for p in self.folder.iterdir()}
        pub, roles = self.read_results()
        self.assertEqual(pub['items']['editor_in_charge']['value'], '张明')
        self.assertEqual(pub['items']['editor_in_charge']['evidence'][0]['page'], 1)
        self.assertEqual(next(r for r in roles['roles'] if r['role'] == 'copyright')['status'], 'found')
        self.assertEqual({p.name: p.read_bytes() for p in self.folder.iterdir()}, before)
        self.write_layout('李明')
        self.assertEqual(self.read_results()[0]['items']['editor_in_charge']['value'], '李明')

    def test_fresh_production_artifact_is_reused_and_replaced_source_is_not_reported_as_current(self):
        self.write_data('publication.json', results.build_publication('T01', self.record, self.book))
        self.write_data('page_roles.json', results.build_page_roles('T01', self.record, self.book))
        with (patch.object(publication, 'build', side_effect=AssertionError('fresh publication reparsed')),
              patch.object(pages, 'build', side_effect=AssertionError('fresh roles reparsed'))):
            self.assertEqual(self.read_results()[0]['items']['editor_in_charge']['value'], '张明')
        old_time = self.original.stat().st_mtime_ns
        self.original.write_bytes(b'replacement PDF fixture')
        os.utime(self.original, ns=(old_time, old_time))
        pub, roles = self.read_results()
        self.assertEqual(pub['read_state'], 'source_unavailable')
        self.assertIsNone(pub['items']['editor_in_charge']['value'])
        self.assertEqual(pub['items']['editor_in_charge']['status'], 'not_checked')
        self.assertEqual(roles['read_state'], 'source_unavailable')
        self.assertTrue(all(role['status'] == 'not_checked' for role in roles['roles']))

    def test_delivery_distinguishes_unchecked_fields_without_publishing_old_or_empty_values(self):
        self.layout.unlink()
        self.write_data('publication.json', {'items': {'publisher': {'value': '无当前出处', 'status': 'found'}}})
        report = delivery.build('T01')
        self.assertEqual(report['items']['publisher']['status'], 'not_checked')
        self.assertEqual(report['items']['copyright']['status'], 'not_checked')
        self.assertEqual(report['counts']['total'], 47)
        self.assertGreater(report['counts']['unresolved'], 0)
        self.assertFalse(any(row['field'] in ('publisher', 'copyright') for row in delivery.flatten(report)))

    def test_delivery_does_not_treat_registered_metadata_as_a_verified_copyright_field(self):
        pub = {'items': {'publisher': {'value': '登记出版社', 'status': 'found', 'method': 'import'}}}
        pg = {'roles': [{'name': '版权页', 'status': 'needs_review', 'spans': []}]}
        with patch.object(delivery, 'read_results', return_value=(pub, pg)):
            report = delivery.build('T01')
        self.assertEqual(report['items']['publisher']['status'], 'needs_review')
        self.assertFalse(any(row['field'] == 'copyright' for row in delivery.flatten(report)))

    def test_unreadable_copyright_marks_unresolved_fields_only_when_no_readable_source_exists(self):
        evidence = [{'page': 2, 'source': 'pdf_page'}]
        roles = {'roles': [{'role': 'copyright', 'status': 'unreadable', 'evidence': evidence}]}
        supplied = {'value': '人工登记出版社', 'method': 'import', 'status': 'found'}
        pub = {'source': {}, 'items': {'publisher': supplied, 'edition': {'value': None, 'status': 'not_found'}}}
        projected = results._with_unreadable_metadata(pub, roles)
        self.assertEqual(projected['items']['publisher'], supplied)
        self.assertEqual(projected['items']['edition']['status'], 'unreadable')
        self.assertEqual(projected['items']['edition']['evidence'], evidence)
        self.assertEqual(pub['items']['edition']['status'], 'not_found')
        supported = {**pub, 'source': {'cip_page': 1}}
        self.assertEqual(results._with_unreadable_metadata(supported, roles), supported)

    def test_original_resolution_excludes_symlink_files_and_upload_aliases(self):
        library = results._metadata('T01', self.record)
        self.assertEqual(results._original_pdf(library, None), os.path.realpath(self.original))
        alias = self.original.parent.parent / '20260101-123456-abcdef'
        alias.symlink_to(self.original.parent, target_is_directory=True)
        self.assertIsNone(results._original_pdf(library, alias / self.original.name))
        linked = self.original.parent.parent / '20260101-123456-abbccd' / self.original.name
        linked.parent.mkdir()
        linked.symlink_to(self.original)
        self.assertIsNone(results._original_pdf(library, linked))
