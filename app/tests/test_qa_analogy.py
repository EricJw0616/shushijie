"""Chapter-specific analogy retrieval is lexical, generic and read-only."""
import collections
import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import qa_service


class AnalogyRetrievalTests(unittest.TestCase):
    def index(self):
        rows = [
            ('A-01', '导读', '作者用什么比喻解释分流网络？分流网络的特点是分担压力。' * 3),
            ('A-02', '分流网络', '相邻岸边的卵石像豆子一样小。'),
            ('A-03', '分流网络', '我们的布置不是彼此分离的小岛，而是像树枝一样从一条主干分开。'),
            ('A-04', '检查水位', '水面不是一条静止的线，而是好像一面摇动的镜子。'),
        ]
        docs = []
        for anchor, chapter, quote in rows:
            raw = collections.Counter(qa_service._search_terms(quote))
            terms = raw.copy()
            terms.update(qa_service._search_terms(chapter))
            docs.append({'anchor': anchor, 'code': 'A', 'book': '城市水道', 'chapter': chapter,
                         'quote': quote, 'terms': terms, 'raw_terms': raw, 'length': sum(raw.values())})
        return {'books': [{'code': 'A', 'title': '城市水道'}], 'docs': docs,
                'df': collections.Counter(term for doc in docs for term in doc['terms']),
                'avg_length': sum(doc['length'] for doc in docs) / len(docs)}

    def retrieve(self, question):
        request = qa_service.prepare_question({'question': question, 'book_codes': ['A']})
        return qa_service._retrieve(request, self.index(), ['A'])

    def test_actual_comparison_in_requested_chapter_precedes_summary_and_incidental_analogy(self):
        docs = self.retrieve('《城市水道》中，作者用什么比喻解释分流网络？请给出一句能回查的原文。')
        self.assertEqual(docs[0]['anchor'], 'A-03')
        self.assertIn('像树枝一样', docs[0]['quote'])

    def test_missing_chapter_and_ordinary_question_do_not_trigger_analogy_ranking(self):
        idx = self.index()
        for question in ('作者用了什么比喻解释地下管线？', '分流网络有什么特点？'):
            with self.subTest(question=question):
                request = qa_service.prepare_question({'question': question, 'book_codes': ['A']})
                self.assertFalse(qa_service._analogy_chapter(request, idx, ['A']))
        docs = self.retrieve('《城市水道》中，分流网络有什么特点？')
        self.assertEqual(docs[0]['anchor'], 'A-01')
