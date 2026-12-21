"""右侧「流程助手」的离线大脑：不配模型也能问答、定位并改写需求规格。

这里只做确定性的事：用户写明编号（R-003）、章节号（2.2）或明确动作时，
直接定位到那一行/那一节，生成修改草案；看不懂的请求返回可操作的提示，
绝不猜着改。真正的写盘仍走 app.py 里已有的「预览 → 确认」链路。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

import doc_templates
import spec_edit
from spec_parser import parse_spec

REQ_LINE_RE = re.compile(
    r"^(?P<prefix>\s*[-*]\s+\[[Pp][012]\]\s+)(?P<rid>R-\d{3,})\s+(?P<body>.*)$", re.I)
QUOTE_SPLIT = "｜原话："
KIND_WORDS = (
    ("non_functional", r"性能|响应时间|并发|安全|权限|可用|兼容|可维护|稳定"),
    ("interface", r"接口|API|对接|回调|协议|第三方"),
    ("data", r"数据|字段|保存|存储|保存期限|精度"),
    ("acceptance", r"验收|测试用例|判定标准"),
    ("other", r"其他需求|补充说明"),
)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _rid(message: str) -> str:
    match = re.search(r"\bR-?(\d{3,})\b", message, re.I)
    return f"R-{int(match.group(1)):03d}" if match else ""


def _split_body(body: str) -> tuple[str, str]:
    if QUOTE_SPLIT in body:
        text, quote = body.split(QUOTE_SPLIT, 1)
        return text.strip(), QUOTE_SPLIT + quote.strip()
    return body.strip(), ""


def _clean_new_text(text: str) -> str:
    value = _norm(text)
    value = re.sub(r"^(?:为|成|如下|下面这样)\s*", "", value)
    value = re.sub(r"[，,]?\s*(?:其他|其余)(?:内容|部分|不变|不动)。?$", "", value)
    return value.strip(" 。；;，,").strip()


def _lines(spec_text: str) -> List[str]:
    return str(spec_text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")


def find_requirement(spec_text: str, rid: str) -> Optional[Dict[str, Any]]:
    """在 Markdown 里定位一条需求，返回所在行、正文、原话与优先级。"""
    target = _rid(rid)
    if not target:
        return None
    for index, line in enumerate(_lines(spec_text)):
        match = REQ_LINE_RE.match(line)
        if not match or match.group("rid").upper() != target:
            continue
        text, quote = _split_body(match.group("body"))
        return {"line": index, "rid": target, "prefix": match.group("prefix"),
                "text": text, "quote": quote,
                "priority": re.search(r"\[([Pp][012])\]", match.group("prefix")).group(1).upper()}
    return None


def _next_rid(spec_text: str) -> str:
    numbers = [int(m.group(1)) for m in re.finditer(r"\bR-?(\d{3,})\b", spec_text, re.I)]
    numbers.extend(int(n) for n in re.findall(r"<!-- req-high-water: (\d{1,12}) -->", spec_text))
    return f"R-{max(numbers, default=0) + 1:03d}"


def _kind_for(message: str) -> str:
    for kind, pattern in KIND_WORDS:
        if re.search(pattern, message):
            return kind
    return "functional"


def _insert_section(lines: List[str], heading_number: int, heading: str, block: List[str]) -> bool:
    prefix = f"## {heading_number} "
    for index, line in enumerate(lines):
        if line.startswith(prefix) and doc_templates.strip_numbering(line[3:]) == heading:
            end = len(lines)
            for later in range(index + 1, len(lines)):
                if lines[later].startswith("## "):
                    end = later
                    break
            lines[end:end] = [""] + block + [""]
            return True
    return False


def _insert_other(lines: List[str], block: List[str]) -> bool:
    for index, line in enumerate(lines):
        if line.startswith("## 8 ") or line.startswith("## 9 "):
            lines[index:index] = [""] + block
            return True
    lines.extend([""] + block)
    return True


def _append_acceptance(lines: List[str], block: List[str]) -> bool:
    for index, line in enumerate(lines):
        if line.startswith("## 9 "):
            lines[index:index] = block + [""]
            return True
    lines.extend(block)
    return True


def replace_requirement(spec_text: str, rid: str, new_text: str,
                        priority: Optional[str] = None) -> Optional[str]:
    found = find_requirement(spec_text, rid)
    if not found or not _clean_new_text(new_text):
        return None
    lines = _lines(spec_text)
    pri = (priority or found["priority"]).upper()
    lines[found["line"]] = f"- [{pri}] {found['rid']} {_clean_new_text(new_text)}{found['quote']}"
    return "\n".join(lines).strip() + "\n"


def delete_requirement(spec_text: str, rid: str) -> Optional[str]:
    found = find_requirement(spec_text, rid)
    if not found:
        return None
    lines = _lines(spec_text)
    lines.pop(found["line"])
    lines = [line for line in lines if not re.match(rf"^- {re.escape(found['rid'])}[：:]", line.strip())]
    return "\n".join(lines).strip() + "\n"


def add_requirement(spec_text: str, text: str, kind: Optional[str] = None,
                    priority: str = "P1") -> Optional[str]:
    value = _clean_new_text(text)
    if not value:
        return None
    kind = kind or _kind_for(value)
    rid = _next_rid(spec_text)
    line = spec_edit._req_line({"req_id": rid, "text": value, "priority": priority.upper(),
                                "kind": kind, "quote": ""})
    lines = _lines(spec_text)
    if kind == "functional":
        numbers = [int(m.group(1)) for m in re.finditer(r"^### 3\.(\d+)\s", "\n".join(lines), re.M)]
        heading = f"### 3.{max(numbers, default=0) + 1} 对话新增"
        for index, item in enumerate(lines):
            if item.startswith("## 4 "):
                lines[index:index] = [heading, line, ""]
                break
        else:
            lines.extend([heading, line])
    elif kind == "non_functional":
        _insert_section(lines, 4, "非功能需求", [line])
    elif kind == "interface":
        _insert_section(lines, 5, "接口需求", [line])
    elif kind == "data":
        _insert_section(lines, 6, "数据需求", [line])
    elif kind == "acceptance":
        _append_acceptance(lines, [line])
    else:
        _insert_other(lines, [line])
    return "\n".join(lines).strip() + "\n"


def replace_section(spec_text: str, title: str, new_text: str) -> Optional[str]:
    """替换某个章节的正文（保留标题，替换到下一个同级或更浅标题之前）。"""
    target = doc_templates.strip_numbering(title)
    if not target or not _norm(new_text):
        return None
    lines = _lines(spec_text)
    for index, line in enumerate(lines):
        match = re.match(r"^(#{2,6})\s+(.+?)\s*$", line)
        if not match or doc_templates.strip_numbering(match.group(2)) != target:
            continue
        level = len(match.group(1))
        end = len(lines)
        for later in range(index + 1, len(lines)):
            other = re.match(r"^(#{2,6})\s+", lines[later])
            if other and len(other.group(1)) <= level:
                end = later
                break
        block = [part.strip() for part in re.split(r"[；;]", new_text) if part.strip()]
        rendered = [f"- {part}" for part in block] if len(block) > 1 else [block[0] if block else ""]
        return "\n".join(lines[: index + 1] + [""] + rendered + [""] + lines[end:]).strip() + "\n"
    return None


def _validated(spec_text: str, draft: str) -> str:
    """用现有规格门禁复核一遍，不让对话改出解析不了的稿子。"""
    import requirements_workflow

    candidate = {"draft": spec_text, "phase": "proposal_pick", "feedback": [], "user_edits": []}
    requirements_workflow.apply_spec_edit(candidate, draft)
    return candidate["draft"]


def plan_edit(message: str, spec_text: str, page: str = "") -> Optional[Dict[str, Any]]:
    """把一句修改意见翻译成预览草案；看不懂就返回 None，让调用方给提示。"""
    text = _norm(message)
    if not text:
        return None
    rid = _rid(text)
    draft: Optional[str] = None
    locations: List[str] = []
    reply = ""

    if rid and re.search(r"删除|去掉|移除|删掉|不要这?条", text):
        found = find_requirement(spec_text, rid)
        if not found:
            return {"action": "reply", "reply": f"没找到 {rid}。当前规格里的编号可以用「查看需求列表」确认。"}
        draft = delete_requirement(spec_text, rid)
        locations = [f"{rid} 原正文：{found['text'][:60]}"]
        reply = f"定位到 {rid}，准备删除这条需求。删除后若有任务仍引用它，追溯门禁会拦下重排。"
    elif rid and re.search(r"优先级\s*(?:改成|改为|设为)?\s*P[012]|(?:改成|改为|设为)\s*P[012]", text, re.I):
        match = re.search(r"P([012])", text, re.I)
        found = find_requirement(spec_text, rid)
        if not found or not match:
            return {"action": "reply", "reply": f"没找到要改优先级的 {rid}。"}
        draft = replace_requirement(spec_text, rid, found["text"], f"P{match.group(1)}")
        locations = [f"{rid} 优先级 {found['priority']} → P{match.group(1)}"]
        reply = f"定位到 {rid}，准备把优先级改成 P{match.group(1)}。"
    elif rid and re.search(r"改成|改为|替换为|重写为|写成", text):
        found = find_requirement(spec_text, rid)
        if not found:
            return {"action": "reply", "reply": f"没找到 {rid}。请确认编号，或先问我「有哪些需求」。"}
        marker = re.search(r"改成|改为|替换为|重写为|写成", text)
        value = _clean_new_text(text[marker.end():])
        if not value:
            return {"action": "reply", "reply": f"你想把 {rid} 改成什么？请直接写出新正文。"}
        if re.search(r"[｜|]\s*原话\s*[:：]", value):
            return {"action": "reply", "reply": "需求正文里不能包含「｜原话：」，那是出处标注语法；请只写新正文。"}
        draft = replace_requirement(spec_text, rid, value)
        locations = [f"{rid} 原正文：{found['text'][:60]}", f"改为：{value[:60]}"]
        reply = f"定位到 {rid}，准备改写这条需求；优先级与原话标注保持不变。"
    elif re.search(r"新增|增加|添加|补充", text) and re.search(r"需求|验收|接口|数据|功能|约束", text):
        value = re.sub(r"^(?:新增|增加|添加|补充)(?:一条|一个)?\s*", "", text)
        value = re.sub(r"^(?:非功能|功能|接口|数据|其他|验收)?\s*需求\s*[:：]\s*", "", value)
        value = re.sub(r"^(?:非功能|功能|接口|数据|其他|验收)\s*[:：]\s*", "", value)
        value = _clean_new_text(value)
        if not value:
            return {"action": "reply", "reply": "请写出要新增的具体内容，例如「新增需求：导出 PDF 时保留原文页码」。"}
        if re.search(r"[｜|]\s*原话\s*[:：]", value):
            return {"action": "reply", "reply": "需求正文里不能包含「｜原话：」，请只写需求内容。"}
        kind = _kind_for(text)
        priority = "P0" if re.search(r"P0|必须|一定", text, re.I) else "P1"
        draft = add_requirement(spec_text, value, kind, priority)
        locations = [f"{doc_templates_label(kind)}：{value[:60]}"]
        reply = f"准备在「{doc_templates_label(kind)}」章节新增一条 {priority} 需求。"
    elif re.search(r"把|将|将?第", text) and re.search(r"改成|改为|替换为", text):
        match = re.search(r"(?:把|将)?\s*(?:第)?([\d]+(?:\.[\d]+)*)\s*\.?\s*([\u4e00-\u9fffA-Za-z ]{2,18}?)\s*(?:改成|改为|替换为)\s*(.+)", text)
        if match:
            title = match.group(2).strip()
            draft = replace_section(spec_text, title, match.group(3))
            locations = [f"{match.group(1)} {title} → {_norm(match.group(3))[:60]}"]
            reply = f"定位到「{title}」，准备替换这一节的正文。"
    else:
        fallback = _document_format(spec_text, text)
        if fallback is None:
            return None
        draft = fallback
        locations = ["7.1 约束：首版支持的文件格式"]
        reply = "定位到首版文件格式约束，准备补上 Word。"

    if not draft:
        return {"action": "reply", "reply": "没有定位到可改的位置。请写明需求编号（如 R-003）或章节名。"}
    try:
        draft = _validated(spec_text, draft)
    except ValueError as exc:
        return {"action": "reply", "reply": f"这次修改没通过规格检查：{exc}"}
    return {"target": "requirements", "label": "需求规格", "draft": draft,
            "locations": locations, "reply": reply}


def doc_templates_label(kind: str) -> str:
    return {"functional": "功能需求", "non_functional": "非功能需求", "interface": "接口需求",
            "data": "数据需求", "acceptance": "验收标准", "other": "其他需求"}.get(kind, "功能需求")


def _document_format(spec_text: str, message: str) -> Optional[str]:
    from workflow_revision import document_format_edit
    return document_format_edit(spec_text, message)


def try_answer(question: str, spec_text: str, tasks: Optional[List[Dict[str, Any]]] = None,
               pending: Optional[List[Dict[str, Any]]] = None,
               design: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """只回答能从当前资料里查到的事实；查不到返回 None，交给模型或提示示例。"""
    text = _norm(question)
    # 含明确修改动词的句子是「指令」，不是「查询」；先让 plan_edit 去定位。
    if re.search(r"改成|改为|替换为|重写为|写成|删除|去掉|移除|删掉|新增|增加|添加|补充|优先级", text):
        return None
    parsed = parse_spec(spec_text)
    reqs = parsed.requirements or []
    if re.search(r"等你处理|待办|待确认问题|卡在哪", text):
        items = pending or []
        if not items:
            return "当前没有「等你处理」的事项。"
        return "当前有 " + str(len(items)) + " 件事等你处理：" + "；".join(
            f"{item.get('type_label') or item.get('type')}：{item.get('title')}" for item in items[:6])
    if re.search(r"施工图|设计规格", text):
        if not design:
            return "这个会话还没有施工图。先让需求规格通过评审，再生成《产品设计规格书》。"
        phase = design.get("phase") or "未生成"
        return f"施工图当前状态：{phase}。" + (
            "需求规格改过，旧图已作废，需要重新生成并通过评审。" if design.get("stale") else "")
    found = find_requirement(spec_text, text)
    if found:
        return f"{found['rid']}（{found['priority']}）：{found['text']}" + (
            "｜原话：" + found["quote"].split(QUOTE_SPLIT, 1)[-1] if found["quote"] else "")
    if re.search(r"多少条|几个需求|统计|需求列表|有哪些需求", text):
        kinds: Dict[str, int] = {}
        for req in reqs:
            kinds[doc_templates_label(req.kind)] = kinds.get(doc_templates_label(req.kind), 0) + 1
        parts = [f"{key} {value} 条" for key, value in kinds.items()]
        return f"当前规格共 {len(reqs)} 条需求：" + "、".join(parts) + "。"
    if re.search(r"模块", text):
        names = [m.get("name") or m.get("module_id") for m in (parsed.modules or [])]
        return "当前模块：" + ("、".join(str(n) for n in names if n) or "未识别到模块") + "。"
    if re.search(r"验收|判定标准", text):
        rows = parsed.acceptance or []
        return "当前验收标准 " + str(len(rows)) + " 条：" + "；".join(str(x)[:80] for x in rows[:5])
    if re.search(r"约束", text):
        rows = parsed.constraints or []
        return "当前约束 " + str(len(rows)) + " 条：" + "；".join(str(x)[:100] for x in rows[:5])
    if re.search(r"追溯|覆盖|断链|漏做|漏了任务|没任务", text):
        covered = {ref.get("req_id") for task in (tasks or []) for ref in task.get("source_refs", [])}
        missing = [r.req_id for r in reqs if r.req_id and r.req_id not in covered]
        return ("每条需求都有任务承接。" if not missing else
                f"有 {len(missing)} 条需求暂未定位到承接任务：{('、'.join(missing[:8]))}。")
    if re.search(r"任务|TODO|T-\d+", text, re.I):
        rows = tasks or []
        return "当前有 " + str(len(rows)) + " 个任务：" + "；".join(
            f"{t.get('task_id')} {t.get('title')}" for t in rows[:6])
    return None


def answer(question: str, spec_text: str, tasks: Optional[List[Dict[str, Any]]] = None,
           pending: Optional[List[Dict[str, Any]]] = None,
           design: Optional[Dict[str, Any]] = None) -> str:
    """try_answer 的兜底版本：查不到时给出可用指令示例，不假装回答。"""
    return try_answer(question, spec_text, tasks, pending, design) or (
        "我可以查当前规格、需求编号、模块、验收、约束、任务、追溯和施工图状态；"
        "也可以直接说「把 R-003 改成…」「新增需求：…」「删除 R-005」。"
        "这次没看懂你的问题，请写得更具体一点。")
