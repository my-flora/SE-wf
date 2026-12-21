"""需求追溯矩阵：把「用户原话 → 规格 → 任务 → 验收 → 证据」算成可判定报告。

本模块补的是既有质量口径的几处断点：

0. 只有「需求 → 任务 → 验收 → 证据」是向下的，缺了「用户 → 需求」这一环。
   少了它，AI 自己发明的需求只要自己安排了任务，覆盖率就是 100%：数据完美、
   产品一半没人要。所以每条功能需求都要带 `quote`（用户原话），并且必须能在
   用户原话里逐字找到——找不到就是编的出处。
1. `contracts.check_coverage` / `validate_coverage_gate` 只到「需求 ↔ 任务」两层，
   任务有没有验收标准、验收标准有没有证据，是另一条链，没有统一口径；
2. `delivery_workflow._criterion` 生成规格级验收（`SPEC-AC*`）时 `source_refs` 恒为 `[]`，
   于是「整体验收条件」既查不到支撑需求，也查不到认领任务——文档里看起来齐，
   实际上断链。

判据分两级，**不再一律 fail-visible**：

- **阻断**（`gate()`，编排前生效）：需求没有任何任务承接（漏做）、任务引用了规格里
  不存在的需求号（出处不实）、需求没有任何用户原话支撑（凭空加的功能）、
  需求声称的原话在用户原话里找不到（引文造假）。这四类让追溯链从源头断开，
  后面验收和证据再齐，也只是在给不存在的东西作证。
- **提醒**（照旧只报不拦）：仅由待确认任务支撑、验收条件暂无通过证据、
  整体验收无人认领、未提供用户原话（无法校验出处）。它们表示「还没验完」，
  是流程中段的正常状态，拦它们等于用假门禁挡住正常流程。

`trace.no_criteria`（任务有承接但都没有验收标准）也留在提醒一级：这类任务会先被
标成待确认、不进计划，而 `validate_coverage_gate` 对同一件事给的就是警告。
同一种缺陷两个严重级别、严的那个还负责拦流程，是最难向人解释的一种不一致。

参考实现（均为外部工程，只借口径不借代码）：
- 需求编号必须同时出现在任务与验证文档中，缺失即 error；
- 「模型声明完成」不等于完成，必须有可核验的证据条目。
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional

LEVEL_ERROR = "error"
LEVEL_WARNING = "warning"

STATUS_LABEL = {
    "covered": "已覆盖",
    "pending_only": "待确认",
    "no_criteria": "缺验收",
    "uncovered": "未覆盖",
}

# 需求的「向上出处」：从用户原话到需求的这一环。
# 四级链（需求→任务→验收→证据）再严，也只能证明「说到的都做到了」，
# 证明不了「说的是他想要的」。这一维补的就是那一环。
SOURCE_LABEL = {
    "sourced": "有原话",
    "documented": "出自文档",
    "approved": "已批准规格",
    "manual": "你亲手修改",
    "none": "无出处",
    "invented": "引文不实",
    "unverified": "未校验",
}


def _kw_tokens(text: str) -> set:
    """关键词切分：连续英文/数字段保留原词，中文段切成 2-gram。

    只按整段中文比对（原口径）会漏掉「教材封面上传」对「教材封面上传后」这种
    前后缀差异，导致验收条件明明有任务承接却被判成无人认领；切 2-gram 后
    取交集更稳，也不引入分词依赖。
    """
    out = set()
    for seg in re.findall(r"[A-Za-z0-9]{2,}|[\u4e00-\u9fff]{2,}", text or ""):
        if re.fullmatch(r"[\u4e00-\u9fff]+", seg):
            out.update(seg[i:i + 2] for i in range(len(seg) - 1))
        else:
            out.add(seg.lower())
    return out


def _task_blob(task: Dict[str, Any]) -> str:
    return " ".join([
        task.get("title") or "",
        task.get("deliverable") or "",
        " ".join(task.get("acceptance_criteria") or []),
    ])


CLAIM_MIN_SHARED = 3
CLAIM_RATIO = 0.15


def _claims(want: set, have: set) -> bool:
    """验收条件是否被某个任务认领：共享词片 ≥3 个，且覆盖验收文本 15% 以上。

    只数交集个数会把「首页」这种高频词当成认领依据，一条验收条件被十几条任务
    「认领」，矩阵看着齐其实没意义；只看比例又会把长句验收判成无人认领。
    两个门槛同时生效，实测案例 A 的三条整体验收各自收敛到 2–3 条任务。
    """
    shared = want & have
    return len(shared) >= CLAIM_MIN_SHARED and len(shared) / len(want) >= CLAIM_RATIO


def _brief(text: str, limit: int = 20) -> str:
    text = (text or "").strip().replace("\n", " ")
    return text if len(text) <= limit else text[:limit] + "…"


def _refs_of(task: Dict[str, Any]) -> List[str]:
    refs = []
    for ref in task.get("source_refs") or []:
        rid = (ref or {}).get("req_id") if isinstance(ref, dict) else None
        if rid:
            refs.append(str(rid))
    return refs


def _squash(text: Any) -> str:
    """归一化到「只比值」：去空白与标点，忽略大小写。

    核对的是「这句话是不是用户说的」，不是「标点是否一致」。模型抄原话时把
    句号写成逗号、多打一个空格，不该被判定成造假；反过来，换个说法（改词、
    概括）必须判不过——所以只能做去标点，不能做同义词替换。
    """
    return re.sub(r"[\s\W_]+", "", str(text or "")).casefold()


def _quote_ok(quote: str, corpus: str) -> bool:
    """原话必须是用户原话里一段连续的文字（去掉标点后仍连续）。"""
    q = _squash(quote)
    return bool(q) and bool(corpus) and q in corpus


def _doc_line(docs: Iterable[str], snippet: str) -> int:
    """引文在用户提供的文档里第一次出现的行号（1 起，找不到返回 0）。"""
    q = _squash(snippet)
    if not q:
        return 0
    for doc in docs or []:
        for i, line in enumerate(str(doc or "").splitlines(), 1):
            if q in _squash(line):
                return i
    return 0


def _evidence_index(evidence: Optional[Iterable[Dict[str, Any]]]) -> Dict[str, List[Dict[str, Any]]]:
    """按验收条件编号归集证据：只认带 criterion 的条目。"""
    index: Dict[str, List[Dict[str, Any]]] = {}
    for item in evidence or []:
        if not isinstance(item, dict):
            continue
        key = item.get("criterion") or item.get("criterion_id")
        if not key:
            continue
        index.setdefault(str(key), []).append(item)
    return index


def build(
    spec: Dict[str, Any],
    tasks: List[Dict[str, Any]],
    criteria: Optional[List[Dict[str, Any]]] = None,
    evidence: Optional[List[Dict[str, Any]]] = None,
    user_source: Optional[Iterable[str]] = None,
    document_source: Optional[Iterable[str]] = None,
    approved_source: Optional[Iterable[str]] = None,
    manual_source: Optional[Iterable[str]] = None,
) -> Dict[str, Any]:
    """计算追溯矩阵。

    spec / tasks 用 `to_dict()` 后的稳定结构；criteria 是交付态里的验收条件清单
    （不传时退化为「任务自带 acceptance_criteria」，用于计划阶段）；
    evidence 是交付态里已跑出来的证据条目（不传则不做证据判定）；
    user_source 是用户自己说过/选过的原话（想法、补充、勾选的选项、决策理由），
    传了才校验「需求是不是来自用户」，不传只留一条提醒；
    document_source 是用户自己提供/指定的规格文档原文（导入、粘贴、读工作区）。
    走「我已有设计规格」时用户给的是一份文档而不是口语原话，需求带的是文档里的
    措辞——只拿 user_source 对，条条都会判成引文造假。文档出处单记一档
    `documented`，不并进 `sourced`：它证明的是「这份文档里写着，第 N 行」，
    不是「用户亲口说过」。AI 起草、用户点确认的草稿不属于文档出处，别传进来。
    approved_source 是用户在需求工作流里明确批准过的需求规格（AI 起草 + 人工确认）。
    这类规格的「｜原话」是模型按文档措辞补的，既不是用户逐字原话，也不是用户自带文档；
    出处单记一档 `approved`（已批准规格）——它证明「这份规格你确认过」，不是「你说过」。
    manual_source 是用户亲手改过或新增的需求编号：它既不是当初输入里的原话，也不是
    文档引文，而是人明确改成了这样——单记一档 `manual`（你亲手修改），不再拿旧原话
    去判它「引文不实」，但任务承接、验收、证据这几环照旧检查。
    """
    spec = spec or {}
    tasks = tasks or []
    requirements = spec.get("requirements") or []
    by_task = {str(t.get("task_id")): t for t in tasks}
    ev_index = _evidence_index(evidence)
    check_evidence = bool(evidence)
    manual_ids = {str(x) for x in (manual_source or []) if str(x or "").strip()}
    has_manual = bool(manual_ids)

    sources = [str(s) for s in (user_source or []) if str(s or "").strip()]
    corpus = _squash("".join(sources))
    # None 表示调用方根本没提供语料（单测、离线脚本）：不校验，也不提醒。
    # 空列表表示「有项目但用户一个字都没说过」：句句话都得当提醒摆出来。
    check_source = user_source is not None
    has_corpus = bool(corpus)
    docs = [str(d) for d in (document_source or []) if str(d or "").strip()]
    doc_corpus = _squash("".join(docs))
    has_doc = bool(doc_corpus)
    approved_docs = [str(d) for d in (approved_source or []) if str(d or "").strip()]
    approved_corpus = _squash("".join(approved_docs))
    has_approved = bool(approved_corpus)

    # 交付态 criteria 按 task_id 归集；计划阶段用任务自带验收标准
    if criteria:
        crit_by_task: Dict[str, List[Dict[str, Any]]] = {}
        for c in criteria:
            crit_by_task.setdefault(str(c.get("task_id") or ""), []).append(c)
        crit_of = lambda tid: crit_by_task.get(tid, [])  # noqa: E731
    else:
        crit_of = lambda tid: [  # noqa: E731
            {"id": f"{tid}-AC{i}", "task_id": tid, "text": text, "origin": "plan"}
            for i, text in enumerate((by_task.get(tid) or {}).get("acceptance_criteria") or [], 1)
        ]

    issues: List[Dict[str, Any]] = []
    rows: List[Dict[str, Any]] = []

    valid_req_ids = {str(r.get("req_id")) for r in requirements if r.get("req_id")}

    # 0. 向上检查：需求有没有用户原话撑着。
    # 只查功能需求——非功能、约束、验收条件本来就是工程侧补的（做到什么程度），
    # 门禁管的是「做不做这个功能」，不是「做到什么标准」。
    if check_source and not has_corpus and not has_doc:
        issues.append({
            "level": LEVEL_WARNING,
            "code": "trace.source_unknown",
            "req_id": "",
            "message": "没有拿到用户原话，无法核对需求是否来自用户；本报告只验了「需求→任务→验收→证据」这三级",
        })
    elif check_source and not has_corpus and has_doc:
        issues.append({
            "level": LEVEL_WARNING,
            "code": "trace.source_document_only",
            "req_id": "",
            "message": "没有拿到用户亲口原话，需求出处改按你提供的规格文档核对（只证明文档里写着，不证明是你亲口说的）",
        })

    # 1. 反向检查：任务引用了规格里不存在的需求编号
    for task in tasks:
        for rid in _refs_of(task):
            if rid not in valid_req_ids:
                issues.append({
                    "level": LEVEL_ERROR,
                    "code": "trace.orphan_ref",
                    "req_id": rid,
                    "message": f"{task.get('task_id')} 引用了规格中不存在的需求 {rid}",
                })

    # 2. 正向检查：逐条需求算它的任务 / 验收 / 证据
    for req in requirements:
        rid = str(req.get("req_id") or "")
        if not rid:
            continue

        quote = str(req.get("quote") or "").strip()
        body = str(req.get("text") or "").strip()
        functional = str(req.get("kind") or "functional") == "functional"
        doc_line = 0
        if not functional:
            source = "n/a"
            # 非功能需求和约束以前一律记 n/a，等于「AI 自己加的并发量、兼容性」无人过问。
            # 它不该阻断交付（很多条目本来就来自行业惯例），但必须能被看见、能被追问。
            claim = quote or body
            supported = ((has_corpus and _quote_ok(claim, corpus))
                         or (has_doc and _quote_ok(claim, doc_corpus))
                         or (has_approved and _quote_ok(claim, approved_corpus)))
            if claim and (has_corpus or has_doc or has_approved) and not supported:
                issues.append({
                    "level": LEVEL_WARNING,
                    "code": "trace.nonfunctional_no_source",
                    "req_id": rid,
                    "message": f"{rid}「{_brief(body)}」是非功能需求或约束，但你说过的话里没有它；"
                               f"请确认是保留还是删掉（这条不阻断交付）",
                })
        elif rid in manual_ids:
            # 用户亲手改过/新增的条目：出处就是「他自己改的」，不再拿旧原话去判引文。
            source = "manual"
        elif has_corpus and quote and _quote_ok(quote, corpus):
            source = "sourced"
        elif has_doc and _quote_ok(quote or body, doc_corpus):
            # 规格是用户自己给的一份文档：出处是「文档第 N 行」，不是「他亲口说过」。
            # 命中判据与用户原话同一套（去标点后逐字连续），文档里没有的句子照样拦。
            source = "documented"
            doc_line = int(req.get("line") or 0) or _doc_line(docs, quote or body)
        elif has_approved and _quote_ok(quote or body, approved_corpus):
            # 需求规格是工作流起草、用户明确批准过的稿子：出处是「已批准规格」，
            # 不是「用户亲口原话」，也不是用户自带的规格文档。引文仍须在批准稿里找得到。
            source = "approved"
        elif not has_corpus and not has_doc and not has_approved:
            source = "unverified"
        elif quote:
            source = "invented"
            issues.append({
                "level": LEVEL_ERROR,
                "code": "trace.invented_source",
                "req_id": rid,
                "message": f"{rid} 声称出自「{_brief(quote, 18)}」，但"
                           + ("在你说过的话、你提供的文档和你已批准的规格里都找不到" if has_approved and has_doc
                              else "在你说过的话和你已批准的规格里都找不到" if has_approved
                              else "在你说过的话和你提供的文档里都找不到" if has_doc else "用户从没这样说过")
                           + "（引文不实）",
            })
        else:
            source = "none"
            issues.append({
                "level": LEVEL_ERROR,
                "code": "trace.no_source",
                "req_id": rid,
                "message": f"{rid}「{_brief(body)}」没有用户原话支撑，这条是模型自己加的；"
                           f"在规格里给它补一句「｜原话：你当时的说法」，或者删掉它",
            })

        owners = [t for t in tasks if rid in _refs_of(t)]
        criteria_rows: List[Dict[str, Any]] = []
        for task in owners:
            for c in crit_of(str(task.get("task_id"))):
                hits = ev_index.get(str(c.get("id")), [])
                passed = [h for h in hits if h.get("ok") is True]
                criteria_rows.append({
                    "id": str(c.get("id")),
                    "task_id": str(c.get("task_id") or ""),
                    "text": str(c.get("text") or ""),
                    "evidence": len(hits),
                    "passed": len(passed),
                })

        if not owners:
            status = "uncovered"
            issues.append({
                "level": LEVEL_ERROR,
                "code": "trace.uncovered",
                "req_id": rid,
                "message": f"{rid}「{_brief(req.get('text', ''))}」没有任何任务承接，需求无法落地",
            })
        elif not criteria_rows:
            status = "no_criteria"
            issues.append({
                "level": LEVEL_ERROR,
                "code": "trace.no_criteria",
                "req_id": rid,
                "message": f"{rid}「{_brief(req.get('text', ''))}」有任务承接，但支撑任务都没有验收标准，完成与否无法判定",
            })
        elif all(t.get("status") == "pending" for t in owners):
            status = "pending_only"
            issues.append({
                "level": LEVEL_WARNING,
                "code": "trace.pending_only",
                "req_id": rid,
                "message": f"{rid}「{_brief(req.get('text', ''))}」仅由待确认任务支撑，确认后才会进入执行",
            })
        else:
            status = "covered"

        if check_evidence and status in ("covered", "pending_only"):
            if not any(c["passed"] for c in criteria_rows):
                issues.append({
                    "level": LEVEL_WARNING,
                    "code": "trace.no_evidence",
                    "req_id": rid,
                    "message": f"{rid}「{_brief(req.get('text', ''))}」的验收条件还没有一条通过证据",
                })

        rows.append({
            "req_id": rid,
            "text": str(req.get("text") or ""),
            "module": str(req.get("module") or ""),
            "priority": str(req.get("priority") or ""),
            "kind": str(req.get("kind") or "functional"),
            "quote": quote,
            "source": source,
            "source_label": SOURCE_LABEL.get(source, ""),
            "doc_line": doc_line,
            "status": status,
            "status_label": STATUS_LABEL[status],
            "tasks": [{"task_id": t.get("task_id"), "title": t.get("title"), "status": t.get("status")} for t in owners],
            "criteria": criteria_rows,
        })

    # 3. 规格级验收条件认领：把 SPEC-AC 反查到任务与需求，补上原本断掉的那一跳
    acceptance_rows: List[Dict[str, Any]] = []
    for i, text in enumerate(spec.get("acceptance") or [], 1):
        want = _kw_tokens(text)
        claimed = [
            str(t.get("task_id")) for t in tasks
            if want and _claims(want, _kw_tokens(_task_blob(t)))
        ]
        implied = sorted({rid for tid in claimed for rid in _refs_of(by_task.get(tid) or {})})
        status = "claimed" if claimed else "unclaimed"
        if not claimed:
            issues.append({
                "level": LEVEL_WARNING,
                "code": "trace.acceptance_unclaimed",
                "message": f"整体验收条件 AC-{i}「{_brief(text, 24)}」没有任务认领，演示时无法逐条核验",
            })
        if claimed and not implied:
            issues.append({
                "level": LEVEL_WARNING,
                "code": "trace.acceptance_no_req",
                "message": f"整体验收条件 AC-{i}「{_brief(text, 24)}」的认领任务都没有需求出处，无法反查它验证的是哪条需求",
            })
        acceptance_rows.append({
            "id": f"AC-{i}",
            "text": str(text or ""),
            "claimed_by": claimed,
            "req_ids": implied,
            "status": status,
        })

    errors = [i for i in issues if i["level"] == LEVEL_ERROR]
    warnings = [i for i in issues if i["level"] == LEVEL_WARNING]
    total = len(rows)
    covered = sum(1 for r in rows if r["status"] in ("covered", "pending_only"))
    with_criteria = sum(1 for r in rows if r["criteria"])
    with_evidence = sum(1 for r in rows if any(c["passed"] for c in r["criteria"]))
    func_rows = [r for r in rows if r["source"] != "n/a"]
    sourced = sum(1 for r in func_rows if r["source"] == "sourced")
    documented = sum(1 for r in func_rows if r["source"] == "documented")
    approved = sum(1 for r in func_rows if r["source"] == "approved")
    manual = sum(1 for r in func_rows if r["source"] == "manual")
    if approved and not sourced and not documented:
        issues.append({
            "level": LEVEL_WARNING,
            "code": "trace.source_approved",
            "req_id": "",
            "message": f"需求出处按你已批准的需求规格核对（{approved} 条）：规格由工作流起草、经你确认，引文不是逐字亲口原话",
        })
        warnings = [i for i in issues if i["level"] == LEVEL_WARNING]
    return {
        "ok": not errors,
        "evidence_checked": check_evidence,
        "source_checked": has_corpus or has_doc or has_approved or has_manual,
        "stats": {
            "requirements": total,
            "covered": covered,
            "with_criteria": with_criteria,
            "with_evidence": with_evidence,
            "tasks": len(tasks),
            "criteria": sum(len(r["criteria"]) for r in rows),
            "acceptance": len(acceptance_rows),
            "sourced": sourced,
            "documented": documented,
            "approved": approved,
            "manual": manual,
            "source_checked_count": len(func_rows),
            "source_ratio": round(sourced / len(func_rows), 3) if func_rows else 0.0,
            "coverage_ratio": round(covered / total, 3) if total else 0.0,
            "criteria_ratio": round(with_criteria / total, 3) if total else 0.0,
            "evidence_ratio": round(with_evidence / total, 3) if total else 0.0,
        },
        "rows": rows,
        "acceptance": acceptance_rows,
        "issues": issues,
        "error_count": len(errors),
        "warning_count": len(warnings),
    }


# 只有这四类断链值得拦流程。加码之前先问一句「它证明这份计划是错的吗」：
# 漏做、出处造假（任务引用了不存在的需求号、需求引用了用户没说过的原话）证明得了；
# 「还没验完」证明不了，那只是进度。
# 向上那一环（无原话 / 引文不实）必须和漏做同级：一份计划把用户没要的功能全做完了，
# 下游全部自洽，它依然是错的——只是错在源头，下游的门禁一个都查不出来。
BLOCKING_CODES = frozenset({"trace.uncovered", "trace.orphan_ref", "trace.no_source", "trace.invented_source"})


def gate(report: Dict[str, Any]) -> Dict[str, Any]:
    """把追溯报告判成「能不能继续往下编排」。

    老口径是「报出来但不拦」。问题在于拦不住的那部分，报告再显眼也只是文档里的
    一行字——计划照旧冻结，漏做的需求照旧没人认领，而所有统计都显示"已生成"。
    收紧之后仍然分级，因为把「验收还没跑」也做成阻断，等于让正常流程走不动。
    """
    issues = [i for i in (report.get("issues") or []) if isinstance(i, dict)]
    reasons = [i for i in issues if i.get("code") in BLOCKING_CODES]
    advisory = [i for i in issues if i.get("code") not in BLOCKING_CODES]
    return {
        "blocked": bool(reasons),
        "codes": sorted({str(i.get("code")) for i in reasons}),
        "reasons": [
            {"code": i.get("code"), "req_id": i.get("req_id"), "message": i.get("message")}
            for i in reasons
        ],
        "advisory": advisory,
        "advisory_count": len(advisory),
    }


def render_markdown(report: Dict[str, Any], product: str = "") -> str:
    """把追溯矩阵渲染成可贴进答辩材料 / PR 的 Markdown 文档。"""
    stats = report.get("stats") or {}
    checked = bool(report.get("evidence_checked"))
    title = f"# 需求追溯矩阵 · {product}" if product else "# 需求追溯矩阵"
    lines = [title, ""]
    evidence_note = f"有通过证据 {stats.get('with_evidence', 0)} 条" if checked else "证据待交付阶段补齐"
    lines.append(
        "> 需求 {r} 条 ｜ 已覆盖 {c} 条（{pct}%）｜ 有验收标准 {k} 条 ｜ {s} ｜ {e} ｜ 任务 {t} 条".format(
            r=stats.get("requirements", 0),
            c=stats.get("covered", 0),
            pct=int(round((stats.get("coverage_ratio") or 0) * 100)),
            k=stats.get("with_criteria", 0),
            s=(
                f"有用户原话 {stats.get('sourced', 0)}/{stats.get('source_checked_count', 0)} 条"
                + (f"，另有 {stats.get('documented')} 条出自你提供的文档" if stats.get("documented") else "")
                + (f"，另有 {stats.get('approved')} 条出自你已批准的需求规格" if stats.get("approved") else "")
                + (f"，另有 {stats.get('manual')} 条由你亲手修改" if stats.get("manual") else "")
                if report.get("source_checked") else "未校验用户原话"
            ),
            e=evidence_note,
            t=stats.get("tasks", 0),
        )
    )
    lines.append("")

    lines.append("## 一、需求 → 任务 → 验收 → 证据")
    lines.append("")
    lines.append("| 需求 | 摘要 | 用户原话 | 支撑任务 | 验收条件 | 已通过证据 | 状态 |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- |")
    for row in report.get("rows") or []:
        tasks = "、".join(t["task_id"] for t in row["tasks"]) or "—"
        crit = str(len(row["criteria"])) if row["criteria"] else "—"
        if not checked:
            passed = "待补"
        else:
            passed = str(sum(c["passed"] for c in row["criteria"])) if row["criteria"] else "—"
        if row.get("source") == "documented":
            line = f" L{row['doc_line']}" if row.get("doc_line") else ""
            quote = (_brief(row.get("quote") or row.get("text") or "", 18) + f"（出自文档{line}）")
        elif row.get("source") == "approved":
            quote = (_brief(row.get("quote") or row.get("text") or "", 18) + "（出自已批准规格）")
        elif row.get("source") == "manual":
            quote = (_brief(row.get("text") or row.get("quote") or "", 18) + "（你亲手修改）")
        else:
            quote = _brief(row.get("quote") or "", 18) if row.get("quote") else f"（{row.get('source_label') or '无出处'}）"
        lines.append(
            f"| {row['req_id']} | {_brief(row['text'], 26)} | {quote} | {tasks} | {crit} | "
            f"{passed} | {row['status_label']} |"
        )
    lines.append("")

    lines.append("## 二、整体验收条件认领")
    lines.append("")
    lines.append("| 验收条件 | 内容 | 认领任务 | 可追溯需求 | 状态 |")
    lines.append("| --- | --- | --- | --- | --- |")
    for row in report.get("acceptance") or []:
        claimed = "、".join(row["claimed_by"]) or "—"
        reqs = "、".join(row["req_ids"]) or "—"
        state = "已认领" if row["status"] == "claimed" else "无人认领"
        lines.append(f"| {row['id']} | {_brief(row['text'], 26)} | {claimed} | {reqs} | {state} |")
    lines.append("")

    issues = report.get("issues") or []
    lines.append(f"## 三、缺口清单（{report.get('error_count', 0)} 个阻断 / {report.get('warning_count', 0)} 个提醒）")
    lines.append("")
    if not issues:
        lines.append("无缺口：每条需求都有任务承接、有验收标准，整体验收条件均有认领。")
    else:
        for issue in issues:
            mark = "阻断" if issue["level"] == LEVEL_ERROR else "提醒"
            lines.append(f"- **[{mark}]** `{issue['code']}` {issue['message']}")
    lines.append("")
    return "\n".join(lines).rstrip() + "\n"
