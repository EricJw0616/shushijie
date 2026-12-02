"""Authorization state and credential behavior across real SQLite connections."""

import hashlib
import json
import sqlite3
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from access_store import AccessStore, AccessStoreError


ADMIN_PASSWORD = 'Administrator-Password-1'
TEMP_PASSWORD = 'Read01'
USER_PASSWORD = 'Own123'


class AccessStoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db_path = Path(tmp.name) / 'accounts.sqlite3'
        self.access = AccessStore(self.db_path)
        self.admin = self.access.bootstrap_admin('Root', ADMIN_PASSWORD)
        self.admin_id = self.admin['account_id']

    def create(self, username, **fields):
        return self.access.create_account(self.admin_id, username, TEMP_PASSWORD, **fields)

    def activate(self, username):
        account, token = self.access.authenticate(username, TEMP_PASSWORD)
        self.access.change_password(token, TEMP_PASSWORD, USER_PASSWORD)
        return self.access.get_account(account['account_id'])

    def assert_error(self, code, func, *args, **kwargs):
        with self.assertRaises(AccessStoreError) as raised:
            func(*args, **kwargs)
        self.assertEqual(raised.exception.code, code)

    def test_bootstrap_is_single_use_and_credentials_are_persisted_only_as_hashes(self):
        self.assertIsNone(AccessStore(self.db_path).bootstrap_admin('Replacement', 'invalid'))
        account, token = self.access.authenticate('root', ADMIN_PASSWORD)
        self.assertEqual(account['role'], 'admin')
        self.assertFalse(account['must_change_password'])
        self.assertEqual(AccessStore(self.db_path).resolve_session(token), account)
        with closing(sqlite3.connect(self.db_path)) as conn:
            saved_hash = conn.execute('SELECT password_hash FROM accounts').fetchone()[0]
            saved_token = conn.execute('SELECT token_hash FROM sessions').fetchone()[0]
        self.assertTrue(saved_hash.startswith('pbkdf2-sha256$600000$'))
        self.assertNotIn(ADMIN_PASSWORD, saved_hash)
        self.assertNotEqual(token, saved_token)
        self.assertNotIn('password_hash', account)
        self.assert_error('duplicate_username', self.create, 'ＲＯＯＴ')

    def test_temporary_password_blocks_business_access_and_change_revokes_other_sessions(self):
        created = self.create('Reader', capabilities=['book.read'])
        a, token_a = self.access.authenticate('Reader', TEMP_PASSWORD)
        _, token_b = self.access.authenticate('Reader', TEMP_PASSWORD)
        self.assertTrue(a['must_change_password'])
        self.assert_error('forbidden', self.access.claim_book, created['account_id'], 'B01')
        self.assert_error('invalid_request', self.access.change_password, token_a, TEMP_PASSWORD, TEMP_PASSWORD)
        self.access.change_password(token_a, TEMP_PASSWORD, USER_PASSWORD)
        self.assertIsNone(self.access.resolve_session(token_a))
        self.assertIsNone(self.access.resolve_session(token_b))
        self.assert_error('invalid_credentials', self.access.authenticate, 'Reader', TEMP_PASSWORD)
        account, live_token = self.access.authenticate('Reader', USER_PASSWORD)
        self.assertFalse(account['must_change_password'])
        self.access.logout(live_token)
        self.assertIsNone(self.access.resolve_session(live_token))
        self.assertNotIn(TEMP_PASSWORD, json.dumps(self.access.list_audit(self.admin_id)))
        self.assertNotIn(USER_PASSWORD, json.dumps(self.access.list_audit(self.admin_id)))

    def test_new_password_requires_six_characters_and_ascii_letter_and_digit(self):
        for password in ('Ab123', 'abcdef', '123456', '中12345', 'Abc１２３'):
            with self.subTest(password=password):
                self.assert_error('invalid_request', self.access.create_account, self.admin_id, 'Reader', password)
        account = self.create('Reader')
        account_id = account['account_id']
        self.assert_error('invalid_request', self.access.reset_password, self.admin_id, account_id, 'abcde!')
        _, token = self.access.authenticate('Reader', TEMP_PASSWORD)
        self.assert_error('invalid_request', self.access.change_password, token, TEMP_PASSWORD, 'Ab123')
        self.access.change_password(token, TEMP_PASSWORD, 'Ab12!?')
        self.assertFalse(self.access.authenticate('Reader', 'Ab12!?')[0]['must_change_password'])

    def test_existing_password_hash_still_authenticates_after_new_password_rule(self):
        legacy_password = 'Existing-Password'
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            previous_hash = conn.execute('SELECT password_hash FROM accounts WHERE account_id = ?',
                                         (self.admin_id,)).fetchone()[0]
            method, rounds, salt, _ = previous_hash.split('$')
            digest = hashlib.pbkdf2_hmac('sha256', legacy_password.encode(), bytes.fromhex(salt), int(rounds), dklen=32)
            conn.execute('UPDATE accounts SET password_hash = ? WHERE account_id = ?',
                         (f'{method}${rounds}${salt}${digest.hex()}', self.admin_id))
        account, _ = self.access.authenticate('root', legacy_password)
        self.assertEqual(account['account_id'], self.admin_id)

    def test_disable_reenable_reset_and_session_expiration(self):
        account = self.create('Reader')
        aid = account['account_id']
        _, token = self.access.authenticate('Reader', TEMP_PASSWORD)
        self.access.update_account(self.admin_id, aid, status='disabled')
        self.assertIsNone(self.access.resolve_session(token))
        self.assert_error('invalid_credentials', self.access.authenticate, 'Reader', TEMP_PASSWORD)
        self.access.reset_password(self.admin_id, aid, USER_PASSWORD)
        self.assertEqual(self.access.get_account(aid)['status'], 'disabled')
        self.access.update_account(self.admin_id, aid, status='active')
        self.assertIsNone(self.access.resolve_session(token))
        current, token = self.access.authenticate('Reader', USER_PASSWORD)
        self.assertTrue(current['must_change_password'])
        with patch('access_store.time.time', return_value=4_000_000_000):
            self.assertIsNone(self.access.resolve_session(token))
        self.access.reset_password(self.admin_id, aid, TEMP_PASSWORD)
        self.assertIsNone(self.access.resolve_session(token))

    def test_concurrent_changes_cannot_disable_both_administrators(self):
        self.assert_error('last_admin', self.access.update_account, self.admin_id, self.admin_id, role='user')
        second = self.create('Second', role='admin')
        self.activate('Second')

        def disable(account_id):
            try:
                self.access.update_account(account_id, account_id, status='disabled')
            except AccessStoreError as error:
                return error.code
            return 'disabled'

        with ThreadPoolExecutor(max_workers=2) as pool:
            result = list(pool.map(disable, [self.admin_id, second['account_id']]))
        self.assertCountEqual(result, ['disabled', 'last_admin'])
        self.assertEqual(sum(row['status'] == 'active' for row in self.access.list_accounts()), 1)

    def test_account_settings_change_atomically_and_plain_users_cannot_manage_accounts(self):
        group = self.access.save_group(self.admin_id, None, '已授权书目', ['B01'])
        reader = self.create('Reader', capabilities=['book.read'], book_group_ids=[group['group_id']])
        self.activate('Reader')
        aid = reader['account_id']
        self.assert_error('forbidden', self.access.update_account, aid, aid, role='admin')
        self.assert_error('forbidden', self.access.list_accounts, aid)
        self.assert_error('forbidden', self.access.list_audit, aid)
        self.assert_error('invalid_request', self.access.update_account, self.admin_id, aid,
                          status='disabled', capabilities=[], book_group_ids=['unknown-group'])
        current = self.access.get_account(aid)
        self.assertEqual(current['status'], 'active')
        self.assertEqual(current['capabilities'], ['book.read'])
        self.assertEqual(current['book_group_ids'], [group['group_id']])

    def test_group_project_and_task_access_follow_current_grants(self):
        group = self.access.save_group(self.admin_id, None, '首批图书', ['B01'])
        self.create('Owner', capabilities=['delivery.export'], book_group_ids=[group['group_id']])
        self.create('Colleague', capabilities=['delivery.export'])
        owner = self.activate('Owner')
        colleague = self.activate('Colleague')
        aid = owner['account_id']
        bid = colleague['account_id']
        project = 'prj-aaaaaaaaaaaaaaaa'
        self.access.claim_book(aid, 'OWNED')
        self.access.claim_book(bid, 'OWNED')
        self.access.claim_project(aid, project)
        self.access.claim_project(bid, project)
        self.assertEqual(self.access.project_owner(project), aid)
        self.assertEqual(self.access.allowed_book_codes(owner), {'B01', 'OWNED'})
        self.assertFalse(self.access.can_access_book(colleague, 'OWNED'))
        self.assertTrue(self.access.can_access_project(owner, project))
        self.assertFalse(self.access.can_access_project(colleague, project))
        self.assert_error('forbidden', self.access.set_project_members, bid, project, [bid])
        self.access.set_project_members(aid, project, [bid])
        self.assertTrue(self.access.can_access_project(colleague, project))
        self.access.claim_task(aid, 'artifact-1', 'B01', project, 'delivery.export')
        self.access.claim_task(bid, 'artifact-1')
        self.assertTrue(self.access.can_access_task(owner, 'artifact-1'))
        self.assertFalse(self.access.can_access_task(colleague, 'artifact-1'))
        self.access.save_group(self.admin_id, group['group_id'], '首批图书', [])
        self.assertFalse(self.access.can_access_task(owner, 'artifact-1'))
        self.assertEqual(self.access.allowed_book_codes(owner), {'OWNED'})
        self.access.set_project_members(aid, project, [])
        self.assertFalse(self.access.can_access_project(colleague, project))
        self.assertTrue(self.access.can_access_project(owner, project))
        self.assertIsNone(self.access.allowed_task_ids(self.admin))

    def test_accepted_upload_keeps_owner_even_when_account_disabled_before_processing(self):
        self.create('Uploader')
        uploader = self.activate('Uploader')
        aid = uploader['account_id']
        disabled = self.access.update_account(self.admin_id, aid, status='disabled')
        self.assert_error('forbidden', self.access.claim_book, aid, 'B01')
        self.access.claim_processed_book(aid, 'B01')
        self.assertFalse(self.access.can_access_book(disabled, 'B01'))
        enabled = self.access.update_account(self.admin_id, aid, status='active')
        self.assertTrue(self.access.can_access_book(enabled, 'B01'))
        ownership = [row for row in self.access.list_audit(self.admin_id) if row['action'] == 'book.owner.claim']
        self.assertEqual([(row['actor_id'], row['target_id']) for row in ownership], [(aid, 'B01')])

    def test_business_audit_uses_known_actor_and_omits_credentials_and_unstructured_data(self):
        aid = self.create('Exporter')['account_id']
        self.access.update_account(self.admin_id, aid, status='disabled')
        self.assert_error('account_not_found', self.access.record_event, 'unknown', 'book.source.download', 'B01')
        self.access.record_event(aid, 'book.source.download', 'B01', {
            'format': 'pdf', 'password': TEMP_PASSWORD, 'session_token': 'private-session',
            'input': {'content': 'private-document'}, 'mode': {'nested': 'private-data'},
        })
        latest = self.access.list_audit(self.admin_id)[0]
        self.assertEqual(latest['actor_id'], aid)
        self.assertEqual(latest['action'], 'book.source.download')
        self.assertEqual(latest['target_id'], 'B01')
        self.assertEqual(latest['detail'], {'format': 'pdf'})

    def test_rate_limit_counts_failed_attempts_and_expires(self):
        with patch('access_store.time.time', return_value=2_000_000_000):
            for _ in range(5):
                self.assert_error('invalid_credentials', self.access.authenticate, 'Root', 'wrong', 'test-source')
            self.assert_error('rate_limited', self.access.authenticate, 'ROOT', ADMIN_PASSWORD, 'test-source')
            self.assert_error('invalid_credentials', self.access.authenticate, 'Unknown', 'wrong', 'test-source')
        with patch('access_store.time.time', return_value=2_000_010_000):
            account, token = self.access.authenticate('ROOT', ADMIN_PASSWORD, 'test-source')
            self.assertEqual(account['account_id'], self.admin_id)
            self.assertEqual(account, self.access.resolve_session(token))


if __name__ == '__main__':
    unittest.main()
