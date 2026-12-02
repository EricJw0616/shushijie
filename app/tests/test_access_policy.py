"""Regression coverage for commercial authorization at shared business endpoints."""

import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import access_policy as policy
import project_intelligence
import projects


PROJECT_ID = 'prj-' + 'a' * 16
EXPORT_ID = 'export-' + 'b' * 16
OTHER_ID = 'prj-' + 'c' * 16


class TestScope:
    def __init__(self):
        self.allowed_books = {'A1'}

    def allowed_book_codes(self, account):
        return self.allowed_books

    def can_access_book(self, account, code):
        return code in self.allowed_books

    def can_access_project(self, account, project_id):
        return project_id == PROJECT_ID

    def can_access_task(self, account, identifier):
        return identifier in ('20261202-131415-abcdef', 'probe:owned')


class AccessPolicyTests(unittest.TestCase):
    def setUp(self):
        self.scope = TestScope()
        self.account = self.account_with('books.view', 'editorial.edit')

    def account_with(self, *grants):
        return {'role': 'user', 'status': 'active', 'capabilities': grants}

    def check(self, method, path, query=None, body=None, *, scoped_paths=()):
        return policy.authorize(self.scope, self.account, method, path, query or {}, body,
                                scoped_paths=scoped_paths)

    def test_requires_feature_and_book_for_direct_original(self):
        with self.assertRaises(policy.AccessDenied) as error:
            self.check('GET', '/api/book/source', {'code': ['A1']})
        self.assertEqual(error.exception.status, 403)
        self.account = self.account_with('books.original')
        self.check('GET', '/api/book/source', {'code': ['A1']})
        with self.assertRaises(policy.AccessDenied) as error:
            self.check('GET', '/api/book/source', {'code': ['B2']})
        self.assertEqual(error.exception.status, 404)

    def test_shared_services_default_closed_until_scoped(self):
        self.account = self.account_with('apps.qa')
        with self.assertRaises(policy.AccessDenied):
            self.check('POST', '/api/qa/ask', body={'book_codes': []})
        with self.assertRaises(policy.AccessDenied):
            self.check('POST', '/api/qa/ask', body={'book_codes': ['B2']}, scoped_paths=('/api/qa/ask',))
        self.check('POST', '/api/qa/ask', body={'book_codes': []}, scoped_paths=('/api/qa/ask',))
        with self.assertRaises(policy.AccessDenied):
            self.check('GET', '/api/book/segment', {'code': 'A1'})

    def test_project_creation_and_mutation_check_book_and_asset_references(self):
        self.check('POST', '/api/projects', body={'kind': 'editorial', 'brief': {'source_code': 'A1'}})
        with self.assertRaises(policy.AccessDenied):
            self.check('POST', '/api/projects', body={'kind': 'editorial', 'brief': {'source_code': 'B2'}})
        p = {'id': PROJECT_ID, 'kind': 'editorial', 'brief': {'source_code': 'A1'}}
        with patch.object(projects, '_read', return_value=p):
            self.check('GET', '/api/projects/' + PROJECT_ID)
            with self.assertRaises(policy.AccessDenied):
                self.check('GET', '/api/projects/' + OTHER_ID)
            self.check('POST', '/api/projects/' + PROJECT_ID, body={'action': 'review'})
            with self.assertRaises(policy.AccessDenied):
                self.check('POST', '/api/projects/' + PROJECT_ID, body={'action': 'confirm_collected_material'})
            with self.assertRaises(policy.AccessDenied):
                self.check('POST', '/api/projects/' + PROJECT_ID, body={'action': 'add_asset', 'asset_id': 'B2:quote:0001'})
            with self.assertRaises(policy.AccessDenied):
                self.check('POST', '/api/projects/' + PROJECT_ID, body={'action': 'export'})

    def test_old_export_rechecks_its_frozen_sources(self):
        self.account = self.account_with('editorial.export')
        p = {'id': PROJECT_ID, 'kind': 'editorial', 'exports': [{'id': EXPORT_ID}]}
        frozen = {'id': EXPORT_ID, 'project_id': PROJECT_ID, 'asset_revisions': {'B2:quote:0001': 'v1'}}
        path = '/api/projects/' + PROJECT_ID + '/exports/' + EXPORT_ID
        with patch.object(projects, '_read', return_value=p), patch.object(policy.store, 'read_json', return_value=frozen):
            with self.assertRaises(policy.AccessDenied) as error:
                self.check('GET', path, {'format': 'pdf'})
            self.assertEqual(error.exception.status, 404)
            self.scope.allowed_books.add('B2')
            self.check('GET', path, {'format': 'pdf'})

    def test_scope_extraction_ignores_diagnostic_codes_and_keeps_snapshot_sources(self):
        artifact = {
            'capability': 'recommend',
            'snapshot': {'search_book_codes': ['A1', 'B2'],
                         'materials': [{'code': 'A1', 'book': '测试'}],
                         'review': {'issues': [{'code': 'invalid_fact'}]}},
        }
        self.assertEqual(policy.referenced_books(artifact), {'A1', 'B2'})
        self.assertFalse(policy.project_artifact_visible(self.scope, self.account, artifact))
        self.scope.allowed_books.add('B2')
        self.assertTrue(policy.project_artifact_visible(self.scope, self.account, artifact))
        del artifact['snapshot']['search_book_codes']
        self.assertFalse(policy.project_artifact_visible(self.scope, self.account, artifact))

    def test_unknown_route_and_unowned_upload_probe_are_closed(self):
        self.account = self.account_with('books.upload')
        self.check('GET', '/api/jobs/20261202-131415-abcdef')
        with self.assertRaises(policy.AccessDenied):
            self.check('POST', '/api/platform/new-route')
        with self.assertRaises(policy.AccessDenied):
            self.check('POST', '/api/upload', body={'token': 'different'}, scoped_paths=('/api/upload',))
        self.check('POST', '/api/upload', body={'token': 'owned'}, scoped_paths=('/api/upload',))

    def test_recommendation_empty_selection_is_not_an_unscoped_library(self):
        project = {'id': PROJECT_ID, 'kind': 'editorial', 'title': '观察', 'items': [],
                   'brief': {'topic': '科学观察', 'audience': '读者'}}
        with patch.object(project_intelligence.store, 'library_rows', return_value=[]) as library, \
                patch.object(project_intelligence.assets, 'all_assets', return_value=[]) as candidates:
            snapshot = project_intelligence.build_input(project, 'recommend', [], allowed_book_codes=set())
        library.assert_called_once_with(book_codes=set())
        candidates.assert_called_once_with(book_codes=set())
        self.assertEqual(snapshot['search_book_codes'], [])
        self.assertEqual(snapshot['materials'], [])


if __name__ == '__main__':
    unittest.main()
