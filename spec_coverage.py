"""原始需求追溯。读取、匹配和复核不产生写入。"""
from collections import Counter, defaultdict
from datetime import datetime
from hashlib import sha256
import re

from spec_parser import parse_spec
from spec_risk import inventory

ACTIONS = ("人工关联", "待补充", "本期不涉及", "无需关联")
PENDING = ("待确认", "待补充", "待复核", "关联失效")
TITLE = re.compile(r"^(?:#{1,6}\s*|[一二三四五六七八九十百\d]+[、.．]\s*)?"
                   r"[^，。；：:！？\n]{0,18}(?:功能|需求|说明|背景|简介|约束|管理端|学生端|管理员端)[:：]?$")
ACTION = re.compile(r"支持|可以|需要|应当|必须|允许|禁止|不得|最多|至少|自动|提供|能够|不超过|限制|要求|实现")
# 「验收：下单后 5 分钟内出餐」这类句子进的是验收章节，不是需求条目。
# 不单独认出来，它永远匹配不到任何需求，覆盖表上就永远挂一条"待确认"。
ACCEPT_LINE = re.compile(r"^\s*验收(?:条件|标准)?\s*[:：]")
GOAL_LINE = re.compile(r"^\s*(?:目标|目的|定位|背景|面向人群|适用人群)\s*[:：]")


def digest(text):
    return sha256(text.encode("utf-8")).hexdigest()


def normalize(text):
    return re.sub(r"\s+", " ", text).strip(" 。；")


def _match_key(text):
    """去掉「功能：」「验收：」这类章节前缀再比对。

    用户写「功能：浏览菜单」，规格里是「- 浏览菜单」。不剥前缀就永远对不上，
    覆盖表会把已经覆盖的条目显示成"漏抽"，逼人一条条重新点一遍。
    """
    stripped = re.sub(r"^\s*(?:目标|功能|验收条件|验收标准|验收|背景|范围|约束|角色|场景|模块|需求)\s*[:：]\s*",
                      "", str(text))
    return normalize(stripped)


def sources(words, scope):
    """把用户说过的每句话切成一条来源，返回 {source_id: (原文, 分类标签, 出处标签)}。

    words 的元素可以是字符串，也可以是 {"text": ..., "label": ...}。
    label 记这句话是哪来的："原话" 是需求输入框里打的，A-01 是第 1 个澄清答复。
    需求条目上挂到 A-03，就能倒推"这条是因为我答了那个问题"，而不是凭空出现。
    """
    result = {}
    first = True
    for word in words:
        label = "原话"
        if isinstance(word, dict):
            label = str(word.get("label") or "原话").strip() or "原话"
            word = word.get("text")
        if not isinstance(word, str):
            continue
        # 只有多行输入的第一行才可能是产品名（"计数器\n目标：…"）。
        # 单行输入整段都是需求原文，不能把"用户点餐"当标题吞掉。
        multiline = len(word.strip().splitlines()) > 1
        for part in re.split(r"[\n。；;]+", word):
            part = re.sub(r"^\s*(?:[-*+]|\d+[.)、])\s+", "", part).strip()
            if not part or part.strip("！!。 ") in {"谢谢", "好的", "继续", "谢谢你"}:
                continue
            intro = re.match(r"^(?:本项目|该系统|本系统|我想开发|我想做|我想写|想做|项目背景|主要面向)", part)
            parts = re.split(r"[，,](?=(?:系统|管理员|学生|用户)?(?:支持|需要|应当|必须|可以|允许|提供|能够))",
                             part, maxsplit=1) if intro else [part]
            for raw in parts:
                key = normalize(raw)
                if not key:
                    continue
                tag = ""
                if ACCEPT_LINE.match(raw):
                    tag = "验收条件"
                elif GOAL_LINE.match(raw):
                    tag = "项目目标"
                elif not ACTION.search(raw):
                    if TITLE.fullmatch(raw):
                        tag = "分类标题"
                    elif intro and raw == parts[0] and re.fullmatch(
                            r"(?:(?:本项目|本系统|该系统)?主要面向[^，,]{1,40}"
                            r"|(?:我想做|我想开发|我想写|想做一个)[^，,]{1,40}(?:系统|小程序|平台|网站|应用))", raw):
                        tag = "项目背景"
                    elif first and multiline and len(raw) <= 14:
                        tag = "项目名称"
                first = False
                result.setdefault(digest(scope + "\n" + key), (raw, tag, label))
    return result


def preview(words, scope="", spec=None, items=None):
    """生成规格之前的切句预览。

    用户贴一整段需求时，系统先把它切成句子摆出来，让人确认"这几句是需求、
    这几句只是背景"，再交给模型写规格。生成后再对账当然也能发现漏抽，
    但那时返工成本已经上去了。
    """
    options = targets(spec, items) if (spec is not None and items) else {}
    links = auto_links(options)
    rows = []
    for sid, (source, tag, origin) in sources(words, scope).items():
        category = tag or "需求句"
        rows.append(dict(source_id=sid, source=source, category=category, origin=origin,
                         linked=sorted(links.get(_match_key(source), set()) | links.get(normalize(source), set())),
                         is_requirement=category == "需求句"))
    return dict(rows=rows, total=len(rows),
                requirements=sum(1 for row in rows if row["is_requirement"]),
                # 不算需求的句子（标题 / 背景 / 目标 / 验收条件）：预览里要说清有几条
                ignored=sum(1 for row in rows if not row["is_requirement"]))


def targets(spec, items):
    counts = Counter(r.req_id for r in spec.requirements)
    return {item["id"]: dict(id=item["id"], text=r.text, quote=r.quote, module=r.module,
                             line=r.line, fingerprint=digest(normalize(r.text)))
            for r, item in zip(spec.requirements, items) if item["id"] and counts[item["id"]] == 1}


def auto_links(options):
    links = defaultdict(set)
    for rid, item in options.items():
        for s in (item["quote"], item["text"]):
            if s:
                links[normalize(s)].add(rid)
    return links


def _fragments(text):
    tokens = re.findall(r"[\u4e00-\u9fff]+|[a-z0-9]+", text.lower())
    return {t[i:i+2] for t in tokens for i in range(len(t)-1)} - {"支持", "可以", "进行", "系统", "用户", "能够"}


def _constraints(text):
    numbers = set(re.findall(r"\d+(?:\.\d+)?(?:分钟|小时|秒|天|次|个|人|%|月|年)?", re.sub(r"\s+", "", text)))
    roles = set(re.findall("管理员|学生|教师|访客|顾客|店员|老师", text))
    limits = set(re.findall("禁止|不得|不能|不允许|至少|最多|仅限|不超过|不低于", text))
    return numbers, roles, limits


def _conflicts(source, text):
    """原话虽一致，但两侧明确给出的数值或角色不同，不能直接视为覆盖。"""
    left, right = _constraints(source), _constraints(text)
    return any(a and b and a != b for a, b in zip(left, right))


def _shared_terms(source, fragments):
    """合并相邻二元片段，避免把“备注少辣”展示成三个重叠的词。"""
    terms = []
    start = None
    source = source.lower()
    for i in range(len(source)):
        if source[i:i+2] in fragments:
            if start is None:
                start = i
        elif start is not None:
            terms.append(source[start:i+1])
            start = None
    return "、".join(dict.fromkeys(terms[:5]))


def suggestions(coverage, sid):
    row = next((r for r in coverage["rows"] if r["source_id"] == sid), None)
    if not row:
        return []
    source = row["source"]
    terms = _fragments(source)
    constraints = _constraints(source)
    candidates = []
    for target in coverage["targets"]:
        text = target["text"]
        fragments = _fragments(text + " " + target["quote"])
        common = terms & fragments
        exact = normalize(source) in (normalize(target["quote"]), normalize(text))
        if not common and not exact:
            continue
        module = bool(terms & _fragments(target["module"]))
        score = 2 * len(common) / max(1, len(terms) + len(fragments)) + int(exact) + .1 * module
        if score < .12:
            continue
        reason = "原话或正文相同" if exact else "共同片段 " + _shared_terms(source, common)
        if module:
            reason += "，所属模块相关"
        differences = [label for label, a, b in zip(("数值或时间", "角色权限", "限制条件"),
                                                    constraints, _constraints(text)) if a != b]
        warning = "请核对" + "、".join(differences) + "差异" if differences else ""
        candidates.append((score, dict(id=target["id"], reason=reason, warning=warning)))
    return [hint for _, hint in sorted(candidates, key=lambda entry: -entry[0])[:3]]


def build(spec, items, words, *, scope="", records=None, previous=None):
    options = targets(spec, items)
    auto = auto_links(options)
    rows = []
    entries = sources(words, scope)
    old = {}
    if entries and previous:
        prior = parse_spec(previous)
        old = targets(prior, inventory(previous, prior))
    prior_links = auto_links(old)
    for sid, (source, tag, origin) in entries.items():
        record = (records or {}).get(sid) or {}
        key = _match_key(source)
        action = record.get("status")
        ids = sorted(auto.get(key, set()) | auto.get(normalize(source), set())
                     | prior_links.get(key, set()) | prior_links.get(normalize(source), set()))
        if action:
            ids = record["requirement_ids"]
        status = action or ("自动关联" if ids else "无需关联" if tag else "待确认")
        missing = [rid for rid in ids if rid not in options]
        hashes = record.get("content_hashes", {})
        changed = []
        for rid in ids:
            if rid not in options:
                continue
            prior_hash = hashes.get(rid) if action else old.get(rid, {}).get("fingerprint")
            if ((prior_hash and prior_hash != options[rid]["fingerprint"])
                    or (not action and _conflicts(source, options[rid]["text"]))):
                changed.append(rid)
        if missing:
            status = "关联失效"
        elif changed:
            status = "待复核"
        prior_text = record.get("originals", {}) if action else {
            rid: old[rid]["text"] for rid in ids if rid in old}
        rows.append(dict(source_id=sid, source=source, status=status, ids=ids, missing=missing,
                         changed=changed, originals=prior_text, manual=bool(action), origin=origin,
                         reason=record.get("reason", tag), confirmed_at=record.get("confirmed_at", ""),
                         pending=status in PENDING))
    counts = Counter(row["status"] for row in rows)
    total = len(rows) - counts["无需关联"] - counts["本期不涉及"]
    linked = counts["自动关联"] + counts["人工关联"]
    return dict(rows=rows, counts=dict(counts), available=bool(rows), total=total,
                pending=total-linked, linked=linked, targets=list(options.values()),
                progress=round(100 * linked / total, 1) if total else None)


def validate_store(store):
    if (not isinstance(store, dict) or not isinstance(store.get("records", {}), dict)
            or type(store.get("revision", 0)) is not int):
        raise ValueError("关联记录无效")
    for r in store.get("records", {}).values():
        if (not isinstance(r, dict) or r.get("status") not in ACTIONS
                or not isinstance(r.get("requirement_ids"), list)
                or not all(isinstance(i, str) for i in r["requirement_ids"])
                or not all(isinstance(r.get(field), dict) and all(isinstance(v, str) for v in r[field].values())
                           for field in ("originals", "content_hashes"))
                or not all(isinstance(r.get(field), str) for field in ("reason", "confirmed_at"))):
            raise ValueError("关联记录格式错误，请检查存档")


def update(store, coverage, body, version, reset=False):
    if body.get("spec_version") != version or body.get("revision") != store.get("revision", 0):
        raise ValueError("正文或关联记录已更新，请重新检测后再核对")
    row = next((r for r in coverage["rows"] if r["source_id"] == body.get("source_id")), None)
    if not row:
        raise ValueError("原始需求已变化，请重新检测")
    sid = row["source_id"]
    records = dict(store.get("records", {}))
    revision = store.get("revision", 0) + 1
    if reset:
        records.pop(sid, None)
    else:
        action, ids, reason = body.get("status"), body.get("requirement_ids", []), body.get("reason", "")
        if action not in ACTIONS or not isinstance(reason, str) or len(reason) > 1000:
            raise ValueError("请选择处理方式，说明最多 1000 字")
        if action == "本期不涉及" and not reason.strip():
            raise ValueError("请填写本期不涉及的原因")
        options = {item["id"]: item for item in coverage["targets"]}
        if not isinstance(ids, list) or any(not isinstance(i, str) or i not in options for i in ids):
            raise ValueError("需求编号缺失或重复，请重新选择")
        ids = list(dict.fromkeys(ids)) if action == "人工关联" else []
        if action == "人工关联" and not ids:
            raise ValueError("请至少选择一条有效需求")
        records[sid] = dict(source_id=sid, source_text=row["source"], status=action,
                            requirement_ids=ids, reason=reason.strip(), revision=revision,
                            confirmed_at=datetime.now().astimezone().isoformat(timespec="seconds"),
                            spec_version=version, content_hashes={i: options[i]["fingerprint"] for i in ids},
                            originals={i: options[i]["text"] for i in ids})
    return dict(records=records, revision=revision)


def update_many(store, coverage, body, version):
    """批量裁决：一次处理多条待确认原话。

    逐条复用 `update` 的校验，任意一条不合法就整批拒绝。批量操作最怕
    写进去一半——用户看到"成功 18 条、失败 2 条"只会更乱，不如一条都不写。
    """
    items = body.get("items")
    if not isinstance(items, list) or not items:
        raise ValueError("请至少选择一条原始需求")
    if len(items) > 200:
        raise ValueError("一次最多处理 200 条原始需求")
    working = dict(records=dict(store.get("records", {})), revision=store.get("revision", 0))
    result = working
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("批量裁决的每一项必须是对象")
        payload = {key: value for key, value in body.items() if key != "items"}
        payload.update({key: value for key, value in item.items() if key != "revision"})
        payload["spec_version"] = version
        payload["revision"] = working["revision"]
        result = update(working, coverage, payload, version, False)
        working = dict(records=result["records"], revision=result["revision"])
    return result
