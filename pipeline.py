"""流水线编排：把 解析 → 分解 → 质量 → 编排 串起来，并产出可回放的事件。

对外只暴露两个动作：
- run()：一份规格文本进来，一套 spec/tasks/plan/覆盖率/事件出去；
- reorchestrate()：人工审核改过任务之后，只重跑编排（并给出计划版本差异）。

事件流既是界面进度条的数据源，也是"状态变化有记录"的证据（WorkflowEvent）。
"""
from __future__ import annotations

import datetime
import hashlib
import json
import time
from typing import Any, Callable, Dict, List, Optional

from config import DecomposeConfig, LLMConfig, OrchestrateConfig, apply_profile, load_llm_config
from observability import open_span
from contracts import (
    DesignSpec,
    Task,
    WorkflowEvent,
    check_coverage,
    validate_coverage_gate,
    validate_spec,
    validate_tasks,
)
from graph import TaskGraph
from orchestrator import orchestrate
from pm_agent import PMAgent
from spec_parser import parse_spec
import traceability

Sink = Optional[Callable[[WorkflowEvent], None]]


class EventLog:
    def __init__(self, sink: Sink = None):
        self.events: List[WorkflowEvent] = []
        self.sink = sink

    def push(self, phase: str, etype: str, message: str, task_id: str = "") -> None:
        ev = WorkflowEvent(
            seq=len(self.events) + 1,
            phase=phase,
            event_type=etype,
            message=message,
            task_id=task_id,
            ts=datetime.datetime.now().strftime("%H:%M:%S"),
        )
        self.events.append(ev)
        if self.sink:
            self.sink(ev)


def _config_fingerprint(dcfg: DecomposeConfig, ocfg: OrchestrateConfig) -> str:
    """配置指纹：分解+编排配置的确定性哈希。同一版本内配置漂移可被比对发现。"""
    blob = json.dumps({"decompose": dcfg.to_dict(), "orchestrate": ocfg.to_dict()}, ensure_ascii=False, sort_keys=True)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:10]


def _next_version(old_plan: Optional[Dict[str, Any]]) -> int:
    """旧版本号 +1；无旧版本视为首版之后的首次修订。"""
    try:
        return int((old_plan or {}).get("version") or 0) + 1
    except (TypeError, ValueError):
        return 2


def _supersedes_of(old_plan: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    old = old_plan if isinstance(old_plan, dict) else {}
    return {"plan_id": old.get("plan_id", ""), "version": old.get("version") or 0, "generated_at": old.get("generated_at", "")}


class Pipeline:
    def __init__(self, llm_cfg: Optional[LLMConfig] = None, sink: Sink = None):
        self.llm_cfg = llm_cfg or load_llm_config()
        self.sink = sink
        self.plan_seq = 0
        self.last_plan = None

    # ------------------------------------------------------------ 主链路

    def run(
        self,
        spec_text: str,
        dcfg: Optional[DecomposeConfig] = None,
        ocfg: Optional[OrchestrateConfig] = None,
        recorder=None,
        design: Optional[Dict[str, Any]] = None,
        user_source: Optional[List[str]] = None,
        document_source: Optional[List[str]] = None,
        approved_source: Optional[List[str]] = None,
        manual_source: Optional[List[str]] = None,
        profile: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        dcfg = dcfg or DecomposeConfig()
        ocfg = ocfg or OrchestrateConfig()
        log = EventLog(self.sink)

        # design 是「施工图」（设计规格）：模块接口、数据模型、任务级验收映射。
        # 没有它也能跑，但那等于让 PM Agent 从效果图猜施工方案——所以传进来就一定要用上。
        design = design if isinstance(design, dict) else None
        if design:
            log.push("input", "info", f"已附施工图：{len(design.get('modules') or [])} 个模块、"
                                      f"{len(design.get('acceptance_map') or [])} 条验收映射")
        log.push("input", "info", f"收到需求规格 {len(spec_text)} 字符，开始解析")
        parse_stage = open_span(recorder, "parse", "spec-parser", chars=len(spec_text)).begin()
        try:
            spec = parse_spec(spec_text)
        except ValueError as e:
            parse_stage.end(status="error", error=str(e))
            _emit(recorder, "anomaly", stage="parse", data={"code": "spec_parse_failed", "detail": str(e)[:200]})
            log.push("parse", "error", str(e))
            return {"ok": False, "error": str(e), "events": _ev(log), "spec": None, "tasks": [], "plan": None}

        spec_errors = validate_spec(spec)
        parse_stage.end(modules=len(spec.modules), requirements=len(spec.requirements), questions=len(spec.questions), errors=len(spec_errors))
        _emit(recorder, "artifact.produced", stage="parse", actor="spec-parser", data={"kind": "spec", "ref": "artifacts/spec.json", "count": len(spec.requirements)})
        if recorder is not None:
            recorder.save_artifact("spec.json", spec.to_dict())
        log.push(
            "parse",
            "info" if not spec_errors else "warn",
            f"解析出 {len(spec.modules)} 个模块、{len(spec.requirements)} 条需求、{len(spec.questions)} 个待确认项",
        )
        for err in spec_errors:
            log.push("parse", "warn", err)
        if not spec.requirements:
            _emit(recorder, "anomaly", stage="parse", data={"code": "no_requirements", "detail": "规格未解析出需求条目"})
            return {
                "ok": False,
                "error": "规格未解析出需求条目，请参考 examples/ 的模板结构",
                "events": _ev(log),
                "spec": spec.to_dict(),
                "tasks": [],
                "plan": None,
            }

        # ---- PM Agent ----
        t_dec = time.time()
        dec_stage = open_span(recorder, "decompose", "pm-agent", granularity=dcfg.granularity).begin()
        agent = PMAgent(self._client(), dcfg, emit=lambda p, e, m: log.push(p, e, m))
        tasks, meta = agent.decompose(spec, design=design, profile=profile)
        dec_ms = int((time.time() - t_dec) * 1000)
        dec_stage.end(tasks=len(tasks), mode=meta["mode"], llm_tasks=meta.get("llm_tasks", 0), rule_tasks=meta.get("rule_tasks", 0))
        mode_label = {"llm": "大模型分解", "rule": "规则分解", "rule_fallback": "规则兜底（LLM 不可用）"}.get(meta["mode"], meta["mode"])
        breakdown = f"（LLM {meta['llm_tasks']} / 规则补 {meta['rule_tasks']}）" if meta["mode"] == "llm" else ""
        log.push("decompose", "info", f"{mode_label}：输出 {len(tasks)} 条任务{breakdown}")

        # 阶段边界口径的模型调用：LLM 分解成功记 llm.call，降级记 llm.fallback（含原因）
        ok_llm = meta["mode"] == "llm"
        _emit(
            recorder,
            "llm.call" if ok_llm else "llm.fallback",
            stage="decompose",
            actor="pm-agent",
            data={
                "name": "任务分解",
                "model": self.llm_cfg.model if ok_llm else "rule-template",
                "duration_ms": dec_ms,
                "ok": ok_llm,
                **({"error": "LLM 不可用或调用失败，已走规则兜底"} if not ok_llm else {}),
            },
        )
        if recorder is not None:
            recorder.save_artifact("tasks.json", [t.to_dict() for t in tasks])
        _emit(recorder, "artifact.produced", stage="decompose", actor="pm-agent", data={"kind": "tasks", "ref": "artifacts/tasks.json", "count": len(tasks)})

        pending = [t for t in tasks if t.status == "pending"]
        if pending:
            log.push("decompose", "warn", f"{len(pending)} 条任务因缺少出处/交付物/验收标准被标为待确认，不会进入计划")

        # ---- 质量检查（分工③） ----
        qual_stage = open_span(recorder, "quality", "quality").begin()
        coverage = check_coverage(tasks, spec)
        validation = validate_coverage_gate(tasks, spec)
        qual_stage.end(coverage_ratio=coverage["coverage_ratio"], executable_coverage_ratio=coverage["executable_coverage_ratio"])
        _emit(recorder, "artifact.produced", stage="quality", actor="quality", data={"kind": "coverage", "count": len(coverage.get("missing_requirements") or []), "quality": coverage})
        if coverage.get("missing_requirements"):
            _emit(recorder, "anomaly", stage="quality", data={"code": "coverage_gap", "detail": "未覆盖需求：" + "、".join(coverage["missing_requirements"][:8])})
        log.push(
            "quality",
            "info" if coverage["executable_coverage_ratio"] >= 0.9 else "warn",
            f"需求映射覆盖率 {int(coverage['coverage_ratio'] * 100)}%（{coverage['covered_requirements']}/{coverage['total_requirements']}），"
            f"可执行覆盖率 {int(coverage['executable_coverage_ratio'] * 100)}%（{coverage['executable_covered_requirements']}/{coverage['total_requirements']}）"
            + (f"，未覆盖：{', '.join(coverage['missing_requirements'])}" if coverage["missing_requirements"] else ""),
        )
        if coverage["pending_only_requirements"]:
            log.push("quality", "warn", "仅由待确认任务支撑的需求：" + ", ".join(coverage["pending_only_requirements"]))
        if coverage["duplicate_tasks"]:
            log.push("quality", "warn", "疑似重复任务：" + "；".join(coverage["duplicate_tasks"]))
        if coverage["missing_deliverables"]:
            log.push("quality", "warn", "缺少交付物的任务：" + "、".join(coverage["missing_deliverables"]))
        if coverage["missing_criteria"]:
            log.push("quality", "warn", "缺少验收标准的任务：" + "、".join(coverage["missing_criteria"]))
        # 覆盖分级校验：Error=覆盖缺口，Warning=质量隐患；fail-visible，不拦计划但必须显式呈现
        for issue in validation["issues"]:
            log.push("quality", "error" if issue["level"] == "error" else "warn", issue["message"])
        if validation["issues"]:
            _emit(
                recorder,
                "anomaly" if validation["error_count"] else "quality.issue",
                stage="quality",
                data={
                    "code": "coverage_gate",
                    "errors": validation["error_count"],
                    "warnings": validation["warning_count"],
                    "issues": validation["issues"][:20],
                },
            )
            log.push(
                "quality",
                "error" if validation["error_count"] else "warn",
                f"覆盖校验{'未通过' if not validation['ok'] else '有提醒'}：{validation['error_count']} 个缺口 / {validation['warning_count']} 个提醒",
            )
        else:
            log.push("quality", "info", "覆盖分级校验通过：需求与整体验收条件均有任务认领")

        # ---- 需求追溯（编排前的门禁）----
        # 先算，因为它是门禁：等计划冻结完再报断链，等于先造一栋漏了一间房的楼再贴告示。
        # user_source 是用户自己的原话：没有它，门禁只能验「说到的都做到了」，
        # 验不了「说的是他想要的」。
        trace = traceability.build(spec.to_dict(), [t.to_dict() for t in tasks], user_source=user_source,
                                   document_source=document_source, approved_source=approved_source,
                                   manual_source=manual_source)
        trace_gate = traceability.gate(trace)
        for issue in trace["issues"]:
            log.push("quality", "error" if issue["level"] == "error" else "warn", issue["message"])
        log.push(
            "quality",
            "info" if trace["ok"] else "error",
            f"需求追溯{'通过' if trace['ok'] else '存在断链'}：{trace['stats']['covered']}/{trace['stats']['requirements']} 条需求有任务承接，"
            f"{trace['stats']['with_criteria']} 条有验收标准，{trace['stats']['sourced']}/{trace['stats']['source_checked_count']} 条有用户原话"
            + (f"（另有 {trace['stats']['documented']} 条出自你提供的文档）" if trace["stats"].get("documented") else "")
            + (f"（另有 {trace['stats']['approved']} 条出自已批准需求规格）" if trace["stats"].get("approved") else "")
            + (f"（另有 {trace['stats']['manual']} 条由你亲手修改）" if trace["stats"].get("manual") else "")
            + ("" if trace["ok"] else f"，{trace['error_count']} 个断链需处理"),
        )
        if recorder is not None:
            recorder.save_artifact("traceability.json", trace)
        _emit(
            recorder,
            "artifact.produced",
            stage="quality",
            actor="traceability",
            data={"kind": "traceability", "ref": "artifacts/traceability.json", "count": trace["stats"]["requirements"]},
        )
        if trace_gate["blocked"]:
            detail = "；".join(str(item.get("message")) for item in trace_gate["reasons"][:3])
            log.push(
                "quality", "error",
                f"追溯门禁未通过，已阻止编排：{len(trace_gate['reasons'])} 处断链（{detail}）"
                + (f"；另有 {trace_gate['advisory_count']} 条提醒" if trace_gate["advisory_count"] else ""),
            )
            _emit(
                recorder,
                "anomaly",
                stage="quality",
                data={
                    "code": "traceability_blocked",
                    "count": len(trace_gate["reasons"]),
                    "codes": trace_gate["codes"],
                    "issues": trace_gate["reasons"][:20],
                },
            )
            log.push("done", "error", "计划未生成：先补齐断链的需求，再重新编排")
            # 返回体仍然带上已算好的 spec / tasks / coverage / traceability：
            # 拦住不等于什么都不给，否则用户只知道"失败了"，不知道该补哪一条需求。
            return {
                "ok": False,
                "blocked": "traceability",
                "message": f"需求追溯有 {len(trace_gate['reasons'])} 处断链，未生成计划：" + detail,
                "spec": spec.to_dict(),
                "tasks": [t.to_dict() for t in tasks],
                "plan": None,
                "coverage": coverage,
                "validation": validation,
                "traceability": trace,
                "trace_gate": trace_gate,
                "meta": {**meta, "llm": self.llm_cfg.to_dict(), "decompose_config": dcfg.to_dict(), "orchestrate_config": ocfg.to_dict()},
                "events": _ev(log),
            }

        # ---- 编排 ----
        structure_errors = validate_tasks(tasks, spec)
        if structure_errors:
            for err in structure_errors:
                log.push("orchestrate", "warn", "契约校验：" + err)
        self.plan_seq += 1
        ocfg = apply_profile(ocfg, tasks)  # S/M 档（ADR-007 S1）：小项目先压成单线程
        plan_stage = open_span(recorder, "orchestrate", "orchestrator", strategy=ocfg.strategy).begin()
        plan = orchestrate(tasks, spec, ocfg, self.plan_seq, version=1, config_fingerprint=_config_fingerprint(dcfg, ocfg))
        plan_stage.end(batches=len(plan.batches), critical_path_days=plan.stats.get("critical_path_days", 0), valid=plan.valid)
        _emit(
            recorder,
            "plan.version",
            stage="orchestrate",
            actor="orchestrator",
            data={"plan_id": plan.plan_id, "version": 1, "supersedes": {}, "config_fingerprint": plan.config_fingerprint},
        )
        log.push("orchestrate", "info", f"计划冻结为 v{plan.version}（配置指纹 {plan.config_fingerprint}），后续修改将生成新版本")
        if not plan.valid:
            log.push("orchestrate", "error", "计划未通过校验：" + "；".join(plan.errors))
            _emit(recorder, "anomaly", stage="orchestrate", data={"code": "plan_invalid", "detail": "；".join(plan.errors)[:200]})
        log.push(
            "orchestrate",
            "info",
            f"生成 {plan.plan_id}：{len(plan.batches)} 个批次、最大并行宽度 {plan.stats.get('max_parallel_width', 0)}、"
            f"关键路径 {plan.stats.get('critical_path_days', 0)} 人日",
        )
        if plan.blocked:
            log.push("orchestrate", "warn", f"{len(plan.blocked)} 条任务未进入批次，原因见阻塞清单")
        _emit(
            recorder,
            "artifact.produced",
            stage="orchestrate",
            actor="orchestrator",
            data={
                "kind": "plan",
                "ref": f"artifacts/plan_v{self.plan_seq}.json",
                "plan_id": plan.plan_id,
                "batches": len(plan.batches),
                "tasks": len(tasks),
                "critical_path_days": plan.stats.get("critical_path_days", 0),
                "max_parallel_width": plan.stats.get("max_parallel_width", 0),
            },
        )
        if recorder is not None:
            recorder.save_artifact(f"plan_v{self.plan_seq}.json", plan.to_dict())
        log.push("done", "done", "任务分解与执行编排完成，可人工审核后重新编排")

        self.last_plan = plan
        return {
            "ok": True,
            "spec": spec.to_dict(),
            "tasks": [t.to_dict() for t in tasks],
            "plan": plan.to_dict(),
            "plan_delta": plan_delta(None, plan),
            "coverage": coverage,
            "validation": validation,
            "traceability": trace,
            "trace_gate": trace_gate,
            "meta": {**meta, "llm": self.llm_cfg.to_dict(), "decompose_config": dcfg.to_dict(), "orchestrate_config": ocfg.to_dict()},
            "events": _ev(log),
        }

    def reorchestrate(self, payload: Dict[str, Any], ocfg: OrchestrateConfig,
                      user_source: Optional[List[str]] = None,
                      document_source: Optional[List[str]] = None,
                      approved_source: Optional[List[str]] = None,
                      manual_source: Optional[List[str]] = None,
                      require_source_refs: bool = True) -> Dict[str, Any]:
        """人工审核后重排：接收前端编辑过的任务集，产出新计划与差异。

        manual_source 是用户亲手改过/新增的需求编号（改了规格表之后重排）：
        这些条目的出处记「你亲手修改」，不再拿旧原文当反证。
        """
        log = EventLog(self.sink)
        spec = _spec_from_dict(payload.get("spec") or {})
        tasks = _tasks_from_payload(payload.get("tasks") or [], spec, require_source_refs=require_source_refs)
        if not tasks:
            return {"ok": False, "error": "没有可编排的任务", "events": _ev(log)}

        # 人工改过的任务保留人工标记，避免被当成规则产物
        log.push("review", "info", f"人工审核完成，提交 {len(tasks)} 条任务，开始重新编排")

        # 门禁也要盯住这里：run() 有规则补洞，需求基本不会被漏；人工删任务才是
        # 真正会删断覆盖的入口。删掉某条需求唯一的承接任务后照旧冻结计划，
        # 等于让「人工审核」变成把漏做合法化的通道。
        trace = traceability.build(spec.to_dict(), [t.to_dict() for t in tasks], user_source=user_source,
                                   document_source=document_source, approved_source=approved_source,
                                   manual_source=manual_source)
        trace_gate = traceability.gate(trace)
        if trace_gate["blocked"]:
            detail = "；".join(str(item.get("message")) for item in trace_gate["reasons"][:3])
            log.push("quality", "error", f"追溯门禁未通过，已阻止重排：{len(trace_gate['reasons'])} 处断链（{detail}）")
            return {
                "ok": False,
                "blocked": "traceability",
                "message": f"需求追溯有 {len(trace_gate['reasons'])} 处断链，未生成新版本：" + detail,
                "spec": spec.to_dict(),
                "tasks": [t.to_dict() for t in tasks],
                "plan": None,
                "traceability": trace,
                "trace_gate": trace_gate,
                "events": _ev(log),
            }

        self.plan_seq += 1
        ocfg = apply_profile(ocfg, tasks)
        old_payload = payload.get("plan") if isinstance(payload.get("plan"), dict) else (self.last_plan.to_dict() if self.last_plan else None)
        rv = _next_version(old_payload)
        new_plan = orchestrate(tasks, spec, ocfg, self.plan_seq, version=rv, supersedes=_supersedes_of(old_payload), config_fingerprint=_config_fingerprint(DecomposeConfig(), ocfg))
        for err in new_plan.errors:
            log.push("orchestrate", "warn", "契约校验：" + err)
        log.push("orchestrate", "info", f"生成 {new_plan.plan_id}（策略：{ocfg.strategy}），{len(new_plan.batches)} 个批次")
        log.push("plan", "info", f"人工修订生成新版本 v{new_plan.version}，旧版本 v{(new_plan.supersedes.get('version') or 0)} 已冻结、不可变，可对比回滚")

        diff: List[str] = []
        if isinstance(self.last_plan, type(new_plan)):
            diff = diff_plans(self.last_plan, new_plan)
            log.push("diff", "info", f"与上一版计划差异 {len(diff)} 条" if diff else "与上一版计划一致")
        delta = plan_delta(self.last_plan, new_plan)
        self.last_plan = new_plan

        coverage = check_coverage(tasks, spec)
        return {
            "ok": True,
            "spec": spec.to_dict(),
            "tasks": [t.to_dict() for t in tasks],
            "plan": new_plan.to_dict(),
            "plan_diff": diff,
            "plan_delta": delta,
            "coverage": coverage,
            "traceability": trace,
            "trace_gate": trace_gate,
            "events": _ev(log),
        }

    def dynamic_replan(self, payload: Dict[str, Any], ocfg: OrchestrateConfig, recorder=None,
                       require_source_refs: bool = True) -> Dict[str, Any]:
        """编排动态化：执行中注入失败后自动重排。

        failed_task_ids：演练/执行中失败的任务 → 重新纳入排期（返工）；
        done_task_ids：已完成任务 → 保留 done，不再排期；
        其余未完成任务按当前策略自动重新分批，并给出与旧计划的差异。
        """
        log = EventLog(self.sink)
        spec = _spec_from_dict(payload.get("spec") or {})
        tasks = _tasks_from_payload(payload.get("tasks") or [], spec, require_source_refs=require_source_refs)
        if not tasks:
            return {"ok": False, "error": "没有可编排的任务", "events": _ev(log)}
        known = {t.task_id for t in tasks}
        failed = [tid for tid in (payload.get("failed_task_ids") or []) if tid in known]
        done_ids = {tid for tid in (payload.get("done_task_ids") or []) if tid in known} - set(failed)

        _emit(
            recorder,
            "replan.trigger",
            stage="replan",
            actor="executor",
            data={"cause": payload.get("cause") or ("injected" if failed else "manual"), "failed_ids": failed, "done_ids": sorted(done_ids)},
        )

        for t in tasks:
            if t.task_id in done_ids:
                t.status = "done"
            elif t.task_id in set(failed):
                t.status = "ready"
                t.pending_reason = ""
                log.push("run", "error", f"{t.task_id} {t.title} 执行失败，自动纳入返工并重排其下游")
                _emit(recorder, "task.retry", stage="replan", actor="executor", data={"task_id": t.task_id, "reason": "失败返工"})

        log.push(
            "replan",
            "warn" if failed else "info",
            f"动态重排触发：{len(failed)} 条失败返工、{len(done_ids)} 条已完成（不再排期），其余任务按策略「{ocfg.strategy}」自动重新编排",
        )
        self.plan_seq += 1
        ocfg = apply_profile(ocfg, tasks)
        old_raw = payload.get("plan")
        old_v = _next_version(old_raw if isinstance(old_raw, dict) else None)
        new_plan = orchestrate(
            tasks, spec, ocfg, self.plan_seq,
            version=old_v,
            supersedes=_supersedes_of(old_raw if isinstance(old_raw, dict) else None),
            config_fingerprint=_config_fingerprint(DecomposeConfig(), ocfg),
        )
        for err in new_plan.errors:
            log.push("orchestrate", "warn", "契约校验：" + err)
        log.push("orchestrate", "info", f"动态新计划 {new_plan.plan_id}：{len(new_plan.batches)} 个批次")
        log.push("plan", "info", f"版本冻结 v{new_plan.version}，取代 {new_plan.supersedes.get('plan_id') or '旧计划'} v{(new_plan.supersedes.get('version') or 0)}；旧版本不可变，可随时对比回滚")
        _emit(
            recorder,
            "plan.version",
            stage="replan",
            actor="orchestrator",
            data={"plan_id": new_plan.plan_id, "version": new_plan.version, "supersedes": new_plan.supersedes, "config_fingerprint": new_plan.config_fingerprint, "cause": "replan"},
        )

        diff: List[str] = []
        delta_old = None
        if isinstance(old_raw, dict) and old_raw.get("batches"):
            old = _PlanShim(old_raw)
            delta_old = old
            diff = diff_plans(old, new_plan, done_ids)
            log.push("diff", "info", f"与失败前计划差异 {len(diff)} 条")
        delta = plan_delta(delta_old, new_plan, done_ids)
        _emit(
            recorder,
            "replan.done",
            stage="replan",
            actor="orchestrator",
            data={"failed_ids": failed, "diff_count": len(diff), "batches": len(new_plan.batches), "done_count": len(done_ids)},
        )
        return {
            "ok": True,
            "spec": spec.to_dict(),
            "tasks": [t.to_dict() for t in tasks],
            "plan": new_plan.to_dict(),
            "plan_diff": diff,
            "plan_delta": delta,
            "events": _ev(log),
        }

    def _client(self):
        if not self.llm_cfg.available:
            return None
        try:
            from llm import DeepSeekClient

            return DeepSeekClient(self.llm_cfg)
        except Exception:
            return None


# ---------------------------------------------------------------- 差异


class _PlanShim:
    """把前端传回的旧计划 dict 包成 diff_plans 需要的形状。"""

    def __init__(self, raw: Dict[str, Any]):
        self.strategy = raw.get("strategy", "")
        self.batches = [
            _BatchShim(b) for b in (raw.get("batches") or []) if isinstance(b, dict)
        ]
        self.blocked = [_BlockedShim(b) for b in (raw.get("blocked") or []) if isinstance(b, dict)]


class _BatchShim:
    def __init__(self, raw: Dict[str, Any]):
        self.batch_index = raw.get("batch_index", 0)
        self.task_ids = raw.get("task_ids") or []


class _BlockedShim:
    def __init__(self, raw: Any):
        if isinstance(raw, dict):
            self.task_id = raw.get("task_id", "")
        else:
            self.task_id = str(raw)


def _batch_positions(plan) -> Dict[str, int]:
    """任务 → 所在批次；同一任务重复出现时以最后一次为准。plan=None 视为空计划。"""
    positions: Dict[str, int] = {}
    for b in getattr(plan, "batches", []) or []:
        for tid in b.task_ids:
            positions[tid] = b.batch_index
    return positions


def plan_delta(old, new, done_ids=None) -> Dict[str, Any]:
    """计划版本差异的结构化表示，供前端精确高亮。

    与 diff_plans() 使用同一套判定口径，但返回字段而不是文案：
    added / removed / moved / blocked / critical_path / batch_count / strategy。
    old=None 表示首版计划，此时所有任务都算新增。
    done_ids 里的任务从计划中消失时记为 reason=done，不再误报成阻塞。
    """
    done = set(done_ids or [])
    ow, nw = _batch_positions(old), _batch_positions(new)
    old_batches = getattr(old, "batches", []) or []
    new_batches = getattr(new, "batches", []) or []
    old_ids, new_ids = set(ow), set(nw)
    added = [{"task_id": tid, "batch": nw[tid]} for tid in sorted(new_ids - old_ids)]
    removed = [
        {"task_id": tid, "from_batch": ow[tid], "reason": "done" if tid in done else "blocked_or_removed"}
        for tid in sorted(old_ids - new_ids)
    ]
    moved = [
        {"task_id": tid, "from_batch": ow[tid], "to_batch": nw[tid]}
        for tid in sorted(old_ids & new_ids) if ow[tid] != nw[tid]
    ]
    old_blocked = {b.task_id for b in (getattr(old, "blocked", []) or [])}
    new_blocked = {b.task_id for b in (getattr(new, "blocked", []) or [])}
    blocked_added = sorted(new_blocked - old_blocked)
    blocked_removed = sorted(old_blocked - new_blocked)
    old_critical = list(getattr(old, "critical_path", []) or [])
    new_critical = list(getattr(new, "critical_path", []) or [])
    old_strategy = getattr(old, "strategy", "") or ""
    new_strategy = getattr(new, "strategy", "") or ""
    strategy_changed = old_strategy != new_strategy
    batch_count_changed = len(old_batches) != len(new_batches)
    critical_changed = old_critical != new_critical
    changed = bool(
        added or removed or moved or blocked_added or blocked_removed
        or strategy_changed or batch_count_changed or critical_changed
    )
    return {
        "changed": changed,
        "strategy": {"from": old_strategy, "to": new_strategy, "changed": strategy_changed},
        "added": added,
        "removed": removed,
        "moved": moved,
        "blocked": {"added": blocked_added, "removed": blocked_removed},
        "critical_path": {"from": old_critical, "to": new_critical, "changed": critical_changed},
        "batch_count": {"from": len(old_batches), "to": len(new_batches), "changed": batch_count_changed},
    }


def diff_plans(old, new, done_ids=None) -> List[str]:
    """计划版本差异文案：保留原有口径，底层改为基于 plan_delta()。"""
    delta = plan_delta(old, new, done_ids)
    out: List[str] = []
    if delta["strategy"]["changed"]:
        out.append(f"编排策略：{delta['strategy']['from']} → {delta['strategy']['to']}")

    removed = {item["task_id"]: item for item in delta["removed"]}
    added = {item["task_id"]: item for item in delta["added"]}
    moved = {item["task_id"]: item for item in delta["moved"]}
    for tid in sorted(set(removed) | set(added) | set(moved)):
        if tid in removed:
            item = removed[tid]
            if item["reason"] == "done":
                out.append(f"{tid} 已完成，不再排期")
            else:
                out.append(f"{tid} 从第 {item['from_batch']} 批移出（转为阻塞或已删除）")
        elif tid in added:
            out.append(f"{tid} 新增到第 {added[tid]['batch']} 批")
        else:
            item = moved[tid]
            out.append(f"{tid} 由第 {item['from_batch']} 批调整为第 {item['to_batch']} 批")

    for tid in delta["blocked"]["added"]:
        out.append(f"{tid} 转为阻塞")
    for tid in delta["blocked"]["removed"]:
        out.append(f"{tid} 解除阻塞")
    if delta["critical_path"]["changed"]:
        old_cp = " → ".join(delta["critical_path"]["from"]) or "无"
        new_cp = " → ".join(delta["critical_path"]["to"]) or "无"
        out.append(f"关键路径：[{old_cp}] → [{new_cp}]")
    if delta["batch_count"]["changed"]:
        out.append(f"批次数：{delta['batch_count']['from']} → {delta['batch_count']['to']}")
    if not out:
        out.append("计划内容与上一版一致")
    return out


# ---------------------------------------------------------------- 序列化辅助


def _ev(log: EventLog) -> List[Dict[str, Any]]:
    return [e.to_dict() for e in log.events]


def _emit(recorder, etype: str, stage: str = "", actor: str = "system", status: str = "ok", data=None) -> None:
    """观测埋点的安全出口：没有 recorder 或写盘失败都不该影响主流程。"""
    if recorder is None:
        return
    try:
        recorder.emit(etype, stage=stage, actor=actor, status=status, data=data)
    except Exception:  # noqa: BLE001
        pass


def _spec_from_dict(d: Dict[str, Any]) -> DesignSpec:
    from contracts import Module, Question, Requirement

    spec = DesignSpec(
        spec_id=d.get("spec_id", "SPEC-LOCAL"),
        product=d.get("product", "未命名产品"),
        goal=d.get("goal", ""),
        version=d.get("version", "1.0"),
        constraints=list(d.get("constraints") or []),
        acceptance=list(d.get("acceptance") or []),
        source_format=d.get("source_format", "markdown"),
        raw_chars=int(d.get("raw_chars") or 0),
        doc_sections=dict(d.get("doc_sections") or {}),
    )
    spec.modules = [
        Module(module_id=m.get("module_id", f"M{i:02d}"), name=m.get("name", ""), summary=m.get("summary", ""), requirement_ids=list(m.get("requirement_ids") or []))
        for i, m in enumerate(d.get("modules") or [], start=1)
    ]
    spec.requirements = [
        Requirement(
            req_id=r.get("req_id", ""),
            text=r.get("text", ""),
            module=r.get("module", ""),
            kind=r.get("kind", "functional"),
            priority=r.get("priority", "P1"),
            section=r.get("section", ""),
            line=int(r.get("line") or 0),
            quote=str(r.get("quote") or ""),
        )
        for r in d.get("requirements") or []
    ]
    spec.questions = [
        Question(q_id=q.get("q_id", ""), target=q.get("target", ""), question=q.get("question", ""), severity=q.get("severity", "normal"))
        for q in d.get("questions") or []
    ]
    return spec


def _tasks_from_payload(items: List[Dict[str, Any]], spec: DesignSpec,
                        require_source_refs: bool = True) -> List[Task]:
    from contracts import SourceRef, normalize_task_status

    tasks: List[Task] = []
    for i, it in enumerate(items, start=1):
        refs = [
            SourceRef(req_id=(r.get("req_id") if isinstance(r, dict) else str(r)), section=(r.get("section", "") if isinstance(r, dict) else ""), line=int((r.get("line") or 0) if isinstance(r, dict) else 0), quote=(r.get("quote", "") if isinstance(r, dict) else ""))
            for r in (it.get("source_refs") or [])
        ]
        crit = it.get("acceptance_criteria") or []
        if isinstance(crit, str):
            crit = [crit]
        tasks.append(
            Task(
                task_id=it.get("task_id") or f"T-{i:02d}",
                title=str(it.get("title") or "").strip(),
                description=str(it.get("description") or ""),
                module=str(it.get("module") or "通用"),
                kind=it.get("kind") if it.get("kind") in ("contract", "backend", "frontend", "data", "test", "ops", "doc") else "backend",
                deliverable=str(it.get("deliverable") or ""),
                acceptance_criteria=[str(c) for c in crit if str(c).strip()],
                depends_on=[str(d) for d in (it.get("depends_on") or [])],
                suggested_role=it.get("suggested_role") if it.get("suggested_role") in ("pm", "backend", "frontend", "qa", "devops", "design") else "backend",
                files_allowed=[str(p).strip() for p in (it.get("files_allowed") or []) if str(p).strip()][:20],
                files_forbidden=[str(p).strip() for p in (it.get("files_forbidden") or []) if str(p).strip()][:20],
                estimate_days=max(0.5, min(2.0, float(it.get("estimate_days") or 1.0))),
                priority=it.get("priority") if it.get("priority") in ("P0", "P1", "P2") else "P1",
                source_refs=refs,
                origin="human" if it.get("origin") == "human" else (it.get("origin") or "rule"),
            )
        )
    tasks = [t for t in tasks if t.title]
    normalize_task_status(tasks, spec, require_source_refs=require_source_refs)
    return tasks


def simulate(tasks: List[Dict[str, Any]], plan: Dict[str, Any], fail_task_ids: Optional[List[str]] = None, recorder=None) -> Dict[str, Any]:
    """演练推进：按批次顺序产出状态事件，供界面演示"运行中"的追踪视图。

    fail_task_ids 用于注入失败：被点名的任务产出 fail 事件而不是 done，
    供动态重排演示（这是演示用的推演，不谎称真实执行了代码）。
    传入 recorder 时，同一批事件同时写入 Run Store，成为可回放、可复盘的观测数据。
    """
    fails = {tid for tid in (fail_task_ids or []) if tid}
    by_id = {t["task_id"]: t for t in tasks}
    events = []
    seq = 0
    blocked: Dict[str, str] = {}  # 被阻塞任务 -> 等待中的失败源头
    for b in plan.get("batches") or []:
        for tid in b.get("task_ids") or []:
            t = by_id.get(tid)
            if not t:
                continue
            meta = {"task_id": tid, "batch": b.get("batch_index"), "role": t.get("suggested_role") or "", "title": t.get("title") or ""}
            # 失败传播：前置任务失败或已被阻塞 → 本任务不可能开工，产出 block 事件
            culprit = next((d for d in (t.get("depends_on") or []) if d in fails or d in blocked), "")
            if culprit:
                blocked[tid] = culprit
                seq += 1
                events.append(
                    {
                        "seq": seq,
                        "phase": "run",
                        "event_type": "block",
                        "task_id": tid,
                        "message": f"{tid} {t['title']} 阻塞：等待 {culprit} 返工完成，本批不开始",
                        "ts": "",
                    }
                )
                _emit(
                    recorder,
                    "task.block",
                    stage="execute",
                    actor="executor",
                    status="blocked",
                    data={**meta, "waiting_on": culprit},
                )
                continue
            seq += 1
            events.append(
                {
                    "seq": seq,
                    "phase": "run",
                    "event_type": "start",
                    "task_id": tid,
                    "message": f"{tid} {t['title']} 开始（第 {b['batch_index']} 批）",
                    "ts": "",
                }
            )
            _emit(recorder, "task.start", stage="execute", actor="executor", data=meta)
            seq += 1
            if tid in fails:
                events.append(
                    {
                        "seq": seq,
                        "phase": "run",
                        "event_type": "fail",
                        "task_id": tid,
                        "message": f"{tid} 执行失败（演示注入）：交付物未通过验收，需返工并触发动态重排",
                        "ts": "",
                    }
                )
                _emit(recorder, "task.fail", stage="execute", actor="executor", status="error", data={**meta, "reason": "演示注入：交付物未通过验收"})
            else:
                events.append(
                    {
                        "seq": seq,
                        "phase": "run",
                        "event_type": "done",
                        "task_id": tid,
                        "message": f"{tid} 完成，交付物：{t.get('deliverable', '')}",
                        "ts": "",
                    }
                )
                _emit(recorder, "task.done", stage="execute", actor="executor", data={**meta, "deliverable": t.get("deliverable") or ""})
    return {"ok": True, "events": events}


def dump_json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)
