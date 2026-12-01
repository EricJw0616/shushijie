"""Conservative, literal institution actions; no entity co-occurrence edges."""
import re


_HAN = r'\u3400-\u9fff'
_BOUNDARY = re.compile(r'(?:^|[，。；：！？\n])\s*(?:(?:随后|后来|同时|此外|同年|当年|目前)[，,]?\s*)?')
_NAME = re.compile(rf'[{_HAN}]{{2,40}}')
_GENERIC = {'政府', '省政府', '市政府', '县政府', '省委', '市委', '县委', '党委', '中央',
            '省人大', '市人大', '省人大常委会', '市人大常委会', '公司', '大学', '学院', '学校',
            '委员会', '领导小组', '工作组', '部门', '机关', '机构', '地方政府', '中央政府'}
_BAD_START = re.compile(r'^(?:各|有关|相关|上述|该|本|某|这个|那个|一个|部分|这些|那些|所有|当地|上级|下级|'
                        r'根据|按照|通过|自从|以来|历届|当时|如果|假如|倘若|建议|要求|希望|'
                        r'大力|积极|支持|鼓励|帮助|推动|促进|作者|书中|文中|据|我们|他们|有人|请|让|若|'
                        r'未|不|将|拟|年|为|经|由|在|向|对|与|和)')
_SUFFIX = (r'人民政府|人大常委会|人民法院|人民检察院|管理委员会|委员会|领导小组|'
           r'管理局|研究院|研究所|科学院|工程院|海关|省委|市委|县委|党委|政府|大学|学院|公司|集团|出版社')
_ORG = re.compile(rf'[{_HAN}]{{2,24}}?(?:{_SUFFIX})')
_JOIN = re.compile(r'\s*(?:、|和|与|及)\s*')
_MODIFIER = r'\s*(?:(?:先后|相继|正式|联合|共同|分别|专门|又|曾|还|已)\s*)*'
_DOC_VERB = re.compile(_MODIFIER + r'(?P<verb>(?:拟|计划|决定|提出)(?:制定|制订|修订|出台|发布)|'
                       r'审议通过|表决通过|批准|批复|通过|出台|印发|颁布|发布|制定|制订|修订|废止)' + r'(?:了|的)?\s*')
_DOCUMENT = re.compile(r'《(?P<title>[^《》\n]{4,100})》')
_DOCUMENT_END = re.compile(r'(?:条例|规定|意见|办法|方案|纲要|规划|细则|通知|决议|决定|报告|备忘录|协议|章程|准则|标准|指引|倡议|计划|政策|法)$')
_DAMAGED = re.compile(r'[。；！？]|[“「]\s*[”」]|[\u3400-\u9fff]\d{4,}[\u3400-\u9fff]|[（(][—–－-]+年?[）)]')
# Imported dates sometimes migrate into neighbouring words while disappearing
# from document titles. Do not invent the missing part of a policy's name.
_BROKEN_NUMBER_LAYOUT = re.compile(rf'[{_HAN}]\d{{5,7}}[{_HAN}]')
_SIGN_START = re.compile(_MODIFIER + r'(?:与|和|同)\s*')
_SIGN_END = re.compile(r'\s*(?:共同|联合|分别)?(?P<verb>签署|签订)(?:了)?\s*'
                       r'(?P<document>合作备忘录|合作框架协议|战略合作协议|合作协议|合作协定|备忘录|协议|协定)')
_CREATE = re.compile(_MODIFIER + r'(?P<verb>获批设立|获准设立|批复同意设立|批准设立|批复设立|'
                     r'提出设立|决定设立|拟设立|计划设立|决定成立|提出成立|拟成立)\s*')
_CREATED_NAME = re.compile(rf'(?P<name>[{_HAN}]{{4,36}}?(?:{_SUFFIX}|试验区|示范区|开发区))(?=[，。；：！？\n]|$)')
_INTENT_CONTEXT = re.compile(r'如果|假如|假设|倘若|要是|设想|例如|比如|据说|传闻|可能|也许|建议|要求|希望|应当|应该|必须|需要|尚未|并未|没有|否认|不要|不得|不能')
_RETRACTED = re.compile(r'传闻|不实|被否认|尚未|并未|没有|未曾|不成立|并非事实|的建议|的设想|的计划|的可能|是否|[？?]')
_SENTENCE = re.compile(r'[。；！？\n]')


def _valid_name(name):
    return bool(_NAME.fullmatch(name) and '的' not in name and name not in _GENERIC and not _BAD_START.match(name))


def _actor(text, pos, hints, organization_only=False):
    allowed = {'机构'} if organization_only else {'机构', '地区'}
    choices = [(name, kind) for name, kind in hints.items()
               if kind in allowed and isinstance(name, str) and _valid_name(name) and text.startswith(name, pos)]
    match = _ORG.match(text, pos)
    if match and _valid_name(match.group()):
        choices.append((match.group(), '机构'))
    return max(choices, key=lambda item: len(item[0]), default=None)


def _group(text, pos, hints, organization_only=False):
    actors = []
    while len(actors) < 5:
        actor = _actor(text, pos, hints, organization_only)
        if actor is None:
            break
        actors.append(actor)
        pos += len(actor[0])
        join = _JOIN.match(text, pos)
        if not join or not _actor(text, join.end(), hints, organization_only):
            break
        pos = join.end()
    return actors, pos


def _row(source, target, target_type, rel, anchor, quote, origin):
    return {'source': {'label': source[0], 'type': source[1]},
            'target': {'label': target, 'type': target_type},
            'rel': rel, 'anchor': anchor, 'quote': quote, 'origin': origin}


def extract(text, anchor, hints):
    """Yield the kg_extract row contract, with both endpoints in the quotation.

    Hints are local source-verified label→type pairs. Generic references such as
    省政府 are deliberately not resolved to a guessed province. A proposal or
    approval retains its verb; it is never promoted to completed construction.
    """
    if not isinstance(text, str) or not anchor:
        return
    hints = hints if isinstance(hints, dict) else {}
    seen = set()
    for boundary in _BOUNDARY.finditer(text):
        start = boundary.end()
        context = _SENTENCE.split(text[max(0, start - 90):start])[-1]
        if _INTENT_CONTEXT.search(context):
            continue
        actors, pos = _group(text, start, hints)
        if not actors:
            continue
        candidates = []
        verb = _DOC_VERB.match(text, pos)
        document = _DOCUMENT.match(text, verb.end()) if verb else None
        if (document and _DOCUMENT_END.search(document['title']) and not _DAMAGED.search(document['title'])
                and not _BROKEN_NUMBER_LAYOUT.search(text)):
            origin = '据同段机构共同办理文件的记述整理' if len(actors) > 1 else '据同段政策文件记述整理'
            for actor in actors:
                candidates.append(_row(actor, document.group(), '政策', verb['verb'], anchor,
                                       text[start:document.end()], origin))

        # Signing is a bilateral action, not a set of pairwise relationships
        # among every institution mentioned in the list.
        if actors[0][1] == '机构':
            signing = _SIGN_START.match(text, start + len(actors[0][0]))
            partners, end = _group(text, signing.end(), hints, True) if signing else ([], pos)
            signed = _SIGN_END.match(text, end) if partners else None
            if signed:
                for partner, _kind in partners:
                    candidates.append(_row(actors[0], partner, '机构', signed['verb'] + signed['document'], anchor,
                                           text[start:signed.end()], '据同段机构签约记述整理'))

        creation = _CREATE.match(text, pos)
        target = _CREATED_NAME.match(text, creation.end()) if creation else None
        if target and _valid_name(target['name']):
            target_type = '案例' if target['name'].endswith(('试验区', '示范区', '开发区')) else '机构'
            for actor in actors:
                candidates.append(_row(actor, target['name'], target_type, creation['verb'], anchor,
                                       text[start:target.end()], '据同段机构设立或审批记述整理'))
        for row in candidates:
            source, target = row['source']['label'], row['target']['label']
            key = (source, row['rel'], target)
            end = start + len(row['quote'])
            sentence_end = _SENTENCE.search(text, end)
            following = text[end:sentence_end.end() if sentence_end else len(text)]
            if (source != target and key not in seen and source in row['quote'] and target in row['quote']
                    and not _RETRACTED.search(following)):
                seen.add(key)
                yield row
