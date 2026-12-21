"""Resolve conversation targets and trace changed requirements to saved tasks."""
import difflib
import json
import re

from spec_parser import parse_spec

LABELS = {"requirements": "需求规格", "design": "设计规格", "tasks": "开发任务", "tests": "测试用例"}

def is_document_scope_change(message):
    """Recognize declarative first-release document support requests."""
    return bool(re.search(r"第[一1]版|首版|一期", message)
                and re.search(r"支持|接收|接受", message)
                and re.search(r"word|docx?|pptx?|pdf", message, re.I)
                and not re.search(r"[？?]|是否|能否|可以吗|吗[。！!]?$", message))

def document_format_edit(spec, message):
    """Expand an explicit first-release document format list in place."""
    if not re.fullmatch(
        r"\s*(?:第[一1]版本?|首版|一期)\s*(?:可以|要|需(?:要)?|应|也)?\s*支持\s*"
        r"(?:(?:word|docx?|pptx?|pdf)[\s、,/，和与及]*)+等?[。！!]?\s*",
        message, re.I,
    ):
        return None
    requested = set(re.findall(r"word|docx?|pptx?|pdf", message, re.I))
    if not any(item.lower() in {"word", "doc", "docx"} for item in requested):
        return None
    matches = list(re.finditer(
        r"^(?P<prefix>[ \t]*[-*][ \t]+(?:第[一1]版|首版|一期)仅支持文本型)"
        r"(?P<formats>PDF[ /、]+PPT|PPT[ /、]+PDF)(?=[，。；,; \t]|$)",
        spec, re.M | re.I,
    ))
    if len(matches) != 1:
        return None
    match = matches[0]
    end = match.end("formats")
    return spec[:end] + "/Word" + spec[end:]


def target_for(message, page, previous=None):
    explicit = {
        "requirements": r"(?:^|改|修改|更新)(?:需求规格|需求规则|产品需求)",
        "design": r"(?:^|改|修改|更新)(?:设计规格|施工图|接口设计|数据模型)",
        "tasks": r"(?:拆分?|合并|新增|修改|调整|^)(?:开发任务|任务清单|任务\s*T-?\d+)|\bT-\d+\b",
        "tests": r"(?:^|补|改|增加|新增|修改)(?:测试用例|权限测试|验收用例|测)",
    }
    matched = [stage for stage, pattern in explicit.items() if re.search(pattern, message)]
    if len(matched) > 1:
        raise ValueError("这条消息涉及多个阶段，请先明确要修改哪一份产物。")
    if matched:
        return matched[0]
    if re.search(r"只能|才能|才可以|仅限|只有|谁可以|谁能", message):
        return "requirements"
    return previous or {"design": "design", "tasks": "tasks", "plan": "tasks", "quality": "tests"}.get(page, "requirements")


def difference(before, after):
    return "\n".join(difflib.unified_diff(before.splitlines(), after.splitlines(),
                                          fromfile="当前版本", tofile="修改草案", lineterm=""))


def is_advice_question(message):
    """Protect clear comparisons from being treated as document edits."""
    return bool(re.search(r"还是.+(?:更合适|更好|更合理|更稳)|哪个(?:更合适|更好|更合理)", message)
                and not re.search(r"改成|改为|选定|就用|请修改|帮我改", message))


def answer_question(client, message, requirements, history, pending):
    return client.chat([
        {"role": "system", "content": "直接回答用户关于项目的问题。依据当前规格和待确认差异说明建议与原因。不要编辑规格，也不要声称已保存修改。"},
        *history,
        {"role": "user", "content": json.dumps({"question": message, "requirements": requirements,
                                                "pending_diff": pending.get("diff", "")}, ensure_ascii=False)},
    ]).strip()


def plan_edit(client, message, page, requirements, design, tasks, tests, previous,
              history=None, draft=None):
    evidence = {
        "message": message, "page": page, "previous_target": previous,
        "conversation": history or [], "pending_draft": draft or {},
        "requirements": requirements,
        "design": design,
        "tasks": [{key: task.get(key) for key in
                   ("task_id", "title", "description", "source_refs", "acceptance_criteria")} for task in tasks],
        "tests": tests,
    }
    return client.chat_json(
        "你是项目对话助手。先判断用户在提问、讨论建议、要求修改，还是在回答上一轮澄清。"
        "提问、讨论、查看差异或询问影响时正常回答，返回 action=reply 和 reply，保留已有草案。"
        "需要补充关键条件时返回 action=reply 和具体问题。"
        "用户明确要求新增、删除或改动，或明确答复上一轮修改所需条件时，返回 action=edit。"
        "结合对话与待确认草案理解‘它’、‘刚才那条’和简短答复。用户无需指出行号。"
        "产品范围或业务规则变更优先改需求规格。为同一个请求定位所有重复、冲突或依赖的表述，"
        "覆盖功能、约束、数据、接口和验收标准。只返回 JSON 对象，字段为 target"
        "（requirements/design/tasks/tests）、task_id（任务编号或空）、"
        "locations（字符串数组，逐项写待改章节和变更内容）、task_ids（受影响的现有任务编号数组）。"
        "编辑时也返回 reply，简要说明理解。不得自行决定用户未限定的范围。",
        json.dumps(evidence, ensure_ascii=False), retries=0)


def requirement_impact(before, after, tasks):
    old = parse_spec(before).requirements
    new = parse_spec(after).requirements
    new_content = {(r.kind, r.module, r.text) for r in new}
    changed = {r.req_id for r in old if (r.kind, r.module, r.text) not in new_content}
    return [task for task in tasks if any(
        ref.get("req_id") in changed for ref in task.get("source_refs", []))]


def impact_for(stage, before, after, tasks):
    affected = requirement_impact(before, after, tasks) if stage == "requirements" else []
    diff_lines = difference(before, after).splitlines()
    if stage == "design":
        changed = [line[1:] for line in diff_lines
                   if line.startswith(("+", "-")) and not line.startswith(("+++", "---"))]
        mentions = set(re.findall(r"\b(?:REQ|R|T)-[A-Z0-9-]+\b", "\n".join(changed), re.I))
        affected = [task for task in tasks if task["task_id"] in mentions or any(
            ref.get("req_id") in mentions for ref in task.get("source_refs", []))]
    claim_change = stage == "requirements" and any(
        "认领" in line and re.search(r"只有|仅|才能|才可以", line) and re.search(r"审核通过|通过审核|认证通过|通过认证", line)
        for line in diff_lines
        if line.startswith("+") and not line.startswith("+++"))
    if claim_change:
        known = {task["task_id"] for task in affected}
        affected += [task for task in tasks if task["task_id"] not in known and "认领" in task.get("title", "")]
        tests = [
            {"id": "claim-approved", "title": "审核通过的救助者认领待处理任务，预期认领成功"},
            {"id": "claim-unapproved", "title": "未通过审核的用户尝试认领，预期拒绝且任务保持待处理"},
        ]
    else:
        tests = [{"id": task["task_id"] + ":" + str(index), "title": criterion}
                 for task in affected for index, criterion in enumerate(task.get("acceptance_criteria", []), 1)]
    return {"tasks": [{"id": t["task_id"], "title": t["title"]} for t in affected], "tests": tests}
