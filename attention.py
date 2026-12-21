"""项目级「等你处理」清单：只读汇总，不改任何状态。

现在要让用户回答、审批、签收、兜底的事情，散在不同的落盘文件里：
- <PROJECTS>/_workflow/<sid>/state.json（需求会话 / 交付会话）
- <PROJECTS>/_workflow/<sid>/design.json（需求会话旁边的施工图）

这个模块只把它们收成一张清单：每条给出「什么事、在哪个会话、去处理」。不写文件、
不动 revision、不推进流程——处理完一件事刷新页面，对应条目自然消失。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List

import delivery_workflow

GROUP_LABEL = {"blocking": "卡住流程", "confirm": "等你确认", "later": "可以稍后处理"}
GROUP_ORDER = {"blocking": 0, "confirm": 1, "later": 2}

TYPE_LABEL = {
    "clarify": "待回答",
    "review": "审查退回",
    "pick": "待选方案",
    "decision": "待裁决",
    "waiting": "流程卡住",
    "signoff": "待签收",
    "paused": "已暂停",
    "design_stale": "施工图过期",
    "design_review": "施工图待批准",
    "design_fix": "施工图有阻断项",
    "pending_task": "任务待确认",
}


def _read(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _brief(text: Any, limit: int = 60) -> str:
    line = re.sub(r"\s+", " ", str(text or "")).strip()
    return line if len(line) <= limit else line[: limit - 1] + "…"


def _item(kind: str, group: str, title: str, detail: Any, sid: str, session_kind: str,
          updated_at: str) -> Dict[str, Any]:
    return {
        "type": kind,
        "type_label": TYPE_LABEL.get(kind, kind),
        "group": group,
        "group_label": GROUP_LABEL.get(group, group),
        "title": title,
        "detail": _brief(detail, 160),
        "session_id": sid,
        "session_kind": session_kind,
        "updated_at": updated_at,
    }


def _first_blocking(design: Dict[str, Any]) -> str:
    blocking = (design.get("audit") or {}).get("blocking") or []
    for entry in blocking:
        if isinstance(entry, dict) and str(entry.get("detail") or "").strip():
            return str(entry["detail"])
    return "可施工性评审有阻断项，请调整后重新生成"


def _collect_design(base: Path, sid: str, updated_at: str, items: List[Dict[str, Any]]) -> None:
    design = _read(base / "design.json")
    if not isinstance(design, dict):
        return
    phase = str(design.get("phase") or "")
    stamp = str(design.get("at") or design.get("approved_at") or updated_at)
    if phase == "stale" or design.get("stale"):
        items.append(_item("design_stale", "confirm", "施工图已作废，需要重新生成",
                           design.get("stale_reason") or "需求规格已修改，旧施工图作废，请重新生成并通过评审",
                           sid, "requirements", stamp))
    elif phase == "review":
        items.append(_item("design_review", "confirm", "施工图等你批准",
                           "可施工性评审已通过，批准后才能送入编排", sid, "requirements", stamp))
    elif phase == "draft":
        items.append(_item("design_fix", "confirm", "施工图有阻断项，还不能批准",
                           _first_blocking(design), sid, "requirements", stamp))


def _collect_requirements(session: Dict[str, Any], base: Path, items: List[Dict[str, Any]]) -> None:
    state = session.get("state") or {}
    sid = str(session.get("id") or base.name)
    updated = str(session.get("updated_at") or "")
    phase = str(state.get("phase") or "")
    question = str(state.get("question") or "").strip()
    if phase == "clarification" and question:
        items.append(_item("clarify", "blocking", "回答需求澄清问题", question,
                           sid, "requirements", updated))
    elif phase == "review":
        feedback = [str(entry).strip() for entry in (state.get("feedback") or [])
                    if str(entry).strip()]
        if feedback:
            items.append(_item("review", "blocking", "审查退回，等你补充规格", feedback[0],
                               sid, "requirements", updated))
    elif phase == "proposal_pick":
        names = [str(p.get("name") or "").strip()
                 for p in (state.get("debate") or {}).get("proposals") or []
                 if isinstance(p, dict) and str(p.get("name") or "").strip()]
        detail = ("候选：" + " / ".join(names[:6])) if names else "讨论方案已出，等你选一个方案定稿"
        items.append(_item("pick", "blocking", "选一个方案，规格才能定稿", detail,
                           sid, "requirements", updated))
    elif phase == "decision" and question:
        items.append(_item("decision", "blocking", "讨论卡住，等你裁决", question,
                           sid, "requirements", updated))
    if str(session.get("publish_error") or "").strip():
        items.append(_item("waiting", "blocking", "规格没能写回本地工作区",
                           session["publish_error"], sid, "requirements", updated))
    _collect_design(base, sid, updated, items)


def _collect_delivery(session: Dict[str, Any], items: List[Dict[str, Any]]) -> None:
    state = session.get("state") or {}
    sid = str(session.get("id") or "")
    updated = str(session.get("updated_at") or "")
    status = str(state.get("status") or "")
    if state.get("paused"):
        reason = str(state.get("pause_reason") or "").strip()
        items.append(_item("paused", "later", "交付流程已暂停",
                           (reason + "（点继续可接着跑）") if reason else "点继续可接着跑",
                           sid, "delivery", updated))
    elif status == "waiting":
        question = str(state.get("question") or "").strip()
        items.append(_item("waiting", "blocking", "流程卡住了，等你处理",
                           question or "请打开会话查看原因并补充处理意见",
                           sid, "delivery", updated))
    elif delivery_workflow.requires_signoff(state):
        items.append(_item("signoff", "confirm", "签收交付物",
                           "交付已通过审查；签收后才会写回项目并允许打包下载",
                           sid, "delivery", updated))
    pending = [task for task in (state.get("tasks") or [])
               if isinstance(task, dict) and task.get("status") == "pending"]
    if pending:
        reasons = list(dict.fromkeys(
            str(task.get("pending_reason") or "").strip()
            for task in pending if str(task.get("pending_reason") or "").strip()))
        detail = "；".join(reasons[:3]) or "这些任务缺少出处或验收条件，需要你确认"
        items.append(_item("pending_task", "later", f"{len(pending)} 个任务待确认", detail,
                           sid, "delivery", updated))


def pending(project_id: str, workflow_dir: Any) -> List[Dict[str, Any]]:
    """汇总该项目下所有「等你处理」的事项。按「卡住流程 > 等你确认 > 可稍后」排序，同档新的在前。"""
    root = Path(workflow_dir)
    if not project_id or not root.is_dir():
        return []
    items: List[Dict[str, Any]] = []
    for state_file in root.glob("*/state.json"):
        session = _read(state_file)
        if not isinstance(session, dict) or session.get("project_id") != project_id:
            continue
        if session.get("kind") == "requirements":
            _collect_requirements(session, state_file.parent, items)
        elif session.get("kind") == "delivery":
            _collect_delivery(session, items)
    items.sort(key=lambda item: item.get("updated_at") or "", reverse=True)
    items.sort(key=lambda item: GROUP_ORDER.get(item.get("group") or "", 9))
    return items
