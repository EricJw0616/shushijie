# -*- coding: utf-8 -*-
"""第 1 期：出版信息抽取（19 项）。

设计原则（和标签规范一致）：
  1. 只抽原文明确写出的，不猜、不补、不跨段拼。
  2. 每个值都带证据（段号 + 原文片段）；没有证据就不落值。
  3. 在可读材料中没定位到的记 not_found；版权页页数字段只采用原书标注。
  4. 优先版权页；没有版权页再用书名页/封面/封底；最后才用出版社元数据导入。
  5. 大模型不在这条线里：出版信息是“抄”，不是“写”。

用法：
    python3 publication.py B58 B60
    python3 publication.py --all --library ../../app/data/library.json
    python3 publication.py B58 --print
"""
import io
import json
import os
import re
import sys
import unicodedata
from contextlib import closing
from decimal import Decimal

import paths as P

# 19 项：key -> (编号, 名称, 标签ID)
TAGS = {
    'book_title':        ('001', '书名', 'BT-71ccb069-a77e-45de-a4b4-3c2322eaf1a9'),
    'author':            ('002', '作者', 'BT-62ce941f-6d46-4a26-8696-618c71f14437'),
    'publisher':         ('003', '出版社', 'BT-11fb3350-eba7-4253-a7d5-5efbd14c2629'),
    'impression':        ('004', '印次', 'BT-3525ecdd-d79d-44a7-99eb-25bb5cb37a10'),
    'editor_in_charge':  ('005', '责任编辑', 'BT-a2f36062-578b-40e6-901a-0870a5328049'),
    'subtitle':          ('006', '副书名', 'BT-7756af62-fecd-4450-9237-fe48eda29805'),
    'cip_number':        ('007', 'CIP核字号', 'BT-06ef352d-72f6-46cf-94c5-965d62869bc0'),
    'translators':       ('008', '翻译相关人员', 'BT-e46bd50e-4e3c-4bf9-a2a3-ac4f8dd6b0d2'),
    'publication_date':  ('009', '出版时间', 'BT-12d035f3-47da-4b25-a385-f5eb662d059d'),
    'edition':           ('010', '版次', 'BT-1fceec86-f27c-4254-a328-824981c408de'),
    'binding':           ('011', '装帧形式', 'BT-ac0546a6-85cc-4f60-a846-1ee1a7cc75c3'),
    'book_format':       ('012', '开本', 'BT-2e11e387-92ea-4b77-bd20-4f27d5325b23'),
    'pages':             ('013', '页数', 'BT-a949d63a-c652-49c7-884a-398c2199f5ca'),
    'word_count':        ('014', '字数', 'BT-0b7898fd-c10c-4909-90e5-322b277988e4'),
    'price':             ('015', '定价', 'BT-c6ef9e8b-4f2e-48f3-8f37-00281e0cc05f'),
    'series':            ('016', '丛书名', 'BT-cbaf86d6-3715-4919-affc-6c7bdc429898'),
    'author_bio':        ('017', '作者简介', 'BT-af5034cd-64a4-44bf-aae6-acf37f277781'),
    'classification':    ('027', '分类信息', 'BT-PUBMETA-f9e3ea05-90ed-4831-9866-73b4ff95a3b6'),
    'isbn':              ('081', '书号', 'BT-SEED-ea709b09-b1fa-437f-b586-8c7e89ef9efe'),
}

PACK = {'id': 'publishing_dataset_foundation', 'version': '1.7.0', 'revision': 1}
PUBLICATION_RULE_VERSION = 'publication-v2'

# 版权页里常见的下一个字段名，用来截断取值
NEXT_LABEL = re.compile(
    r'责任校对|美术编辑|封面设计|装帧设计|插图|插页|出版发行|印\s*刷|开\s*本|印\s*张|'
    r'印\s*数|字\s*数|版\s*次|印\s*次|书\s*号|定\s*价|版权所有|出版人|地\s*址|'
    r'邮政编码|邮购电话|网\s*址|电子信箱|产品经理|责任编辑|媒介推广|出品人|'
    r'主\s*编|副\s*主\s*编|编\s*委|序\s*言|前\s*言|目\s*录'
)

BINDING_WORDS = re.compile(r'精装|平装|线装|胶装|骑马订|锁线精装|裸脊|活页')


def _rows(code):
    p = os.path.join(P.OUT, code, 'segments.jsonl')
    if not os.path.exists(p):
        return []
    with io.open(p, encoding='utf-8') as stream:
        return [json.loads(line) for line in stream if line.strip()]


def _book(code):
    p = os.path.join(P.OUT, code, 'book.json')
    if not os.path.exists(p):
        return {}
    with io.open(p, encoding='utf-8') as stream:
        return json.load(stream)


def _library(path):
    if not path or not os.path.exists(path):
        return {}
    with io.open(path, encoding='utf-8') as stream:
        d = json.load(stream)
    return d.get('books') or {}


def _ocr_fields(code):
    p = os.path.join(P.OUT, code, 'ocr', 'fields.json')
    if not os.path.exists(p):
        return {}
    try:
        with io.open(p, encoding='utf-8') as stream:
            return json.load(stream).get('fields') or {}
    except (OSError, ValueError):
        return {}


def _ocr_pub(code):
    p = os.path.join(P.OUT, code, 'ocr', 'publication.json')
    if not os.path.exists(p):
        return {}
    pub = {}
    try:
        with io.open(p, encoding='utf-8') as stream:
            pub = json.load(stream)
        if pub.get('rule_version') == PUBLICATION_RULE_VERSION:
            return pub
        from ocr import pubfields
        with io.open(os.path.join(os.path.dirname(p), 'pages.jsonl'), encoding='utf-8') as stream:
            return pubfields.extract(json.loads(line) for line in stream if line.strip())
    except (OSError, ValueError):
        return pub


def _apply_ocr(items, code):
    """OCR 版权页补洞：只补 not_found，不覆盖已有规则/导入值。"""
    pub = _ocr_pub(code)
    focused = pub.get('copyright_items') or {}
    for key, item in focused.items():
        if key in items and items[key]['status'] == 'not_found' and item['status'] != 'not_found':
            items[key] = item
    for key, meta in (pub.get('fields') or {}).items():
        if key in ('editor_in_charge', 'word_count', 'classification'):
            continue
        if key not in items or items[key].get('status') != 'not_found':
            continue
        v = meta.get('value')
        if v in (None, ''):
            continue
        ev = [{'page': meta.get('page'), 'quote': meta.get('quote') or str(v),
               'source': 'ocr'}]
        note = 'OCR 版权页识别（第 %s 页）' % meta.get('page')
        if key == 'author':
            val = {'raw': str(v), 'people': []}
            note += '；角色未拆'
        elif key == 'isbn':
            val = [{'type': 'ISBN-13' if len(re.sub(r'\D', '', str(v))) == 13 else '其他书号',
                    'value': str(v), 'valid': isbn13_ok(str(v))}]
        elif key == 'cip_number':
            val = {'number': str(v), 'raw': str(v)}
        elif key == 'book_format':
            val = split_format(str(v))
        elif key == 'price':
            val = {'raw': str(v), 'amount': float(re.sub(r'[^\d.]', '', str(v)) or 0),
                   'currency': 'CNY'}
        else:
            val = str(v)
        items[key] = _item(key, val, 'found', 'ocr', 0.8, ev, note)
    return pub.get('page') if pub.get('found') else None


def _cut(s):
    """截到下一个字段名之前。"""
    s = (s or '').strip(' ：:')
    m = NEXT_LABEL.search(s)
    if m:
        s = s[:m.start()]
    return s.strip(' ：:，,；;。')


def _ev(seg, quote):
    quote = (quote or '').strip()
    if seg.get('page'):
        compact = ''.join(quote.split())
        line = next((line for line in seg['文本'].splitlines() if compact in ''.join(line.split())), quote)
        return {'page': seg['page'], 'quote': line[:300], 'source': seg.get('source') or 'pdf_layout'}
    return {'seg': seg.get('id', ''), 'quote': quote[:300]}


_RUNNING_HEAD = re.compile(r'\d{1,4}\s*[▏|]')


def _find_import_evidence(rows, value):
    """书目库导入值 → 原文段 + 逐字引文。

    只认「能在这段文字里连续找到」的值；找不到返回空，不拿书眉/页码头冒充。
    带卷次括号的书名（如「（上册）」）先试全串，再试主书名。
    """
    if isinstance(value, dict):
        value = value.get('raw') or ''
    s = str(value or '').strip()
    if not s:
        return []
    cands = [s]
    m = re.match(r'^(.*?)[（(][^）)]*[）)]\s*$', s)
    if m and m.group(1).strip():
        cands.append(m.group(1).strip())
    for cand in cands:
        if len(cand) < 2:
            continue
        for r in rows:
            t = r.get('文本') or ''
            i = t.find(cand)
            if i < 0:
                continue
            ctx = t[max(0, i - 12):i + len(cand) + 12]
            if _RUNNING_HEAD.search(ctx):
                continue
            return [{'seg': r.get('id', ''), 'quote': cand}]
    return []


def _item(key, value=None, status='not_found', method='', confidence=None,
          evidence=None, note=''):
    no, name, tid = TAGS[key]
    return {
        'no': no, 'name': name, 'tag_id': tid, 'field': key,
        'value': value, 'status': status, 'method': method,
        'confidence': confidence, 'evidence': evidence or [], 'note': note,
    }


# ---------- 书号 ----------

def isbn13_ok(s):
    d = re.sub(r'\D', '', s or '')
    if len(d) != 13:
        return False
    total = sum((1 if i % 2 == 0 else 3) * int(c) for i, c in enumerate(d[:12]))
    return (10 - total % 10) % 10 == int(d[12])


def isbn10_ok(s):
    d = re.sub(r'[^0-9Xx]', '', s or '').upper()
    if len(d) != 10:
        return False
    total = 0
    for i, c in enumerate(d):
        v = 10 if c == 'X' else int(c)
        total += (10 - i) * v
    return total % 11 == 0


# ---------- 角色拆分 ----------

ROLE = re.compile(r'(副主编|主编|编著|著|编|译|绘)\s*$')
COUNTRY = re.compile(r'^[（(][^）)]{1,6}[）)]')


def _clean_name(n):
    n = (n or '').strip(' .．,，、；;')
    n = COUNTRY.sub('', n)
    n = re.sub(r'\s+', ' ', n).strip()
    return n


def _split_top(raw):
    """按顶层分隔符切分，括号里的点/逗号不切（外国人名 Exupery,S.）。"""
    parts, buf, depth = [], [], 0
    for ch in raw:
        if ch in '（(':
            depth += 1
        elif ch in '）)':
            depth = max(0, depth - 1)
        if depth == 0 and ch in '；;。':
            parts.append(''.join(buf)); buf = []
        elif depth == 0 and ch == '.':
            parts.append(''.join(buf)); buf = []
        else:
            buf.append(ch)
    if buf:
        parts.append(''.join(buf))
    return [p.strip() for p in parts if p.strip()]


def parse_roles(raw):
    """从“赵云旺，李世乾主编；齐春荣、康少膑副主编”拆出 [{name, role}]。"""
    raw = re.sub(r'\s+', ' ', raw or '').strip()
    out = []
    for part in _split_top(raw):
        part = part.strip()
        if not part:
            continue
        m = ROLE.search(part)
        if not m:
            continue
        role = m.group(1)
        names = part[:m.start()].strip(' ，,、')
        # 外国人名带括号/逗号时整体保留；中文名按逗号顿号拆
        chunks = [names] if re.search(r'[A-Za-z]', names) else re.split(r'[，,、]', names)
        for c in chunks:
            n = _clean_name(c)
            if len(re.sub(r'[^\u4e00-\u9fa5A-Za-z]', '', n)) < 2:
                continue
            if n and all(x['name'] != n for x in out):
                out.append({'name': n, 'role': role})
    return out


def _author_value(people):
    if not people:
        return ''
    return '、'.join('%s（%s）' % (p['name'], p['role']) for p in people)


# ---------- 版权页 ----------

_CIP_HEADING = re.compile(r'图\s*书\s*在\s*版\s*编\s*目|C[ \t]*I[ \t]*P[)）]?\s*数据(?!\s*核\s*字)', re.I)
_CIP_VERIFICATION = re.compile(r'C[ \t]*I[ \t]*P\s*数据\s*核\s*字', re.I)
_CLASS_LABEL = re.compile(r'(?:中\s*图\s*(?:法\s*)?|中国图书馆分类法\s*)分\s*类\s*号[：: \t]*')
_CLASS_VALUE = re.compile(
    r'[A-ZＡ-Ｚ]{1,3}[0-9０-９]{1,4}(?:[.．][ \t]*[0-9０-９]+)*(?:[-－=＝][0-9０-９]+)*'
    r'(?=$|[\s,，。;；/、①-⑳一-龥])'
)
_CLASS_SECTION = re.compile(r'(?:Ⅳ|I[ \t]*V)\s*[.．、:]\s*[①-⑳]?\s*')
_CLASS_PRIMARY_LINE = re.compile(r'(?m)^[^\S\r\n]*(?:Ⅰ|I)[ \t]*[.．][ \t]*')
_CLASS_ENUM = re.compile(r'[ \t]*[②-⑳][ \t]*')
_EDITOR = re.compile(r'责\s*任\s*编\s*辑')
_EDITOR_NAME = re.compile(r'[\u3400-\u9fff]{1,6}(?:[·・][\u3400-\u9fff]{1,5})*')
_WORD_LABEL = re.compile(r'字\s*数')
_WORD_VALUE = re.compile(
    r'(?P<number>[0-9０-９]{1,3}(?:[ ,，\t\u00a0\u2000-\u200a\u3000]+[0-9０-９]{3}){1,4}'
    r'|[0-9０-９]{1,15})(?P<fraction>[.．][0-9０-９]{1,5})?'
    r'(?:[^\S\r\n]*(?P<unit>[千仟万萬](?:[^\S\r\n]*字)?|字))?(?![0-9０-９.．])'
)


def _trusted(seg):
    return seg and not any(seg.get(key) for key in
                           ('source_issue', 'source_layout_suspect', 'source_structure_suspect'))


def find_cip(rows):
    """Use a catalog segment only when it contains corroborating imprint evidence."""
    candidates = []
    for row in rows:
        text = row.get('文本') or ''
        role = row.get('source_role') or row.get('source_kind')
        if not _trusted(row) or role in ('body', 'caption', 'table', 'toc'):
            continue
        heading = _CIP_HEADING.search(text)
        verification = _CIP_VERIFICATION.search(text)
        strong_id = verification and re.match(
            r'\s*(?:第\s*)?[（(]?\s*[12]\d{3}[)）]?\s*第?\s*[A-Za-z0-9]+\s*号',
            text[verification.end():])
        if strong_id or (heading and (any(isbn13_ok(raw) or isbn10_ok(raw) for raw in _ISBN.findall(text))
                                     or re.search(r'[/／][^\n]{2,90}\.\s*-{1,2}', text[heading.end():]))):
            candidates.append(row)
    return candidates[0] if len(candidates) == 1 else None


def _classification_matches(text):
    """Read section IV within CIP, or an explicitly labeled library classification."""
    heading = _CIP_HEADING.search(text)
    verification = _CIP_VERIFICATION.search(text)
    markers = list(_CLASS_LABEL.finditer(text))
    if heading or verification:
        first = heading.start() if heading else max(0, verification.start() - 500)
        last = verification.start() if verification else min(len(text), first + 1200)
        sections = list(_CLASS_SECTION.finditer(text, first, last))
        if sections:
            markers.extend(sections)
        else:
            # Some valid CIP layouts have a standalone section I containing only the class code.
            for marker in _CLASS_PRIMARY_LINE.finditer(text, first, last):
                match = _CLASS_VALUE.match(text, marker.end())
                line_end = text.find('\n', marker.end())
                if match and not text[match.end():line_end if line_end >= 0 else last].strip():
                    markers.append(marker)
    found = []
    for marker in markers:
        quote_start, start = marker.start(), marker.end()
        while match := _CLASS_VALUE.match(text, start):
            code = unicodedata.normalize('NFKC', ''.join(match[0].split()))
            found.append((code, text[quote_start:match.end()]))
            enumeration = _CLASS_ENUM.match(text, match.end())
            if not enumeration:
                break
            quote_start, start = enumeration.start(), enumeration.end()
    return found


def _label_values(text, label, structured=False):
    """Yield the value-bearing part of a label line, or its immediate continuation."""
    for marker in label.finditer(text):
        before_label = text[text.rfind('\n', 0, marker.start()) + 1:marker.start()].strip()
        if structured and before_label and not _EXTRA_END.search(before_label):
            continue
        end_of_line = text.find('\n', marker.end())
        if end_of_line < 0:
            end_of_line = len(text)
        value_start = marker.end()
        after_label = text[value_start:end_of_line]
        tail = after_label.lstrip(' :：\t\u3000｜|')
        can_continue = label is not _EDITOR or ':' in after_label or '：' in after_label
        if not tail and can_continue and end_of_line < len(text):
            value_start = end_of_line + 1
            end_of_line = text.find('\n', value_start)
            if end_of_line < 0:
                end_of_line = len(text)
            tail = text[value_start:end_of_line].lstrip(' \t\u3000')
        value_start = end_of_line - len(tail)
        yield marker.start(), value_start, tail


def _editors(text, structured):
    matches = []
    for start, value_start, tail in _label_values(text, _EDITOR, structured):
        boundary = _EXTRA_END.search(tail)
        raw = (tail[:boundary.start()] if boundary else tail).strip(' \t\u3000，,；;。|｜')
        names = [''.join(name.split()) for name in re.split(r'[、，,；;]', raw)]
        if not names or not all(_EDITOR_NAME.fullmatch(name) and 2 <= len(name) <= 12 for name in names):
            continue
        if sum(map(len, names)) > 32:
            continue
        matches.append(('、'.join(names), text[start:value_start + len(raw)]))
    return matches


def _word_counts(text, structured):
    matches = []
    units = {'千': 1000, '仟': 1000, '万': 10000, '萬': 10000, '字': 1}
    for start, value_start, tail in _label_values(text, _WORD_LABEL, structured):
        match = _WORD_VALUE.match(tail)
        if not match:
            continue
        remainder = tail[match.end():].strip()
        if remainder and remainder[0] not in '，,；;。|｜（(' and not _EXTRA_END.match(remainder):
            continue
        raw = match[0]
        number = unicodedata.normalize('NFKC', match['number'])
        digits = re.sub(r'[^0-9]', '', number)
        fraction = unicodedata.normalize('NFKC', match['fraction'] or '')
        unit = ''.join((match['unit'] or '').split())
        multiplier = units.get(unit[:1]) or (1 if number != digits else None)
        amount = Decimal(digits + fraction) * multiplier if multiplier else None
        count = int(amount) if amount is not None and amount == int(amount) else None
        matches.append(({'raw': raw, 'normalized': count, 'unit': unit}, text[start:value_start + len(raw)]))
    return matches


def copyright_fields(text, *, structured=False):
    """Only values with literal, page-local proof from the copyright text."""
    return {'editor_in_charge': _editors(text, structured), 'word_count': _word_counts(text, structured),
            'classification': _classification_matches(text)}


def _unique_matches(matches):
    distinct = {}
    for value, quote in matches:
        identity = value.get('normalized') if isinstance(value, dict) else value
        if identity is None:
            identity = value['raw']
        distinct.setdefault(identity, (value, quote))
    return list(distinct.values())


def copyright_items(seg, method='rule'):
    """Apply the same manuscript field validation to native and OCR copyright pages."""
    items = {}
    fields = copyright_fields(seg['文本'], structured=bool(seg.get('page'))) if _trusted(seg) else {}
    source_name = '版权页OCR' if method == 'ocr' else '版权页'

    def evidence(quote):
        if method == 'ocr':
            return {'page': seg['page'], 'quote': quote, 'source': 'ocr'}
        return _ev(seg, quote)

    for key in ('editor_in_charge', 'word_count'):
        matches = _unique_matches(fields.get(key, []))
        if len(matches) == 1:
            value, quote = matches[0]
            known = key != 'word_count' or value['normalized'] is not None
            confidence = 0.8 if method == 'ocr' else 0.95 if key == 'editor_in_charge' else 0.9
            items[key] = _item(key, value, 'found' if known else 'needs_review', method,
                               confidence, [evidence(quote)],
                               '' if known else '现有证据未能确认换算单位，保留版面数字')
        elif matches:
            note = '同一版权页识别出多个不同的' + TAGS[key][1]
            items[key] = _item(key, status='needs_review', method=method,
                               evidence=[evidence(quote) for _, quote in matches], note=note)
        else:
            items[key] = _item(key)

    classifications = _unique_matches(fields.get('classification', []))
    if classifications:
        import clc
        values = []
        for code, quote in classifications:
            prefix = re.match(r'[A-Z]+', code)[0]
            name = clc.NAME.get(prefix, '') or clc.NAME.get(prefix[:1], '')
            values.append({'system': '中图法', 'version': '', 'code': code, 'name': name,
                           'source': source_name, 'note': '类目名仅到一级' if name and len(code) > 2 else ''})
        items['classification'] = _item('classification', values, 'found', method,
                                        0.8 if method == 'ocr' else 0.95,
                                        [evidence(quote) for _, quote in classifications])
    else:
        items['classification'] = _item('classification')
    return items


def printed_classification(item):
    """Return the legacy book-level classification from grounded publication metadata."""
    if (item or {}).get('status') != 'found' or not item.get('evidence'):
        return None
    first = next(iter(item.get('value') or []), {})
    code = first.get('code') or ''
    if not _CLASS_VALUE.fullmatch(code):
        return None
    import clc
    prefix = code[0]
    if prefix not in clc.NAME:
        return None
    return {'代码': prefix, '名称': clc.NAME[prefix], '细分号': code,
            '依据': ['版权页 CIP：%s' % code], '来源': first.get('source') or '版权页', '置信': ''}


_ISBN = re.compile(r'ISBN[\s:：]*([0-9][0-9\- \t\u3000\u2000-\u200a]{8,20}[0-9Xx])', re.I)
_EXTRA_FIELDS = {
    'proofreader': r'责任\s*校对',
    'art_design': r'美术\s*编辑|责任\s*美编|封面\s*设计|装帧\s*设计',
    'printing_company': r'制版\s*印\s*刷|印\s*刷(?:\s*(?:装\s*订|厂|单位))?|承印(?:厂|单位)|印制单位',
    'print_sheets': r'印\s*张',
}
_EXTRA_MARKER = re.compile('|'.join('(?P<%s>%s)' % pair for pair in _EXTRA_FIELDS.items()))
_EXTRA_END = re.compile('|'.join(_EXTRA_FIELDS.values()) + '|策划编辑|文字编辑|责任印务|图文制作|'
                        r'排\s*版|出版发行|经销|发行|标准书号|ISBN|' + NEXT_LABEL.pattern)
_EXTRA_CREDIT = re.compile(r'[\u3400-\u9fff·][\u3400-\u9fff·\s、，,]{0,26}[\u3400-\u9fff·]')
_PRINTING_COMPANY = re.compile(r'[\u3400-\u9fffA-Za-z0-9·（）()&\-—\s]{2,64}?'
                               r'(?:有限责任公司|股份有限公司|有限公司|公司|印刷厂|印刷中心|印务中心)')
_PRINT_SHEETS = re.compile(r'[0-9０-９]+(?:[.．][0-9０-９]+)?')


def _extra_publication(seg):
    """Read explicit credits without joining lines, source segments or pages."""
    values = {key: [] for key in _EXTRA_FIELDS}
    if seg and (seg.get('id') or seg.get('page')) and not any(seg.get(k) for k in (
            'source_issue', 'source_layout_suspect', 'source_structure_suspect')):
        for line in seg['文本'].splitlines():
            for field in _EXTRA_MARKER.finditer(line):
                key = field.lastgroup
                tail = line[field.end():]
                # A word inside a company name or «第 1 次印刷» is not a press credit.
                if ((seg.get('page') and field.start() and not re.match(r'[\s；;｜|]', line[field.start() - 1])) or
                        (key == 'printing_company' and not re.match(r'[\s:：]', tail))):
                    continue
                tail = re.sub(r'^[\s:：]+', '', tail)
                if key == 'printing_company':
                    company = _PRINTING_COMPANY.match(tail)
                    if not company or (remainder := tail[company.end():].strip()) and not _EXTRA_END.match(remainder):
                        continue
                    value = company[0]
                else:
                    end = _EXTRA_END.search(tail)
                    value = (tail[:end.start()] if end else tail).rstrip().rstrip('，,；;。').rstrip()
                    if not (_PRINT_SHEETS if key == 'print_sheets' else _EXTRA_CREDIT).fullmatch(value):
                        continue
                quote = line[field.start():line.index(value, field.end()) + len(value)]
                evidence = dict(_ev(seg, quote), quote=quote)
                credit = {'role': field[0], 'value': value} if key == 'art_design' else value
                if not any(existing == credit for existing, _ in values[key]):
                    values[key].append((credit, evidence))
    items = {}
    for key, matches in values.items():
        status, value = 'not_found', None
        if matches:
            status = 'found'
            if key == 'art_design':
                value = [credit for credit, _ in matches]
            elif len(matches) == 1:
                value = matches[0][0]
            else:
                status = 'needs_review'
        items[key] = {'field': key, 'value': value, 'status': status,
                      'method': 'rule' if matches else '', 'evidence': [ev for _, ev in matches]}
    return items


def _native_copyright_text(source_pdf, number):
    if not source_pdf:
        return ''
    try:
        import pypdfium2 as pdfium
        from pdf_column_verify import PDFIUM_LOCK
        with PDFIUM_LOCK, closing(pdfium.PdfDocument(source_pdf)) as document:
            if not 1 <= number <= len(document):
                return ''
            with closing(document[number - 1]) as page, closing(page.get_textpage()) as text_page:
                return text_page.get_text_range().replace('\r\n', '\n').strip()
    except (OSError, RuntimeError, ValueError, ImportError):
        return ''


def _copyright_score(seg):
    fields = parse_cip(seg)
    verified = sum(bool(fields.get(key)) for key in ('isbn_raw', 'edition', 'impression', 'format_raw', 'price_raw',
                                                      'publisher', 'people', 'cip_number', 'series'))
    return verified + sum(item['status'] == 'found'
                          for item in (*copyright_items(seg).values(), *_extra_publication(seg).values()))


def _copyright_layout(code, title, source_pdf=None):
    """Find a native copyright page for this edition, even without a CIP header."""
    from pages import classify_pages, load_layout, page_lines

    def title_key(value):
        return re.sub(r'[\W_]+', '', value or '').casefold()

    if not title_key(title):
        return None
    try:
        layout, _ = load_layout(code)
    except (ValueError, OSError):
        return None
    if not layout:
        return None
    structure = classify_pages(layout, title)
    spans = [span for role in structure['roles'] if role['role'] == 'copyright' for span in role['spans']]
    selected = []
    title_id = title_key(title)
    for page in layout:
        if not any(span['from'] <= page['page'] <= span['to'] for span in spans):
            continue
        lines = [line['t'].strip() for line in page_lines(page) if line.get('k') in ('body', 'heading')]
        body = '\n'.join(lines)
        if title_id not in title_key(body):
            continue
        isbns = {re.sub(r'[^\dXx]', '', match) for match in _ISBN.findall(body)}
        if isbns and (len(isbns) != 1 or not any(isbn13_ok(isbn) or isbn10_ok(isbn) for isbn in isbns)):
            continue
        rooted_catalog = find_cip([{'文本': body}])
        if not (rooted_catalog or isbns and (_EDITOR.search(body) or re.search(r'出版\s*发行|版\s*次', body))):
            continue
        archived = {'文本': body, 'page': page['page'],
                    'source_layout_suspect': bool(page.get('layout_review') or page.get('ocr') or
                                                  page.get('column_order') == 'unresolved')}
        literal = _native_copyright_text(source_pdf, page['page'])
        native_isbns = {re.sub(r'[^\dXx]', '', match) for match in _ISBN.findall(literal)
                        if isbn13_ok(match) or isbn10_ok(match)}
        if literal and title_id in title_key(literal) and (native_isbns == isbns if isbns else find_cip([{'文本': literal}])):
            native = {'文本': literal, 'page': page['page'], 'source': 'pdf_native'}
            if not _trusted(archived) or _copyright_score(native) > _copyright_score(archived):
                archived = native
        selected.append(archived)
    return selected[0] if len(selected) == 1 else None


def copyright_source(code, rows, title, source_pdf=None):
    native = _copyright_layout(code, title, source_pdf)
    return native if _trusted(native) else find_cip(rows)


def parse_cip(seg):
    t = (seg.get('文本') or '').replace('\u3000', ' ')
    # A verification footer can follow the catalog record. Only a heading starts it.
    heading = _CIP_HEADING.search(t)
    bibliography = t[heading.start():] if heading else t
    out = {'_seg': seg}

    m = re.search(r'(?:C[ \t]*I[ \t]*P[)）]?\s*数据|数据)\s*([^/／]{2,80}?)\s*[/／]', bibliography, re.I)
    if not m:
        m = re.search(r'图书在版编目[^数]{0,24}数据\s*([^/／]{2,80}?)\s*[/／]', bibliography)
    if m:
        out['title'] = _cut(m.group(1))

    m = re.search(r'[/／]\s*(.{2,160}?)\s*(?:[.．]\s*-{1,2}|--)', bibliography, re.S)
    if m:
        out['author_quote'] = m.group(1).strip()
        out['author_raw'] = re.sub(r'(?<=[一-龥])[^\S\r\n]*\n[^\S\r\n]*(?=[一-龥])', '', out['author_quote'])
        out['author_raw'] = ' '.join(out['author_raw'].split())
        out['people'] = parse_roles(out['author_raw'])

    m = re.search(r'(?:\.\s*-{1,2}|\.--)\s*([\u4e00-\u9fa5]{2,8})\s*[：:]', bibliography)
    if m:
        out['publisher_city'] = m.group(1)

    m = re.search(r'[：:]\s*([\u4e00-\u9fa5]{2,20}出版社)', bibliography)
    if not m:
        m = re.search(r'([\u4e00-\u9fa5]{2,20}出版社)', t)
    if m:
        out['publisher'] = m.group(1)

    m = re.search(r'([12]\d{3})\s*[年.]\s*(\d{1,2})', t)
    if m:
        out['date'] = '%s年%s月' % (m.group(1), m.group(2))
        out['date_quote'] = m.group(0)

    m = _ISBN.search(t)
    if m:
        out['isbn_raw'] = m.group(1).strip()

    m = re.search(r'核\s*字\s*((?:[（(]\s*[12]\d{3}\s*[）)]\s*)?第?\s*[0-9][A-Za-z0-9]{3,20}\s*号)', t)
    if m:
        out['cip_raw'] = m.group(0)
        out['cip_number'] = ''.join(m.group(1).split())

    m = re.search(r'开\s*本\s*([^\n]{0,45})', t)
    if m:
        out['format_raw'] = _cut(m.group(1))

    m = re.search(r'定\s*价\s*([\d.]+\s*元?)', t)
    if m:
        out['price_raw'] = m.group(1).strip()

    m = re.search(r'(\d{4})\s*年\s*(\d{1,2})\s*月\s*第\s*(\d+)\s*版', t)
    if m:
        out['edition_date'] = '%s年%s月' % (m.group(1), m.group(2))
        out['edition_quote'] = m.group(0)
        out['edition'] = '第%s版' % m.group(3)

    m = re.search(r'第\s*(\d+)\s*次印刷', t)
    if m:
        out['impression'] = '第%s次印刷' % m.group(1)

    m = re.search(r'(\d{1,4})\s*页', t)
    if m:
        out['pages'] = m.group(1) + '页'

    m = BINDING_WORDS.search(t)
    if m:
        out['binding'] = m.group(0)

    m = re.search(r'([\u4e00-\u9fa5A-Za-z0-9·\-—]{2,24}(?:丛书|文库|书系))', t)
    if m:
        out['series'] = m.group(1)

    return out


# ---------- 书名页/封面/封底 ----------

def parse_front(rows):
    """没有版权页时，从正文前几段找作者署名、作者简介。

    只在有明确“主编：/编著：”标签时采信；没有标签不猜（避免把书名末字并进人名）。
    出版社不从这里取：封面文字常粘连，交给书目库导入更稳。
    """
    out = {}
    front = [r for r in rows if str(r.get('篇序')) == '0'][:10] or rows[:10]
    for r in front:
        t = (r.get('文本') or '').replace('\u3000', ' ')
        if 'people' not in out:
            ppl = []
            for m in re.finditer(r'(副\s*主\s*编|主\s*编|编\s*著)\s*[：:]\s*([^\n]{2,40}?)'
                                 r'(?=副\s*主\s*编|主\s*编|编\s*著|编\s*委|序\s*言|前\s*言|目\s*录|$)', t):
                role = re.sub(r'\s+', '', m.group(1))
                val = m.group(2)
                for n in re.split(r'[、，,\s]+', val):
                    n = _clean_name(n)
                    if len(n) >= 2 and all(x['name'] != n for x in ppl):
                        ppl.append({'name': n, 'role': role})
            if ppl:
                out['people'] = ppl
                out['author_seg'] = r
                first = re.search(r'(副\s*主\s*编|主\s*编|编\s*著)\s*[：:]', t)
                last = None
                for mm in re.finditer(r'(副\s*主\s*编|主\s*编|编\s*著)\s*[：:]\s*([^\n]{2,40}?)'
                                      r'(?=副\s*主\s*编|主\s*编|编\s*著|编\s*委|序\s*言|前\s*言|目\s*录|$)', t):
                    last = mm
                if first and last:
                    out['author_quote'] = t[first.start():last.end()]
    for r in rows:
        t = (r.get('文本') or '').replace('\u3000', ' ')
        m = re.search(r'作者简介|作者介绍|作者小传', t)
        if m:
            body = t[m.end():]
            body = re.split(r'前\s*言|目\s*录|序\s*言|第[一二三四五六七八九十]+章', body)[0]
            body = body.strip(' ：:，,。.')
            if len(body) >= 40:
                out['author_bio'] = body[:1200]
                out['author_bio_seg'] = r
            break
    return out


# ---------- 开本 ----------

def split_format(raw):
    raw = (raw or '').strip()
    if not raw:
        return []
    out = []
    size = re.search(r'(\d{2,4}\s*(?:毫米|mm)?\s*[×xX*]\s*\d{2,4}\s*(?:毫米|mm))', raw, re.I)
    if size:
        out.append({'type': '尺寸标注', 'value': re.sub(r'\s+', '', size.group(1))})
    fmt = re.search(r'(\d+\s*/\s*\d+|\d{1,2}\s*开)', raw)
    if fmt:
        out.append({'type': '开数', 'value': re.sub(r'\s+', '', fmt.group(1))})
    if not out:
        out.append({'type': '原文', 'value': raw})
    return out


# ---------- 主流程 ----------

def build(code, library=None, *, source_pdf=None):
    rows = _rows(code)
    book = _book(code)
    lib = (library or {}).get(code) or {}
    cip = copyright_source(code, rows, book.get('book') or lib.get('book'), source_pdf)
    c = parse_cip(cip) if cip else {}
    if cip and cip.get('page'):
        if not find_cip([cip]):
            # Without a CIP heading, use explicitly labeled fields.
            allowed = ('isbn_raw', 'format_raw', 'price_raw', 'edition_date', 'edition_quote',
                       'edition', 'impression')
            c = {key: c[key] for key in allowed if key in c}
        published = re.search(r'(?m)^出版(?:发行|单位|社)\s*[：:]?\s*([^\n]{2,32}?出版社)', cip['文本'])
        if published:
            c.setdefault('publisher', published.group(1).strip())
    f = parse_front(rows) if rows else {}

    items = copyright_items(cip)

    # 001 书名
    cip_title = c.get('title') or ''
    bad_title = (len(cip_title) > 30 or '()' in cip_title or '（）' in cip_title
                 or '著' in cip_title or '绘' in cip_title)
    if cip_title and not bad_title:
        items['book_title'] = _item('book_title', cip_title, 'found', 'rule', 0.98,
                                    [_ev(cip, cip_title)])
    elif lib.get('book'):
        ev = _find_import_evidence(rows, lib['book'])
        note = '书目库导入' + ('' if ev else '；原文文字层未找到可连续定位的书名')
        if ev and lib['book'] != (ev[0].get('quote') or '') and ('（' in lib['book'] or '(' in lib['book']):
            note += '；书名锚到原文主书名，括号内卷次不在文字层'
        items['book_title'] = _item('book_title', lib['book'], 'found', 'import', 0.9,
                                    ev, note)
    else:
        items['book_title'] = _item('book_title')

    # 002 作者
    people = c.get('people') or f.get('people') or []
    if people:
        items['author'] = _item('author', {'raw': c.get('author_raw') or _author_value(people),
                                           'people': people},
                                'found', 'rule', 0.92 if c.get('people') else 0.85,
                                [_ev(cip if c.get('people') else f.get('author_seg'),
                                     c.get('author_quote') or c.get('author_raw') or f.get('author_quote') or _author_value(people))],
                                '' if c.get('people') else '作者取自书名页/封面署名，建议复核')
    elif lib.get('author'):
        ev = _find_import_evidence(rows, lib['author'])
        items['author'] = _item('author', {'raw': lib['author'], 'people': []},
                                'found', 'import', 0.7, ev,
                                '书目库导入，未拆角色' + ('' if ev else '；原文未找到可定位署名'))
    else:
        items['author'] = _item('author')

    # 003 出版社
    cip_pub = c.get('publisher') or ''
    lib_pub = lib.get('publisher') or ''
    if cip_pub and lib_pub and cip_pub in lib_pub and len(lib_pub) > len(cip_pub):
        ev = _find_import_evidence(rows, lib_pub)
        note = '版权页出版社名被截断，采用书目库全称'
        if ev:
            note += '；原文可定位到全称'
        else:
            ev = [_ev(cip, cip_pub)]
            note += '；原文证据只到前缀'
        items['publisher'] = _item('publisher', lib_pub, 'found', 'import', 0.9, ev, note)
    elif cip_pub:
        items['publisher'] = _item('publisher', cip_pub, 'found', 'rule', 0.97,
                                   [_ev(cip, cip_pub)])
    elif lib.get('publisher'):
        ev = _find_import_evidence(rows, lib['publisher'])
        items['publisher'] = _item('publisher', lib['publisher'], 'found', 'import', 0.8,
                                   ev, '书目库导入' + ('' if ev else '；原文未找到可定位出版社名'))
    else:
        items['publisher'] = _item('publisher')

    # 004 印次
    if c.get('impression'):
        items['impression'] = _item('impression', c['impression'], 'found', 'rule', 0.97,
                                    [_ev(cip, c['impression'])])
    else:
        items['impression'] = _item('impression')

    # 006 副书名
    title = c.get('title') or ''
    m = re.match(r'^(.{2,40}?)\s*[：:—]{1,2}\s*(.{2,40})$', title)
    if m:
        items['subtitle'] = _item('subtitle', {'main': m.group(1).strip(), 'sub': m.group(2).strip()},
                                  'needs_review', 'rule', 0.6, [_ev(cip, title)],
                                  '按标题分隔符切分，需人工确认')
    else:
        items['subtitle'] = _item('subtitle')

    # 007 CIP 核字号
    if c.get('cip_number'):
        items['cip_number'] = _item('cip_number', {'number': c['cip_number'], 'raw': c.get('cip_raw')},
                                    'found', 'rule', 0.98, [_ev(cip, c.get('cip_raw') or c['cip_number'])])
    else:
        items['cip_number'] = _item('cip_number')

    # 008 翻译相关人员
    trans = [p for p in people if '译' in p['role']]
    if trans:
        items['translators'] = _item('translators', trans, 'found', 'rule', 0.9,
                                     [_ev(cip if c.get('people') else f.get('author_seg'),
                                          c.get('author_quote') or c.get('author_raw') or _author_value(people))])
    else:
        items['translators'] = _item('translators')

    # 009 出版时间
    date = c.get('edition_date') or c.get('date')
    if date:
        items['publication_date'] = _item('publication_date', date, 'found', 'rule', 0.93,
                                          [_ev(cip, c.get('edition_quote') or c.get('date_quote') or date)])
    else:
        items['publication_date'] = _item('publication_date')

    # 010 版次
    if c.get('edition'):
        items['edition'] = _item('edition', c['edition'], 'found', 'rule', 0.97,
                                 [_ev(cip, c['edition'])])
    else:
        items['edition'] = _item('edition')

    # 011 装帧形式
    if c.get('binding'):
        items['binding'] = _item('binding', c['binding'], 'found', 'rule', 0.9,
                                 [_ev(cip, c['binding'])])
    else:
        items['binding'] = _item('binding')

    # 012 开本
    if c.get('format_raw'):
        vals = split_format(c['format_raw'])
        items['book_format'] = _item('book_format', vals, 'found', 'rule',
                                     0.9 if len(vals) > 1 else 0.75,
                                     [_ev(cip, c['format_raw'])],
                                     '' if len(vals) > 1 else '只识别到一类，未推算另一类')
    else:
        items['book_format'] = _item('book_format')

    # 013 页数（绝不用 PDF 页数）
    if c.get('pages'):
        items['pages'] = _item('pages', c['pages'], 'found', 'rule', 0.9,
                               [_ev(cip, c['pages'])])
    else:
        items['pages'] = _item('pages', note='在已读版权页未定位到印刷页数' if cip else '尚未定位到可读的版权页')

    # 015 定价
    if c.get('price_raw'):
        amount = re.search(r'[\d.]+', c['price_raw'])
        items['price'] = _item('price',
                               {'raw': c['price_raw'], 'amount': float(amount.group(0)) if amount else None,
                                'currency': 'CNY'},
                               'found', 'rule', 0.95, [_ev(cip, c['price_raw'])])
    else:
        items['price'] = _item('price')

    # 016 丛书名
    if c.get('series'):
        items['series'] = _item('series', c['series'], 'found', 'rule', 0.8,
                                [_ev(cip, c['series'])])
    else:
        items['series'] = _item('series')

    # 017 作者简介
    if f.get('author_bio'):
        items['author_bio'] = _item('author_bio', f['author_bio'], 'found', 'rule', 0.85,
                                    [_ev(f['author_bio_seg'], f['author_bio'][:120])],
                                    '抽取现成简介，未改写')
    else:
        items['author_bio'] = _item('author_bio')

    item = items['classification']
    if item['status'] == 'not_found' and (suggestion := book.get('CLC') or {}).get('代码'):
        code_ = suggestion.get('细分号') or suggestion.get('代码') or ''
        label = suggestion.get('名称') or ''
        item['note'] = f'现有证据未能确认原书分类号。档案类别：{code_} {label}'.strip()

    # 081 书号
    ids = []
    if c.get('isbn_raw'):
        raw = c['isbn_raw']
        digits = re.sub(r'[^\dXx]', '', raw)
        kind = 'ISBN-13' if len(digits) == 13 else ('ISBN-10' if len(digits) == 10 else '其他书号')
        valid = isbn13_ok(raw) if len(digits) == 13 else (isbn10_ok(raw) if len(digits) == 10 else None)
        ids.append({'type': kind, 'value': raw, 'valid': valid})
    if ids:
        items['isbn'] = _item('isbn', ids, 'found' if ids[0]['valid'] else 'needs_review', 'rule',
                              0.98 if ids[0]['valid'] else 0.6, [_ev(cip, c['isbn_raw'])],
                              '' if ids[0]['valid'] else '校验位不通过，需人工核对')
    else:
        items['isbn'] = _item('isbn')

    # OCR 补洞：原生文字层没有书名时，用封面/书名页 OCR + 书目库交叉校验
    ocr_title = (_ocr_fields(code).get('book_title') or {})
    if (ocr_title.get('value') and ocr_title.get('status') in ('A', 'B')
            and not (items['book_title'].get('evidence'))):
        status = 'found' if ocr_title['status'] == 'A' else 'needs_review'
        items['book_title'] = _item('book_title', ocr_title['value'], status, 'ocr',
                                    ocr_title.get('confidence'),
                                    ocr_title.get('evidence') or [],
                                    ocr_title.get('note') or 'OCR 封面识别')

    ocr_page = _apply_ocr(items, code)
    if ocr_page and not cip and items['pages']['status'] == 'not_found':
        items['pages']['note'] = '在已读版权页未定位到印刷页数'

    stats = {'found': 0, 'not_found': 0, 'needs_review': 0, 'not_applicable': 0}
    for it in items.values():
        stats[it['status']] = stats.get(it['status'], 0) + 1

    rec = {
        'code': code,
        'book': book.get('book') or lib.get('book') or '',
        'pack': PACK,
        'rule_version': PUBLICATION_RULE_VERSION,
        'generated_at': __import__('datetime').datetime.now().isoformat(timespec='seconds'),
        'source': {'format': lib.get('source_format', ''),
                   'pages': lib.get('source_pages'),
                   'cip_seg': (cip or {}).get('id', ''),
                   'cip_page': (cip or {}).get('page'),
                   'ocr_cip_page': ocr_page},
        'items': {key: items[key] for key in TAGS},
        'extra_items': _extra_publication(cip),
        'stats': stats,
    }
    return rec


def write(rec):
    d = os.path.join(P.OUT, rec['code'])
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, 'publication.json')
    tmp = p + '.tmp'
    with io.open(tmp, 'w', encoding='utf-8') as fp:
        json.dump(rec, fp, ensure_ascii=False, indent=1)
    os.replace(tmp, p)
    return p


def main(argv):
    lib_path = ''
    show = False
    codes = []
    i = 1
    while i < len(argv):
        a = argv[i]
        if a == '--all':
            codes = sorted([d for d in os.listdir(P.OUT)
                            if os.path.isdir(os.path.join(P.OUT, d)) and re.match(r'^[A-Z][A-Z0-9]{0,3}$', d)])
        elif a == '--library':
            i += 1
            lib_path = argv[i]
        elif a == '--print':
            show = True
        elif a.startswith('-'):
            print('unknown option', a)
            return 2
        else:
            codes.append(a)
        i += 1
    if not codes:
        print(__doc__)
        return 2
    lib = _library(lib_path)
    for code in codes:
        rec = build(code, lib)
        path = write(rec)
        s = rec['stats']
        print('%s %-28s found=%2d not_found=%2d review=%d -> %s'
              % (code, rec['book'][:26], s['found'], s['not_found'], s['needs_review'], path))
        if show:
            print(json.dumps(rec, ensure_ascii=False, indent=1))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
