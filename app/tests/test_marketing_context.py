import copy
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import marketing_context as M
import projects as P
import project_intelligence as I
import marketing
import marketing_state


class MarketingContextTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [patch.object(M,'OUT',self.tmp.name), patch.object(P,'DIR',os.path.join(self.tmp.name,'projects'))]
        for p in self.patches: p.start()

    def tearDown(self):
        for p in reversed(self.patches): p.stop()
        self.tmp.cleanup()

    def write_profile(self, code, audience='研究人员'):
        os.makedirs(os.path.join(self.tmp.name,code),exist_ok=True)
        value = {'generated_at':'2026-11-21','items':{
            'audience':{'status':'needs_review','note':'待编辑判断','value':[
                {'text':audience,'basis':'推断','reason':'根据内容估计','evidence':[{'seg':'p1','quote':'书中原文'}]}]},
            'summary':{'status':'rejected','value':{'text':'已拒绝内容'}}}}
        with open(os.path.join(self.tmp.name,code,'marketing.json'),'w') as f: json.dump(value,f)

    def test_old_brief_stays_unchanged_and_no_buyer_is_inferred_from_age(self):
        brief={'audience':'11–14岁','goal':'一分钟知识讲解'}
        self.assertEqual(M.normalize(brief),{})
        context, revisions=M.build(brief, {'target_books':[]})
        self.assertEqual(context['roles'],{'viewer':'11–14岁','book_readers':'','decision_maker':''})
        self.assertEqual(context['purpose'],''); self.assertEqual(revisions,{})
        stored=P.create_project({'kind':'marketing','title':'旧项目','brief':brief})
        self.assertNotIn('purpose',stored['brief']);self.assertEqual(stored['brief']['audience'],'11–14岁')

    def test_roles_survive_save_and_change_fingerprint_without_changing_draft(self):
        p=P.create_project({'kind':'marketing','title':'共读','brief':{'audience':'家长','purpose':'purchase',
                    'book_readers':'家长和孩子','decision_maker':'家长'}})
        p=P.update_project(p['id'],{'action':'save','revision':p['revision'],'draft':'已确认正文'})['project']
        original=I.fingerprint(p)
        updated=P.update_project(p['id'],{'action':'save','revision':p['revision'],
                    'brief':{**p['brief'],'purpose':'inform','audience':'中学生'}})['project']
        self.assertNotEqual(I.fingerprint(updated),original)
        self.assertEqual(updated['draft'],'已确认正文')
        self.assertEqual(updated['brief']['decision_maker'],'家长')
        context,_=M.build(updated['brief'],{'target_books':[]})
        self.assertEqual(context['roles']['decision_maker'],'')
        self.assertEqual(context['roles']['book_readers'],'家长和孩子')
        self.assertEqual(P.get_project(p['id'])['brief'],updated['brief'])

    def test_purchase_buyer_can_remain_unknown_and_invalid_enum_is_rejected(self):
        value=M.normalize({'purpose':'purchase','book_readers':'成年读者','decision_maker':''})
        self.assertEqual(value['decision_maker'],'')
        for bad in ('sales',None,123):
            with self.subTest(bad=bad),self.assertRaises(ValueError):M.normalize({'purpose':bad})
        with self.assertRaises(ValueError):M.normalize({'book_readers':['儿童']})

    def test_only_selected_profiles_are_attributed_hypotheses_and_versions_stale(self):
        self.write_profile('A1');self.write_profile('B2','另一图书读者')
        context,revisions=M.build({'audience':'中学生','purpose':'inform'},{'target_books':[{'code':'A1','book':'自然书'}]})
        self.assertEqual([b['code'] for b in context['books']],['A1'])
        profile=context['books'][0]; field=profile['fields'][0]
        self.assertEqual(field['field'],'audience');self.assertEqual(field['status'],'needs_review')
        self.assertEqual(field['values'][0]['basis'],'推断')
        self.assertEqual(field['values'][0]['evidence'][0]['anchor'],'p1')
        self.assertEqual(context['roles']['viewer'],'中学生')
        snapshot={'marketing_context':copy.deepcopy(context),'book_profile_revisions':revisions}
        self.assertEqual(M.stale_reason(snapshot),'')
        self.write_profile('A1','编辑修订后的读者推断')
        self.assertIn('已更新',M.stale_reason(snapshot))
        self.assertEqual(snapshot['marketing_context']['books'][0]['fields'][0]['values'][0]['text'],'研究人员')
        self.assertEqual(M.stale_reason({}),'')

    def test_bibliography_reuses_the_library_record_without_reinterpreting_legacy_drafts(self):
        from marketing_tasks import context as task_context

        record = {'book': '自然书', 'author': ' 作者甲 ', 'translator': '译者乙', 'publisher': '', 'edition': '第 2 版'}
        brief = {'marketing_task': 'channel', 'target_codes': ['A1'], 'channels': ['公众号', '小红书']}
        config = task_context(brief, {'A1': record})
        context, revisions = M.build(brief, config)
        facts = context['books'][0]['bibliography']
        self.assertEqual(facts, {'author': '作者甲', 'translator': '译者乙', 'edition': '第 2 版'})
        snapshot = {'marketing_context': context, 'book_profile_revisions': revisions}
        with patch('store.load_library', return_value={'books': {'A1': record}}):
            self.assertEqual(M.stale_reason(snapshot), '')
            record['edition'] = '第 3 版'
            self.assertIn('书目信息已更新', M.stale_reason(snapshot))
            self.assertEqual(facts['edition'], '第 2 版')
            del context['books'][0]['bibliography']
            self.assertEqual(M.stale_reason(snapshot), '')

    def test_explicit_reader_labels_require_a_direct_statement_for_new_and_stored_rows(self):
        values = [
            ('喜欢虚构日常故事的读者', '推断可能感兴趣', '测试范围为虚构日常故事', '推断'),
            ('亲子家庭', '由题材而来', '这本书写了树林动物', '推断'),
            ('亲子家庭', '原文有明确说明', '本书适合亲子家庭。', '原文明示'),
            ('中学生', '据原文', '本书不适合中学生。', '推断'),
            ('中学生', '据原文', '本书适合中学生？', '推断'),
        ]
        judgments = [dict(text=claim, reason=reason, quote=quote, seg='p'+str(i), basis='原文明示')
                     for i, (claim, reason, quote, _) in enumerate(values)]
        rows = [{'id': row['seg'], '文本': row['quote']} for row in judgments]
        with patch.object(marketing, '_rows', return_value=rows), patch.object(marketing, '_book', return_value={}), \
             patch.object(marketing, '_call_json', side_effect=[{}, {'audience': judgments}]):
            generated = marketing.build('test')
        expected = [row[-1] for row in values]
        self.assertEqual([r['basis'] for r in generated['items']['audience']['value']], expected)
        legacy = {'items': {'audience': {'value': [dict(r, evidence=[{'seg': r['seg'], 'quote': r['quote']}])
                                                   for r in judgments]}}}
        with patch.object(marketing_state.store, 'read_json', return_value=legacy), \
             patch.object(marketing_state.store, 'marketing_flags', return_value={}), \
             patch.object(M, '_load', return_value=(legacy, 'legacy')):
            current = marketing_state.raw_rows('test')
            profile = M.book_profile({'code': 'test', 'book': '测试来源'})
        self.assertEqual([r['basis'] for r in current], expected)
        self.assertEqual([r['basis'] for r in profile['fields'][0]['values']], expected[:4])
        self.assertTrue(all(r['evidence'] for r in current))

    def test_marketing_samples_opening_and_late_chapters_and_only_verifies_input_quotes(self):
        rows = [
            {'id': f'p{i}', '篇序': i, '篇': f'第{i}章',
             '文本': f'这是第{i}章有来源的独立测试句子。' + '补充内容。' * 130}
            for i in range(1, 6)
        ]
        a = {'keywords': [{'keyword': '首章', 'seg': 'p1', 'quote': '这是第1章有来源的独立测试句子。'},
                          {'keyword': '未发送', 'seg': 'p2', 'quote': '这是第2章有来源的独立测试句子。'}],
             'summary': '', 'summary_evidence': []}
        b = {'audience': [], 'gains': [{'text': '失去出处的候选', 'seg': 'p2', 'quote': '这是第2章有来源的独立测试句子。'}],
             'emotions': [], 'leads': []}
        with patch.object(marketing, '_book', return_value={}), \
             patch.object(marketing, '_pub', return_value={}), \
             patch.object(marketing, '_call_json', side_effect=[a, b]) as ask:
            result = marketing.build('test', 650, rows=rows)
        prompt = ask.call_args_list[0].args[0]
        self.assertIn('[p1]', prompt)
        self.assertIn('[p5]', prompt)
        self.assertNotIn('[p2]', prompt)
        self.assertLessEqual(result['input_chars'], 650)
        self.assertEqual(result['stats']['sampled_chapters'], 3)
        self.assertEqual([row['keyword'] for row in result['items']['keywords']['value']], ['首章'])
        self.assertEqual(result['stats']['category_statuses']['gains'], 'evidence_rejected')
        self.assertEqual(result['stats']['category_statuses']['audience'], 'no_evidence')
        self.assertEqual(result['stats']['category_statuses']['scenarios'], 'invalid_response')

    def test_narration_capacity_fixes_requested_duration_before_model_generation(self):
        for notes, seconds in [('约30秒，竖屏',30),('一分钟科普',60),('半分钟',30),
                                ('1.5分钟',90),('一分半',90),('1分30秒',90),
                                ('全片60秒，开场5秒',60),('三十秒',30),('30 seconds',30)]:
            with self.subTest(notes=notes):
                budget=M.narration_capacity({'writing_notes':notes})
                self.assertEqual(budget['duration_seconds'],seconds)
                self.assertEqual(budget['limit'],seconds*4)
                self.assertEqual(budget['target_characters'],int(seconds*4*.8))
                self.assertEqual(budget['duration_source'],'brief.writing_notes')
        self.assertEqual(M.narration_capacity({'goal':'1分钟科普知识'})['duration_seconds'],60)
        self.assertEqual(M.narration_capacity({})['duration_source'],'default')
        with self.assertRaisesRegex(ValueError,'总计划时长'):
            M.narration_capacity({'writing_notes':'30秒或者60秒'})

    def test_many_book_profiles_are_budgeted_only_in_model_view(self):
        self.write_profile('A1')
        context,_=M.build({'audience':'中学生','topic':'自然观察'},{'target_books':[{'code':'A1','book':'自然书'}]})
        base=context['books'][0]
        base['fields'][0]['values'] *= 20
        context['books']=[{**copy.deepcopy(base),'code':'B%d'%i} for i in range(12)]
        original=copy.deepcopy(context)
        small=M.prompt_context(context,budget=7000)
        self.assertLessEqual(len(json.dumps(small['books'],ensure_ascii=False,separators=(',',':'))),7000)
        self.assertEqual(len(small['books']),12)
        self.assertTrue(all(book['fields'] and book['context_excerpted'] for book in small['books']))
        self.assertTrue(all(book['fields'][0]['status']=='needs_review' for book in small['books']))
        self.assertEqual(context,original)

    def test_missing_profiles_do_not_invent_information_but_later_creation_is_stale(self):
        context,revisions=M.build({'audience':'普通读者'},{'target_books':[{'code':'C3','book':'新入库'}]})
        self.assertEqual(context['books'][0]['fields'],[])
        self.assertEqual(revisions,{'C3':'missing'})
        self.write_profile('C3')
        self.assertTrue(M.stale_reason({'book_profile_revisions':revisions}))

if __name__=='__main__':unittest.main()
