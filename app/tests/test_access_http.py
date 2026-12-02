"""Exercise the commercial access boundary through a real local HTTP server."""

import http.client
import json
import sys
import tempfile
import threading
import unittest
from contextlib import ExitStack
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server
from access_store import AccessStore


BOOK_A = 'AUTHBOOKA'
BOOK_B = 'AUTHBOOKB'
ADMIN_PASSWORD = 'HTTP-Test-Admin-Password-1'
TEMP_PASSWORD = 'Http01'
USER_PASSWORD = 'Own123'


class AccessHTTPTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        for name in ('out', 'library', 'jobs', 'uploads'):
            (root / name).mkdir()
        self._fixture_books(root)

        for module, fields in (
            (server.store, {'DATA': root, 'LIBFILE': root / 'library.json',
                            'JOBDIR': root / 'jobs', 'UPLOADDIR': root / 'uploads',
                            '_CARD_CACHE': {}, '_TAG_CACHE': {}}),
            (server.E, {'OUT': root / 'out', 'LIB': root / 'library'}),
            (server.projects, {'DIR': root / 'projects'}),
        ):
            for field, value in fields.items():
                stack.enter_context(patch.object(module, field, str(value) if isinstance(value, Path) else value))
        stack.enter_context(patch.object(server, '_log'))
        stack.enter_context(patch.object(server.source_review, 'book_checks', return_value={
            'actions': [], 'review_queue': {'items': [], 'diagnostics_count': 0}}))

        self.access = AccessStore(root / 'access.sqlite3')
        self.admin_id = self.access.bootstrap_admin('administrator', ADMIN_PASSWORD)['account_id']
        self.app = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.app.access_store = self.access
        self.app.access_origin = ''
        self.origin = 'http://127.0.0.1:%d' % self.app.server_port
        self.thread = threading.Thread(target=self.app.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
        self.thread.start()
        stack.callback(self._stop_server)

    def _stop_server(self):
        self.app.shutdown()
        self.app.server_close()
        self.thread.join(timeout=2)

    def _fixture_books(self, root):
        records = {}
        for index, code in enumerate((BOOK_A, BOOK_B), start=1):
            title = '范围校验图书 %s' % code
            book = {'code': code, 'book': title, '原型': 'P2', '段数': index, '汉字_切段': index * 100}
            server.store.write_json(str(root / 'out' / code / 'book.json'), book)
            source_job = '20260101-090000-%06d' % index
            upload = root / 'uploads' / source_job
            upload.mkdir()
            (upload / 'original.pdf').write_bytes(b'%PDF-1.4\n' + code.encode('ascii'))
            records[code] = {'code': code, 'book': title, 'source_format': 'pdf',
                             'original_job': source_job, 'status': 'ready'}
        server.store.write_json(str(root / 'out' / 'books.json'), list(records.values()))
        server.store.write_json(str(root / 'library.json'), {'books': records})

    def request(self, method, path, body=None, *, cookie=None, origin=None, media_type='application/json'):
        headers = {'Origin': self.origin if origin is None else origin}
        if cookie:
            headers['Cookie'] = cookie
        if body is not None:
            headers['Content-Type'] = media_type
        conn = http.client.HTTPConnection(*self.app.server_address, timeout=5)
        try:
            conn.request(method, path, body=json.dumps(body) if body is not None else None, headers=headers)
            response = conn.getresponse()
            raw = response.read()
            data = json.loads(raw) if response.getheader('Content-Type', '').startswith('application/json') else raw
            return response.status, data, dict(response.getheaders())
        finally:
            conn.close()

    def success(self, method, path, body=None, cookie=None):
        status, data, headers = self.request(method, path, body, cookie=cookie)
        self.assertEqual(status, 200, f'{method} {path}: {data}')
        return data, headers

    def sign_in(self, username, password):
        data, headers = self.success('POST', '/api/auth/login', {'username': username, 'password': password})
        self.assertIn('HttpOnly', headers['Set-Cookie'])
        self.assertIn('SameSite=Lax', headers['Set-Cookie'])
        return data['user'], headers['Set-Cookie'].split(';', 1)[0]

    def user(self, username, code, *capabilities):
        group = self.access.save_group(self.admin_id, None, '授权书目 ' + username, [code])
        user = self.access.create_account(self.admin_id, username, TEMP_PASSWORD, capabilities=capabilities,
                                          book_group_ids=[group['group_id']])
        _, temp_cookie = self.sign_in(username, TEMP_PASSWORD)
        self.success('POST', '/api/auth/password', {'current_password': TEMP_PASSWORD,
                     'new_password': USER_PASSWORD}, temp_cookie)
        _, cookie = self.sign_in(username, USER_PASSWORD)
        return user['account_id'], cookie

    def test_book_and_task_scopes_cover_lists_dashboard_search_and_direct_links(self):
        aid, a_cookie = self.user('reader-a', BOOK_A, 'books.original', 'jobs.manage')
        bid, b_cookie = self.user('reader-b', BOOK_B, 'books.view', 'jobs.manage')
        job_a = server.store.new_job('marketing', {'title': '专属任务 A', 'book_code': BOOK_A})
        job_b = server.store.new_job('marketing', {'title': '专属任务 B', 'book_code': BOOK_B})
        self.access.claim_task(aid, job_a['id'], book_code=BOOK_A)
        self.access.claim_task(bid, job_b['id'], book_code=BOOK_B)

        for code, cookie, job, segments in ((BOOK_A, a_cookie, job_a, 1), (BOOK_B, b_cookie, job_b, 2)):
            with self.subTest(book=code):
                books, _ = self.success('GET', '/api/books', cookie=cookie)
                self.assertEqual([book['code'] for book in books['books']], [code])
                self.assertEqual(books['stats']['books'], 1)
                self.assertEqual(books['stats']['segments'], segments)
                results, _ = self.success('GET', '/api/search?q=AUTHBOOK', cookie=cookie)
                self.assertEqual([book['code'] for book in results['books']], [code])
                self.assertEqual(results['totals']['books'], 1)
                dashboard, _ = self.success('GET', '/api/workspace/overview', cookie=cookie)
                self.assertEqual(dashboard['books'], 1)
                self.assertEqual(dashboard['backend']['segments'], segments)
                self.assertEqual([row['id'] for row in dashboard['recent_jobs']], [job['id']])
                tasks, _ = self.success('GET', '/api/jobs', cookie=cookie)
                self.assertEqual([row['id'] for row in tasks['jobs']], [job['id']])

        pdf, headers = self.success('GET', f'/api/book/source?code={BOOK_A}', cookie=a_cookie)
        self.assertTrue(pdf.endswith(BOOK_A.encode()))
        self.assertIn('no-store', headers['Cache-Control'])
        self.assertEqual(self.request('GET', f'/api/book/source?code={BOOK_B}', cookie=a_cookie)[0], 404)
        self.assertEqual(self.request('GET', f'/api/book/source?code={BOOK_B}', cookie=b_cookie)[0], 403)
        self.assertEqual(self.request('GET', f'/api/jobs/{job_b["id"]}', cookie=a_cookie)[0], 404)
        self.assertEqual(self.request('POST', '/api/jobs/delete', {'id': job_b['id']}, cookie=a_cookie)[0], 404)
        self.assertIsNotNone(server.store.get_job(job_b['id']))
        self.success('GET', f'/api/jobs/{job_b["id"]}', cookie=b_cookie)

    def test_project_creation_sharing_revocation_and_source_scope(self):
        aid, a_cookie = self.user('editor-a', BOOK_A, 'editorial.edit')
        bid, b_cookie = self.user('editor-b', BOOK_B, 'editorial.edit')
        project_path = '/api/projects'
        members_path = '/api/access/project-members'
        result, _ = self.success('POST', project_path, {'title': '团队方案'}, a_cookie)
        pid = result['project']['id']
        self.assertEqual(self.access.project_owner(pid), aid)
        self.assertEqual(self.request('GET', f'{project_path}/{pid}', cookie=b_cookie)[0], 404)
        self.success('POST', members_path, {'pid': pid, 'member_ids': [bid]}, a_cookie)
        self.success('GET', f'{project_path}/{pid}', cookie=b_cookie)
        listed, _ = self.success('GET', project_path, cookie=b_cookie)
        self.assertEqual([project['id'] for project in listed['projects']], [pid])
        self.assertEqual(self.request('POST', members_path, {'pid': pid, 'member_ids': []}, cookie=b_cookie)[0], 403)
        self.success('POST', members_path, {'pid': pid, 'member_ids': []}, a_cookie)
        self.assertEqual(self.request('GET', f'{project_path}/{pid}', cookie=b_cookie)[0], 404)
        listed, _ = self.success('GET', project_path, cookie=b_cookie)
        self.assertEqual(listed['projects'], [])

        self.assertEqual(self.request('POST', members_path, {'pid': pid, 'owner_id': bid}, cookie=a_cookie)[0], 403)
        _, admin_cookie = self.sign_in('administrator', ADMIN_PASSWORD)
        transferred, _ = self.success('POST', members_path, {'pid': pid, 'owner_id': bid}, admin_cookie)
        self.assertEqual(transferred['owner_id'], bid)
        self.assertIn(aid, transferred['member_ids'])
        self.success('GET', f'{project_path}/{pid}', cookie=a_cookie)
        self.success('GET', f'{project_path}/{pid}', cookie=b_cookie)
        self.success('POST', members_path, {'pid': pid, 'member_ids': []}, admin_cookie)
        self.assertEqual(self.request('GET', f'{project_path}/{pid}', cookie=a_cookie)[0], 404)

        result, _ = self.success('POST', project_path, {'title': '有图书范围的方案',
                                 'brief': {'source_code': BOOK_A}}, a_cookie)
        pid = result['project']['id']
        self.success('POST', members_path, {'pid': pid, 'member_ids': [bid]}, a_cookie)
        self.assertEqual(self.request('GET', f'{project_path}/{pid}', cookie=b_cookie)[0], 404)
        self.assertEqual(self.request('GET', f'{members_path}?pid={pid}', cookie=b_cookie)[0], 404)
        self.assertEqual(self.request('POST', project_path, {'title': '越权图书来源', 'brief': {'source_code': BOOK_B}},
                                      cookie=a_cookie, media_type='text/plain')[0], 415)

    def test_cross_origin_admin_and_session_invalidation(self):
        self.assertEqual(self.request('GET', '/api/books')[0], 401)
        self.assertEqual(self.request('POST', '/api/auth/login', {'username': 'administrator', 'password': ADMIN_PASSWORD},
                                      origin='https://untrusted.invalid')[0], 403)
        _, admin_cookie = self.sign_in('administrator', ADMIN_PASSWORD)
        target, user_cookie = self.user('ordinary', BOOK_A, 'books.view')
        self.assertEqual(self.request('GET', '/api/admin/access', cookie=user_cookie)[0], 403)
        disable = {'id': target, 'status': 'disabled'}
        path = '/api/admin/access/users/save'
        self.assertEqual(self.request('POST', path, disable, cookie=admin_cookie, origin='https://untrusted.invalid')[0], 403)
        self.success('GET', '/api/books', cookie=user_cookie)
        self.success('POST', path, disable, admin_cookie)
        self.assertEqual(self.request('GET', '/api/books', cookie=user_cookie)[0], 401)
        self.success('POST', path, {'id': target, 'status': 'active'}, admin_cookie)
        self.assertEqual(self.request('GET', '/api/auth/me', cookie=user_cookie)[0], 401)
        _, new_cookie = self.sign_in('ordinary', USER_PASSWORD)
        invalid_create = {'username': 'rejected', 'password': 'Ab123'}
        self.assertEqual(self.request('POST', path, invalid_create, cookie=admin_cookie)[0], 400)
        invalid_reset = {'id': target, 'password': 'Abc１２３'}
        self.assertEqual(self.request('POST', '/api/admin/access/users/reset', invalid_reset, cookie=admin_cookie)[0], 400)
        self.success('GET', '/api/auth/me', cookie=new_cookie)
        self.success('POST', '/api/admin/access/users/reset', {'id': target, 'password': TEMP_PASSWORD}, admin_cookie)
        self.assertEqual(self.request('GET', '/api/auth/me', cookie=new_cookie)[0], 401)
        identity, reset_cookie = self.sign_in('ordinary', TEMP_PASSWORD)
        self.assertTrue(identity['must_change_password'])
        self.assertEqual(self.request('GET', '/api/books', cookie=reset_cookie)[0], 403)

    def test_https_proxy_uses_secure_cookie_and_per_account_limit(self):
        self.origin = self.app.access_origin = 'https://books.example.test'
        path = '/api/auth/login'
        for _ in range(5):
            self.assertEqual(self.request('POST', path, {'username': 'administrator', 'password': 'wrong'})[0], 401)
        _, headers = self.success('POST', path, {'username': 'administrator', 'password': ADMIN_PASSWORD})
        self.assertIn('Secure', headers['Set-Cookie'])


if __name__ == '__main__':
    unittest.main()
