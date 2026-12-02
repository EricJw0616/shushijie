"""Read the stored outputs for one book, using the same evidence wherever a result appears."""
import os
from collections import Counter, defaultdict

import assets_service
import engine_bridge as E
import inventory_decisions
import label_coverage
import store


_TAG_GROUPS = {'L4': '内容标签', 'L7': '议题标签', 'L6': '论断线索', 'L3': '参考书型',
               'L2': '语言特点', 'L1': '篇章结构', 'L0': '原文质量', 'L5': '可用索引'}
_CARD_LABEL = {kind: label for label, kinds in E.CD.CARD_KINDS.items() for kind in kinds}
_ASSET_CHECK = {'quote': '金句', 'theme': '议题', 'summary': '章节摘要'}
_MARKETING_CHECK = {'summary': '内容简介', 'audience': '读者对象', 'scenarios': '场景'}
_NO_RECORDS = {'not_found': '已检查，书中没有找到可列出的内容。', 'not_applicable': '这本书不适用。',
               'not_run': '这本书尚无本项整理记录。', 'blocked': '本次整理未完成，可在解析记录中查看。',
               'unsupported': '目前没有这项的单独结果。', 'review': '目前没有可逐条核对的内容。'}


def _value(value):
    if value is None:
        return ''
    if isinstance(value, list):
        return '、'.join(filter(None, (_value(v) for v in value)))
    if isinstance(value, dict):
        if value.get('raw'):
            return _value(value['raw'])
        return ' · '.join(_value(v) for v in value.values() if v not in (None, '', [], {}) and not isinstance(v, bool))
    return str(value).strip()


def tag_key(layer, tag):
    identity = [layer, tag.get('类'), tag.get('标签'), tag.get('锚点')]
    return 'tag:' + assets_service.digest(identity)


def _usable(segment):
    return bool(segment and segment.get('文本') and not any(segment.get(k) for k in (
        'source_layout_suspect', 'source_structure_suspect', 'source_issue'))
        and segment.get('source_ocr_status') in (None, '', 'body'))


def _tag_origin(tag):
    return {'实测': '系统检查', '抽取': '原文提取', '判断': '系统建议'}.get(tag.get('来源'), tag.get('来源') or '')


def _asset_link(asset):
    return {'asset_id': asset['id'], 'asset_status': asset['status'],
            'asset_blocked': bool(asset.get('needs_structure_review') or asset.get('stale') or not asset.get('evidence_valid')),
            'reminder_ignored': bool(asset.get('reminder_ignored')), 'reminder_reason': asset.get('reminder_reason') or ''}


def _matches(quote, segment):
    compact = ''.join((quote or '').split())
    return bool(compact and compact in ''.join((segment.get('文本') or '').split()))


class BookInventory:
    def __init__(self, code, detail, assets):
        self.code = code
        self.detail = detail
        self.assets = assets
        self.segs = store.source_index(code)
        self.saved = inventory_decisions.read(code)
        self.by_label = defaultdict(list)
        self.candidates = defaultdict(list)
        self.tags = {}
        self.indexes = defaultdict(list)
        self.same_candidate = {}
        self.card_entries = {}
        self.theme_assets = {}
        self.reading_entries = {}
        self.reading_status = {}
        self.fact_assets = {a['legacy_id']: a for a in assets if a['kind'] == 'fact' and a.get('legacy_id')}
        self.folder = os.path.join(E.OUT, code)

    def segment(self, anchor):
        index, _ = store.resolve_anchor(self.code, anchor, self.segs)
        return self.segs[0][index] if index is not None else {}

    def entry(self, title, text='', anchor='', quote='', origin='', reason='', page=None):
        segment = self.segment(anchor)
        return {'title': _value(title), 'text': _value(text), 'anchor': segment.get('id') or '',
                'page': segment.get('source_page') or page, 'chapter': segment.get('篇') or '',
                'quote': _value(quote), 'origin': origin, 'reason': reason}

    def decision(self, key, row, item, can_confirm=True):
        seg = self.segment(item['anchor'])
        evidence = [row, seg.get('id'), seg.get('文本'), seg.get('source_page'), item['page']]
        for proof in (item.get('evidence') or [])[1:]:
            alternate = self.segment(proof['anchor'])
            evidence.append([alternate.get('id'), alternate.get('文本'), alternate.get('source_page')])
        return inventory_decisions.bind(self.code, key, evidence, self.saved, can_confirm and _usable(seg))

    def add_assets(self):
        for asset in self.assets:
            kind = asset['kind']
            key = _ASSET_CHECK.get(kind) or _MARKETING_CHECK.get(asset.get('marketing_key'))
            if not key:
                continue
            ev = next(iter(asset.get('evidence') or []), {})
            item = self.entry(asset['title'], asset['text'], ev.get('anchor'), ev.get('quote'),
                              asset['origin'], asset.get('quality_note') or asset.get('explanation') or '')
            item.update(_asset_link(asset))
            self.by_label[key].append(item)
            if kind == 'theme':
                self.theme_assets[(item['title'], item['anchor'])] = item

    def add_cards(self):
        for card in store.read_jsonl(os.path.join(self.folder, 'cards.jsonl')):
            if store._is_dup_card(card):
                continue
            kind = card.get('类型') or ''
            label = card.get('抽取项') or _CARD_LABEL.get(kind) or kind
            fields = card.get('字段') or {}
            title = next((fields[k] for k in ('词条', '中名', '人物', '姓名', '篇名', '回目', '书名', '规则', '概念')
                          if fields.get(k)), next(iter(fields.values()), label))
            text = '\n'.join(f'{key}　{_value(val)}' for key, val in fields.items() if val not in (None, '', [], {}))
            item = self.entry(title, text, card.get('锚点'), card.get('原文'), '原文提取',
                              card.get('限制') or card.get('精度说明') or card.get('依据') or '')
            asset = self.fact_assets.get(card.get('id'))
            if asset:
                item.update(_asset_link(asset))
            segment = self.segment(card.get('锚点'))
            automatic = inventory_decisions.auto_verified_card(self.code, card, segment)
            if automatic:
                item['source_auto_verified'] = True
            if card.get('id'):
                self.card_entries[card['id']] = item
            if kind.endswith('候选') and store._card_kind(kind) != '索引' and card.get('id'):
                if not automatic or 'card:' + card['id'] in self.saved:
                    item['decision'] = inventory_decisions.card_decision(self.code, card, segment, self.saved)
                    if not item['decision']['can_confirm']:
                        item['reason'] = inventory_decisions.card_problem(self.code, card, segment)
                        item['source_blocked'] = True
                self.candidates[label].append(item)
                self.same_candidate[(item['title'], item['anchor'], item['quote'])] = item
            elif card.get('锚点') and not _usable(segment):
                item['source_blocked'] = True
            self.by_label[label].append(item)

    def add_tags(self):
        reading = []
        for layer, name in _TAG_GROUPS.items():
            group = []
            for tag in (self.detail.get('tags') or {}).get(layer) or []:
                item = self.entry(tag.get('标签'), tag.get('值'), tag.get('seg_id') or tag.get('锚点'),
                                  tag.get('原文'), _tag_origin(tag), tag.get('验证') or '', tag.get('source_page'))
                related = self.card_entries.get(tag.get('卡片')) if layer == 'L4' else None
                if related is None and layer == 'L4':
                    related = self.same_candidate.get((item['title'], item['anchor'], item['quote']))
                if related is None and layer == 'L7':
                    if tag.get('类') in label_coverage.READING_KEYS:
                        related = self.reading_entries.get((tag.get('类'), item['title'], item['anchor']))
                        if related is None:
                            continue
                    else:
                        related = self.theme_assets.get((item['title'], item['anchor']))
                if (related or {}).get('source_blocked'):
                    continue
                if related:
                    item.update((k, related[k]) for k in ('asset_id', 'asset_status', 'asset_blocked', 'reminder_ignored',
                                                          'reminder_reason', 'decision', 'source_auto_verified',
                                                          'source_blocked', 'evidence') if k in related)
                    if related.get('evidence'):
                        item['reason'] = related['reason']
                    if related.get('asset_blocked') or (related.get('decision') and not related['decision']['can_confirm']):
                        item['reason'] = related['reason']
                elif tag.get('状态') == '待核对' or layer in ('L6', 'L7'):
                    source = self.segment(item['anchor'])
                    problem = inventory_decisions.card_problem(self.code, {'原文': item['quote']}, source)
                    template = layer == 'L7' and ('今用' in (tag.get('性质') or '') or (tag.get('类') or '').startswith('T0'))
                    if template:
                        item['origin'] = '关键词匹配'
                        item['reason'] = '这是一条关键词匹配线索。需要其他原文佐证，才能把它当作本书主题。'
                    item['decision'] = self.decision(tag_key(layer, tag), tag, item, not problem and not template)
                    if not template and not item['decision']['can_confirm']:
                        item['reason'] = problem or '这项判断缺少可核实的完整原文，请先核对出处。'
                target = reading if layer == 'L7' and tag.get('类') in label_coverage.READING_KEYS else group
                target.append(item)
            self.tags[name] = group
        if reading:
            self.tags['核心概念与关键事实'] = reading

    def add_names(self):
        classes = {c: k for k, vals in label_coverage._ENTITY_KEYS.items() for c in vals}
        classes['person'] = '人物'
        known_people = {item['title'] for item in self.by_label['人物']}
        cat_names = dict(store.ENTITY_CATS)
        for name in store.get_entities(self.code, limit=None)['items']:
            label = classes.get(name['cat'])
            item = self.entry(name['name'], f"书中记录 {name['count']} 次", name['seg'], origin='名称索引',
                              reason='需要引用这个名称时，可到原文查看上下文。')
            self.indexes[cat_names.get(name['cat'], name['cat'])].append(item)
            if not label or (label == '人物' and name['name'] in known_people):
                continue
            self.by_label[label].append(item)
            if label == '人物':
                known_people.add(name['name'])
        for row in store.read_jsonl(os.path.join(self.folder, 'people.jsonl')):
            name = row.get('人物')
            if name and name not in known_people:
                item = self.entry(name, f"书中记录 {row.get('频次', 0)} 次", row.get('首现'), origin='人物索引',
                                  reason='这是原文中的人物线索，使用时请核对姓名。')
                self.by_label['人物'].append(item)
                known_people.add(name)

    def add_publication(self):
        pub = label_coverage.publication_values(self.detail)
        for label, key in label_coverage._PUBLICATION_KEYS.items():
            row = pub.get(key) or {}
            if row.get('value') in (None, '', [], {}):
                continue
            ev = next(iter(row.get('evidence') or []), {})
            method = row.get('method')
            origin = '入库时填写' if method == 'import' else '出版信息'
            reason = row.get('note') or '可对照书名页或版权页核对。'
            item = self.entry(row['value'], '', ev.get('seg'), ev.get('quote'), origin, reason, ev.get('page'))
            if method == 'import' or row.get('status') == 'needs_review' or '复核' in reason or '核对' in (row.get('note') or ''):
                item['decision'] = self.decision('publication:' + key, row, item,
                                                  _matches(item['quote'], self.segment(item['anchor'])))
                if not item['decision']['can_confirm']:
                    item['reason'] = '当前记录缺少可核对的原文出处。可先保留入库信息，等取得版权页后再核对。'
            self.by_label[label].append(item)
        cip = self.detail.get('cip') or {}
        for label in ('出版地', '印张', '语种'):
            if cip.get(label) and not self.by_label[label]:
                self.by_label[label].append(self.entry(cip[label], anchor=cip.get('_seg'), origin='版权页'))

    def add_deep(self):
        from taglib import contextual_evidence

        for label, (key, title_key) in label_coverage.READING_KEYS.items():
            values, status = label_coverage.reading_values(self.detail, key, source_lookup=self.segment)
            self.reading_status[label] = (len(values), status)
            for row in values:
                if not isinstance(row, dict):
                    self.by_label[label].append(self.entry(row, origin='内容归纳', reason='这项历史记录没有保存出处。'))
                    continue
                contextual = key == 'concepts' and row.get('basis') == 'contextual'
                proofs = contextual_evidence(row, self.segment) if contextual else []
                if contextual and not proofs:
                    continue
                ev = next(iter(proofs or row.get('evidence') or []), {})
                title = row.get(title_key) or row.get('value') or label
                text = ' · '.join(_value(row[k]) for k in ('definition', 'value', 'unit', 'condition', 'time', 'why_core') if row.get(k))
                reason = '书中多处论述' if contextual else '建议对照原文，核实含义、适用条件和数字。'
                item = self.entry(title, text, ev.get('seg') or ev.get('anchor'), ev.get('quote'),
                                  origin='内容归纳', reason=reason)
                extras = []
                for proof in proofs:
                    source = self.segment(proof['seg'])
                    extras.append({'anchor': proof['seg'], 'quote': proof['quote'], 'page': source.get('source_page'),
                                   'chapter': source.get('篇') or ''})
                if extras:
                    item['evidence'] = extras
                decision_key = 'reading:' + assets_service.digest([key, title, ev.get('seg') or ev.get('anchor')])
                segment = self.segment(item['anchor'])
                problem = inventory_decisions.card_problem(self.code, {'原文': item['quote']}, segment)
                item['decision'] = self.decision(decision_key, row, item, not problem)
                if problem:
                    item.update(source_blocked=True, reason=problem)
                self.by_label[label].append(item)
                self.reading_entries[(label, item['title'], item['anchor'])] = item

    def checks(self):
        groups = []
        for group in self.detail['tag_coverage']['groups']:
            items = []
            for check in group['items']:
                records = self.by_label[check['label']]
                count = len(records) or check['count']
                status, note = check['status'], check.get('note') or ''
                if check['label'] in self.reading_status:
                    count, status = self.reading_status[check['label']]
                if records and status in ('not_run', 'not_found', 'unsupported', 'not_applicable'):
                    status, note = 'available', '按这本书已保存的记录列出。'
                if not records and count:
                    note = f'历史记录登记了 {count} 条，目前缺少可展开的明细。'
                    status = 'blocked'
                elif not records:
                    note = note or _NO_RECORDS.get(status, '这项记录未保留明细。')
                    if status == 'review':
                        note = '这项没有可逐条核对的结果。' + note
                        status = 'blocked'
                if records and status != 'blocked':
                    current = [r.get('decision') for r in records]
                    states = Counter()
                    for record, decision in zip(records, current):
                        state = (decision or {}).get('state') or record.get('asset_status')
                        if record.get('reminder_ignored'):
                            state = 'ignored'
                        states[{'approved': 'confirmed'}.get(state, state)] += 1
                    if all(r.get('source_auto_verified') for r in records) and not any(d and d['state'] == 'open' for d in current):
                        status = 'available'
                    elif all(state in ('confirmed', 'ignored', 'rejected') for state in states):
                        actions = {'confirmed': '已确认', 'ignored': '已忽略提醒', 'rejected': '已停用'}
                        note = '，'.join(f'{name} {states[k]} 条' for k, name in actions.items() if states[k]) + '。'
                        status = 'available'
                    elif any(d and d['state'] == 'open' for d in current):
                        status = 'review'
                    elif status == 'review' and check['label'] != '引书' and not any(
                            d or r.get('asset_id') for d, r in zip(current, records)):
                        status, note = 'available', '可在使用时查看原文。'
                    blocked = sum(bool((r.get('asset_blocked') or r.get('source_blocked'))
                                       and not r.get('reminder_ignored') and r.get('asset_status') != 'rejected') for r in records)
                    if blocked:
                        note = f'有 {blocked} 条需先核对原文。展开可查看原因和出处。'
                        if blocked == len(records):
                            status = 'blocked'
                items.append({**check, 'status': status, 'count': count, 'note': note, 'records': records})
            groups.append({'name': group['name'], 'items': items})
        return groups

    def result(self, view='all'):
        if view not in ('all', 'materials', 'tags', 'checks'):
            raise ValueError('请选择本书材料、标签或解析检查。')
        self.add_assets()
        self.add_cards()
        result = {'code': self.code, 'book': self.detail['row']['book'], 'has_pdf': bool(store.original_pdf(self.code)),
                  'asset_counts': dict(Counter(a['kind'] for a in self.assets if a['status'] != 'rejected'))}
        if view in ('materials', 'all'):
            result['locations'] = {s['id']: {'chapter': s.get('篇') or '', 'page': s.get('source_page')}
                                   for s in self.segs[0] if s.get('id')}
            result['candidates'] = [{'name': k, 'items': v} for k, v in self.candidates.items()]
        if view in ('tags', 'checks', 'all'):
            self.add_names()
            self.add_deep()
        if view in ('tags', 'all'):
            self.add_tags()
            result['indexes'] = [{'name': k, 'items': v} for k, v in self.indexes.items()]
            result['tags'] = [{'name': k, 'items': v} for k, v in self.tags.items()]
        if view in ('checks', 'all'):
            self.add_publication()
            result['checks'] = self.checks()
        return result


def check_summary(code, detail):
    groups = BookInventory(code, detail, assets_service.all_assets(code)).result('checks')['checks']
    summary = [{'name': group['name'],
                'items': [{k: v for k, v in item.items() if k != 'records'} for item in group['items']]}
               for group in groups]
    counts = Counter(item['status'] for group in summary for item in group['items'])
    return {'groups': summary, 'counts': dict(counts), 'total': sum(counts.values())}


def for_book(code, view='all'):
    detail = store.get_book_detail(code, detailed_coverage=False)
    if not detail:
        return None
    return BookInventory(code, detail, assets_service.all_assets(code)).result(view)


def find_decision(code, key):
    view = {'tag': 'tags', 'card': 'materials', 'publication': 'checks', 'reading': 'checks'}.get(key.partition(':')[0])
    if not view:
        return None
    result = for_book(code, view)
    if not result:
        return None
    for group in result.get('tags', []) + result.get('candidates', []):
        for item in group['items']:
            if item.get('decision', {}).get('key') == key:
                return item['decision']
    for group in result.get('checks', []):
        for check in group['items']:
            for row in check['records']:
                if row.get('decision', {}).get('key') == key:
                    return row['decision']
    return None


def recent(*, book_codes=None):
    books = store.library_rows(**({'book_codes': book_codes} if book_codes is not None else {}))
    rows = sorted(books, key=lambda r: (r.get('added_at') or '', r['code']), reverse=True)[:6]
    reviews = assets_service._reviews()
    return [{'code': r['code'], 'book': r['book'], 'updated_at': r.get('added_at') or '',
             'tag_count': r['tags'], 'asset_counts': dict(Counter(a['kind'] for a in assets_service._build_book(r)
                 if assets_service._apply_review(a, reviews)['status'] != 'rejected'))}
            for r in rows]


def library_counts(code):
    record = store.get_record(code) if store.is_code(code) else None
    if not record:
        return None
    folder = os.path.join(E.OUT, code)

    def saved(name):
        return store.read_json(os.path.join(folder, name + '.json'), {}) or {}

    from publication_results import read_results
    publication, page_roles = read_results(code, record, E.book_json(code) or {}, out=E.OUT,
                                          source_pdf=store.original_pdf(code))
    pub = publication.get('items') or {}
    roles = page_roles.get('roles') or []
    deep = saved('deep').get('items') or {}
    names = store.get_entities(code, limit=1)['counts']
    marketing = saved('marketing').get('items') or {}
    return {'pub': sum(v.get('value') not in (None, '', [], {}) and v.get('status') in ('found', 'needs_review')
                       for v in pub.values()),
            'page': sum(r.get('status') == 'found' for r in roles),
            'publication_state': publication.get('read_state') or '',
            'page_roles_state': page_roles.get('read_state') or '',
            'ent': sum(names.values()), 'entc': names,
            'fact': len((deep.get('facts') or {}).get('value') or []),
            'quote': len(saved('understanding').get('quotes') or []),
            'mk': sum(bool(v.get('value')) for v in marketing.values())}
