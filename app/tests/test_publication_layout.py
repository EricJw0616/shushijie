import pathlib
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / 'platform/engine'))
import pages
import publication


class PublicationLayoutTests(unittest.TestCase):
    def test_same_edition_copyright_page_without_cip_header(self):
        lines = ['书名　走进工程实践　七年级上', '出版发行　浙江科学技术出版社',
                 '版　次　2025年8月第1版', '书号 ISBN　978-7-5739-1846-8',
                 '定　价　17.45元', '策划编辑　莫亚元　责任编辑　刘依婷　责任校对　陈中威',
                 '责任美编　曹莞君　责任印务　吕　琰', '封面设计　郑　宁',
                 '印刷装订　浙江新华印刷技术有限公司', '印　张　10']
        source = {'page': 2, 'lines': [{'k': 'body', 't': text} for text in lines]}
        ad = dict(source, page=20, lines=[{'k': 'body', 't': '另一册工程实践'}] + source['lines'][1:])
        with patch.object(pages, 'load_layout', return_value=([source, ad], {})), \
                patch.object(publication, '_book', return_value={'book': '走进工程实践（七年级上）'}), \
                patch.object(publication, '_rows', return_value=[]), \
                patch.object(publication, '_ocr_fields', return_value={}), \
                patch.object(publication, '_ocr_pub', return_value={}):
            record = publication.build('BX')
        items = record['items']
        self.assertEqual(len(items), 19)
        self.assertEqual(sum(record['stats'].values()), 19)
        self.assertEqual(record['source']['cip_page'], 2)
        for key in ('isbn', 'price', 'edition', 'publisher', 'editor_in_charge'):
            self.assertEqual(items[key]['status'], 'found')
            self.assertEqual(items[key]['evidence'][0]['page'], 2)
            self.assertIn(items[key]['evidence'][0]['quote'], lines)
        self.assertEqual(items['editor_in_charge']['value'], '刘依婷')
        self.assertEqual(items['classification']['status'], 'not_found')
        extras = record['extra_items']
        self.assertEqual(extras['proofreader']['value'], '陈中威')
        self.assertEqual(extras['art_design']['value'], [{'role': '责任美编', 'value': '曹莞君'},
                                                       {'role': '封面设计', 'value': '郑　宁'}])
        self.assertEqual(extras['printing_company']['value'], '浙江新华印刷技术有限公司')
        self.assertEqual(extras['print_sheets']['value'], '10')
        for item in extras.values():
            self.assertEqual(item['status'], 'found')
            for evidence in item['evidence']:
                self.assertEqual(evidence['page'], 2)
                self.assertTrue(any(evidence['quote'] in line for line in lines))

    def test_compact_in_print_cip_fields_keep_literal_proof(self):
        text = ('图书在版编目（CIP）数据某书 / 徐知远著. -- 上海:示例出版社。'
                '责任编辑张青责任校对胡　天装帧设计孙小枝制版印刷  北京盛通印刷股份有限公司'
                '经销新华书店开本880毫米×1230毫米印张5.25印数8000字数99千字')
        with patch.object(publication, '_book', return_value={'book': '某书'}), \
                patch.object(publication, '_rows', return_value=[{'id': 'BX-03-P12', '文本': text}]), \
                patch.object(publication, '_ocr_fields', return_value={}), \
                patch.object(publication, '_ocr_pub', return_value={}):
            extras = publication.build('BX')['extra_items']
        self.assertEqual(extras['proofreader']['value'], '胡　天')
        self.assertEqual(extras['art_design']['value'], [{'role': '装帧设计', 'value': '孙小枝'}])
        self.assertEqual(extras['printing_company']['value'], '北京盛通印刷股份有限公司')
        self.assertEqual(extras['print_sheets']['value'], '5.25')
        for item in extras.values():
            self.assertEqual(item['evidence'][0]['seg'], 'BX-03-P12')
            self.assertIn(item['evidence'][0]['quote'], text)

    def test_unknown_or_split_fields_are_not_inferred(self):
        rows = ['责任校对：', '徐知远', '美术编辑：', '印张　电子版',
                '2025年8月第1次印刷', '图文制作　北京某某印刷技术有限公司']
        page = {'page': 1, '文本': '\n'.join(rows)}
        self.assertTrue(all(item['status'] == 'not_found' and item['value'] is None
                            for item in publication._extra_publication(page).values()))
        duplicated = {**page, '文本': '印张　10\n印张　12'}
        sheets = publication._extra_publication(duplicated)['print_sheets']
        self.assertEqual(sheets['status'], 'needs_review')
        self.assertIsNone(sheets['value'])
        self.assertEqual(len(sheets['evidence']), 2)

    def test_competing_isbns_do_not_create_a_confirmed_copyright_page(self):
        lines = ['走进工程实践', '出版发行 浙江科学技术出版社', '定价 17.45元',
                 'ISBN 978-7-5739-1846-8', 'ISBN 978-7-5722-8697-1']
        page = {'page': 2, 'lines': [{'k': 'body', 't': text} for text in lines]}
        with patch.object(pages, 'load_layout', return_value=([page], {})):
            self.assertIsNone(publication._copyright_layout('BX', '走进工程实践'))
