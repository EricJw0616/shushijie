"""Graph recovery consumes local sources without rerunning paid extraction."""
import copy
import os
import sys
import unittest
from contextlib import ExitStack
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import runner
import server


class GraphJobLifecycleTests(unittest.TestCase):
    def graph(self):
        return {'meta': {'form': '人物 · 工程',
                         'counts': {'content_relations': 5, 'directory_relations': 12}}}

    def supplement(self, parts, graph_error=None):
        job = {'id': 'J', 'kind': 'upload_supplement', 'status': 'queued',
               'book_code': 'T01', 'title': '测试书', 'parts': parts, 'warnings': []}
        calls = []
        with ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ, {'BOOKDISTILL_AUTO_GRAPH': '1'}))
            stack.enter_context(patch.object(runner.store, 'get_job', side_effect=lambda _: copy.deepcopy(job)))
            stack.enter_context(patch.object(runner.store, 'update_job', side_effect=lambda _, **fields: job.update(copy.deepcopy(fields))))
            stack.enter_context(patch.object(runner.store, 'append_job_log'))
            stack.enter_context(patch.object(runner.store, 'read_jsonl', return_value=[{'id': 'T01-01-P01', '文本': '测试正文'}]))
            stack.enter_context(patch.object(runner.E, 'book_json', return_value={'code': 'T01'}))
            def build(code):
                calls.append('kg')
                if graph_error:
                    raise graph_error
                return self.graph()
            kg = stack.enter_context(patch.object(runner.KG, 'auto_build', side_effect=build))
            entities = stack.enter_context(patch.object(runner, '_entities', side_effect=lambda *_: calls.append('entities') or 'done'))
            understanding = stack.enter_context(patch.object(runner, '_understanding'))
            marketing = stack.enter_context(patch.object(runner, '_marketing'))
            export = stack.enter_context(patch.object(runner, '_run'))
            write_book = stack.enter_context(patch.object(runner.store, 'upsert_book'))
            runner.run_upload_supplement('J')
        return job, calls, kg, entities, understanding, marketing, export, write_book

    def test_graph_only_recovery_does_not_repeat_models_or_search_export(self):
        job, calls, kg, entities, understanding, marketing, export, write_book = self.supplement(['kg'])
        self.assertEqual(job['status'], 'done')
        self.assertEqual(job['outputs'], {'kg': 'done'})
        self.assertEqual(calls, ['kg'])
        kg.assert_called_once_with('T01')
        for mock in (entities, understanding, marketing, export, write_book):
            mock.assert_not_called()
        self.assertEqual([s['key'] for s in job['steps']], ['kg'])
        self.assertEqual(job['steps'][0]['progress'], 100)
        self.assertIn('5 条内容关系', job['steps'][0]['detail'])
        self.assertIn('12 条目录结构关联', job['steps'][0]['detail'])

    def test_failed_graph_recovery_preserves_book_and_is_retryable_again(self):
        job, _, _, _, _, _, _, write_book = self.supplement(['kg'], SystemExit('建图未完成'))
        self.assertEqual(job['status'], 'partial')
        self.assertEqual(job['outputs'], {'kg': 'partial'})
        self.assertEqual(job['steps'][0]['status'], 'partial')
        write_book.assert_not_called()
        plan = self.retry(job)
        self.assertEqual(plan[1]['parts'], ['kg'])

    def test_name_supplement_refreshes_graph_after_names_without_force_rebuild(self):
        job, calls, kg, entities, _, _, export, _ = self.supplement(['entities'])
        self.assertEqual(calls, ['entities', 'kg'])
        self.assertEqual(job['outputs'], {'entities': 'done', 'kg': 'done'})
        kg.assert_called_once_with('T01')
        entities.assert_called_once_with('J', 'T01')
        export.assert_called_once()

    def test_graph_skip_is_an_explicit_output_state(self):
        for env, count in (({'BOOKDISTILL_AUTO_GRAPH': '0'}, 1), ({'BOOKDISTILL_AUTO_GRAPH': '1'}, 0)):
            with self.subTest(env=env, count=count), patch.dict(os.environ, env), \
                 patch.object(runner, '_set_step') as step, patch.object(runner.KG, 'auto_build') as build:
                self.assertEqual(runner._upload_graph('J', 'T01', count), 'not_requested')
                self.assertEqual(step.call_args.args[2], 'skipped')
                build.assert_not_called()

    def retry(self, changes):
        job = {'id': 'J', 'kind': 'upload', 'status': 'partial', 'title': '测试书', 'book_code': 'T01'}
        job.update(changes)
        with patch.object(server.store, 'load_library', return_value={'books': {'T01': {'book': '测试书'}}}):
            return server._retry_plan(job)

    def test_old_upload_with_only_graph_step_failure_gets_graph_only_retry(self):
        plan = self.retry({'steps': [{'key': 'kg', 'status': 'partial'}]})
        self.assertEqual(plan[0], 'upload_supplement')
        self.assertEqual(plan[1]['parts'], ['kg'])
        self.assertEqual(plan[2], '补做关系图谱')

    def test_interrupted_supplement_resumes_pending_graph_step(self):
        for state in ('running', 'pending', 'failed'):
            with self.subTest(state=state):
                plan = self.retry({'kind': 'upload_supplement', 'status': 'failed', 'parts': ['entities'],
                                   'outputs': {'entities': 'done'}, 'steps': [{'key': 'kg', 'status': state}]})
                self.assertEqual(plan[1]['parts'], ['kg'])

    def test_interrupted_graph_retry_before_steps_has_a_recovery_plan(self):
        plan = self.retry({'kind': 'upload_supplement', 'status': 'failed', 'parts': ['kg']})
        self.assertEqual(plan[1]['parts'], ['kg'])

    def test_success_or_explicit_skip_does_not_replay_historical_graph_failure(self):
        for state in ('done', 'not_requested'):
            with self.subTest(state=state):
                self.assertIsNone(self.retry({'outputs': {'kg': state}, 'steps': [{'key': 'kg', 'status': 'partial'}]}))


if __name__ == '__main__':
    unittest.main()
