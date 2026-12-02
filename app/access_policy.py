"""Access policy for the BookWorld web application."""

import os
import re

import store


_GROUPS = (
    ('来源图书', (
        ('books.view', '浏览书目'), ('books.text', '检索和查看原文'),
        ('books.original', '查看完整原件'), ('books.upload', '上传和解析'),
        ('books.manage', '维护书目信息'), ('books.export', '导出书目'),
    )),
    ('内容成果', (
        ('assets.view', '查看成果'), ('assets.review', '核对和确认'),
        ('assets.revise', '修订原文'), ('assets.generate', '生成或重跑成果'),
        ('assets.export', '导出成果'),
    )),
    ('选题策划', (
        ('editorial.view', '查看选题项目'), ('editorial.edit', '创建、编辑和生成选题'),
        ('editorial.export', '导出选题成果'),
    )),
    ('营销策划', (
        ('marketing.view', '查看营销项目'), ('marketing.edit', '创建、编辑和生成营销方案'),
        ('marketing.export', '导出营销成果'),
    )),
    ('内容应用和营销工具', (
        ('apps.graph', '关系探索和图谱'), ('apps.hotspot', '热点匹配'),
        ('apps.marketing', '营销资料'), ('apps.qa', '智能问答'),
        ('apps.creator', '图书达人匹配'), ('apps.creator.manage', '维护达人资料'),
        ('apps.xhs', '小红书笔记'),
    )),
    ('运行和平台管理', (
        ('jobs.view', '查看本人运行任务'), ('jobs.manage', '重试和清理本人任务'),
        ('platform.settings', '管理解析设置'), ('platform.trash', '移除和恢复图书'),
    )),
)
# Restrictions apply to the response as well as the route. These grants include
# the read access shown in their labels or required by their corresponding UI.
_IMPLIED = {
    'books.view': ('books.text', 'books.original', 'books.upload', 'books.manage', 'books.export', 'platform.trash'),
    'assets.view': ('assets.review', 'assets.revise', 'assets.generate', 'assets.export'),
    'editorial.view': ('editorial.edit', 'editorial.export'),
    'marketing.view': ('marketing.edit', 'marketing.export'),
    'apps.creator': ('apps.creator.manage',),
    'jobs.view': ('jobs.manage',),
}
CAPABILITIES = tuple(
    {'key': key, 'label': label, 'group': group,
     'dependencies': [required for required, grants in _IMPLIED.items() if key in grants]}
    for group, entries in _GROUPS
    for key, label in entries
)
CAPABILITY_IDS = frozenset(item['key'] for item in CAPABILITIES)


class AccessDenied(Exception):
    def __init__(self, message='当前账号无权使用此功能', status=403):
        super().__init__(message)
        self.status = status


def _admin(account):
    return bool(account and account.get('role') == 'admin')


def has_capability(account, key):
    if not account or account.get('status', 'active') != 'active' or account.get('must_change_password'):
        return False
    grants = account.get('capabilities') or ()
    return _admin(account) or key in grants or any(grant in grants for grant in _IMPLIED.get(key, ()))


def effective_capabilities(account):
    return [item['key'] for item in CAPABILITIES if has_capability(account, item['key'])]


_BOOK_KEY = frozenset(('book_code', 'source_code', 'target_code', 'resume_code'))
_BOOK_LIST = frozenset(('codes', 'book_codes', 'source_codes', 'target_codes', 'request_book_codes', 'search_book_codes'))
_ASSET_KEY = frozenset(('asset_id', 'marketing_asset_id', 'relation_asset_id', 'source_asset_id'))
_ASSET_LIST = frozenset(('asset_ids', 'draft_asset_ids', 'cited_asset_ids', 'matched_source_passages'))
_ASSET_MAP = frozenset(('assets', 'asset_revisions', 'input_asset_revisions', 'draft_asset_revisions', 'source_labels'))
_ASSET_ID = re.compile(r'([A-Za-z0-9_-]{1,24}):(?:overview|summary|quote|theme|fact|marketing|relation|passage):')


def _codes(values, output):
    for value in values:
        if isinstance(value, str) and store.is_code(value):
            output.add(value)


def _assets(values, output):
    for value in values:
        if isinstance(value, str) and (match := _ASSET_ID.match(value)):
            output.add(match[1])


def referenced_books(value):
    """Find structured book references, including IDs in frozen source maps."""
    codes, pending = set(), [value]
    while pending:
        data = pending.pop()
        if isinstance(data, (list, tuple)):
            pending.extend(data)
        elif isinstance(data, dict):
            if 'book' in data:
                _codes([data.get('code')], codes)
            for key, item in data.items():
                if key in _BOOK_KEY:
                    _codes([item], codes)
                elif key in _BOOK_LIST and isinstance(item, (list, tuple)):
                    _codes(item, codes)
                elif key in _ASSET_KEY or key == 'id':
                    _assets([item], codes)
                elif key in _ASSET_LIST and isinstance(item, (list, tuple)):
                    _assets(item, codes)
                elif key in _ASSET_MAP and isinstance(item, dict):
                    _assets(item, codes)
                elif key == 'book_profile_revisions' and isinstance(item, dict):
                    _codes(item, codes)
                if isinstance(item, (list, tuple, dict)):
                    pending.append(item)
    return codes


def project_artifact_visible(access, account, artifact):
    if _admin(account):
        return True
    if not isinstance(artifact, dict):
        return False
    if artifact.get('capability') == 'recommend':
        snapshot = artifact.get('snapshot') or {}
        # Older global recommendation runs have totals for an unrecorded
        # search scope. A user can rerun them with today's scoped library.
        if 'search_book_codes' not in snapshot and not snapshot.get('book_codes'):
            return False
    codes = referenced_books(artifact)
    return not codes or codes.issubset(access.allowed_book_codes(account) or set())


def project_visible(access, account, project):
    if not project or project.get('kind') not in ('editorial', 'marketing'):
        return False
    visible = bool(
        has_capability(account, project['kind'] + '.view')
        and access.can_access_project(account, project.get('id'))
        and project_artifact_visible(access, account, project)
    )
    if not visible or _admin(account):
        return visible
    run_id = (project.get('draft_generation') or {}).get('run_id')
    if run_id and project.get('draft'):
        try:
            _check_artifact(access, account, project, run_id=run_id)
        except AccessDenied:
            return False
    return True


def _resource_error():
    return AccessDenied('内容不存在或超出当前账号的数据范围', 404)


def _require(account, *capabilities):
    if not any(has_capability(account, key) for key in capabilities):
        raise AccessDenied()


def _check_books(access, account, codes):
    if codes and not set(codes).issubset(access.allowed_book_codes(account) or set()):
        raise _resource_error()


def _check_book(access, account, code):
    if not isinstance(code, str) or not store.is_code(code) or not access.can_access_book(account, code):
        raise _resource_error()


def _query(query, key):
    values = query.get(key, ())
    if isinstance(values, str):
        return values
    if len(values) > 1:
        raise AccessDenied('同一个筛选项只能提供一次', 400)
    return values[0] if values else ''


_PROJECT = re.compile(
    r'/api/projects/(?P<project>prj-[a-f0-9]{16})'
    r'(?:(?P<simple>/name-checks|/revise-selection|/reuse)'
    r'|(?P<assist>/assist)(?:/(?P<run>assist-[a-f0-9]{16})(?P<download>/download)?)?'
    r'|/exports/(?P<export>export-[a-f0-9]{16}))?'
)
_JOB = re.compile(r'/api/jobs/(\d{8}-\d{6}-[a-f0-9]{6})')
_XHS_JOB = re.compile(r'/api/xhs-writing/jobs/([a-f0-9]{32})')
_PROJECT_COLLECTIONS = ('/api/projects', '/api/project-records')
_NO_SCOPE_GET = ('/api/version', '/api/clc/classes', '/api/health')
_ADMIN_GET = ('/api/xhs-writing/native', '/api/ops')
_ADMIN_POST = ('/api/xhs-writing/native/open',)
_SOURCE_WRITE = (
    '/api/marketing/source-review/verify', '/api/book/page-review', '/api/book/quality-review',
    '/api/book/column-review', '/api/book/structure-reminder',
)
_SOURCE_READ = ('/api/book/column-review', '/api/book/quality-review', '/api/book/page-review',
                '/api/marketing/source-review')
_ASSET_READ = ('/api/book/report', '/api/book/cards', '/api/book/card')
_ASSET_CONFIRM = (
    '/api/book/content-inventory/decision', '/api/marketing/flag', '/api/editor/flag',
    '/api/book/name-check', '/api/entity-review',
)
_BODY_BOOK_RULES = {
    **dict.fromkeys(_SOURCE_WRITE, 'assets.revise'),
    **dict.fromkeys(_ASSET_CONFIRM, 'assets.review'),
    '/api/book/page-review/table-preview': 'assets.revise',
    '/api/book/quality-review/recognize': 'assets.revise',
    '/api/marketing/export': 'assets.export',
    '/api/books/generate': 'assets.generate',
    '/api/books/tag': 'assets.generate',
    '/api/kg/rebuild': 'assets.generate',
    '/api/kg/request': 'apps.graph',
    '/api/books/delete': 'platform.trash',
    '/api/books/clc': 'books.manage',
    '/api/books/confirm': 'books.manage',
    '/api/books/meta': 'books.manage',
    '/api/books/retype': 'books.upload',
}
_GET_BOOK_RULES = {
    **dict.fromkeys(_ASSET_READ, ('assets.view',)),
    **dict.fromkeys(_SOURCE_READ, ('assets.revise',)),
    '/api/book/tags': ('books.text',),
    '/api/book/segment': ('books.text', 'assets.revise'),
    '/api/book/segments': ('books.text',),
    '/api/book/entity': ('books.text',),
    '/api/book/entities': ('books.text',),
    '/api/book/name-check': ('assets.review',),
    '/api/book/entity-review': ('assets.review',),
    '/api/book/source': ('books.original',),
    '/api/book/source-page': ('books.original',),
    '/api/book/content-inventory': ('assets.view',),
    '/api/editor': ('assets.review',),
    '/api/marketing/flags': ('apps.marketing', 'assets.view'),
    '/api/marketing/review-issues': ('assets.review',),
    '/api/kg': ('apps.graph',),
    '/api/kg/segment': ('books.text',),
    '/api/xhs-writing/book': ('apps.xhs',),
}

# Aggregate paths get enabled for ordinary users only when their handlers
# explicitly promise to apply the corresponding resource/capability filters.
_AGGREGATE_GET = {
    '/api/books': (), '/api/workspace/overview': (), '/api/review-queue': ('assets.review',),
    '/api/content-inventory/recent': ('assets.view',),
    '/api/editor/pending': ('assets.review',),
    '/api/entity-review/pending': ('assets.review',),
    '/api/content-assets': ('assets.view', 'apps.marketing'),
    '/api/assets': ('assets.view',),
    '/api/assets/todo': ('assets.view',),
    '/api/assets/fields': ('assets.view',),
    '/api/kg/books': ('apps.graph',),
    '/api/kg/view': ('apps.graph',),
    '/api/qa/status': ('apps.qa',),
    '/api/search': ('books.view', 'books.text', 'assets.view'),
    '/api/jobs': ('jobs.view',),
    '/api/archive': ('assets.view',),
    '/api/trash': ('platform.trash',),
}
_PROJECT_UPDATE_ACTIONS = frozenset((
    'save', 'reconcile_draft_refs', 'adopt_recommendation', 'adopt_topic_angle', 'confirm_collected_material',
    'add_asset', 'remove_asset', 'update_item', 'refresh_asset', 'apply_generation', 'review', 'export', 'feedback',
))


def _scoped(path, scoped_paths):
    if path not in scoped_paths:
        raise AccessDenied()


def _project_record(access, account, pid):
    import projects
    if not access.can_access_project(account, pid):
        raise _resource_error()
    try:
        project = projects._read(pid)
    except ValueError as err:
        raise _resource_error() from err
    if not project_visible(access, account, project):
        raise _resource_error()
    return project


def authorize_project_member_request(access, account, project_id):
    return _project_record(access, account, project_id)


def _check_artifact(access, account, project, *, run_id=None, export_id=None):
    if run_id:
        import project_assist
        try:
            artifact = project_assist._read(project['id'], run_id)
        except ValueError as err:
            raise _resource_error() from err
    else:
        import projects
        if not any(item.get('id') == export_id for item in project.get('exports', [])):
            raise _resource_error()
        artifact = store.read_json(os.path.join(projects.DIR, 'exports', export_id + '.json'), None)
        if not artifact or artifact.get('project_id') != project['id']:
            raise _resource_error()
    if not project_artifact_visible(access, account, artifact):
        raise _resource_error()


def _activate_project(access, account, method, match, body, scoped_paths):
    parts = match.groupdict()
    pid, simple, run_id, export_id = (parts[key] for key in ('project', 'simple', 'run', 'export'))
    assist, download = parts['assist'], parts['download']
    if method == 'POST' and (download or run_id or export_id or simple == '/name-checks'):
        raise AccessDenied()
    if method == 'GET' and simple and simple != '/name-checks':
        raise AccessDenied()
    if _admin(account):
        return
    project = _project_record(access, account, pid)
    kind = project['kind']
    if method == 'GET':
        if download or export_id:
            _require(account, kind + '.export')
        if run_id or export_id:
            _check_artifact(access, account, project, run_id=run_id, export_id=export_id)
        elif assist:
            _scoped('/api/projects/:id/assist', scoped_paths)
        return
    action = body.get('action') or 'save'
    if not assist and not simple and action not in _PROJECT_UPDATE_ACTIONS:
        raise AccessDenied('项目操作无效', 400)
    _require(account, kind + ('.export' if not assist and not simple and action == 'export' else '.edit'))
    if action == 'confirm_collected_material' or (action == 'adopt_recommendation' and body.get('confirm_content')):
        _require(account, 'assets.review')
    candidate = body.get('run_id') or body.get('recovery_run_id')
    if candidate:
        _check_artifact(access, account, project, run_id=candidate)
    if assist:
        _scoped('/api/projects/:id/assist', scoped_paths)
    _check_books(access, account, referenced_books(body))


def authorize(access, account, method, path, query, body=None, *, scoped_paths=()):
    """Reject undeclared business requests and enforce known resource scopes."""
    if not account or account.get('status', 'active') != 'active':
        raise AccessDenied('请先登录', 401)
    if account.get('must_change_password'):
        raise AccessDenied('请先修改临时密码')
    if method not in ('GET', 'POST'):
        raise AccessDenied()
    if body is None:
        body = {}
    if not isinstance(body, dict):
        raise AccessDenied('请求内容必须是 JSON 对象', 400)
    administrator = _admin(account)

    if path in _PROJECT_COLLECTIONS:
        if method == 'POST':
            if path != '/api/projects':
                raise AccessDenied()
            kind = body.get('kind') or 'editorial'
            if kind not in ('editorial', 'marketing'):
                raise AccessDenied('项目类型无效', 400)
            _require(account, kind + '.edit')
            if not administrator:
                _check_books(access, account, referenced_books(body))
        elif not administrator:
            kind = _query(query, 'kind')
            if kind and kind not in ('editorial', 'marketing'):
                raise AccessDenied('项目类型无效', 400)
            _require(account, *([kind + '.view'] if kind else ['editorial.view', 'marketing.view']))
            _scoped(path, scoped_paths)
        return
    if match := _PROJECT.fullmatch(path):
        _activate_project(access, account, method, match, body, scoped_paths)
        return

    if method == 'GET':
        if path in _NO_SCOPE_GET:
            return
        if path in _ADMIN_GET and administrator:
            return
        if path == '/api/book':
            if not administrator:
                _require(account, 'books.view', 'assets.view', 'apps.marketing')
                _check_book(access, account, _query(query, 'code'))
                _scoped(path, scoped_paths)
            return
        if path in _GET_BOOK_RULES:
            _require(account, *_GET_BOOK_RULES[path])
            if not administrator:
                _check_book(access, account, _query(query, 'code'))
                if path == '/api/marketing/source-review':
                    _check_books(access, account, referenced_books({'asset_id': _query(query, 'asset_id')}))
            return
        if path == '/api/content-assets/detail':
            asset_id = _query(query, 'id')
            if asset_id.split(':', 2)[1:2] == ['marketing']:
                _require(account, 'assets.view', 'apps.marketing')
            else:
                _require(account, 'assets.view')
            if not administrator:
                _check_book(access, account, asset_id.split(':', 1)[0])
            return
        if path in _AGGREGATE_GET:
            if administrator:
                return
            if capabilities := _AGGREGATE_GET[path]:
                _require(account, *capabilities)
            if path == '/api/content-assets' and not has_capability(account, 'assets.view') and _query(query, 'kind') != 'marketing':
                raise AccessDenied()
            if path == '/api/kg/view':
                codes = _query(query, 'codes')
                _check_books(access, account, codes.split(',') if codes else ())
            if path == '/api/search':
                requested = _query(query, 'scope')
                if requested in ('text', 'segments', 'tags'):
                    _require(account, 'books.text')
                elif requested in ('cards', 'assets'):
                    _require(account, 'assets.view')
            for key in ('code', 'book'):
                if code := _query(query, key):
                    _check_book(access, account, code)
            _scoped(path, scoped_paths)
            return
        if match := _JOB.fullmatch(path):
            if not administrator and not access.can_access_task(account, match[1]):
                raise _resource_error()
            return
        if match := _XHS_JOB.fullmatch(path):
            _require(account, 'apps.xhs')
            if not administrator and not access.can_access_task(account, match[1]):
                raise _resource_error()
            return
        if path == '/api/settings':
            _require(account, 'platform.settings')
            return

    if method == 'POST':
        if path in _ADMIN_POST and administrator:
            return
        if path in _BODY_BOOK_RULES:
            _require(account, _BODY_BOOK_RULES[path])
            if not administrator:
                _check_book(access, account, body.get('code'))
                _check_books(access, account, referenced_books(body))
            return
        if path == '/api/content-assets/review':
            _require(account, 'assets.review')
            if not administrator:
                _check_book(access, account, str(body.get('id') or '').split(':', 1)[0])
            return
        if path in ('/api/settings', '/api/settings/reset'):
            _require(account, 'platform.settings')
            return
        if path == '/api/trash/restore':
            _require(account, 'platform.trash')
            if not administrator:
                restored = next((item for item in store.list_trash() if item.get('id') == body.get('trash_id')), None)
                _check_book(access, account, (restored or {}).get('code'))
            return
        if path in ('/api/jobs/delete', '/api/jobs/retry', '/api/jobs/clear'):
            _require(account, 'jobs.manage')
            if not administrator:
                if path == '/api/jobs/clear':
                    _scoped(path, scoped_paths)
                elif not access.can_access_task(account, body.get('id')):
                    raise _resource_error()
            return
        if path in ('/api/upload', '/api/probe'):
            _require(account, 'books.upload')
            if path == '/api/upload' and not administrator:
                _scoped(path, scoped_paths)
                if body.get('token') and not access.can_access_task(account, 'probe:' + str(body['token'])):
                    raise _resource_error()
            return
        if path in ('/api/xhs-writing/materials', '/api/xhs-writing/jobs', '/api/xhs-writing/generate', '/api/xhs-writing/revise'):
            _require(account, 'apps.xhs')
            if not administrator:
                _check_books(access, account, referenced_books(body))
            return
        if path in ('/api/creator-match/works', '/api/creator-match/audiences'):
            _require(account, 'apps.creator.manage')
            return
        if path in ('/api/creator-match', '/api/creator-match/works/search'):
            _require(account, 'apps.creator')
            if not administrator:
                _check_books(access, account, referenced_books(body))
            return
        if path in ('/api/hotspot/fetch', '/api/hotspot/preview', '/api/hotspot/analyze', '/api/hotspot/match'):
            _require(account, 'apps.hotspot')
            if path in ('/api/hotspot/preview', '/api/hotspot/match') and not administrator:
                _scoped(path, scoped_paths)
            return
        if path == '/api/qa/ask':
            _require(account, 'apps.qa')
            if not administrator:
                _check_books(access, account, referenced_books(body))
                _scoped(path, scoped_paths)
            return
    raise AccessDenied()
