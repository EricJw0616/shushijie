import pathlib
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / 'platform/engine'))
import pages
import publication
from ocr import pubfields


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


    def test_native_layout_takes_precedence_over_compacted_cip_and_keeps_literal_evidence(self):
        lines = ['城市史新编/阿白著. -- 北京：示例出版社，2022.1',
                 'ISBN 978-7-5739-1846-8', 'Ⅲ.①城市—历史研究 Ⅳ.①K296.1=4',
                 '中国版本图书馆CIP数据核字(2022)第123456号',
                 '责任编辑：穆 远', '文字编辑：夏成', '字 数：125.5千',
                 '开 本 850mm×1168mm 1/32', '版次 2022年1月第1版']
        page = {'page': 2, 'lines': [{'k': 'body', 't': line} for line in lines]}
        compact = {'id': 'BX-00-P01', '文本': ''.join(lines), 'source_kind': 'front_matter'}
        with patch.object(pages, 'load_layout', return_value=([page], {})), \
                patch.object(publication, '_book', return_value={'book': '城市史新编'}), \
                patch.object(publication, '_rows', return_value=[compact]), \
                patch.object(publication, '_ocr_pub', return_value={}):
            result = publication.build('BX')
        items = result['items']
        self.assertEqual(result['source']['cip_page'], 2)
        self.assertEqual(items['editor_in_charge']['value'], '穆远')
        self.assertEqual(items['word_count']['value'], {'raw': '125.5千', 'normalized': 125500, 'unit': '千'})
        self.assertEqual(items['classification']['value'][0]['code'], 'K296.1=4')
        self.assertEqual(publication.printed_classification(items['classification'])['代码'], 'K')
        self.assertEqual(items['book_format']['value'][0]['value'], '850mm×1168mm')
        for key in ('editor_in_charge', 'word_count', 'classification'):
            self.assertEqual(items[key]['evidence'][0]['page'], 2)
            self.assertIn(items[key]['evidence'][0]['quote'], lines)

    def test_ocr_uses_same_field_rules_with_literal_split_label_proof(self):
        text = ('图 书 在 版 编 目（C I P）数据\n'
                '工程科学新编/焦东著. -- 杭州：示例出版社，2024.1\n'
                '书号 ISBN 978-7-5739-1846-8\n'
                'Ⅳ. ①ＴＰ３１１．１３②ＴＵ７１２－４９\n'
                '责 任\n编 辑：\n焦 东\n'
                '字\n 数：260 千 字')
        parsed = pubfields.extract([{'page': 4, 'text': text}])
        fields = parsed['copyright_items']
        self.assertEqual(fields['editor_in_charge']['value'], '焦东')
        self.assertEqual(fields['word_count']['value']['normalized'], 260000)
        self.assertEqual([item['code'] for item in fields['classification']['value']], ['TP311.13', 'TU712-49'])
        for key in ('editor_in_charge', 'word_count', 'classification'):
            for evidence in fields[key]['evidence']:
                self.assertEqual(evidence['page'], 4)
                self.assertEqual(evidence['source'], 'ocr')
                self.assertIn(evidence['quote'], text)

    def test_discussion_around_field_names_is_not_catalog_data(self):
        text = ('本章讲解图书在版编目和版权页的使用。\n'
                '例如本书的责任编辑 冯华\n文档的字数 150千\n例子为 Ⅳ.①K827=49')
        self.assertIsNone(publication.find_cip([{'id': 'BX-01-P08', '文本': text}]))
        self.assertFalse(pubfields.extract([{'page': 1, 'text': text}])['found'])
        page = {'page': 2, '文本': ('图书在版编目（CIP）数据\n'
                                    '例子是 Ⅰ．I247.5\n此处的字数 88千\n由责任编辑 王平\n'
                                    '字 数：172千克\nⅣ.①K827=未确认')}
        actual = publication.copyright_items(page)
        self.assertTrue(all(item['status'] == 'not_found' for item in actual.values()))

    def test_unclear_units_and_conflicting_fields_require_review(self):
        text = '责任编辑：成伍\n责任编辑：于林\n字数：137\n'
        items = publication.copyright_items({'page': 5, '文本': text})
        editor = items['editor_in_charge']
        self.assertIsNone(editor['value'])
        self.assertEqual(editor['status'], 'needs_review')
        self.assertEqual(len(editor['evidence']), 2)
        count = items['word_count']
        self.assertEqual(count['status'], 'needs_review')
        self.assertEqual(count['value']['raw'], '137')
        self.assertIsNone(count['value']['normalized'])


    def test_original_page_restores_fields_when_stored_layout_lost_label_fragments(self):
        archived = ['图书在版编目（CIP）数据', '边城新志 / 金宇著. -- 北京：示例出版社',
                    'ISBN 978-7-5739-1846-8', 'Ⅰ. K296. 21-56',
                    '中国国家版本馆数据核字第', '号', 'CIP', '2025UX1314',
                    '责任编辑 欧时', '千字', '325', '元', '56.00']
        original = ('责任编辑 欧时\n字 数 325千字\n定 价 56.00元\n'
                    '图书在版编目（CIP）数据\n边城新志 / 金宇著. -- 北京：示例出版社\n'
                    'ISBN 978-7-5739-1846-8\nⅠ. K296. 21-56\n中国国家版本馆CIP数据核字第2025UX1314号')
        page = {'page': 4, 'lines': [{'k': 'body', 't': line} for line in archived]}
        with patch.object(pages, 'load_layout', return_value=([page], {})), \
                patch.object(publication, '_book', return_value={'book': '边城新志'}), \
                patch.object(publication, '_rows', return_value=[]), \
                patch.object(publication, '_ocr_pub', return_value={}), \
                patch.object(publication, '_native_copyright_text', return_value=original) as direct:
            record = publication.build('BX', source_pdf='/same-edition.pdf')
        direct.assert_called_once_with('/same-edition.pdf', 4)
        self.assertEqual(record['items']['word_count']['value']['normalized'], 325000)
        self.assertEqual(record['items']['price']['value']['amount'], 56)
        self.assertEqual(record['items']['classification']['value'][0]['code'], 'K296.21-56')
        self.assertEqual(record['items']['cip_number']['value']['number'], '第2025UX1314号')
        for key in ('word_count', 'price', 'classification', 'cip_number'):
            proof = record['items'][key]['evidence'][0]
            self.assertEqual(proof['source'], 'pdf_native')
            self.assertEqual(proof['page'], 4)
            self.assertIn(proof['quote'], original.splitlines())
