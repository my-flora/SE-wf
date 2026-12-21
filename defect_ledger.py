"""缺陷台账：把每轮审查报出的问题记成"条目"，让"第几条修没修好"可回答。

为什么要有这个模块
------------------
原来的口径是"本轮审查零问题才算过"：`state["issues"]` 每轮清空重算，结案条件是整轮干净。
这等于把返工当成**整包核销**——只要还有一条没修好，其余已经修好的条目也在同一轮里被重算、
被重审、被重跑。代价有四笔：正确区域被重写导致已有证据作废、改一处坏一处的回归风险被外包给
模型、进度只能报"第 N 轮返工"、以及"集合一直在换但始终不空"的振荡落进停滞检测的盲区。

这个模块只做一件事：从 `state["history"]`（每轮的 issues + evidence）投影出一份台账，
给每条缺陷一个**跨轮稳定的身份**和**独立的状态**，并把它自己的结案证据挂上去。

两个刻意的取舍
--------------
1. **不自称"逐条核销"**。真正的逐条核销要求"改一处、只验这一条"，那要改返工的执行方式
   （定向 patch + 单条复验），不在本模块能力范围内。本模块能给出的最强结论是：
   这条还开着 / 已关 / 关了又开，以及它的结案是"有证据"还是"仅因未再报出"。
   后者标 `unverified`，不假装是核销——把弱结案说成结案，比不记台账更危险。
2. **不改控制流**。这里全是纯函数，输入历次快照，输出可 JSON 化的事实。
   要不要因振荡转人工，由调用方决定（`delivery_workflow` 里只有一处 if）。
"""
from __future__ import annotations

import hashlib
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

import metrics

STATUS_OPEN = "open"
STATUS_CLOSED = "closed"

STATUS_LABELS = {
    STATUS_OPEN: "未关",
    STATUS_CLOSED: "已关",
}

CLOSURE_VERIFIED = "verified"       # 有该条对应的通过证据
CLOSURE_UNVERIFIED = "unverified"   # 只是因为"这一轮没再报出"

# 同一文件在一轮里"关掉一条、又新开一条"，最典型的成因就是改坏了别处：
# 关掉的那条本来是对的，新开的那条是这轮改出来的。
CHURN_WINDOW = 3                    # 判"关了又开"为振荡的轮次窗口


# ---------------------------------------------------------------- 身份

def normalize_message(text: Any) -> str:
    """归一化问题描述：折叠空白、统一大小写、截断。

    模型每轮复述同一条缺陷时，标点、空格、大小写都可能变。不归一化就认不出是同一件事，
    台账会变成"每轮新增若干条"，反而比不记更误导。
    """
    return re.sub(r"\s+", " ", str(text or "").strip()).lower()[:400]


def fingerprint_parts(issue: Dict[str, Any]) -> Tuple[Tuple[str, ...], str, str, str]:
    """跨轮身份：任务集合 + 位置 + 验收条件 + 归一化描述。

    与 `delivery_workflow._issue_fingerprint` 逐字同口径（那边用于同轮去重与停滞判定）。
    两边各写一份是刻意的：本模块不该反向依赖流程模块；口径漂移由测试直接比对两个函数兜住。
    """
    issue = issue or {}
    return (tuple(sorted(str(t) for t in (issue.get("task_ids") or []))),
            str(issue.get("path") or ""),
            str(issue.get("criterion") or ""),
            normalize_message(issue.get("message")))


def key(issue: Dict[str, Any]) -> str:
    """把身份压成一个字符串键：台账、事件、前端都要能直接当 key 用。

    描述本身不拼进键里（太长且含换行），用它的哈希前 12 位——碰撞概率远低于"两条缺陷
    除描述外一模一样"的概率，而那种情况本来就该合并。
    """
    tasks, path, criterion, message = fingerprint_parts(issue)
    digest = hashlib.sha1(message.encode("utf-8")).hexdigest()[:12]
    return "|".join([path, criterion, ",".join(tasks), digest])


# ---------------------------------------------------------------- 结案证据

def _check_summary(check: Dict[str, Any]) -> Dict[str, Any]:
    return {k: check[k] for k in ("kind", "ok", "method", "matched_test_id", "criterion", "path")
            if k in check}


def closure_of(item: Dict[str, Any], record: Dict[str, Any]) -> Dict[str, Any]:
    """判断"这一轮里，这条缺陷有没有拿到属于它自己的通过证据"。

    优先按验收条件（criterion）找：验收条件本身就是可独立复核的最小单位，平台已经把每条
    条件的引用核对结果连同 matched_test_id 一起落进 evidence。
    没有 criterion 时退回按文件路径找——比"什么都没查"强，但只是间接口径，同样标 verified，
    因为证据确实指向这个文件。
    都找不到就是 `unverified`：这条只是"这一轮没再报出"，可能是真修好了，也可能只是模型这轮
    没提到。两者的可信度差一个量级，不能混为一谈。
    """
    criterion = str(item.get("criterion") or "")
    path = str(item.get("path") or "")
    for check in record.get("evidence") or []:
        if not isinstance(check, dict) or check.get("ok") is not True:
            continue
        if criterion and str(check.get("criterion") or "") == criterion:
            return {"strength": CLOSURE_VERIFIED, "matched_by": "criterion",
                    "cycle": record.get("cycle"), "check": _check_summary(check)}
        if path and str(check.get("path") or "") == path:
            return {"strength": CLOSURE_VERIFIED, "matched_by": "path",
                    "cycle": record.get("cycle"), "check": _check_summary(check)}
    return {"strength": CLOSURE_UNVERIFIED, "matched_by": "", "cycle": record.get("cycle"),
            "why": "本轮没有这条对应的通过证据，只是没再报出"}


# ---------------------------------------------------------------- 台账构建

def _new_item(issue: Dict[str, Any], cycle: int) -> Dict[str, Any]:
    return {
        "key": key(issue),
        "message": str(issue.get("message") or "").strip()[:400],
        "path": str(issue.get("path") or ""),
        "criterion": str(issue.get("criterion") or ""),
        "task_ids": sorted(str(t) for t in (issue.get("task_ids") or [])),
        "reason": str(issue.get("reason") or ""),
        "severity": metrics.issue_severity(issue),
        "status": STATUS_OPEN,
        "status_label": STATUS_LABELS[STATUS_OPEN],
        "opened_cycle": cycle,
        "last_seen_cycle": cycle,
        "closed_cycle": 0,
        "reopened_count": 0,
        "reopened_at": [],
        "closure": {},
        "closures": [],
    }


def build(history: Sequence[Dict[str, Any]], resolutions: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """从历轮审查快照投影出缺陷台账。

    `history` 元素形如 `{"cycle": n, "issues": [...], "evidence": [...]}`，即
    `delivery_workflow` 里 `state["history"]` 的原样内容。缺字段一律按空处理——
    台账是旁路观测，不能因为老会话少一个键就把交付流程拖死。

    `resolutions` 是**逐条核销**的结果（`state["defect_resolutions"]`）。台账本身只是
    投影，不承载"人已经核对过"这件事；把它单独传进来而不是改写 history，
    是为了不伪造一轮并不存在的审查记录——审计链比好看的数字重要。
    """
    items: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    churn: List[Dict[str, Any]] = []
    cycles = 0

    for index, record in enumerate(history or []):
        if not isinstance(record, dict):
            continue
        cycle = int(record.get("cycle") or index + 1)
        cycles = max(cycles, cycle)
        present: Dict[str, Dict[str, Any]] = {}
        for issue in record.get("issues") or []:
            if not isinstance(issue, dict) or not str(issue.get("message") or "").strip():
                continue
            present[key(issue)] = issue

        closed_paths: Dict[str, str] = {}
        for k, item in items.items():
            if k in present or item["status"] == STATUS_CLOSED:
                continue
            item["status"] = STATUS_CLOSED
            item["status_label"] = STATUS_LABELS[STATUS_CLOSED]
            item["closed_cycle"] = cycle
            item["closure"] = closure_of(item, record)
            item["closures"].append({"cycle": cycle, "strength": item["closure"].get("strength"),
                                     "matched_by": item["closure"].get("matched_by", "")})
            if item["path"]:
                closed_paths[item["path"]] = k

        opened_paths: Dict[str, str] = {}
        for k, issue in present.items():
            item = items.get(k)
            if item is None:
                item = _new_item(issue, cycle)
                items[k] = item
                order.append(k)
                if item["path"]:
                    opened_paths.setdefault(item["path"], k)
                continue
            if item["status"] == STATUS_CLOSED:
                item["status"] = STATUS_OPEN
                item["status_label"] = STATUS_LABELS[STATUS_OPEN]
                item["reopened_count"] += 1
                item["reopened_at"].append(cycle)
                item["closed_cycle"] = 0
                item["closure"] = {}
            item["last_seen_cycle"] = cycle
            item["severity"] = metrics.issue_severity(issue)  # 同一处问题严重度可能被重新判定
            item["reason"] = str(issue.get("reason") or item["reason"])

        for path in sorted(set(closed_paths) & set(opened_paths)):
            churn.append({"cycle": cycle, "path": path,
                          "closed_key": closed_paths[path], "opened_key": opened_paths[path]})

    ledger = {
        "items": [items[k] for k in order],
        "cycles": cycles,
        "churn": churn,
        **_summarize([items[k] for k in order], churn),
    }
    apply_resolutions(ledger, resolutions)
    return ledger


def apply_resolutions(ledger: Dict[str, Any], resolutions: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """把逐条核销结论叠到台账上（就地修改并返回）。

    三条护栏，缺一条这套东西就会变成"把没修的标成修好了"：
    1. 只关 `open` 的条目；已经关过的不动，保留第一次结案的证据；
    2. 核销之后又出现过（`reopened_at` 里有更晚的轮次）或最后出现轮次晚于核销轮次，一律不认；
    3. 结案强度原样保留 `verified` / `unverified`，`verified` 只能来自真实复跑通过的检查，
       没有证据的一律 `unverified`，并把"为什么算关"写进 `why` 给人复核。
    """
    if not isinstance(resolutions, dict) or not resolutions:
        return ledger
    for item in (ledger or {}).get("items") or []:
        entry = resolutions.get(item.get("key"))
        if not isinstance(entry, dict) or item.get("status") != STATUS_OPEN:
            continue
        applied = int(entry.get("applied_cycle") or 0)
        if applied and int(item.get("last_seen_cycle") or 0) > applied:
            continue
        if any(int(c) > applied for c in (item.get("reopened_at") or [])):
            continue
        strength = str(entry.get("strength") or "")
        if strength not in (CLOSURE_VERIFIED, CLOSURE_UNVERIFIED):
            strength = CLOSURE_UNVERIFIED
        closed_cycle = applied or int(item.get("last_seen_cycle") or 0)
        item["status"] = STATUS_CLOSED
        item["status_label"] = "已关（逐条核销）"
        item["closed_cycle"] = closed_cycle
        item["closure"] = {
            "strength": strength,
            "matched_by": str(entry.get("matched_by") or "manual"),
            "cycle": closed_cycle,
            "why": str(entry.get("why") or "")[:300],
            "check": entry.get("check") or {},
        }
        item["closures"].append({"cycle": closed_cycle, "strength": strength,
                                 "matched_by": item["closure"]["matched_by"]})
        item["resolution"] = {"by": str(entry.get("by") or "逐条核销")[:80],
                              "at": str(entry.get("at") or "")[:40]}
    ledger.update(_summarize(ledger.get("items") or [], ledger.get("churn") or []))
    return ledger


def _summarize(items: List[Dict[str, Any]], churn: List[Dict[str, Any]]) -> Dict[str, Any]:
    open_items = [i for i in items if i["status"] == STATUS_OPEN]
    closed = [i for i in items if i["status"] == STATUS_CLOSED]
    return {
        "summary": {
            "total": len(items),
            "open": len(open_items),
            "closed": len(closed),
            "blocking_open": len([i for i in open_items if i["severity"] == "blocking"]),
            "verified_closed": len([i for i in closed if i["closure"].get("strength") == CLOSURE_VERIFIED]),
            "unverified_closed": len([i for i in closed if i["closure"].get("strength") != CLOSURE_VERIFIED]),
            "reopened": len([i for i in items if i["reopened_count"]]),
            "churn": len(churn),
        }
    }


def summary(ledger: Dict[str, Any]) -> Dict[str, Any]:
    return dict((ledger or {}).get("summary") or {})


# ---------------------------------------------------------------- 振荡识别

def oscillation(ledger: Dict[str, Any], window: int = CHURN_WINDOW) -> Dict[str, Any]:
    """找出"在原地来回改"的证据。

    停滞检测（`review_digest` 未变 + 指纹集合相同）只认"什么都没变"。但返工最常见的失败
    形态恰恰是**一直在变**：这条关掉、那条新开，工作区每轮都不同，指纹集合每轮都不同，
    于是永不触发停滞，也永不收敛。

    两种形态都算：
      - reopened：同一条缺陷在窗口内关了又开，说明修复没真正解决问题；
      - churn：同一文件在同一轮里"关掉一条、又新开一条"，说明改这处弄坏了那处。
    两个都没有才算在收敛。
    """
    items = (ledger or {}).get("items") or []
    reopened = []
    for item in items:
        reopens = item.get("reopened_at") or []
        closures = item.get("closures") or []
        if not reopens or not closures:
            continue
        # 只量"最近一次关 → 最近一次重开"这一段：隔了六轮才重新出现，也仍然是同一条没解决，
        # 但把窗口开得太大，会让一个早就稳定的老问题永久拖住收敛判断。
        if int(reopens[-1]) - int(closures[-1].get("cycle") or 0) <= window:
            reopened.append(item)
    churn = list((ledger or {}).get("churn") or [])
    return {
        "is_oscillating": bool(reopened or churn),
        "reopened": reopened,
        "churn": churn,
        "hint": _oscillation_hint(reopened, churn),
    }


def _oscillation_hint(reopened: List[Dict[str, Any]], churn: List[Dict[str, Any]]) -> str:
    parts: List[str] = []
    if reopened:
        sample = reopened[0]
        parts.append(f"「{sample['message'][:40]}」在第 {sample['opened_cycle']} 轮报出、"
                     f"第 {sample['reopened_at'][-1]} 轮重新报出")
    if churn:
        sample = churn[-1]
        parts.append(f"第 {sample['cycle']} 轮在 {sample['path']} 上一关一开")
    return "；".join(parts)


# ---------------------------------------------------------------- 呈现

def render_markdown(ledger: Dict[str, Any], limit: int = 40) -> str:
    """台账 Markdown：复盘、导出、以及"带已知问题交付"时给人看的底稿。"""
    ledger = ledger or {}
    items = list(ledger.get("items") or [])
    stats = summary(ledger)
    if not items:
        return "### 缺陷台账\n\n（没有审查记录）\n"
    lines = [
        "### 缺陷台账",
        "",
        f"共 {stats.get('total', 0)} 条 ｜ 未关 {stats.get('open', 0)}"
        f"（阻断 {stats.get('blocking_open', 0)}）｜ 已关 {stats.get('closed', 0)}"
        f"（有证据 {stats.get('verified_closed', 0)} / 仅未再报 {stats.get('unverified_closed', 0)}）"
        f"｜ 关了又开 {stats.get('reopened', 0)} ｜ 同文件一关一开 {stats.get('churn', 0)}",
        "",
        "| # | 状态 | 严重度 | 位置 | 问题 | 开轮 | 关轮 | 重开 | 结案依据 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for index, item in enumerate(items[:limit], 1):
        closure = item.get("closure") or {}
        basis = {"verified": "有证据", "unverified": "仅未再报"}.get(closure.get("strength"), "—")
        status = item["status_label"]
        if item.get("reopened_count"):
            status += f"（重开 {item['reopened_count']}）"
        lines.append("| {} | {} | {} | {} | {} | {} | {} | {} | {} |".format(
            index, status, item["severity"], item.get("path") or "—",
            str(item.get("message") or "").replace("|", "/")[:60],
            item.get("opened_cycle") or "—", item.get("closed_cycle") or "—",
            item.get("reopened_count") or "—", basis))
    if len(items) > limit:
        lines.append(f"\n（另有 {len(items) - limit} 条未列出）")
    return "\n".join(lines) + "\n"


def open_task_ids(ledger: Dict[str, Any]) -> List[str]:
    """未关条目涉及的任务，供返工编排按台账派单时取用（当前仅作观测出口）。"""
    ids: List[str] = []
    for item in (ledger or {}).get("items") or []:
        if item.get("status") != STATUS_OPEN:
            continue
        for tid in item.get("task_ids") or []:
            if tid not in ids:
                ids.append(tid)
    return ids


def cluster(ledger: Dict[str, Any]) -> List[Dict[str, Any]]:
    """把未关条目按（任务集, 文件）聚成修复批次。

    批次边界取"同一件事的最小可验证单位"：同一文件、同一任务集合。这样一次改动只影响
    一个文件，验证也只需要证明这一簇里的每一条都好了，不必回到整包。
    本函数只给出分组，是否真按簇派单由返工执行侧决定。
    """
    buckets: Dict[Tuple[Tuple[str, ...], str], List[Dict[str, Any]]] = {}
    for item in (ledger or {}).get("items") or []:
        if item.get("status") != STATUS_OPEN:
            continue
        buckets.setdefault((tuple(item.get("task_ids") or []), item.get("path") or ""), []).append(item)
    clusters = []
    for (tasks, path), group in sorted(buckets.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        clusters.append({
            "task_ids": list(tasks),
            "path": path,
            "keys": [item["key"] for item in group],
            "messages": [item["message"] for item in group],
            "blocking": any(item["severity"] == "blocking" for item in group),
            "cycles": sorted({int(item["last_seen_cycle"] or 0) for item in group}),
        })
    return clusters
