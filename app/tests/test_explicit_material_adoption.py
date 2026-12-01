"""Explicit manuscript selection must never silently approve shared sources."""
import copy
import unittest
from unittest.mock import patch

import test_workspace as fixture
import assets_service as A
import projects as P


class ExplicitMaterialAdoptionTests(unittest.TestCase):
    setUp = fixture.WorkspaceTests.setUp
    tearDown = fixture.WorkspaceTests.tearDown
    write = fixture.WorkspaceTests.write
    call = fixture.WorkspaceTests.call

    def project(self):
        return P.create_project({'title': '明确选材', 'kind': 'editorial', 'brief': {'topic': '知识整理'}})

    def test_explicit_selection_adopts_but_keeps_source_review_independent(self):
        p = self.call(self.project(), 'add_asset', asset_id=self.asset['id'], adopt=True)['project']
        self.assertEqual(p['items'][0]['status'], 'adopted')
        self.assertEqual(A.get_asset(self.asset['id'])['status'], 'review')
        self.assertIsNone(p['draft_review'])
        p = self.call(p, 'save', draft='正文引用本书资料。', draft_asset_ids=[self.asset['id']])['project']
        with self.assertRaises(ValueError):
            self.call(p, 'review')
        with self.assertRaises(ValueError):
            self.call(p, 'export', mode='approved')

    def test_collection_remains_a_candidate_without_explicit_selection(self):
        for intent in ({}, {'adopt': False}, {'adopt': 'true'}):
            with self.subTest(intent=intent):
                p = self.call(self.project(), 'add_asset', asset_id=self.asset['id'], **intent)['project']
                self.assertEqual(p['items'][0]['status'], 'selected')
                self.assertEqual(A.get_asset(self.asset['id'])['status'], 'review')

    def test_unverifiable_source_can_be_collected_but_not_selected_for_manuscript(self):
        p = self.project()
        asset = copy.deepcopy(self.asset)
        asset['evidence_valid'] = False
        with patch.object(P.assets, 'get_asset', return_value=asset):
            with self.assertRaisesRegex(ValueError, '先核对'):
                self.call(p, 'add_asset', asset_id=asset['id'], adopt=True)
            self.assertEqual(P.get_project(p['id'])['items'], [])
            collected = self.call(p, 'add_asset', asset_id=asset['id'])['project']
            self.assertEqual(collected['items'][0]['status'], 'selected')


if __name__ == '__main__':
    unittest.main()
