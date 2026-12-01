import pathlib
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import hotspot


class HotspotTests(unittest.TestCase):
    def test_source_and_supported_labels_are_recalled_without_marketing(self):
        library = [{'code': 'B01', 'book': '工程实践'}, {'code': 'B02', 'book': '另一册'}]
        rows = {'B01': [{'id': 'right', '篇': '第二章', 'source_page': 8,
                         '文本': '本章用桥梁模型检验设计。'}],
                'B02': [{'id': 'wrong', 'source_layout_suspect': True, '文本': '这是桥梁模型。'}]}
        theme = {'code': 'B01', 'kind': 'theme', 'kind_label': '主题与观点', 'status': 'review',
                 'title': '原型验证', 'text': '把设计转为可检验的方案', 'evidence_valid': True,
                 'evidence': [{'anchor': 'right', 'quote': rows['B01'][0]['文本']}]}
        rejected = dict(theme, status='rejected', title='已拒绝主题')
        stale = dict(theme, stale=True, title='过时主题')
        with patch.object(hotspot.store, 'library_rows', return_value=library), \
                patch.object(hotspot.store, 'source_rows', side_effect=rows.get), \
                patch.object(hotspot.assets_service, 'all_assets', return_value=[theme, rejected, stale]):
            results = hotspot.preview_many(['桥梁模型', '原型验证', '过时主题', '已拒绝主题'])
            self.assertEqual(results['桥梁模型'][0]['evidence'][0]['page'], 8)
            self.assertEqual([b['code'] for b in results['桥梁模型']], ['B01'])
            self.assertEqual(results['原型验证'][0]['evidence'][0]['basis'], '主题与观点')
            self.assertEqual(results['过时主题'], [])
            self.assertEqual(results['已拒绝主题'], [])
            match = hotspot.match({'原始话题': '桥梁模型', '风险等级': '未评估'})
            self.assertEqual([b['code'] for b in match], ['B01'])
            self.assertEqual(match[0]['safety'], 0)
            self.assertFalse(match[0]['suitable'])

    def test_without_model_topic_is_returned_with_unknown_risk(self):
        with patch.object(hotspot.llm, 'ready', return_value=False):
            result = hotspot.analyze('桥梁模型')
        self.assertEqual(result['风险等级'], '未评估')
        self.assertEqual(result['原始话题'], '桥梁模型')
