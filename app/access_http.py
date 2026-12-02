"""Browser sessions and the HTTP endpoints for BookWorld access management."""

import ipaddress
import re
from http.cookies import CookieError, SimpleCookie
from threading import BoundedSemaphore
from urllib.parse import urlsplit

from access_policy import AccessDenied, CAPABILITIES, authorize_project_member_request, effective_capabilities
from access_store import AccessStoreError


COOKIE = 'bookworld_session'
PROJECT_ID = re.compile(r'prj-[0-9a-f]{16}')
LOGIN_SLOTS = BoundedSemaphore(4)


def is_loopback(host):
    if host in ('localhost', 'localhost.localdomain'):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def public_origin(value):
    if not value:
        return ''
    parsed = urlsplit(value)
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password
            or parsed.path not in ('', '/') or parsed.query or parsed.fragment):
        raise ValueError('BOOKWORLD_PUBLIC_ORIGIN 必须是 HTTPS 站点地址，例如 https://books.example.com')
    port = parsed.port
    host = f'[{parsed.hostname}]' if ':' in parsed.hostname else parsed.hostname
    return f'https://{host}' + (f':{port}' if port and port != 443 else '')


def session_token(handler):
    cookies = SimpleCookie()
    try:
        cookies.load(handler.headers.get('Cookie', ''))
    except CookieError:
        return ''
    return cookies[COOKIE].value if COOKIE in cookies else ''


def check_origin(handler):
    origin = handler.headers.get('Origin')
    expected = getattr(handler.server, 'access_origin', '')
    if not expected:
        host = handler.headers.get('Host', '')
        try:
            hostname = urlsplit('//' + host).hostname or ''
        except ValueError:
            hostname = ''
        if is_loopback(hostname):
            expected = 'http://' + host
    if not expected or origin != expected:
        raise AccessStoreError('请在书世界页面操作。', status=403)


def _cookie(handler, token=''):
    parts = [f'{COOKIE}={token}', 'Path=/', 'HttpOnly', 'SameSite=Lax']
    if not token:
        parts.append('Max-Age=0')
    if getattr(handler.server, 'access_origin', ''):
        parts.append('Secure')
    return '; '.join(parts)


def public_user(row):
    return {
        'id': row['account_id'], 'username': row['username'], 'display_name': row['display_name'],
        'role': row['role'], 'status': row['status'], 'must_change_password': row['must_change_password'],
        'grants': sorted(row['capabilities']), 'group_ids': sorted(row['book_group_ids']),
        'effective_grants': effective_capabilities(row),
    }


def _object(handler):
    if handler.headers.get_content_type() != 'application/json':
        raise AccessStoreError('请求格式应为 JSON。', status=415)
    payload = handler._read_json()
    if not isinstance(payload, dict):
        raise ValueError('请输入有效的请求内容。')
    return payload


def handle(handler, method, path, query, accounts, *, list_books):
    if path == '/api/auth/me' and method == 'GET' and accounts is None:
        handler._json({'ok': True, 'enabled': False, 'user': None})
        return True
    if not path.startswith(('/api/auth/', '/api/admin/access', '/api/access/')):
        return False
    if accounts is None:
        handler._err('账号管理尚未初始化。', 404)
        return True

    try:
        if method == 'POST':
            check_origin(handler)
        token = session_token(handler)
        if (method, path) == ('POST', '/api/auth/login'):
            body = _object(handler)
            if not LOGIN_SLOTS.acquire(blocking=False):
                raise AccessStoreError('登录请求较多，请稍后再试。', status=429)
            try:
                source = None if getattr(handler.server, 'access_origin', '') else handler.client_address[0]
                account, token = accounts.authenticate(body.get('username'), body.get('password'), rate_key=source)
            finally:
                LOGIN_SLOTS.release()
            handler._send({'ok': True, 'enabled': True, 'user': public_user(account)},
                          extra={'Set-Cookie': _cookie(handler, token)})
            return True
        account = accounts.resolve_session(token)
        if (method, path) == ('POST', '/api/auth/logout'):
            accounts.logout(token)
            handler._send({'ok': True}, extra={'Set-Cookie': _cookie(handler)})
            handler.close_connection = True
            return True
        if account is None:
            raise AccessStoreError('请先登录。', status=401)
        actor = account['account_id']
        if (method, path) == ('GET', '/api/auth/me'):
            handler._json({'ok': True, 'enabled': True, 'user': public_user(account)})
        elif (method, path) == ('POST', '/api/auth/password'):
            body = _object(handler)
            accounts.change_password(token, body.get('current_password'), body.get('new_password'))
            handler._send({'ok': True}, extra={'Set-Cookie': _cookie(handler)})
        elif account['must_change_password']:
            raise AccessStoreError('请先修改临时密码。', status=403)
        elif path == '/api/access/project-members':
            _project_members(handler, accounts, account, method, query)
        elif path.startswith('/api/admin/access'):
            if account['role'] != 'admin':
                raise AccessStoreError('该操作需要管理员权限。', status=403)
            _admin(handler, accounts, actor, method, path, list_books)
        else:
            handler._err('接口不存在。', 404)
    except (AccessDenied, AccessStoreError, ValueError) as error:
        if method == 'POST':
            handler.close_connection = True
        handler._err(str(error), getattr(error, 'status', 400))
    return True


def _admin(handler, accounts, actor, method, path, list_books):
    if (method, path) == ('GET', '/api/admin/access'):
        handler._json({'ok': True, 'users': [public_user(row) for row in accounts.list_accounts(actor)],
                       'catalog': CAPABILITIES, 'groups': [_public_group(row) for row in accounts.list_groups(actor)],
                       'books': [{'code': row['code'], 'book': row['book']} for row in list_books()]})
        return
    if (method, path) == ('GET', '/api/admin/access/audit'):
        events = accounts.list_audit(actor)
        names = {row['account_id']: row['display_name'] for row in accounts.list_accounts(actor)}
        group_names = {row['group_id']: row['name'] for row in accounts.list_groups(actor)}
        handler._json({'ok': True, 'events': [
            {**event, 'actor_name': names.get(event['actor_id']),
             'target_name': names.get(event['target_id']) or group_names.get(event['target_id'])}
            for event in events]})
        return
    if method != 'POST':
        handler._err('接口不存在。', 404)
        return
    body = _object(handler)
    if path == '/api/admin/access/users/save':
        mapping = {'display_name': 'display_name', 'role': 'role', 'status': 'status',
                   'grants': 'capabilities', 'group_ids': 'book_group_ids'}
        changes = {mapping[field]: body[field] for field in mapping if field in body}
        if 'grants' in body:
            grants = body['grants']
            keys = {entry['key'] for entry in CAPABILITIES}
            if not isinstance(grants, list) or any(not isinstance(key, str) or key not in keys for key in grants):
                raise ValueError('请选择有效的功能权限。')
        if body.get('id'):
            row = accounts.update_account(actor, body['id'], **changes)
        else:
            changes.setdefault('display_name', body.get('username'))
            row = accounts.create_account(actor, body.get('username'), body.get('password'), **changes)
        handler._json({'ok': True, 'user': public_user(row)})
    elif path == '/api/admin/access/users/reset':
        accounts.reset_password(actor, body.get('id'), body.get('password'))
        handler._json({'ok': True})
    elif path == '/api/admin/access/groups/save':
        codes = body.get('book_codes', [])
        existing = {row['code'] for row in list_books()}
        if not isinstance(codes, list) or any(not isinstance(code, str) or code not in existing for code in codes):
            raise ValueError('请选择书库中现有的图书。')
        group = accounts.save_group(actor, body.get('id'), body.get('name'), codes)
        handler._json({'ok': True, 'group': _public_group(group)})
    else:
        handler._err('接口不存在。', 404)


def _public_group(row):
    return {'id': row['group_id'], 'name': row['name'], 'book_codes': sorted(row['book_codes'])}


def _project_members(handler, accounts, account, method, query):
    body = _object(handler) if method == 'POST' else {}
    pid = body.get('pid') or handler._one(query, 'pid')
    if not isinstance(pid, str) or not PROJECT_ID.fullmatch(pid):
        raise AccessStoreError('找不到可访问的项目。', status=404)
    authorize_project_member_request(accounts, account, pid)
    actor = account['account_id']
    if method == 'POST':
        if 'owner_id' in body and 'member_ids' in body:
            raise ValueError('请分别保存负责人和成员变更。')
        if 'owner_id' in body:
            accounts.set_project_owner(actor, pid, body['owner_id'])
        elif 'member_ids' in body:
            accounts.set_project_members(actor, pid, body['member_ids'])
        else:
            raise ValueError('请选择项目成员或负责人。')
    owner = accounts.project_owner(pid)
    can_manage = account['role'] == 'admin' or owner == actor
    members = accounts.project_members(actor, pid) if can_manage else []
    users = [{'id': row['account_id'], 'username': row['username'], 'display_name': row['display_name'],
              'status': row['status']} for row in accounts.list_accounts()
             if row['status'] == 'active' or row['account_id'] in members or row['account_id'] == owner] if can_manage else []
    handler._json({'ok': True, 'owner_id': owner, 'member_ids': members, 'users': users,
                   'can_manage': can_manage, 'can_transfer': account['role'] == 'admin'})
