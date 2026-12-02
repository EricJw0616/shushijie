"""Local account, session and authorization storage for the commercial workbench."""

import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
import unicodedata
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path


_SCHEMA = '''
CREATE TABLE IF NOT EXISTS accounts (
    account_id TEXT PRIMARY KEY, username TEXT NOT NULL, username_key TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL, password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('admin', 'user')),
    status TEXT NOT NULL CHECK (status IN ('active', 'disabled')),
    must_change_password INTEGER NOT NULL CHECK (must_change_password IN (0, 1)),
    capabilities TEXT NOT NULL, created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL, last_login_at INTEGER
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES accounts(account_id),
    expires_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_account ON sessions (account_id);
CREATE INDEX IF NOT EXISTS sessions_expiry ON sessions (expires_at);
CREATE TABLE IF NOT EXISTS auth_attempts (
    rate_key TEXT PRIMARY KEY, attempts INTEGER NOT NULL, expires_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS auth_attempts_expiry ON auth_attempts (expires_at);
CREATE TABLE IF NOT EXISTS book_groups (group_id TEXT PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS group_books (
    group_id TEXT NOT NULL REFERENCES book_groups(group_id), book_code TEXT NOT NULL,
    PRIMARY KEY (group_id, book_code)
);
CREATE TABLE IF NOT EXISTS account_book_groups (
    account_id TEXT NOT NULL REFERENCES accounts(account_id),
    group_id TEXT NOT NULL REFERENCES book_groups(group_id), PRIMARY KEY (account_id, group_id)
);
CREATE TABLE IF NOT EXISTS book_owners (
    book_code TEXT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES accounts(account_id)
);
CREATE INDEX IF NOT EXISTS book_owners_account ON book_owners (account_id);
CREATE TABLE IF NOT EXISTS project_owners (
    project_id TEXT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES accounts(account_id)
);
CREATE INDEX IF NOT EXISTS project_owners_account ON project_owners (account_id);
CREATE TABLE IF NOT EXISTS project_memberships (
    account_id TEXT NOT NULL REFERENCES accounts(account_id), project_id TEXT NOT NULL,
    PRIMARY KEY (account_id, project_id)
);
CREATE INDEX IF NOT EXISTS memberships_project ON project_memberships (project_id);
CREATE TABLE IF NOT EXISTS tasks (
    task_id TEXT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES accounts(account_id),
    book_code TEXT, project_id TEXT, capability TEXT
);
CREATE INDEX IF NOT EXISTS tasks_account ON tasks (account_id);
CREATE TABLE IF NOT EXISTS audit (
    event_id INTEGER PRIMARY KEY, actor_id TEXT, action TEXT NOT NULL,
    target_id TEXT NOT NULL, detail TEXT NOT NULL, created_at INTEGER NOT NULL
);
'''

_UNSET = object()
_HASH_SLOTS = threading.BoundedSemaphore(4)
_DUMMY_SALT = b'bookworld access'
_BOOK_CODE = re.compile(r'[A-Za-z0-9_-]{1,24}')
_IDENTIFIER = re.compile(r'[A-Za-z0-9_.:-]{1,160}')
_TOKEN = re.compile(r'[A-Za-z0-9_-]{43}')
_AUDIT_METADATA = frozenset(('format', 'mode', 'kind', 'status', 'book_code', 'project_id', 'asset_id', 'job_id'))
_PASSWORD_ROUNDS = 600_000
MIN_PASSWORD_LENGTH = 6
_MAX_PASSWORD_LENGTH = 256


class AccessStoreError(ValueError):
    def __init__(self, message, status=400, code='invalid_request'):
        super().__init__(message)
        self.status = status
        self.code = code


def _timestamp(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat() if value is not None else None


def _username(value):
    value = unicodedata.normalize('NFKC', value).strip() if isinstance(value, str) and len(value) <= 256 else ''
    if not 1 <= len(value) <= 64 or any(char.isspace() or unicodedata.category(char).startswith('C') for char in value):
        raise AccessStoreError('账号名需为 1 到 64 个字符，且不能含空白或控制字符')
    return value, value.casefold()


def _name(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 80:
        raise AccessStoreError('名称需为 1 到 80 个字符')
    if any(unicodedata.category(char).startswith('C') for char in value.strip()):
        raise AccessStoreError('名称不能含控制字符')
    return value.strip()


def _identifier(value, pattern=_IDENTIFIER):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise AccessStoreError('授权标识无效')
    return value


def _identifiers(values, pattern=_IDENTIFIER):
    if not isinstance(values, (list, tuple, set, frozenset)):
        raise AccessStoreError('授权范围必须为列表')
    return sorted({_identifier(value, pattern) for value in values})


def _password_bytes(password):
    if not isinstance(password, str) or len(password) > _MAX_PASSWORD_LENGTH:
        return b''
    try:
        return password.encode('utf-8')
    except UnicodeEncodeError:
        return b''


def _derive_password(password, salt, rounds):
    with _HASH_SLOTS:
        return hashlib.pbkdf2_hmac('sha256', password, salt, rounds, dklen=32)


def _hash_password(password):
    encoded = _password_bytes(password)
    if not encoded or len(password) < MIN_PASSWORD_LENGTH:
        raise AccessStoreError(f'密码长度需为 {MIN_PASSWORD_LENGTH} 到 {_MAX_PASSWORD_LENGTH} 个字符')
    if not re.search(r'[A-Za-z]', password) or not re.search(r'[0-9]', password):
        raise AccessStoreError('密码须同时包含英文字母和数字')
    salt = secrets.token_bytes(16)
    digest = _derive_password(encoded, salt, _PASSWORD_ROUNDS)
    return f'pbkdf2-sha256${_PASSWORD_ROUNDS}${salt.hex()}${digest.hex()}'


def _verify_password(password, stored):
    if stored:
        algorithm, rounds, salt, digest = stored.split('$')
        if algorithm != 'pbkdf2-sha256':
            return False
        key = _derive_password(_password_bytes(password), bytes.fromhex(salt), int(rounds))
        return hmac.compare_digest(key, bytes.fromhex(digest))
    _derive_password(_password_bytes(password), _DUMMY_SALT, _PASSWORD_ROUNDS)
    return False


def _token_hash(token):
    if isinstance(token, str) and _TOKEN.fullmatch(token):
        return hashlib.sha256(token.encode('ascii')).hexdigest()
    return None


def _usable(account):
    return bool(account and account.get('status') == 'active' and not account.get('must_change_password'))


class AccessStore:
    def __init__(self, db_path, *, session_ttl_seconds=8 * 60 * 60, rate_window_seconds=15 * 60):
        path = Path(db_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
        self.db_path = str(path)
        self.session_ttl_seconds = max(1, int(session_ttl_seconds))
        self.rate_window_seconds = max(1, int(rate_window_seconds))
        with closing(self._connect()) as conn:
            conn.executescript(_SCHEMA)

    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=10, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA foreign_keys = ON')
        return conn

    @contextmanager
    def _transaction(self, *, write=False):
        with closing(self._connect()) as conn:
            conn.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            with conn:
                yield conn

    @staticmethod
    def _audit(conn, actor_id, action, target_id, detail=None):
        conn.execute('INSERT INTO audit (actor_id, action, target_id, detail, created_at) VALUES (?, ?, ?, ?, ?)',
                     (actor_id, action, target_id, json.dumps(detail or {}, ensure_ascii=False), int(time.time())))

    @staticmethod
    def _account(conn, row):
        if row is None:
            return None
        account = {key: row[key] for key in ('account_id', 'username', 'display_name', 'role', 'status')}
        account['must_change_password'] = bool(row['must_change_password'])
        account['capabilities'] = json.loads(row['capabilities'])
        for key in ('created_at', 'updated_at', 'last_login_at'):
            account[key] = _timestamp(row[key])
        account['book_group_ids'] = [item[0] for item in conn.execute(
            'SELECT group_id FROM account_book_groups WHERE account_id = ? ORDER BY group_id', (row['account_id'],))]
        account['project_ids'] = [item[0] for item in conn.execute(
            'SELECT project_id FROM project_memberships WHERE account_id = ? ORDER BY project_id', (row['account_id'],))]
        return account

    @staticmethod
    def _row(conn, account_id):
        if not isinstance(account_id, str) or not _IDENTIFIER.fullmatch(account_id):
            return None
        return conn.execute('SELECT * FROM accounts WHERE account_id = ?', (account_id,)).fetchone()

    def _require_active(self, conn, account_id):
        row = self._row(conn, account_id)
        if row is None or row['status'] != 'active' or row['must_change_password']:
            raise AccessStoreError('账号当前不可执行此操作', 403, 'forbidden')
        return row

    def _require_admin(self, conn, account_id):
        row = self._require_active(conn, account_id)
        if row['role'] != 'admin':
            raise AccessStoreError('此操作需要管理员权限', 403, 'forbidden')
        return row

    @staticmethod
    def _check_role_status(role, status):
        if role not in ('admin', 'user') or status not in ('active', 'disabled'):
            raise AccessStoreError('账号角色或状态无效')

    @staticmethod
    def _set_book_groups(conn, account_id, group_ids):
        for group_id in group_ids:
            if conn.execute('SELECT 1 FROM book_groups WHERE group_id = ?', (group_id,)).fetchone() is None:
                raise AccessStoreError('所选书目分组不存在')
        conn.execute('DELETE FROM account_book_groups WHERE account_id = ?', (account_id,))
        conn.executemany('INSERT INTO account_book_groups VALUES (?, ?)',
                         [(account_id, group_id) for group_id in group_ids])

    @staticmethod
    def _set_account_projects(conn, account_id, project_ids):
        conn.execute('DELETE FROM project_memberships WHERE account_id = ?', (account_id,))
        conn.executemany('INSERT INTO project_memberships VALUES (?, ?)',
                         [(account_id, project_id) for project_id in project_ids])

    @staticmethod
    def _revoke_account_sessions(conn, account_id):
        conn.execute('DELETE FROM sessions WHERE account_id = ?', (account_id,))

    def _insert_account(self, conn, username, username_key, display_name, password_hash,
                        role, status, must_change_password, capabilities):
        if conn.execute('SELECT 1 FROM accounts WHERE username_key = ?', (username_key,)).fetchone():
            raise AccessStoreError('账号名已存在', 409, 'duplicate_username')
        account_id = 'acc-' + secrets.token_hex(12)
        now = int(time.time())
        conn.execute('''INSERT INTO accounts (account_id, username, username_key, display_name, password_hash,
                        role, status, must_change_password, capabilities, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                     (account_id, username, username_key, display_name, password_hash, role, status,
                      int(must_change_password), json.dumps(capabilities), now, now))
        return account_id

    def bootstrap_admin(self, username, password, display_name=None):
        """Seed the first administrator only, using an explicitly supplied password."""
        with self._transaction() as conn:
            if conn.execute('SELECT 1 FROM accounts LIMIT 1').fetchone():
                return None
        username, username_key = _username(username)
        display_name = username if display_name is None else _name(display_name)
        password_hash = _hash_password(password)
        with self._transaction(write=True) as conn:
            if conn.execute('SELECT 1 FROM accounts LIMIT 1').fetchone():
                return None
            account_id = self._insert_account(conn, username, username_key, display_name, password_hash,
                                              'admin', 'active', False, [])
            self._audit(conn, None, 'account.bootstrap', account_id)
            return self._account(conn, self._row(conn, account_id))

    def list_accounts(self, actor_id=None):
        with self._transaction() as conn:
            if actor_id is not None:
                self._require_admin(conn, actor_id)
            rows = conn.execute("SELECT * FROM accounts ORDER BY (role = 'admin') DESC, username_key")
            return [self._account(conn, row) for row in rows]

    def get_account(self, account_id):
        with self._transaction() as conn:
            return self._account(conn, self._row(conn, account_id))

    def create_account(self, actor_id, username, password, *, display_name=None, role='user', status='active',
                       capabilities=(), book_group_ids=(), project_ids=()):
        with self._transaction() as conn:
            self._require_admin(conn, actor_id)
        username, username_key = _username(username)
        display_name = username if display_name is None else _name(display_name)
        self._check_role_status(role, status)
        capabilities = _identifiers(capabilities)
        book_group_ids = _identifiers(book_group_ids)
        project_ids = _identifiers(project_ids)
        password_hash = _hash_password(password)
        with self._transaction(write=True) as conn:
            self._require_admin(conn, actor_id)
            account_id = self._insert_account(conn, username, username_key, display_name, password_hash,
                                              role, status, True, capabilities)
            self._set_book_groups(conn, account_id, book_group_ids)
            self._set_account_projects(conn, account_id, project_ids)
            account = self._account(conn, self._row(conn, account_id))
            self._audit(conn, actor_id, 'account.create', account_id, account)
            return account

    def update_account(self, actor_id, account_id, *, display_name=_UNSET, role=_UNSET, status=_UNSET,
                       capabilities=_UNSET, book_group_ids=_UNSET, project_ids=_UNSET):
        with self._transaction(write=True) as conn:
            self._require_admin(conn, actor_id)
            before = self._account(conn, self._row(conn, account_id))
            if before is None:
                raise AccessStoreError('账号不存在', 404, 'account_not_found')
            role = before['role'] if role is _UNSET else role
            status = before['status'] if status is _UNSET else status
            self._check_role_status(role, status)
            if before['role'] == 'admin' and before['status'] == 'active' and (role, status) != ('admin', 'active'):
                other_admin = conn.execute("""SELECT 1 FROM accounts WHERE role = 'admin' AND status = 'active'
                                              AND account_id <> ? LIMIT 1""", (account_id,)).fetchone()
                if other_admin is None:
                    raise AccessStoreError('系统须保留至少一个启用的管理员', 409, 'last_admin')
            changed = {
                'display_name': before['display_name'] if display_name is _UNSET else _name(display_name),
                'role': role,
                'status': status,
                'capabilities': before['capabilities'] if capabilities is _UNSET else _identifiers(capabilities),
                'book_group_ids': before['book_group_ids'] if book_group_ids is _UNSET else _identifiers(book_group_ids),
                'project_ids': before['project_ids'] if project_ids is _UNSET else _identifiers(project_ids),
            }
            if all(before[key] == value for key, value in changed.items()):
                return before
            conn.execute('''UPDATE accounts SET display_name = ?, role = ?, status = ?,
                            capabilities = ?, updated_at = ? WHERE account_id = ?''',
                         (changed['display_name'], role, status, json.dumps(changed['capabilities']),
                          int(time.time()), account_id))
            if changed['book_group_ids'] != before['book_group_ids']:
                self._set_book_groups(conn, account_id, changed['book_group_ids'])
            if changed['project_ids'] != before['project_ids']:
                self._set_account_projects(conn, account_id, changed['project_ids'])
            if status == 'disabled' or role != before['role']:
                self._revoke_account_sessions(conn, account_id)
            self._audit(conn, actor_id, 'account.update', account_id,
                        {key: {'before': before[key], 'after': value}
                         for key, value in changed.items() if before[key] != value})
            return self._account(conn, self._row(conn, account_id))

    def _reserve_attempt(self, conn, namespace, subject, rate_key):
        now = int(time.time())
        conn.execute('DELETE FROM auth_attempts WHERE expires_at <= ?', (now,))
        def digest(key):
            return hashlib.sha256(json.dumps([namespace, *key]).encode('ascii')).hexdigest()

        keys = [(digest(['account', subject]), 15)]
        if rate_key is not None:
            keys.extend(((digest(['source', rate_key]), 30), (digest(['pair', subject, rate_key]), 5)))
        reservations = []
        for key, limit in keys:
            row = conn.execute('SELECT attempts, expires_at FROM auth_attempts WHERE rate_key = ?', (key,)).fetchone()
            if row and row['attempts'] >= limit:
                raise AccessStoreError('尝试过于频繁，请稍后重试', 429, 'rate_limited')
            reservations.append((key, row['expires_at'] if row else now + self.rate_window_seconds))
        for key, expires_at in reservations:
            conn.execute('''INSERT INTO auth_attempts VALUES (?, 1, ?) ON CONFLICT (rate_key)
                            DO UPDATE SET attempts = attempts + 1''', (key, expires_at))
        return reservations

    @staticmethod
    def _release_attempt(conn, reservations):
        conn.executemany('''UPDATE auth_attempts SET attempts = attempts - 1
                            WHERE rate_key = ? AND expires_at = ? AND attempts > 0''', reservations)

    def authenticate(self, username, password, rate_key=''):
        try:
            _, username_key = _username(username)
        except AccessStoreError:
            username_key = ''
        source = str(rate_key)[:160] if rate_key is not None else None
        with self._transaction(write=True) as conn:
            attempts = self._reserve_attempt(conn, 'login', username_key, source)
            row = conn.execute('SELECT * FROM accounts WHERE username_key = ?', (username_key,)).fetchone()
        if not _verify_password(password, row['password_hash'] if row else None):
            raise AccessStoreError('账号或密码错误', 401, 'invalid_credentials')
        if row['status'] != 'active':
            raise AccessStoreError('账号或密码错误', 401, 'invalid_credentials')
        account_id = row['account_id']
        with self._transaction(write=True) as conn:
            current = self._row(conn, account_id)
            if current['status'] != 'active' or current['password_hash'] != row['password_hash']:
                raise AccessStoreError('账号或密码错误', 401, 'invalid_credentials')
            now = int(time.time())
            token = secrets.token_urlsafe(32)
            conn.execute('DELETE FROM sessions WHERE expires_at <= ?', (now,))
            conn.execute('INSERT INTO sessions VALUES (?, ?, ?)',
                         (_token_hash(token), account_id, now + self.session_ttl_seconds))
            conn.execute('UPDATE accounts SET last_login_at = ? WHERE account_id = ?', (now, account_id))
            self._release_attempt(conn, attempts)
            return self._account(conn, self._row(conn, account_id)), token

    @staticmethod
    def _session_row(conn, token_hash):
        return conn.execute("""SELECT accounts.* FROM sessions JOIN accounts USING (account_id)
                               WHERE token_hash = ? AND expires_at > ? AND status = 'active'""",
                            (token_hash, int(time.time()))).fetchone()

    def resolve_session(self, token):
        token_hash = _token_hash(token)
        if token_hash is None:
            return None
        with self._transaction() as conn:
            return self._account(conn, self._session_row(conn, token_hash))

    def logout(self, token):
        token_hash = _token_hash(token)
        if token_hash is not None:
            with self._transaction(write=True) as conn:
                conn.execute('DELETE FROM sessions WHERE token_hash = ?', (token_hash,))

    def reset_password(self, actor_id, account_id, password):
        with self._transaction() as conn:
            self._require_admin(conn, actor_id)
        password_hash = _hash_password(password)
        with self._transaction(write=True) as conn:
            self._require_admin(conn, actor_id)
            if self._row(conn, account_id) is None:
                raise AccessStoreError('账号不存在', 404, 'account_not_found')
            conn.execute('''UPDATE accounts SET password_hash = ?, must_change_password = 1,
                            updated_at = ? WHERE account_id = ?''', (password_hash, int(time.time()), account_id))
            self._revoke_account_sessions(conn, account_id)
            self._audit(conn, actor_id, 'account.password.reset', account_id)
            return self._account(conn, self._row(conn, account_id))

    def change_password(self, token, current_password, new_password):
        token_hash = _token_hash(token)
        with self._transaction(write=True) as conn:
            previous = self._session_row(conn, token_hash)
            if previous is None:
                raise AccessStoreError('请先登录', 401, 'unauthenticated')
            if current_password == new_password:
                raise AccessStoreError('请使用与当前密码不同的新密码')
            attempts = self._reserve_attempt(conn, 'change_password', previous['account_id'], token_hash)
        if not _verify_password(current_password, previous['password_hash']):
            raise AccessStoreError('当前密码错误', 401, 'invalid_credentials')
        password_hash = _hash_password(new_password)
        with self._transaction(write=True) as conn:
            current = self._session_row(conn, token_hash)
            if current is None or current['password_hash'] != previous['password_hash']:
                raise AccessStoreError('请重新登录', 401, 'unauthenticated')
            account_id = current['account_id']
            conn.execute('''UPDATE accounts SET password_hash = ?, must_change_password = 0,
                            updated_at = ? WHERE account_id = ?''', (password_hash, int(time.time()), account_id))
            self._revoke_account_sessions(conn, account_id)
            self._release_attempt(conn, attempts)
            self._audit(conn, account_id, 'account.password.change', account_id)

    def record_event(self, actor_id, action, target_id, detail=None):
        """Record a completed business action using trusted actor and target identifiers."""
        action = _identifier(action)
        target_id = _identifier(target_id)
        if detail is not None and not isinstance(detail, dict):
            raise AccessStoreError('审计信息格式无效')
        metadata = {key: value for key, value in (detail or {}).items()
                    if key in _AUDIT_METADATA and isinstance(value, str) and _IDENTIFIER.fullmatch(value)}
        with self._transaction(write=True) as conn:
            if self._row(conn, actor_id) is None:
                raise AccessStoreError('账号不存在', 404, 'account_not_found')
            self._audit(conn, actor_id, action, target_id, metadata)

    def list_audit(self, actor_id, limit=100):
        limit = max(1, min(int(limit), 500))
        with self._transaction() as conn:
            self._require_admin(conn, actor_id)
            entries = conn.execute('SELECT * FROM audit ORDER BY event_id DESC LIMIT ?', (limit,))
            return [dict(entry, detail=json.loads(entry['detail']), created_at=_timestamp(entry['created_at']))
                    for entry in entries]

    @staticmethod
    def _group(conn, group_id, name):
        books = conn.execute('SELECT book_code FROM group_books WHERE group_id = ? ORDER BY book_code', (group_id,))
        return {'group_id': group_id, 'name': name, 'book_codes': [row[0] for row in books]}

    def list_groups(self, actor_id=None):
        with self._transaction() as conn:
            if actor_id is not None:
                self._require_admin(conn, actor_id)
            groups = conn.execute('SELECT group_id, name FROM book_groups ORDER BY name, group_id')
            return [self._group(conn, row['group_id'], row['name']) for row in groups]

    def save_group(self, actor_id, group_id, name, book_codes):
        name = _name(name)
        book_codes = _identifiers(book_codes, _BOOK_CODE)
        with self._transaction(write=True) as conn:
            self._require_admin(conn, actor_id)
            before = None
            if group_id is None:
                group_id = 'grp-' + secrets.token_hex(8)
                conn.execute('INSERT INTO book_groups VALUES (?, ?)', (group_id, name))
            else:
                _identifier(group_id)
                row = conn.execute('SELECT name FROM book_groups WHERE group_id = ?', (group_id,)).fetchone()
                if row is None:
                    raise AccessStoreError('书目分组不存在', 404, 'group_not_found')
                before = self._group(conn, group_id, row['name'])
                conn.execute('UPDATE book_groups SET name = ? WHERE group_id = ?', (name, group_id))
                conn.execute('DELETE FROM group_books WHERE group_id = ?', (group_id,))
            conn.executemany('INSERT INTO group_books VALUES (?, ?)', [(group_id, code) for code in book_codes])
            after = self._group(conn, group_id, name)
            if after != before:
                self._audit(conn, actor_id, 'book_group.save', group_id, {'before': before, 'after': after})
            return after

    @staticmethod
    def _book_codes(conn, account_id):
        return {row[0] for row in conn.execute('''SELECT book_code FROM group_books
                   JOIN account_book_groups USING (group_id) WHERE account_id = ?
                   UNION SELECT book_code FROM book_owners WHERE account_id = ?''', (account_id, account_id))}

    def allowed_book_codes(self, account):
        if not _usable(account):
            return set()
        if account['role'] == 'admin':
            return None
        with self._transaction() as conn:
            return self._book_codes(conn, account['account_id'])

    def can_access_book(self, account, code):
        if not isinstance(code, str) or not _BOOK_CODE.fullmatch(code):
            return False
        allowed = self.allowed_book_codes(account)
        return allowed is None or code in allowed

    def claim_book(self, actor_id, code):
        code = _identifier(code, _BOOK_CODE)
        with self._transaction(write=True) as conn:
            self._require_active(conn, actor_id)
            self._record_book_owner(conn, actor_id, code)

    def claim_processed_book(self, actor_id, code):
        """Record ownership from the original actor captured in a trusted upload job."""
        code = _identifier(code, _BOOK_CODE)
        with self._transaction(write=True) as conn:
            if self._row(conn, actor_id) is None:
                raise AccessStoreError('账号不存在', 404, 'account_not_found')
            self._record_book_owner(conn, actor_id, code)

    def _record_book_owner(self, conn, actor_id, code):
        insert = conn.execute('INSERT OR IGNORE INTO book_owners VALUES (?, ?)', (code, actor_id))
        if insert.rowcount:
            self._audit(conn, actor_id, 'book.owner.claim', code)

    @staticmethod
    def _project_ids(conn, account_id):
        return {row[0] for row in conn.execute('''SELECT project_id FROM project_memberships WHERE account_id = ?
                   UNION SELECT project_id FROM project_owners WHERE account_id = ?''', (account_id, account_id))}

    def allowed_project_ids(self, account):
        if not _usable(account):
            return set()
        if account['role'] == 'admin':
            return None
        with self._transaction() as conn:
            return self._project_ids(conn, account['account_id'])

    def can_access_project(self, account, project_id):
        if not isinstance(project_id, str) or not _IDENTIFIER.fullmatch(project_id):
            return False
        allowed = self.allowed_project_ids(account)
        return allowed is None or project_id in allowed

    def claim_project(self, actor_id, project_id):
        project_id = _identifier(project_id)
        with self._transaction(write=True) as conn:
            self._require_active(conn, actor_id)
            conn.execute('INSERT OR IGNORE INTO project_owners VALUES (?, ?)', (project_id, actor_id))

    def project_owner(self, project_id):
        project_id = _identifier(project_id)
        with self._transaction() as conn:
            row = conn.execute('SELECT account_id FROM project_owners WHERE project_id = ?', (project_id,)).fetchone()
            return row['account_id'] if row else None

    def set_project_owner(self, actor_id, project_id, new_owner_id):
        project_id = _identifier(project_id)
        new_owner_id = _identifier(new_owner_id)
        with self._transaction(write=True) as conn:
            self._require_admin(conn, actor_id)
            new_owner = self._row(conn, new_owner_id)
            if new_owner is None or new_owner['status'] != 'active':
                raise AccessStoreError('请指定已启用的项目负责人')
            row = conn.execute('SELECT account_id FROM project_owners WHERE project_id = ?', (project_id,)).fetchone()
            previous = row['account_id'] if row else None
            if previous == new_owner_id:
                return new_owner_id
            conn.execute('''INSERT INTO project_owners VALUES (?, ?) ON CONFLICT (project_id)
                            DO UPDATE SET account_id = excluded.account_id''', (project_id, new_owner_id))
            conn.execute('DELETE FROM project_memberships WHERE project_id = ? AND account_id = ?',
                         (project_id, new_owner_id))
            if previous is not None:
                conn.execute('INSERT OR IGNORE INTO project_memberships VALUES (?, ?)', (previous, project_id))
            self._audit(conn, actor_id, 'project.owner.set', project_id, {'before': previous, 'after': new_owner_id})
            return new_owner_id

    def _require_project_manager(self, conn, actor_id, project_id):
        actor = self._require_active(conn, actor_id)
        owner = conn.execute('SELECT account_id FROM project_owners WHERE project_id = ?', (project_id,)).fetchone()
        if actor['role'] != 'admin' and (owner is None or owner['account_id'] != actor_id):
            raise AccessStoreError('此操作需要项目负责人或管理员权限', 403, 'forbidden')

    @staticmethod
    def _project_members(conn, project_id):
        members = conn.execute('SELECT account_id FROM project_memberships WHERE project_id = ? ORDER BY account_id',
                               (project_id,))
        return [row[0] for row in members]

    def project_members(self, actor_id, project_id):
        project_id = _identifier(project_id)
        with self._transaction() as conn:
            self._require_project_manager(conn, actor_id, project_id)
            return self._project_members(conn, project_id)

    def set_project_members(self, actor_id, project_id, account_ids):
        project_id = _identifier(project_id)
        account_ids = _identifiers(account_ids)
        with self._transaction(write=True) as conn:
            self._require_project_manager(conn, actor_id, project_id)
            for account_id in account_ids:
                if self._row(conn, account_id) is None:
                    raise AccessStoreError('所选项目成员不存在')
            before = self._project_members(conn, project_id)
            if account_ids != before:
                conn.execute('DELETE FROM project_memberships WHERE project_id = ?', (project_id,))
                conn.executemany('INSERT INTO project_memberships VALUES (?, ?)',
                                 [(account_id, project_id) for account_id in account_ids])
                self._audit(conn, actor_id, 'project.members.save', project_id, {'before': before, 'after': account_ids})
            return account_ids

    def claim_task(self, actor_id, identifier, book_code=None, project_id=None, capability=None):
        identifier = _identifier(identifier)
        book_code = _identifier(book_code, _BOOK_CODE) if book_code is not None else None
        project_id = _identifier(project_id) if project_id is not None else None
        capability = _identifier(capability) if capability is not None else None
        with self._transaction(write=True) as conn:
            self._require_active(conn, actor_id)
            conn.execute('INSERT OR IGNORE INTO tasks VALUES (?, ?, ?, ?, ?)',
                         (identifier, actor_id, book_code, project_id, capability))

    def allowed_task_ids(self, account):
        if not _usable(account):
            return set()
        if account['role'] == 'admin':
            return None
        with self._transaction() as conn:
            account_id = account['account_id']
            books = self._book_codes(conn, account_id)
            projects = self._project_ids(conn, account_id)
            capabilities = set(account['capabilities'])
            rows = conn.execute('SELECT * FROM tasks WHERE account_id = ?', (account_id,))
            return {row['task_id'] for row in rows if
                    (row['book_code'] is None or row['book_code'] in books) and
                    (row['project_id'] is None or row['project_id'] in projects) and
                    (row['capability'] is None or row['capability'] in capabilities)}

    def can_access_task(self, account, identifier):
        if not isinstance(identifier, str) or not _IDENTIFIER.fullmatch(identifier):
            return False
        allowed = self.allowed_task_ids(account)
        return allowed is None or identifier in allowed
