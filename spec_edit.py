"""需求规格的人工编辑：把用户在页面上改的内容落到结构化规格上，并渲染回 Markdown。

为什么要有这一层：原来工作流是一条单向流水线——规格、任务、计划都是只读产物，
用户发现某条需求写歪了、漏了、多了，只能回到最前面的输入框重跑整条链，
连没问题的部分也一起换掉。这里提供「改哪条只动哪条」的落点：

- 需求行可以改（正文 / 模块 / 优先级 / 类型 / 原话）、删除、新增；编号保持稳定，
  新增的接在最大编号之后，不会因为删掉一条就把后面所有需求号顶掉；
- 用户亲手改过或新增的需求记进 `manual`（追溯里单记一档 `manual`，显示为
  「你亲手修改」）：它不是用户当初输入里的原话，也不是文档引文，而是人明确
  改成了这样——追溯门禁不该拿旧原话去判它「引文不实」，也不该再要求它逐字
  对得上旧输入。没改过的条目原样保留原来的出处档位；
- 改完的规格会重新渲染成模板格式的 Markdown，写回输入框（导出、刷新、后续
  重新分解都读这一份），保证「页面看到的」和「存下来的」是同一份东西。

只做纯数据变换，不碰磁盘、不调模型；接口层在 app.py，门禁在 traceability.py。
"""
from __future__ import annotations

import copy
import hashlib
import re
from typing import Any, Dict, Iterable, List, Optional

from spec_parser import parse_spec

KINDS = ("functional", "non_functional", "interface", "data", "other", "constraint", "acceptance")
PRIORITIES = ("P0", "P1", "P2")
MAX_REQUIREMENTS = 500
MAX_TEXT = 2000
MAX_QUOTE = 300
MAX_MODULE = 60
MAX_PRODUCT = 80
MAX_GOAL = 1000
MAX_LIST_ITEMS = 50
REQ_ID_RE = re.compile(r"^R-(\d+)$")
VAGUE_RE = re.compile(
    r"(等等|等$|之类|等相关|TBD|tbd|TODO|todo|待定|待确认|待补充|视情况|后续再议|另行说明)"
)


def _oneline(value: Any) -> str:
    """压成单行：Markdown 里一个换行就是一个新条目或新标题，需求正文里不能带。"""
    text = re.sub(r"[ \t]*[\r\n]+[ \t]*", " ", str(value or ""))
    return re.sub(r"[ \t]{2,}", " ", text).strip()


def _bounded(value: Any, limit: int, label: str) -> str:
    text = _oneline(value)
    if len(text) > limit:
        raise ValueError(f"{label}过长（最多 {limit} 字，当前 {len(text)} 字）")
    return text


def _req_line(req: Dict[str, Any]) -> str:
    # 带上原编号：删改一条不会顶掉后面的需求号，任务对需求的引用保持对得上。
    rid = str(req.get("req_id") or "").strip()
    prefix = f"{rid} " if rid else ""
    line = f"- [{req.get('priority') or 'P1'}] {prefix}{req.get('text') or ''}"
    quote = str(req.get("quote") or "").strip()
    if quote:
        line += f"｜原话：{quote}"
    return line


def render_markdown(spec: Dict[str, Any]) -> str:
    """按《需求规格说明书》模板（doc_templates.REQ_CHAPTERS）渲染 Markdown。

    结构固定为：1 引言 / 2 总体描述 / 3 功能需求 / 4 非功能需求 / 5 接口需求 /
    6 数据需求 / 7 其他需求 / 8 验收标准 / 9 附录；需求行带稳定编号，parse_spec 能原样解析回来。
    """
    spec = spec or {}
    requirements = spec.get("requirements") or []
    doc = spec.get("doc_sections") or {}
    doc_text = lambda key: str(doc.get(key) or "").strip()  # noqa: E731

    def block(key: str) -> str:
        return doc_text(key) or "（待补充）"

    lines: List[str] = [
        f"# 需求规格说明书 · {_oneline(spec.get('product')) or '未命名产品'}",
        "",
        "## 1 引言",
        "",
    ]
    if doc_text("intro"):
        lines.extend([doc_text("intro"), ""])
    lines.extend([
        "### 1.1 目的", block("purpose"), "",
        "### 1.2 范围", block("scope"), "",
        "### 1.3 术语与缩写", block("terms"), "",
        "## 2 总体描述", "",
    ])
    if doc_text("overall"):
        lines.extend([doc_text("overall"), ""])
    lines.extend([
        "### 2.1 产品目标", _oneline(spec.get("goal")) or "（待补充）", "",
        "### 2.2 目标用户与场景", block("users"), "",
        "### 2.3 假设与依赖", block("assumptions"), "",
        "## 3 功能需求", "",
    ])

    functional = [r for r in requirements if (r.get("kind") or "functional") == "functional"]
    module_names: List[str] = []
    for module in spec.get("modules") or []:
        name = str(module.get("name") or "").strip()
        if name and name not in module_names and any(r.get("module") == name for r in functional):
            module_names.append(name)
    for req in functional:
        name = str(req.get("module") or "通用").strip() or "通用"
        if name not in module_names:
            module_names.append(name)
    if module_names:
        for index, name in enumerate(module_names, start=1):
            lines.extend(["", f"### 3.{index} {name}"])
            lines.extend(_req_line(r) for r in functional
                         if (str(r.get("module") or "通用").strip() or "通用") == name)
    else:
        lines.extend(["", "### 3.1 待补充功能", "", "（暂未填写功能需求）"])

    notes = spec.get("section_notes") or {}

    def kind_block(title: str, kind: str, key: str) -> None:
        items = [r for r in requirements if r.get("kind") == kind]
        lines.extend(["", f"## {title}", ""])
        if items:
            lines.extend(_req_line(r) for r in items)
        elif _oneline(notes.get(key)):
            lines.append(f"- {_oneline(notes.get(key))}")
        else:
            lines.append("（待补充）")

    kind_block("4 非功能需求", "non_functional", "non_functional")
    kind_block("5 接口需求", "interface", "interface")
    kind_block("6 数据需求", "data", "data")

    lines.extend(["", "## 7 其他需求", "", "### 7.1 约束", ""])
    constraint_lines = [f"- {_oneline(c)}" for c in (spec.get("constraints") or []) if _oneline(c)]
    constraint_lines += [_req_line(r) for r in requirements if r.get("kind") == "constraint"]
    lines.extend(constraint_lines or [_oneline(notes.get("constraints")) or "（待补充）"])
    lines.extend(["", "### 7.2 其他", ""])
    other_lines = [_req_line(r) for r in requirements if r.get("kind") == "other"]
    if not other_lines:
        other_lines = [_oneline(notes.get("other")) or "（待补充）"]
    lines.extend(other_lines)

    lines.extend(["", "## 8 验收标准", ""])
    lines.extend(f"- {_oneline(a)}" for a in (spec.get("acceptance") or []) if _oneline(a))
    lines.extend(_req_line(r) for r in requirements if r.get("kind") == "acceptance")

    # 9 附录：由待确认问题与需求原话自动生成（不存原文，避免重渲染时重复/过期）。
    lines.extend(["", "## 9 附录", "", "### 9.1 待确认问题", ""])
    questions = spec.get("questions") or []
    if questions:
        for q in questions:
            tag = "阻断" if q.get("severity") == "blocking" else "待确认"
            lines.append(f"- [{tag}] {q.get('target') or ''}：{q.get('question') or ''}")
    else:
        lines.append("没有待确认项。")
    lines.extend(["", "### 9.2 需求来源与原话", ""])
    for r in requirements:
        rid = str(r.get("req_id") or "").strip()
        if not rid:
            continue
        quote = str(r.get("quote") or "").strip()
        lines.append(f"- {rid}：{quote if quote else '（无原话）'}")
    return "\n".join(lines).strip() + "\n"


def _renumber_modules(data: Dict[str, Any]) -> None:
    """按功能需求里实际出现的模块重建 modules 列表，保证 requirement_ids 与需求一致。"""
    old_order: List[str] = []
    summaries: Dict[str, str] = {}
    for module in data.get("modules") or []:
        name = str(module.get("name") or "").strip()
        if name:
            summaries.setdefault(name, str(module.get("summary") or ""))
            if name not in old_order:
                old_order.append(name)
    names = [name for name in old_order
             if any((r.get("kind") or "functional") == "functional" and r.get("module") == name
                    for r in data.get("requirements") or [])]
    for req in data.get("requirements") or []:
        name = req.get("module") or "通用"
        if (req.get("kind") or "functional") == "functional" and name not in names:
            names.append(name)
    data["modules"] = [
        {
            "module_id": f"M{i:02d}",
            "name": name,
            "summary": summaries.get(name, ""),
            "requirement_ids": [r["req_id"] for r in data.get("requirements") or []
                                if (r.get("kind") or "functional") == "functional" and r.get("module") == name],
        }
        for i, name in enumerate(names, 1)
    ]


def _questions(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """与 spec_parser._build_questions 同一套判据，但用编辑后的稳定编号。"""
    questions: List[Dict[str, Any]] = []

    def add(target: str, question: str, severity: str = "normal") -> None:
        questions.append({"q_id": f"Q-{len(questions) + 1:02d}", "target": target,
                          "question": question, "severity": severity})

    if not data.get("goal"):
        add("任务目标", "规格里没有写任务目标，任务分解缺少优先级依据，请补充一句话目标。", "blocking")
    if not data.get("requirements"):
        add("功能模块", "未识别到任何功能需求条目，请按模板补充「## 3 功能需求 / ### 3.1 模块名 / - 需求」结构。", "blocking")
    for module in data.get("modules") or []:
        if not module.get("requirement_ids"):
            add(module.get("name") or "模块", f"模块「{module.get('name') or ''}」下没有具体需求条目，本期是否包含该模块？")
    if not data.get("acceptance"):
        add("验收条件", "没有验收条件，任务级验收标准只能按通用规则生成，建议补充整体验收口径。")
    if not data.get("constraints"):
        add("约束", "没有技术约束，默认按通用 Web 技术栈排期。")
    for req in data.get("requirements") or []:
        if VAGUE_RE.search(req.get("text") or ""):
            add(req["req_id"], f"需求「{(req.get('text') or '')[:24]}…」表述含“等/待定/TODO”类未闭合措辞，请确认边界。")
    return questions


def compare_requirements(before, after):
    def index(text):
        return {r.req_id: (r.text, r.priority, r.module, r.kind, r.quote)
                for r in parse_spec(text).requirements}
    a, b = index(before), index(after)
    return {"added": sorted(b.keys() - a.keys()), "removed": sorted(a.keys() - b.keys()),
            "changed": sorted(k for k in a.keys() & b.keys() if a[k] != b[k])}


def impact(before, after, tasks=None, delivered=None):
    """改这份规格会波及什么。

    改之前就告诉用户「会废掉哪些任务、哪些验收要重跑」，比改完才发现施工图作废
    再返工要好。任务级的命中靠 source_refs 反查，没有任务数据时只报需求级。
    """
    changes = compare_requirements(before, after)
    affected = set(changes["removed"]) | set(changes["changed"])
    hit_tasks, hit_criteria = [], []
    for task in tasks or []:
        if not isinstance(task, dict):
            continue
        refs = {str(ref.get("req_id")) for ref in task.get("source_refs") or [] if isinstance(ref, dict)}
        if not refs & affected:
            continue
        task_id = str(task.get("task_id") or "")
        if task_id:
            hit_tasks.append(task_id)
        hit_criteria.extend(str(c.get("id")) for c in task.get("criteria") or []
                            if isinstance(c, dict) and c.get("id"))
    parts = []
    if changes["removed"]:
        parts.append(f"删掉 {len(changes['removed'])} 条需求")
    if changes["changed"]:
        parts.append(f"改掉 {len(changes['changed'])} 条需求")
    if changes["added"]:
        parts.append(f"新增 {len(changes['added'])} 条需求")
    parts = parts or ["内容未变"]
    if hit_tasks:
        parts.append(f"{len(hit_tasks)} 个任务要重做")
    if delivered:
        parts.append(f"{int(delivered)} 个已交付文件可能失效")
    return {
        "added": changes["added"],
        "removed": changes["removed"],
        "changed": changes["changed"],
        "tasks": hit_tasks,
        "criteria": hit_criteria,
        "delivered": int(delivered or 0),
        "summary": "；".join(parts),
    }


def preserve_counter(text, high):
    """仅在最大编号已删除时随 Markdown 携带水位，普通文档不加元数据。"""
    text = re.sub(r"(?m)^<!-- req-high-water: \d+ -->\n?", "", text)
    if high > parse_spec(text).req_high_water:
        first, sep, rest = text.partition("\n")
        return f"{first}\n<!-- req-high-water: {high} -->" + sep + rest
    return text


def number_draft(before, text):
    """对显式编号的文档，将新列表项编号固化。旧版自由文本保持原格式。"""
    if before.strip() == text.strip() or text.lstrip().startswith(("{", "[")):
        return text
    old = parse_spec(before)
    new = parse_spec(text)
    if len(old.requirements) == len(new.requirements) and not re.search(
            r"(?m)^\s*[-*+]\s+(?:\[P[012]\]\s+)?R-\d{3,}\s+", before + "\n" + text):
        return text
    markers = re.findall(r"<!-- req-high-water: (\d{1,12}) -->", text)
    high = max([old.req_high_water] + [int(n) for n in markers])
    lines = text.split("\n")
    implicit = []
    explicit = set()
    pattern = re.compile(r"^(\s*[-*+]\s+(?:\[P[012]\]\s+)?)(.*)$")
    for req in new.requirements:
        match = pattern.match(lines[req.line - 1])
        if match and not re.match(r"R-\d{3,}\s+", match[2]):
            implicit.append((req, match))
        else:
            explicit.add(req.req_id)
            high = max(high, int(req.req_id[2:]))
    previous = {r.text: r.req_id for r in old.requirements if r.req_id not in explicit}
    for req, match in implicit:
        rid = previous.pop(req.text, None)
        if not rid:
            high += 1
            rid = f"R-{high:03d}"
        lines[req.line - 1] = f"{match[1]}{rid} {match[2]}"
    return preserve_counter("\n".join(lines), high)


def _next_req_id(existing: Iterable[str]) -> str:
    numbers = [int(m.group(1)) for m in (REQ_ID_RE.match(str(rid or "")) for rid in existing) if m]
    used = {str(rid) for rid in existing}
    n = max(numbers, default=0) + 1
    while f"R-{n:03d}" in used:
        n += 1
    return f"R-{n:03d}"


def apply_edits(spec: Dict[str, Any], edits: Dict[str, Any],
                manual_req_ids: Optional[Iterable[str]] = None,
                tasks: Optional[Iterable[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """把编辑落到规格上，返回新规格 + Markdown + 摘要。

    edits 字段均可选：
      product / goal：整段改写；
      requirements：[{req_id?, text, module?, priority?, kind?, quote?}] —— 带 req_id 是改已有，
        不带是新增（自动分配新编号）；没列出的已有条目保持不变；
      removed：[req_id] 要删掉的需求；
      constraints / acceptance：整张列表替换（传 [] 表示清空）。
    返回 {"spec", "spec_text", "manual", "changes": {"added", "changed", "removed"}}。
    """
    if not isinstance(spec, dict) or not isinstance(edits, dict):
        raise ValueError("缺少规格或编辑内容")
    data = copy.deepcopy(spec)
    requirements: List[Dict[str, Any]] = [dict(r) for r in (data.get("requirements") or []) if isinstance(r, dict)]
    by_id: Dict[str, Dict[str, Any]] = {str(r.get("req_id") or ""): r for r in requirements if r.get("req_id")}

    if len(by_id) != len(requirements):
        raise ValueError("需求编号重复或缺失，请先修正规格")
    high = max(int(data.get("req_high_water") or 0), int(_next_req_id(by_id)[2:]) - 1)
    product = data.get("product")
    if "product" in edits and edits.get("product") is not None:
        product = _bounded(edits.get("product"), MAX_PRODUCT, "产品名")
        if not product:
            raise ValueError("产品名不能为空")
        data["product"] = product
    if "goal" in edits and edits.get("goal") is not None:
        data["goal"] = _bounded(edits.get("goal"), MAX_GOAL, "项目目标")

    removed_raw = edits.get("removed") or []
    if not isinstance(removed_raw, list):
        raise ValueError("removed 应为需求编号列表")
    removed = [str(x).strip() for x in removed_raw if str(x).strip() in by_id]
    removed_set = set(removed)
    if removed_set:
        requirements = [r for r in requirements if str(r.get("req_id")) not in removed_set]

    manual: List[str] = []
    for rid in manual_req_ids or []:
        rid = str(rid or "").strip()
        if rid in by_id and rid not in removed_set and rid not in manual:
            manual.append(rid)

    raw_items = edits.get("requirements")
    changed: List[str] = []
    added: List[str] = []
    if raw_items is not None:
        if not isinstance(raw_items, list):
            raise ValueError("requirements 应为列表")
        if len(raw_items) + len(requirements) > MAX_REQUIREMENTS:
            raise ValueError(f"需求条目过多（最多 {MAX_REQUIREMENTS} 条）")
        edited_ids = set()
        for item in raw_items:
            if not isinstance(item, dict):
                raise ValueError("需求条目格式无效")
            rid = str(item.get("req_id") or "").strip()
            if rid and rid in edited_ids:
                raise ValueError("重复需求编号 " + rid)
            edited_ids.add(rid)
            if rid in removed_set:
                raise ValueError(f"{rid} 在删除列表里，不能再修改")
            if rid and rid not in by_id:
                raise ValueError(f"要修改的需求 {rid} 不存在（可能已被删除）")
            text = _bounded(item.get("text"), MAX_TEXT, "需求正文")
            if not text:
                raise ValueError("需求正文不能为空")
            if re.search(r"[｜|]\s*原话\s*[:：]", text):
                raise ValueError("需求正文里不能包含「｜原话：」，那是出处标注的语法")
            kind = str(item.get("kind") or (by_id.get(rid) or {}).get("kind") or "functional").strip()
            if kind not in KINDS:
                raise ValueError("需求类型只能是 functional / non_functional / interface / data / other / constraint / acceptance")
            priority = str(item.get("priority") or (by_id.get(rid) or {}).get("priority") or "P1").strip().upper()
            if priority not in PRIORITIES:
                raise ValueError("优先级只能是 P0 / P1 / P2")
            module = _bounded(item.get("module", (by_id.get(rid) or {}).get("module")), MAX_MODULE, "模块名") or "通用"
            if "quote" in item and item.get("quote") is not None:
                quote = _bounded(item.get("quote"), MAX_QUOTE, "原话")
            else:
                quote = str((by_id.get(rid) or {}).get("quote") or "").strip()
            if len(quote) > MAX_QUOTE:
                raise ValueError(f"原话过长（最多 {MAX_QUOTE} 字）")
            if rid:
                current = by_id[rid]
                before = {key: str(current.get(key) or "") for key in ("text", "module", "kind", "priority", "quote")}
                after = {"text": text, "module": module, "kind": kind, "priority": priority, "quote": quote}
                if before != after:
                    current.update(after)
                    changed.append(rid)
                    if rid not in manual:
                        manual.append(rid)
            else:
                if len(requirements) >= MAX_REQUIREMENTS:
                    raise ValueError(f"需求条目过多（最多 {MAX_REQUIREMENTS} 条）")
                high += 1
                new_id = f"R-{high:03d}"
                new_req = {
                    "req_id": new_id, "text": text, "module": module, "kind": kind,
                    "priority": priority, "section": "人工补充", "line": 0, "quote": quote,
                }
                requirements.append(new_req)
                by_id[new_id] = new_req
                added.append(new_id)
                manual.append(new_id)

    for field, limit in (("constraints", 300), ("acceptance", 300)):
        if field in edits and edits.get(field) is not None:
            values = edits.get(field)
            if not isinstance(values, list):
                raise ValueError(f"{field} 应为字符串列表")
            cleaned = []
            for item in values:
                text = _bounded(item, limit, "约束/验收条件")
                if text:
                    cleaned.append(text)
            if len(cleaned) > MAX_LIST_ITEMS:
                raise ValueError(f"条目过多（最多 {MAX_LIST_ITEMS} 条）")
            data[field] = cleaned

    manual = [rid for rid in manual if rid in {str(r.get("req_id")) for r in requirements}]
    data["requirements"] = requirements
    _renumber_modules(data)
    data["questions"] = _questions(data)
    data["req_high_water"] = high
    markdown = preserve_counter(render_markdown(data), high)
    data["source_format"] = "markdown"
    data["raw_chars"] = len(markdown)
    data["spec_id"] = "SPEC-" + hashlib.md5(
        (str(data.get("product") or "") + "|" + markdown).encode("utf-8")).hexdigest()[:8].upper()
    return {
        "spec": data,
        "spec_text": markdown,
        "manual": manual,
        "changes": {"added": added, "changed": changed, "removed": removed},
        "impact": impact(render_markdown(spec), markdown, tasks),
    }
