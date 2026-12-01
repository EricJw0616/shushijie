"""Extract relation candidates whose direction is stated in book text."""

from collections import defaultdict
import re

import kg_institution


_HAN = r'\u3400-\u9fff'
_BOUNDARY = r'(?:^|[，。；：！？、\n])\s*'
_TRANSITION = r'(?:(?:随后|接着|同时|其中|此外|同年|当年|例如|比如)[，,]?\s*)?'
_NAME = re.compile(rf'[{_HAN}][{_HAN}·]{{1,25}}')
_ISSUES = ('source_structure_suspect', 'source_layout_suspect', 'source_issue')
_OUTSIDE_TEXT = {'front_matter', 'cover', 'copyright', 'toc', 'caption', 'table', 'header', 'refe'}
_OUTSIDE_CHAPTER = re.compile(r'^(?:前置|目录|版权页|出版说明|导读)(?:$|[：:\s])')
_ENTITY_TYPES = {
    'person': '人物', 'org': '机构', 'city': '地区', 'country': '地区',
    'district': '地区', 'province': '地区', 'region': '地区',
    'nature': '地区', 'landmark': '地区', 'concept': '概念',
}
_QUOTED = r'[“「](?P<name>[^”」“「《》\s，。；：！？]{2,24})[”」]'
_PROGRAM_SUFFIX = r'试点示范区|先行示范区|试点示范城市|试点区|行动计划|工作机制|管理模式|改革|工程|计划|试点|项目|制度|行动'
_PROGRAM_TYPE = {
    '工程': '工程', '项目': '工程', '试点': '案例', '试点区': '案例',
    '试点示范区': '案例', '先行示范区': '案例', '试点示范城市': '案例',
    '工作机制': '概念', '管理模式': '案例',
}
_PROGRAM = re.compile(
    r'\s*(?P<verb>率先启动|率先实施|率先开展|正式启动|提出实施|提议实施|决定实施|'
    r'开始实施|启动|实施|开展|推出|推行|出台|获批|建立|完善)'
    + _QUOTED + rf'(?P<suffix>{_PROGRAM_SUFFIX})?'
)
_PROGRAM_ROLE = re.compile(r'\s*以' + _QUOTED + r'为(?:总)?抓手[，,]?\s*'
                           r'(?P<verb>推进|推动|开展)(?P<action>[^，。；：！？]{4,32})(?=[，。；！？]|$)')
_ACTION_VEHICLE = re.compile(r'\s*(?:积极|着力|大力|持续)?(?:推进|推动|开展)(?:市域|全市|全县|本地)?'
                             r'[“「][^”」\s，。！？]{2,18}[”」][\u3400-\u9fff]{2,8}[，,]以'
                             + _QUOTED + r'为(?:总)?抓手(?=[，。；！？]|$)')
_PROMOTED = re.compile(_QUOTED + r'(?P<suffix>管理模式|工作机制|做法|经验)由')
_PROMOTION = re.compile(r'向全国推广|在全省推广|在全国推广')
_NAMED_AUTHORITY = re.compile(rf'[{_HAN}]{{2,12}}?(?:人民政府|委员会|管理局|行政局|农业局|部)(?=向全国推广|在全省推广|在全国推广)')
_PERSON_ACTION = re.compile(r'\s*(?P<verb>邀请|推荐|辅导|指导|培养|拜访|会见|接见|探望)')
_PERSON_PLACE = re.compile(r'\s*(?P<verb>实地考察|赴|到|考察)了?')
_PLACE_ACTION = re.compile(r'(?P<verb>实地考察|开展调查|进行调查|开展社会调查|开展调研|参加考察)')
_PERSON_NAME = re.compile(rf'\s*[，,]?\s*(?P<rel>原名|本名)(?P<name>[{_HAN}·]{{2,6}})(?=[，。；：！？、\n]|$)')
_STUDY = re.compile(r'(?P<rel>就读于|毕业于|留学于|入读|考入)')
_CAREER = re.compile(r'(?P<rel>被任命为|先后担任|曾担任|担任|出任|任职于|任教于)了?')
_ROLE = re.compile(r'(?P<unit>理学院|物理系|化学系|数学系|工程学院|研究院)?(?:的)?(?P<rank>首任)?'
                   r'(?P<role>副校长|副院长|副教授|副所长|总工程师|秘书长|校长|院长|教授|所长|馆长|社长|主任|主席)')
_CONFERENCE_ROLE = re.compile(r'(?:了)?(?P<unit>(?:大会|会议|代表大会|代表会议)主席团)(?P<title>副主席|主席)(?=[，。；！？]|$)')
_ROLE_END = re.compile(r'(?:[，。；：！？、\n]|时|后|期间|前|工作|任教|学习|毕业|就读|$)')
_WORK_ACTION = re.compile(r'(?:还|亲自|曾|曾经|先后|并)?(?P<verb>撰写|编写|合著|译著|翻译|创作)了?'
                          r'(?P<descriptor>[^《》\s，。；：！？\n]{0,20})《(?P<work>[^《》，。；：！？\n]{2,24})》')
_WORK_TRANSITION = re.compile(r'(?:还|曾|曾经)在[^，。；]{2,20}开设了?[^，。；]{2,20}专业，'
                              r'(?:亲自)?讲授[^，。；]{2,16}[，,]')
_CREATE_ORG = re.compile(r'\s*(?P<verb>发起成立|共同创办|牵头组建|创办|成立|组建)了?')
_DEFINITION = re.compile(_BOUNDARY + rf'所谓[“「]?(?P<term>[{_HAN}]{{2,9}})[”」]?[，,]?'
                         r'(?:指的是|就是指|就是|是指|其实是)(?P<definition>[^，。；：！？《》\n]{5,27})(?=[，。；：！？]|$)')
_HEAD_SOURCE = re.compile(_BOUNDARY + _TRANSITION)
_LOCAL_ACTOR = re.compile(
    rf'(?P<actor>[{_HAN}]{{2,9}}?(?:自治州|自治区|自治县|开发区|街道|省|市|县|镇|村))'
    r'(?=率先|正式|提出|提议|决定|开始|启动|实施|开展|推出|推行|出台|获批|建立|完善|积极|着力|大力|持续|以)'
)
_PLACE_ACTION_END = re.compile(r'[，。；：！？\n]|$')
_WORK_ORIGIN = re.compile(
    _BOUNDARY + r'(?:又)?因为(?P<reason>[^，。；：！？《》\n]{4,28})[，,]'
    r'(?:写|作)了?《(?P<work>[^《》，。；：！？\n]{2,24})》(?P<part>第[一二三四五六七八九十]+篇)?'
)
_WORK_MOTIVATION = re.compile(_BOUNDARY + r'《(?P<work>[^《》，。；：！？\n]{2,24})》[，,]?是'
                                        r'(?P<reason>(?:有感于|为)[^，。；：！？《》\n]{4,26})而作')
_PREFACE = re.compile(r'(?:自序|前言|序言|序|后记|跋|写作说明|创作谈)$')
_FRAME = re.compile(
    r'本(?:模块|节|章)针对(?P<audience>\d{1,2}\s*[～~—–-]\s*\d{1,2}岁[\u3400-\u9fff]{2,8})'
    r'的[^，。；：！？]{2,18}[，,](?:系统|专门)?构建(?P<frame>[^，。；：！？]{4,26}(?:评估|评价)框架)'
)
_DIMENSIONS = re.compile(
    r'本(?:模块|节|章)从(?P<list>[^，。；：！？]{8,65}?)(?P<count>[三四五六七八九])个(?:核心|主要)?维度'
    r'(?:展开(?:详细说明)?|进行|评估|考查|组成|构建)'
)
_COUNTS = dict(zip('三四五六七八九', range(3, 10)))
_DIMENSION = re.compile(rf'[{_HAN}]{{2,10}}')
_MODULE_HEADING = re.compile(r'模块\s*\d{1,2}\s*$')
_TRAINING_LINK = re.compile(
    r'(?:模块\s*\d{1,2}\s*)?(?P<title>[\u3400-\u9fffA-Za-z0-9（） ]{4,27})'
    r'本模块(?:聚焦于?|旨在)[^。；！？]{8,175}[。；]'
    r'(?:先系统解析|先系统阐述)[^。；！？]{7,155}?[，,]再以比赛为导向设计'
    r'(?P<exercise>[^，。；！？\n]{4,35}训练)(?=[，。；！？]|$)'
)
_TERM_CONTEXT = r'理论|秩序|制度|机制|体系|模式|原则|范式|方法|框架'
_INVALID_LABEL_START = re.compile(r'^(?:在|向|对|把|为|由|该|本|某|各|上级|下级|一个|一种|相关|有关|等)')
_NEGATION = re.compile(r'(?:未曾|没有|并未|并非|不能|不是|不要|尚未|不再|并不|不得|否认|取消|停止|暂缓)')
_HYPOTHETICAL = re.compile(r'(?:如果|假如|假设|要是|倘若|譬如说|例如说|设想|有人猜测|有人声称|据传|传闻|谣传)')
_SENTENCE_BOUNDARY = re.compile(r'[。；！？\n]')
_GENERIC_ACTORS = {'党委', '省委', '市委', '县委', '政府', '省政府', '市政府', '县政府', '中央', '大学', '公司', '学院', '学校'}
_MEMOIR = re.compile(r'回忆录|口述史')
_QUOTATION_SIGNAL = re.compile(r'全文如下[：:]|(?:引文|原文|来信|通知|电报)(?:中)?写道[：:]|(?:据|见)《[^》]{2,24}》')


def source_is_eligible(segment):
    """Return whether the extractor may use a segment as evidence."""
    text = segment.get('文本')
    chapter = segment.get('篇') or ''
    return (isinstance(text, str) and bool(text.strip()) and bool(segment.get('id')) and len(text) <= 4000
            and not _OUTSIDE_CHAPTER.match(chapter)
            and segment.get('source_kind') not in _OUTSIDE_TEXT
            and segment.get('source_ocr_status') in (None, '', 'body')
            and not any(segment.get(key) for key in _ISSUES))


def _hints(segments, entities, cards):
    by_anchor = {row['id']: row for row in segments if source_is_eligible(row)}
    local = defaultdict(dict)
    people = set()
    for row in entities or ():
        name, anchor = row.get('name'), row.get('seg')
        kind = _ENTITY_TYPES.get(row.get('cat'))
        text = by_anchor.get(anchor, {}).get('文本', '')
        if kind and isinstance(name, str) and _NAME.fullmatch(name) and name in text:
            local[anchor][name] = kind
        # Older person lists supply an initial anchor, which can be the excluded
        # front matter. The full name remains a hint, never the relation evidence.
        if kind == '人物' and isinstance(name, str) and 3 <= len(name) <= 7 and _NAME.fullmatch(name):
            people.add(name)
    for row in cards or ():
        if row.get('类型') != '人物条目':
            continue
        name = (row.get('字段') or {}).get('姓名')
        source = by_anchor.get(row.get('锚点'), {})
        if isinstance(name, str) and _NAME.fullmatch(name) and source and (
                name == source.get('篇') or name in source.get('文本', '')):
            people.add(name)
    return local, people


def _row(source, source_type, target, target_type, rel, anchor, quote,
         origin='据同段原文明示整理'):
    return {'source': {'label': source, 'type': source_type},
            'target': {'label': target, 'type': target_type},
            'rel': rel, 'anchor': anchor, 'quote': quote, 'origin': origin}


def _program_target(name, suffix):
    if not suffix:
        suffix = next((ending for ending in _PROGRAM_TYPE if name.endswith(ending)), '')
        if not suffix:
            suffix = next((ending for ending in ('改革', '政策', '计划', '制度', '行动') if name.endswith(ending)), '')
        if not suffix:
            return None
    return name, _PROGRAM_TYPE.get(suffix, '政策')


def _actor_names(text, pos, hints):
    matches = [(name, kind) for name, kind in hints.items()
               if kind != '概念' and name not in _GENERIC_ACTORS and text.startswith(name, pos)]
    place = _LOCAL_ACTOR.match(text, pos)
    if place and not _INVALID_LABEL_START.match(place['actor']):
        matches.append((place['actor'], '地区'))
    # Match longest identified subject, without taking a shorter name embedded in it.
    return max(matches, key=lambda item: len(item[0]), default=None)


def _next_hint(text, pos, labels):
    return next((name for name in labels if text.startswith(name, pos)), None)


def _hypothetical_context(text, pos):
    context = _SENTENCE_BOUNDARY.split(text[max(0, pos - 48):pos])[-1]
    return bool(_HYPOTHETICAL.search(context))


def _source_positions(text, chapter):
    yield from (match.end() for match in _HEAD_SOURCE.finditer(text))
    heading = chapter.split('…', 1)[0].strip()
    if heading and heading != chapter and text.startswith(heading):
        yield len(heading)


def _action_rows(text, chapter, anchor, hints):
    people = sorted((name for name, kind in hints.items() if kind == '人物'), key=len, reverse=True)
    places = sorted((name for name, kind in hints.items() if kind == '地区'), key=len, reverse=True)
    organizations = sorted((name for name, kind in hints.items()
                            if kind == '机构' and name not in _GENERIC_ACTORS), key=len, reverse=True)
    for promoted in _PROMOTED.finditer(text):
        promoter = _next_hint(text, promoted.end(), organizations)
        named = _NAMED_AUTHORITY.match(text, promoted.end())
        if named and (not promoter or len(named.group()) > len(promoter)):
            promoter = named.group()
        verb = _PROMOTION.match(text, promoted.end() + len(promoter)) if promoter else None
        if (verb and promoter not in _GENERIC_ACTORS and not _INVALID_LABEL_START.match(promoter)
                and not _hypothetical_context(text, promoted.start()) and not _NEGATION.search(promoted['name'])):
            yield _row(promoter, '机构', promoted['name'], '案例', verb.group(), anchor, text[promoted.start():verb.end()])
    for start in _source_positions(text, chapter):
        if _hypothetical_context(text, start):
            continue
        actor = _actor_names(text, start, hints)
        if actor is None:
            continue
        source, source_type = actor
        pos = start + len(source)
        if source_type in ('地区', '机构'):
            program = _PROGRAM.match(text, pos)
            if program:
                target = _program_target(program['name'], program['suffix'])
                if target and not _NEGATION.search(program['name']):
                    yield _row(source, source_type, *target, program['verb'], anchor, text[start:program.end()])
            vehicle = _PROGRAM_ROLE.match(text, pos) or _ACTION_VEHICLE.match(text, pos)
            if vehicle:
                target = _program_target(vehicle['name'], None)
                if target and not _NEGATION.search(vehicle.group()):
                    yield _row(source, source_type, *target, '以其为抓手', anchor, text[start:vehicle.end()])
        if source_type in ('人物', '机构'):
            created = _CREATE_ORG.match(text, pos)
            target = _next_hint(text, created.end(), organizations) if created else None
            if target and _PLACE_ACTION_END.match(text, created.end() + len(target)):
                yield _row(source, source_type, target, '机构', created['verb'], anchor,
                           text[start:created.end() + len(target)])
        if source_type != '人物':
            continue
        alias = _PERSON_NAME.match(text, pos)
        if alias:
            yield _row(source, source_type, alias['name'], '人物', alias['rel'], anchor, text[start:alias.end()])
        person_action = _PERSON_ACTION.match(text, pos)
        if person_action:
            target = _next_hint(text, person_action.end(), people)
            if target and target != source:
                end = person_action.end() + len(target)
                if _PLACE_ACTION_END.match(text, end) or re.match(r'(?:任教|工作|留学|学习|就读|出任|参会)', text[end:]):
                    yield _row(source, source_type, target, '人物', person_action['verb'], anchor, text[start:end])
        movement = _PERSON_PLACE.match(text, pos)
        if movement:
            place = _next_hint(text, movement.end(), places)
            if not place:
                continue
            end = movement.end() + len(place)
            activity = _PLACE_ACTION.match(text, end)
            if activity:
                end = activity.end()
            if activity or movement['verb'].endswith('考察') and _PLACE_ACTION_END.match(text, end):
                yield _row(source, source_type, place, '地区', movement['verb'] if activity is None else activity['verb'],
                           anchor, text[start:end])


def _person_roles(text, anchor, hints):
    names = [name for name, kind in hints.items() if kind == '人物']
    organizations = sorted((name for name, kind in hints.items() if kind == '机构' and name not in _GENERIC_ACTORS),
                           key=len, reverse=True)
    for name in names:
        for person in re.finditer(re.escape(name), text):
            start, end = person.span()
            if _hypothetical_context(text, start):
                continue
            study = _STUDY.match(text, end)
            if study:
                org = _next_hint(text, study.end(), organizations)
                if org and _ROLE_END.match(text, study.end() + len(org)):
                    yield _row(name, '人物', org, '机构', study['rel'], anchor, text[start:study.end() + len(org)])
            career = _CAREER.match(text, end)
            if career:
                org = _next_hint(text, career.end(), organizations)
                position = _ROLE.match(text, career.end() + len(org)) if org else None
                if position and _ROLE_END.match(text, position.end()):
                    institution = org + (position['unit'] or '')
                    verb = '获任命为' if career['rel'] == '被任命为' else '担任'
                    role = (position['rank'] or '') + position['role']
                    yield _row(name, '人物', institution, '机构', verb + role, anchor, text[start:position.end()])
                conference = _CONFERENCE_ROLE.match(text, career.end())
                if conference:
                    yield _row(name, '人物', conference['unit'], '机构', '担任' + conference['title'], anchor,
                               text[start:conference.end()])
            transition = _WORK_TRANSITION.match(text, end)
            work = _WORK_ACTION.match(text, transition.end() if transition else end)
            if work and not _NEGATION.search(work['descriptor']):
                yield _row(name, '人物', f'《{work["work"]}》', '篇章', work['verb'], anchor, text[start:work.end()])


def _authorship_rows(text, chapter, anchor):
    if not _PREFACE.search(chapter) or not re.search(r'我(?:在|写|作|想|只|不|的|又|于)', text):
        return
    for match in _WORK_ORIGIN.finditer(text):
        reason = match['reason']
        if _NEGATION.search(reason) or reason.startswith(('它', '他', '她', '这', '那')):
            continue
        work = f'《{match["work"]}》{match["part"] or ""}'
        quote = text[match.start('reason') - len('因为'):match.end()]
        yield _row(work, '篇章', reason, '概念', '写作缘起', anchor, quote, '据作者在序跋中的自述整理')
    for match in _WORK_MOTIVATION.finditer(text):
        if not _NEGATION.search(match['reason']):
            work_start = text.index('《', match.start(), match.start('work'))
            yield _row(f'《{match["work"]}》', '篇章', match['reason'], '概念', '写作缘起', anchor,
                       text[work_start:match.end()], '据作者在序跋中的自述整理')


def _framework_rows(text, anchor):
    for match in _FRAME.finditer(text):
        low, high = map(int, re.findall(r'\d+', match['audience']))
        if not 0 < low < high < 100:
            continue
        source = match['frame']
        yield _row(source, '框架', match['audience'], '人群', '面向', anchor, match.group())
        dimensions = _DIMENSIONS.search(text, match.end(), match.end() + 155)
        if dimensions is None or re.search(r'(?:另一|本书|下一)(?:框架|模块|章|节)', text[match.end():dimensions.start()]):
            continue
        values = re.split('[、与和及]', dimensions['list'])
        if len(values) != _COUNTS[dimensions['count']] or not all(_DIMENSION.fullmatch(v) for v in values):
            continue
        for value in values:
            yield _row(source, '框架', value, '维度', '包含维度', anchor, text[match.start():dimensions.end()])


def _training_rows(text, chapter, anchor):
    for match in _TRAINING_LINK.finditer(text):
        has_module_heading = match.group().startswith('模块')
        starts_module_text = _MODULE_HEADING.fullmatch(chapter) and not text[:match.start()].strip()
        if not (has_module_heading or starts_module_text):
            continue
        topic, exercise = match['title'].strip(), match['exercise']
        if not _NEGATION.search(exercise) and not _hypothetical_context(text, match.start()):
            row = _row(topic, '概念', exercise, '案例', '设计配套训练', anchor,
                       match.group(), '据教材模块的训练设计整理')
            module = match.group()[:match.start('title') - match.start()].strip() if has_module_heading else chapter
            row['evidence_label'] = f'{module} {topic}'
            yield row


def _definition_rows(text, chapter, anchor, hints):
    for match in _DEFINITION.finditer(text):
        term, definition = match['term'], match['definition']
        if (term in definition or _INVALID_LABEL_START.match(term) or _NEGATION.search(definition)
                or not re.fullmatch(rf'[{_HAN}]{{5,27}}', definition)
                or _hypothetical_context(text, match.start('term'))):
            continue
        start = text.index('所谓', match.start(), match.start('term'))
        quoted = (text[match.start('term') - 1] in '“「' and text[match.end('term')] in '”」'
                  and text.count(term) >= 2)
        explicit_context = hints.get(term) == '概念' or len(term) >= 3 and term in chapter
        compound = re.search(re.escape(term) + rf'(?:{_TERM_CONTEXT})', text)
        if not (quoted or explicit_context or compound):
            continue
        yield _row(term, '概念', definition, '概念', '定义为', anchor, text[start:match.end()], '据书中定义句整理')


def _apply_memoir_origin(segment, row):
    if not _MEMOIR.search(segment.get('书') or ''):
        return
    text = segment['文本']
    before = text[:text.index(row['quote'])]
    is_quotation = any(before.rfind(left) > before.rfind(right) for left, right in ('“”', '「」', '『』', '‚‛'))
    if is_quotation or _QUOTATION_SIGNAL.search(before):
        row['origin'] = '回忆录中的转引，原始出处待核对'
        row['basis'] = 'interpretation'
    else:
        row['origin'] = '据回忆录所述整理'


def extract(segments, entities, cards):
    """Yield directional, source-grounded candidates for one book."""
    segments = list(segments or ())
    local, people = _hints(segments, entities, cards)
    seen = set()
    for segment in segments:
        if not source_is_eligible(segment):
            continue
        text, anchor = segment['文本'], segment['id']
        hints = {**local.get(anchor, {}), **{name: '人物' for name in people if name in text}}
        chapter = segment.get('篇') or ''
        for candidates in (_action_rows(text, chapter, anchor, hints), _person_roles(text, anchor, hints),
                           _authorship_rows(text, chapter, anchor), _framework_rows(text, anchor),
                           _training_rows(text, chapter, anchor), _definition_rows(text, chapter, anchor, hints),
                           kg_institution.extract(text, anchor, hints)):
            for row in candidates:
                _apply_memoir_origin(segment, row)
                key = (row['source']['label'], row['source']['type'], row['rel'],
                       row['target']['label'], row['target']['type'], row.get('basis', 'explicit'))
                if key in seen or row['source']['label'] == row['target']['label']:
                    continue
                seen.add(key)
                yield row
