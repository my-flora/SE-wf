"""Web 入口：只用标准库 http.server，不装任何依赖。

    python app.py            # http://127.0.0.1:8000
    python app.py --port 8080

接口：
    GET  /                     单页界面
    GET  /api/config           可用策略、粒度预设、LLM 是否可用
    GET  /api/examples         样例规格列表
    GET  /api/example?name=xx  读一份样例规格原文
    POST /api/run              {spec_text, decompose, orchestrate} → 全链路结果
    POST /api/reorchestrate    {spec, tasks, orchestrate} → 重排计划 + 版本差异
    POST /api/simulate         {tasks, plan} → 演练推进的状态事件
    GET  /api/ping             健康检查（前端 boot 探活用），已纳入接口约定
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import subprocess
import threading
import time
import traceback
import uuid
import datetime
import io
import ipaddress
import shutil
import zipfile
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from config import (
    GRANULARITY_PRESETS,
    MODEL_PROBE_TIMEOUT,
    SERVER_PORT,
    STRATEGIES,
    DecomposeConfig,
    LLMConfig,
    OrchestrateConfig,
    load_llm_config,
    load_plan_llm_config,
    load_review_llm_config,
)
from pipeline import Pipeline, simulate
from executor import execute as execute_plan
import delivery_workflow
import local_workspace
import requirements_workflow
import sandbox_deploy
from idea_to_spec import (
    append_user_answer,
    apply_choice_selections,
    choice_questions,
    classify_idea,
    converge_discussion_llm,
    convergence_template,
    draft_from_idea,
    draft_from_idea_llm,
)
from llm import DeepSeekClient, LLMError
from spec_parser import parse_spec
import spec_edit
import spec_quality
import spec_coverage
import discussion_obs
import attention
import chat_offline
import metrics
import export
import roles as role_catalog
import experts as expert_library
import traceability
import discussion as decision_ledger
import design_spec
import doc_templates
import local_product
from local_product import profiles as local_profiles
from local_product import scaffold as local_scaffold
from local_product import release as local_release
from observability import RunRecorder, list_all_runs, list_runs, load_run, open_span, read_events
from templates import get_template, list_templates, template_snapshot

ROOT = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(ROOT, "web")
EXAMPLES = os.path.join(ROOT, "examples")
PROJECTS = os.path.join(ROOT, "projects")

_LOCK = threading.Lock()
_WORKSPACE_LOCK = threading.Lock()
_DIRECTORY_PICKER_LOCK = threading.Lock()
_SESSION_LOCKS = tuple(threading.Lock() for _ in range(64))
_LLM_CFG = load_llm_config()
# 规划角色模型（分解、返工编排）；未单独配置时与执行模型一致。
_PLAN_CFG = load_plan_llm_config()
# 代码审查角色模型：与实现者异构，避免"自己写自己判"（ADR-007 D6）；未配置时退回规划模型。
_REVIEW_CFG = load_review_llm_config()
# 演示开关：只让"任务分解"走规则，而"想法→规格"仍然可用模型。
# 规则分解 <0.05s 且条数可复现（39/43/64），适合现场演示；模型分解约 20s。
_RULE_DECOMPOSE = (os.environ.get("SE_WORKFLOW_RULE_DECOMPOSE") or "").strip().lower() in ("1", "true", "yes")
# 真实执行开关：置 1 时执行引擎走离线模板模式（秒出、确定性），不调模型。
_RULE_EXECUTE = (os.environ.get("SE_WORKFLOW_RULE_EXECUTE") or "").strip().lower() in ("1", "true", "yes")
# 验证质量下限（ADR-007 S5）：可执行验收占比低于它就在交付卡片顶部告警，提醒结论不能只看模型自述。
VERIFY_RATE_FLOOR = 0.8
_PIPELINE = Pipeline(
    LLMConfig(api_key=_PLAN_CFG.api_key, base_url=_PLAN_CFG.base_url, model=_PLAN_CFG.model, enabled=False)
    if _RULE_DECOMPOSE
    else _PLAN_CFG
)


def _new_trace(stage: str) -> dict:
    """开一条调用链路：trace_id 贯穿本次"想法→讨论→规格"或"分解→编排"。"""
    return {
        "trace_id": uuid.uuid4().hex[:12],
        "stage": stage,
        "started_at": _now(),
        "llm_calls": [],
        "ok": True,
    }


def _finish_trace(trace: dict, started: float) -> dict:
    trace["duration_ms"] = int((time.time() - started) * 1000)
    trace["finished_at"] = _now()
    return trace


def _record_llm_call(trace: dict, name: str, model: str, t0: float, ok: bool, error: str = "") -> None:
    trace["llm_calls"].append(
        {
            "name": name,
            "model": model,
            "duration_ms": int((time.time() - t0) * 1000),
            "ok": ok,
            **({"error": str(error)[:200]} if error else {}),
        }
    )
    if not ok:
        trace["ok"] = False


def _persist_trace(project_id, trace: dict, extra: dict = None) -> None:
    """把链路写进项目快照（留最近 20 条）；写不进去也不影响主流程。"""
    if not project_id:
        return
    try:
        pid = _project_id(project_id)
        entry = dict(trace)
        if extra:
            entry.update(extra)
        entry["created_at"] = _now()
        with _WORKSPACE_LOCK:
            project = _read_project(pid)
            traces = project.setdefault("traces", [])
            traces.append(entry)
            project["traces"] = traces[-20:]
            project["updated_at"] = _now()
            _save_project(project)
    except Exception:
        pass


def _start_run(project_id, template: str, config: dict, label: str = ""):
    """开一次运行记录；观测出问题不能拖垮主流程，失败即返回 None。"""
    try:
        if _project_deleted(project_id):
            return None
        return RunRecorder.start(ROOT, project_id=project_id, template=template, config=config, label=label)
    except Exception:  # noqa: BLE001
        return None


def _finish_run(rec, status: str = "ok") -> None:
    if rec is None:
        return
    try:
        rec.finish(status=status)
    except Exception:  # noqa: BLE001
        pass


def _emit_run(rec, etype: str, **kwargs) -> None:
    if rec is None:
        return
    try:
        rec.emit(etype, **kwargs)
    except Exception:  # noqa: BLE001
        pass


def _emit_trace_calls(rec, trace: dict, begin: int, stage: str) -> int:
    """把 trace 里尚未落成事件的模型调用按阶段补发，返回已发到的下标。"""
    calls = trace.get("llm_calls") or []
    for call in calls[begin:]:
        _emit_run(
            rec,
            "llm.call" if call.get("ok", True) else "llm.fail",
            stage=stage,
            actor="pm-agent",
            status="ok" if call.get("ok", True) else "error",
            data={
                "name": call.get("name"),
                "model": call.get("model"),
                "duration_ms": call.get("duration_ms"),
                "ok": call.get("ok", True),
                **(({"error": call.get("error")}) if call.get("error") else {}),
            },
        )
    return len(calls)


def _attach_run(run_id):
    """按 run_id 接续已有运行；找不到就返回 (None, run_id)，不影响主流程。"""
    rid = str(run_id or "").strip()
    if not rid:
        return None, ""
    try:
        return RunRecorder.attach(ROOT, rid), rid
    except Exception:  # noqa: BLE001
        return None, rid


def _run_artifacts(run_id: str) -> dict:
    """读取一次运行的产物：最新版计划 + 任务清单（甘特双条 / DAG 热力的数据源）。

    产物由 pipeline 落在 run 目录 artifacts/ 下；读不到就返回空 dict，
    前端拿到空值时只画计划口径，不报错。
    """
    try:
        meta = load_run(ROOT, run_id)
    except FileNotFoundError:
        return {}
    art_dir = os.path.join(meta.get("dir") or "", "artifacts")
    out: dict = {}
    if os.path.isdir(art_dir):
        plans = sorted(
            (n for n in os.listdir(art_dir) if re.fullmatch(r"plan_v\d+\.json", n)),
            key=lambda n: int(re.findall(r"\d+", n)[0]),
        )
        if plans:
            out["plan_detail"] = _read_json_file(os.path.join(art_dir, plans[-1]))
        tasks_path = os.path.join(art_dir, "tasks.json")
        if os.path.isfile(tasks_path):
            out["tasks_detail"] = _read_json_file(tasks_path)
        spec_path = os.path.join(art_dir, "spec.json")
        if os.path.isfile(spec_path) and out.get("tasks_detail"):
            spec_detail = _read_json_file(spec_path) or {}
            report = traceability.build(spec_detail, out["tasks_detail"] or [])
            out["traceability"] = report
            out["traceability_md"] = traceability.render_markdown(report, spec_detail.get("product") or "")
    return out


def _read_json_file(path: str, attempts: int = 4):
    """读 JSON；Windows 上目标正被 os.replace 顶掉时会短暂读不到，重试几次再认输。

    以前一次失败就返回 None，调用方据此报「会话不存在」：一次瞬时锁冲突就变成
    "对话记录被清理了"，而文件其实完好。这类误判比错误文案更误导人——用户会以为
    任务白做了，转而去重开一个会话。
    """
    for index in range(attempts):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            if index == attempts - 1:
                return None
            time.sleep(0.04)
    return None


def _review_payload(run_id: str) -> dict:
    """把一次运行翻译成指标 + 偏差 + 归因 + 建议 + Markdown 报告。"""
    meta = load_run(ROOT, run_id)
    events = read_events(ROOT, run_id)
    summary = metrics.summarize(meta, events)
    dev = metrics.deviation(summary)
    attr = metrics.attribution(summary)
    sugs = metrics.suggestions(summary, dev)
    review = {
        "run": {k: meta.get(k) for k in ("run_id", "project_id", "label", "template", "status", "started_at", "finished_at", "event_count", "duration_ms")},
        "summary": summary,
        "deviation": dev,
        "attribution": attr,
        "suggestions": sugs,
        # 事件流门禁（P1）：先把"事件本身可不可信"摆在结论前面，避免用脏事件流讲故事
        "contract": metrics.validate_flow_events(events),
        "markdown": metrics.report_markdown(meta, summary, dev, attr, sugs, events),
    }
    return review


def _template_merged_cfgs(body: dict):
    """M4：按请求里的 template 键取模板，其 decompose/orchestrate 作为默认值打底，
    请求里显式传的字段仍然覆盖（模板打底，人说了算）。返回 (模板, 分解配置, 编排配置)。"""
    tpl = get_template(body.get("template"))
    d_src = {**((tpl or {}).get("decompose") or {}), **(body.get("decompose") or {})}
    o_src = {**((tpl or {}).get("orchestrate") or {}), **(body.get("orchestrate") or {})}
    return tpl, _decompose_cfg(d_src), _orchestrate_cfg(o_src)


def _project_local_profile(project: dict):
    """The immutable local-product delivery profile selected by a project."""
    project = project if isinstance(project, dict) else {}
    key = project.get("release_profile") or local_profiles.DEFAULT_PROFILE
    if key != local_profiles.LOCAL_WEB:
        return None
    profile = local_profiles.get_profile(key)
    if not profile:
        raise ValueError("本地成品交付配置缺失，不能按原型模式静默继续")
    return profile


def _local_profile_for_state(state: dict):
    snapshot = (state or {}).get("release_profile")
    if isinstance(snapshot, dict) and snapshot.get("key") == local_profiles.LOCAL_WEB:
        return local_profiles.get_profile(local_profiles.LOCAL_WEB) or snapshot
    return None


def _require_local_model(profile, stage: str) -> None:
    if not profile:
        return
    if not _LLM_CFG.available:
        raise ValueError("本地成品模式需要可用的模型服务，请先配置 DEEPSEEK_API_KEY 后重试")
    if stage == "delivery":
        if _RULE_DECOMPOSE or _RULE_EXECUTE:
            raise ValueError("本地成品模式不能用规则分解或模板执行替代模型生成，请关闭演示开关")
        if not _PLAN_CFG.available:
            raise ValueError("本地成品模式需要可用的规划模型服务，请先配置模型后重试")


def _require_local_workspace(profile, workspace) -> None:
    if not profile:
        return
    if workspace is None:
        raise ValueError("本地成品模式必须绑定一个空的工作区目录")
    if not local_scaffold.is_empty_directory(Path(workspace)):
        raise ValueError("本地成品模式要求工作区为空目录，请选择或新建空文件夹")


def _local_spec_blockers(spec_text: str, profile) -> list:
    if not profile:
        return []
    return local_profiles.spec_violations(spec_text, profile)


def _format_local_blockers(violations: list) -> str:
    items = []
    for item in violations[:8]:
        rid = item.get("req_id") or "需求"
        items.append(f"{rid}（{item.get('term')}）")
    return "；".join(items) + "。本地成品模式只支持单用户、免登录、无外部服务的本机 Web 应用；请修改这些需求，或改用原型模式。"


def _check_local_spec(spec_text: str, profile) -> None:
    violations = _local_spec_blockers(spec_text, profile)
    if violations:
        raise ValueError("本地成品模式不支持这些需求：" + _format_local_blockers(violations))


def _auto_external_suite(project: dict, spec_text: str, project_dir):
    """配置没写卷子时，按规格指纹查登记表自动挂（同一份规格永远同一份卷子）。

    返回 (来源路径, 工作区内目标目录)，没有就返回 ("", "")。
    登记表在 benchmarks/external/index.json，由 `attach_suite.py --register` 维护：
    人认定一次"这道题的卷子是哪一份"，之后所有同规格的项目零人工挂上。
    查不到、或卷子目录被移走，一律返回空——宁可没有卷子（审查按无卷子判），
    也不能挂一个猜出来的卷子去盖章。
    """
    try:
        adapters = Path(__file__).resolve().parent / "benchmarks" / "adapters"
        if str(adapters) not in sys.path:
            sys.path.insert(0, str(adapters))
        import attach_suite
        result = attach_suite.attach(
            {"entry": {"spec_text": spec_text}, "name": project.get("name")},
            attach_suite.load_index(), project_dir=project_dir)
        if result.get("status") != "attached":
            return "", ""
        return result.get("path", ""), str(result.get("instance") or "") or Path(result["path"]).parent.name
    except Exception:
        return "", ""


def _external_suite_status(session: dict, state: dict, workspace=None) -> dict:
    """没挂卷子时，说清是哪一种没挂。

    以前外部卷子为空，前端只显示一行「未知 / N 条验收条件」，人看不出
    是"这个项目本来就没有卷子"、"有卷子但目录被移走"、还是"这份规格从没登记过"，
    于是自然要问：卷子的意义何在？三种情况的处置完全不同，必须分开说。

    `attached_missing` 是补上的第四种：配置里写着卷子名、工作区里却没有这个目录。
    以前这里只要有名字就报「已挂载」，结果界面一片绿、审查时却按"卷子不存在"判失败，
    最费解的一种不一致就是从这儿长出来的。给 workspace 才做这项核对。
    """
    target = str(state.get("external_suite") or "").strip()
    if target:
        if workspace is not None and not (Path(workspace) / target).is_dir():
            return {"state": "attached_missing", "target": target,
                    "hint": "配置里挂着外部卷子 %s，但工作区里没有这个目录；审查会按"
                            "「卷子不存在」判失败。重新挂一次卷子会把目录搬进来。" % target}
        return {"state": "attached", "target": target,
                "hint": "外部卷子已挂载：%s（判分只看卷子退出码）" % target}
    pid = str(session.get("project_id") or "")
    project_dir = Path(_project_dir(pid)) if pid else None
    if project_dir is None or not (project_dir / "project.json").is_file():
        return {"state": "none", "hint": "本项目没有外部卷子；审查按「无卷子」判，不会拿猜出来的卷子盖章"}
    try:
        adapters = Path(__file__).resolve().parent / "benchmarks" / "adapters"
        if str(adapters) not in sys.path:
            sys.path.insert(0, str(adapters))
        import attach_suite
        project = json.loads((project_dir / "project.json").read_text(encoding="utf-8"))
        fingerprint = attach_suite.spec_fingerprint(project, project_dir=project_dir)
        if not fingerprint:
            return {"state": "no_spec",
                    "hint": "取不到规格正文，算不出规格指纹，所以没法自动挂卷子"}
        entry = (attach_suite.load_index().get("specs") or {}).get(fingerprint) or {}
        if not entry:
            return {"state": "unregistered", "fingerprint": fingerprint,
                    "hint": "这份规格还没登记过卷子（指纹 %s）；给项目指定一份独立测试目录并登记后，"
                            "同规格的项目以后会自动挂上" % fingerprint}
        source = str(entry.get("suite_source") or "").strip()
        if not source or not (attach_suite.REPO / source).exists():
            return {"state": "broken", "fingerprint": fingerprint,
                    "hint": "登记表里有这份规格，但卷子目录不见了：%s" % (source or "（空）")}
        return {"state": "registered", "fingerprint": fingerprint,
                "hint": "已登记卷子 %s，重新进入编排时会自动挂上" % source}
    except Exception as exc:  # 卷子状态不该把会话视图带崩
        return {"state": "unknown", "hint": "无法判断卷子状态：%s" % str(exc)[:120]}


def apply_decision_answer(entry: dict, index: str, answer: str):
    """把用户对待定决策点的答复写进讨论与规格（原地改 entry）。

    返回 (error, info)：error 为 None 表示成功。
    抽成独立函数而不是留在 request handler 里，是因为这几条是业务约定
    （只有待定的点能补、答复必须同时进规格），得有单元测试盯着；
    写在 handler 里就只能靠起服务器来验。
    """
    index = str(index or "").strip()
    answer = str(answer or "").strip()
    if not index:
        return "缺少决策点编号", None
    if not answer:
        return "请写下你的答复", None
    if len(answer) > 800:
        return "答复请控制在 800 字内", None
    discussion = entry.get("discussion") or {}
    block = discussion.get("decision_points") or {}
    points = block.get("points")
    if not isinstance(points, list) or not points:
        return "这次讨论还没有决策点", None
    target = next((p for p in points if str(p.get("index") or "") == index), None)
    if target is None:
        return f"没有找到决策点 {index}", None
    # 只接受待定的点：已经了结的点再补一句，会让人以为结论被改过。
    if str(target.get("status") or "") != decision_ledger.STATUS_DEFERRED:
        return "这个点不在待定状态，不需要补答案", None
    target["user_answer"] = answer
    target["status"] = decision_ledger.STATUS_ANSWERED
    target["answered_at"] = _now()
    if not str(target.get("summary") or "").strip():
        target["summary"] = "用户补充：" + answer
    block["points"] = points
    # 统计得跟着重算：改了状态却不改"待定 3 个"，界面会自相矛盾。
    updated = decision_ledger.refresh(block)
    discussion["decision_points"] = updated
    entry["discussion"] = discussion
    md = str(entry.get("draft_current") or entry.get("draft_markdown") or "")
    draft_current = md.strip()
    if draft_current:
        entry["draft_current"] = append_user_answer(md, index, str(target.get("title") or ""), answer)
        draft_current = entry["draft_current"]
    return None, {"decision_points": updated, "draft_current": draft_current}


def build_draft(idea: str, details: str = "", proposal: str = "", project_id=None, template: dict = None,
                roles=None) -> dict:
    """想法 → 多体讨论 + 建设方案 + 多方评价 + 规格草稿。

    proposal 非空表示用户已选定方案，规格对齐该方案重新生成。
    模型优先（任意领域都能进），失败退回快速模板并说明原因。
    全程记录 trace（链路编号 + 每次模型调用的耗时/成败），并写入 Run Store（可回放、可复盘）。
    template：M4 项目类型模板，stages.converge=false 会真的跳过第二轮收敛。
    """
    trace = _new_trace("idea_to_spec")
    started = time.time()
    tpl_key = (template or {}).get("key") or ""
    rec = _start_run(project_id, tpl_key or "idea-to-spec", {"model": _LLM_CFG.model if _LLM_CFG.available else "rule-template", "template_snapshot": template_snapshot(template)}, (idea or "")[:40])
    idea_stage = open_span(rec, "idea", "pm-agent", chars=len(idea)).begin()
    cfg = _LLM_CFG
    if cfg.available:
        # 入口要"敢等"一点，但别把浏览器拖死：单独给 45s 上限
        quick = LLMConfig(api_key=cfg.api_key, base_url=cfg.base_url, model=cfg.model, timeout=MODEL_PROBE_TIMEOUT, enabled=cfg.enabled)
        t0 = time.time()
        try:
            draft = draft_from_idea_llm(idea, details, quick, proposal=proposal, roles=roles)
            draft["elapsed"] = round(time.time() - t0, 1)
            calls = (draft.get("debate_meta") or {}).get("independent_calls") or 1
            _record_llm_call(trace, f"多体讨论+规格（{calls} 次独立调用）", cfg.model, t0, True)
        except ValueError:
            idea_stage.end(status="error", error="想法内容无效")
            _finish_run(rec, "failed")
            raise
        except Exception as exc:  # 模型层任何异常都不该让入口 500：一律退回模板
            _record_llm_call(trace, "讨论与规格生成", cfg.model, t0, False, exc)
            t1 = time.time()
            draft = draft_from_idea(idea, details, roles=roles)
            draft["mode"] = "快速模板（模型降级）"
            draft["warning"] = f"模型生成失败，已退回快速模板：{exc}"
            _record_llm_call(trace, "模板兜底", "rule-template", t1, True)
            # 入口级降级：三阶段任一环节失败都走这里，phase 记为讨论入口（粗粒度标记）
            discussion_obs.emit_defense(rec, "LLM_CALL_FAILED", exc, "fallback_template", "R1a")
    else:
        t0 = time.time()
        draft = draft_from_idea(idea, details, roles=roles)
        if not draft.get("warning"):
            draft["warning"] = "未配置模型，当前为快速模板：只做结构引导，不替你编造功能。"
        _record_llm_call(trace, "模板兜底", "rule-template", t0, True)

    idea_stage.end(discussion=len(draft.get("discussion") or []), proposals=len(draft.get("proposals") or []), mode=draft.get("mode"))
    # 作业1（ADR-006）：第一轮讨论细粒度事件（R1a 发言 / R1b 互评 / R2 主持收敛）
    discussion_obs.emit_discussion_events(rec, draft)
    _emit_run(
        rec,
        "artifact.produced",
        stage="idea",
        actor="pm-agent",
        data={"kind": "discussion", "count": len(draft.get("proposals") or []), "quality": {"points": len(draft.get("discussion") or []), "proposals": len(draft.get("proposals") or []), "critiques": len(draft.get("critiques") or []), "independent_calls": (draft.get("debate_meta") or {}).get("independent_calls", 0)}},
    )
    emitted = _emit_trace_calls(rec, trace, 0, "idea")

    # 第二轮收敛（chatmanager 式）：互相回应 → 共识决策。LLM 主路径 + 规则兜底。
    # 模板的 stages.converge=false 时跳过（轻流程：一轮讨论直接出规格）。
    conv_stage = open_span(rec, "converge", "pm-agent").begin()
    stages_cfg = (template or {}).get("stages") or {}
    if not stages_cfg.get("converge", True):
        conv = {"rebuttals": [], "consensus": {
                    "agreed": [], "diverged": [], "suggestion": {},
                    "converged": False, "unresolved": 0, "need_human": 0,
                    "agreed_count": 0, "diverged_count": 0,
                }, "converge_mode": "模板跳过收敛"}
        _record_llm_call(trace, "模板跳过收敛", "rule-template", time.time(), True)
        draft["rebuttals"] = []
        draft["consensus"] = conv["consensus"]
        draft["converge_mode"] = "模板跳过收敛"
        draft["converge_skipped"] = True
    elif draft.get("discussion"):
        t_conv = time.time()
        conv = None
        if cfg.available and draft.get("source") == "llm":
            quick_conv = LLMConfig(api_key=cfg.api_key, base_url=cfg.base_url, model=cfg.model, timeout=MODEL_PROBE_TIMEOUT, enabled=cfg.enabled)
            try:
                conv = converge_discussion_llm(
                    idea,
                    draft["discussion"],
                    draft.get("proposals") or [],
                    draft.get("evaluations") or [],
                    draft.get("open_questions") or [],
                    quick_conv,
                    roles=roles,
                )
                _record_llm_call(trace, "第二轮收敛", cfg.model, t_conv, True)
            except ValueError:
                conv_stage.end(status="error")
                _finish_run(rec, "failed")
                raise
            except Exception as exc:
                _record_llm_call(trace, "第二轮收敛", cfg.model, t_conv, False, exc)
                discussion_obs.emit_defense(rec, "LLM_CALL_FAILED", exc, "fallback_rule", "converge")
                conv = None
        if conv is None:
            conv = convergence_template(draft)
            _record_llm_call(trace, "规则收敛", "rule-template", t_conv, True)
        draft["rebuttals"] = conv["rebuttals"]
        draft["consensus"] = conv["consensus"]
        draft["converge_mode"] = conv["converge_mode"]
    # 作业1（ADR-006）：第二轮细粒度事件（回应 + 共识；模板跳过收敛时 mode 会标明）
    discussion_obs.emit_discussion_events(rec, draft, round2_only=True)
    cons = draft.get("consensus") or {}
    conv_stage.end(
        rebuttals=len(draft.get("rebuttals") or []),
        agreed=len(cons.get("agreed") or []),
        diverged=len(cons.get("diverged") or []),
        converged=bool(cons.get("converged")),
        need_human=int(cons.get("need_human") or 0),
        unresolved=int(cons.get("unresolved") or 0),
        mode=draft.get("converge_mode") or "",
    )
    _emit_run(
        rec,
        "artifact.produced",
        stage="converge",
        actor="pm-agent",
        data={"kind": "consensus", "count": len(cons.get("agreed") or []), "quality": {
            "rebuttals": len(draft.get("rebuttals") or []),
            "diverged": len(cons.get("diverged") or []),
            "converged": bool(cons.get("converged")),
            "need_human": int(cons.get("need_human") or 0),
            "unresolved": int(cons.get("unresolved") or 0),
        }},
    )
    _emit_trace_calls(rec, trace, emitted, "converge")

    _finish_trace(trace, started)
    draft["trace"] = trace
    _persist_trace(project_id, trace, {"idea": (idea or "")[:80], "mode": draft.get("mode")})
    if rec is not None:
        rec.label = str((idea or "").strip()[:60] or "未命名想法")
        _finish_run(rec, "ok")
        draft["run_id"] = rec.run_id
    return draft



def list_samples():
    """扫描 examples/ 下的 .md 规格，标题取自首行的「# 产品：xxx」。

    放一份新规格进 examples/ 就会出现在界面上，无需改代码。
    """
    items = []
    if not os.path.isdir(EXAMPLES):
        return items
    for fname in sorted(os.listdir(EXAMPLES)):
        if not fname.lower().endswith(".md"):
            continue
        fp = os.path.join(EXAMPLES, fname)
        label = fname[:-3]
        try:
            with open(fp, "r", encoding="utf-8") as f:
                for _ in range(3):
                    line = f.readline()
                    if not line:
                        break
                    line = line.strip()
                    if line.startswith("#"):
                        label = re.sub(r"^#+\s*", "", line)
                        label = re.sub(r"^(产品|product)\s*[：:]\s*", "", label, flags=re.I).strip() or label
                        break
        except OSError:
            pass
        items.append({"name": label, "file": fname, "chars": os.path.getsize(fp)})
    return items


class Handler(BaseHTTPRequestHandler):
    server_version = "SEWorkflow/1.0"

    def log_message(self, fmt, *args):  # 静音默认访问日志
        sys.stderr.write("[http] " + fmt % args + "\n")

    # ------------------------------------------------------------ 基础响应

    def _send(self, code: int, body: bytes, ctype: str, attachment: str = "") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if attachment:
            self.send_header("Content-Disposition", f'attachment; filename="{attachment}"')
            self.send_header("X-Content-Type-Options", "nosniff")
        # 允许从其他 origin 调用（例如在内置预览面板、file:// 页面上打开界面）
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, data, code: int = 200) -> None:
        # 会话打不开这类问题只有一句红字，事后无法复盘到底哪个编号、哪条路径。
        # 失败时把「方法 + 带 id 的路径 + 原因」落到 logs/session-errors.log，
        # 事后看文件就能定位，不必再靠用户复述点了什么。写失败不影响响应。
        if code >= 400 and "workflow-session" in str(getattr(self, "path", "")):
            try:
                body = getattr(self, "_request_body", None)
                body_id = body.get("id") if isinstance(body, dict) else None
                os.makedirs(os.path.join(ROOT, "logs"), exist_ok=True)
                with open(os.path.join(ROOT, "logs", "session-errors.log"), "a", encoding="utf-8") as fh:
                    fh.write("%s %s %s body_id=%s code=%s reason=%s error=%s\n" % (
                        _now(), self.command, self.path, body_id, code,
                        (data or {}).get("reason"), (data or {}).get("error")))
            except OSError:
                pass
        self._send(code, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        raw = self.rfile.read(length).decode("utf-8")
        try:
            return json.loads(raw)
        except json.JSONDecodeError as e:
            raise ValueError(f"请求体不是合法 JSON：{e}") from e

    # ------------------------------------------------------------ 路由

    def do_OPTIONS(self) -> None:
        """跨源预检：POST + JSON 头会先发 OPTIONS，这里直接放行。"""
        self._send(204, b"", "text/plain; charset=utf-8")

    def _local_request(self):
        origin = self.headers.get("Origin")
        authority = self.headers.get("Host", "")
        host = urlparse("//" + authority).hostname
        return (ipaddress.ip_address(self.client_address[0]).is_loopback
                and host in {"127.0.0.1", "localhost", "::1"}
                and (not origin or origin == "http://" + authority)
                and self.headers.get("Sec-Fetch-Site") not in {"cross-site", "same-site"})

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        try:
            if (path == "/api/attention" or path.startswith("/api/project")
                    or path.startswith("/api/workflow-")
                    or path.startswith("/api/sandbox")) and not self._local_request():
                return self._json({"ok": False, "error": "请从本机任务页面操作"}, 403)
            if path == "/api/sandbox/status":
                sid = (query.get("id") or [""])[0]
                if not re.fullmatch(r"[0-9a-f]{32}", sid or ""):
                    return self._json({"ok": False, "error": "工作流会话编号无效"}, 400)
                return self._json(sandbox_deploy.status(sid))
            if path == "/api/attention":
                # 项目级「等你处理」清单：只读汇总各会话/施工图落盘状态，不改任何东西。
                project = _read_project((query.get("id") or [""])[0])
                items = attention.pending(project["id"], Path(PROJECTS) / "_workflow")
                return self._json({"ok": True, "count": len(items), "items": items})
            if path == "/api/project/common-dirs":
                # 新建任务时的一键填入目录，避免每次都从系统弹窗的桌面开始翻。
                return self._json({"ok": True, "dirs": local_workspace.common_directories()})
            if path == "/api/external-suites":
                # 列出题库里可挂的卷子：界面直接列出来点选，不让人手打路径。
                # 卷子仍然来自独立目录（不是平台按规格生成），这里只负责「有哪些可选」。
                pid = (query.get("project_id") or [""])[0]
                project = _read_project(pid) if pid else {}
                adapters = Path(__file__).resolve().parent / "benchmarks" / "adapters"
                if str(adapters) not in sys.path:
                    sys.path.insert(0, str(adapters))
                import attach_suite
                # 正在跑的那次会话用的是哪份卷子。跑一半从顶部换了卷子时，
                # 项目配置变了、这次运行不会跟着变，界面要把这份差异说出来，
                # 否则人会以为新挂的已经生效。
                active = {"session_id": "", "target": "", "status": ""}
                if pid:
                    done = {"delivered", "failed", "aborted", "cancelled"}
                    newest = None
                    for item in (Path(PROJECTS) / "_workflow").glob("*/state.json"):
                        session = _read_json_file(str(item))
                        if not session or session.get("project_id") != pid:
                            continue
                        state = session.get("state") or {}
                        status = str(state.get("status") or state.get("phase") or "")
                        if status in done:
                            continue
                        stamp = str(session.get("updated_at") or "")
                        if newest is None or stamp > newest[0]:
                            newest = (stamp, session, state, status)
                    if newest:
                        _, session, state, status = newest
                        active = {"session_id": session.get("id") or "",
                                  "target": str(state.get("external_suite") or ""),
                                  "status": status}
                return self._json({
                    "ok": True,
                    "suites": attach_suite.discover_suites(),
                    "active": active,
                    "current": {"source": (project or {}).get("external_suite_source") or "",
                                "target": (project or {}).get("external_suite") or ""},
                })
            if path in ("/api/workflow-history", "/api/project/spec"):
                project = _read_project((query.get("id") or [""])[0])
                if path == "/api/workflow-history":
                    return self._json({"ok": True, "sessions": _workflow_history(project["id"])})
                root = _bound_root(project)
                if root is None:
                    raise ValueError("请先绑定本地工作区")
                file = local_workspace.file_path(root, local_workspace.SPEC_PATH)
                if not file.exists():
                    file = local_workspace.file_path(root, local_workspace.DELIVERY_SPEC_PATH)
                if file.stat().st_size > 400_000:
                    raise ValueError("工作区规格过大")
                return self._json({"ok": True, "text": file.read_text(encoding="utf-8")})
            if path == "/spec-panel.js":
                return self._serve_file(os.path.join(WEB, "spec-panel.js"), "text/javascript; charset=utf-8")
            if path in ("/", "/index.html"):
                return self._serve_file(os.path.join(WEB, "index.html"), "text/html; charset=utf-8")
            if path == "/api/ping":
                # 健康检查端点：前端页面加载时用它判断后端是否在线（探活），
                # 返回 pid 便于开发期确认服务重启生效。已纳入①接口约定。
                return self._json({"ok": True, "service": "se-workflow", "pid": os.getpid()})
            if path == "/api/workflow-sessions":
                # 列出某个项目名下已有的会话。前端"查看已有执行"只认浏览器里存的会话号，
                # 那个号一旦被清（换机器、清缓存、上一轮 404 后清理），人就会以为记录丢了，
                # 而会话其实完整躺在 projects/_workflow 里。这里给它一个找回来的入口。
                pid = (query.get("project_id") or [""])[0] or None
                if pid:
                    try:
                        pid = _project_id(pid)
                    except ValueError:
                        return self._json({"ok": False, "error": "任务编号无效"}, 400)
                kind = (query.get("kind") or [""])[0] or None
                limit = min(max(_int_or_zero((query.get("limit") or ["20"])[0]) or 20, 1), 50)
                return self._json({"ok": True, "sessions": _list_workflow_sessions(pid, kind, limit)})
            if path in ("/api/workflow-session", "/api/workflow-artifacts"):
                sid = (query.get("id") or [""])[0]
                try:
                    session_path = _session_path(sid)
                    with _session_lock(sid):
                        session = _read_json_file(str(session_path / "state.json"))
                        if not session or _project_deleted(session.get("project_id")):
                            return self._json(_session_missing_payload(sid), 404)
                        if path == "/api/workflow-session":
                            # 选择题上线前建的会话停在澄清，没有候选可点。加载时补一次并落盘，
                            # 否则用户得重开一个会话才看得到——而"刷新一下就有了"本来能做到。
                            if requirements_workflow.fill_question_options(session["state"]):
                                session["revision"] += 1
                                session["updated_at"] = _now()
                                _write_json(str(session_path / "state.json"), session)
                            return self._json(_session_view(session))
                        state = session["state"]
                        if session["kind"] != "delivery" or state["status"] != "delivered":
                            return self._json({"ok": False, "error": "独立审查通过后才能下载交付物"}, 409)
                        if delivery_workflow.requires_signoff(state):
                            return self._json({"ok": False, "error": "请先完成人工签收，再下载交付物"}, 409)
                        if _local_profile_for_state(state):
                            return self._json({
                                "ok": False,
                                "error": "本地成品请使用签收后的发布包下载入口，不能用普通交付文件代替发布包",
                            }, 409)
                        return self._send(200, _delivery_zip(session_path, state), "application/zip",
                                          attachment="delivery-" + sid + ".zip")
                except ValueError as exc:
                    return self._json({"ok": False, "error": str(exc)}, 400)
            if path == "/api/workflow-release":
                sid = (query.get("id") or [""])[0]
                try:
                    filename, data = _local_release_download(sid)
                    return self._send(200, data, "application/zip", attachment=filename)
                except FileNotFoundError:
                    return self._json(_session_missing_payload(sid), 404)
                except ValueError as exc:
                    return self._json({"ok": False, "error": str(exc)}, 409)
            if path == "/api/config":
                cfg = load_llm_config(ROOT)
                return self._json(
                    {
                        "llm": cfg.to_dict(),
                        "granularity": [{"key": k, **{kk: vv for kk, vv in v.items() if kk == "label"}} for k, v in GRANULARITY_PRESETS.items()],
                        "strategies": [{"key": k, "label": v["label"], "desc": v["desc"]} for k, v in STRATEGIES.items()],
                    }
                )
            if path == "/api/benchmark":
                from workflow_benchmark import CASES
                sample = os.path.join(ROOT, "benchmark-sample.json")
                rows = []
                if os.path.isfile(sample):
                    with open(sample, encoding="utf-8") as source:
                        rows = json.load(source)
                return self._json({"cases": CASES, "model": _LLM_CFG.model, "available": _LLM_CFG.available, "sample": rows})
            if path == "/api/templates":
                return self._json({"ok": True, "templates": list_templates()})
            if path == "/api/release-profiles":
                return self._json({"ok": True, "profiles": local_profiles.list_profiles(),
                                   "default": local_profiles.DEFAULT_PROFILE})
            if path in ("/api/roles", "/api/experts"):
                # 专家库是全局的：它要在「新建任务」之前就能选人，所以不能挂在任务存档里。
                # /api/roles 保留旧路径（前端与测试都在用），两者返回同一份数据。
                lib = expert_library.load(ROOT)
                return self._json({
                    "ok": True,
                    "roles": role_catalog.catalog(lib["custom"], lib["models"]),
                    # 自定义条目的原始定义（含 duty/model），编辑弹层要用它回填
                    "custom": lib["custom"],
                    "models": lib["models"],
                    "model_choices": role_catalog.model_choices(_LLM_CFG.model),
                    "default_model": _LLM_CFG.model,
                    "min": role_catalog.MIN_ROLES,
                    "max": role_catalog.MAX_ROLES,
                    "max_custom": role_catalog.MAX_CUSTOM_ROLES,
                    "default": role_catalog.default_keys(),
                })
            if path == "/api/examples":
                return self._json({"examples": list_samples()})
            if path == "/api/projects":
                return self._json({"projects": _list_projects()})
            if path == "/api/project":
                pid = _project_id((query.get("id") or [""])[0])
                return self._json(_project_view(_read_project(pid)))
            if path == "/api/project/file":
                pid = _project_id((query.get("id") or [""])[0])
                name = (query.get("name") or [""])[0]
                fp = _project_file(_read_project(pid), name)
                if not os.path.isfile(fp):
                    return self._json({"ok": False, "error": "文件不存在"}, 404)
                with open(fp, "r", encoding="utf-8") as f:
                    return self._json({"ok": True, "name": name, "content": f.read()})
            if path == "/api/build-file":
                """托管真实执行产出的构建文件：raw 读取（预览/查看两用）。"""
                raw_pid = (query.get("id") or [""])[0].strip()
                build_id = (query.get("build_id") or [""])[0].strip()
                if raw_pid:
                    if _project_deleted(raw_pid):
                        raise FileNotFoundError("任务已删除")
                    build_dir = os.path.join(_project_dir(_project_id(raw_pid)), "build")
                elif re.fullmatch(r"[0-9a-f]{10}", build_id):
                    build_dir = os.path.join(PROJECTS, "_exec", build_id)
                else:
                    return self._json({"ok": False, "error": "缺少有效的任务或构建编号"}, 400)
                rel = (query.get("name") or [""])[0].strip()
                base = os.path.realpath(build_dir)
                fp = os.path.realpath(os.path.join(base, rel))
                if fp != base and not fp.startswith(base + os.sep):
                    return self._json({"ok": False, "error": "非法路径"}, 400)
                if not os.path.isfile(fp):
                    return self._json({"ok": False, "error": "文件不存在"}, 404)
                mime = {
                    ".html": "text/html; charset=utf-8",
                    ".js": "text/javascript; charset=utf-8",
                    ".css": "text/css; charset=utf-8",
                    ".json": "application/json; charset=utf-8",
                    ".py": "text/plain; charset=utf-8",
                }.get(os.path.splitext(fp)[1].lower(), "text/plain; charset=utf-8")
                with open(fp, "rb") as f:
                    return self._send(200, f.read(), mime)
            if path == "/api/example":
                name = (query.get("file") or [""])[0]
                fp = os.path.join(EXAMPLES, os.path.basename(name))
                if not os.path.isfile(fp):
                    return self._json({"ok": False, "error": "样例不存在"}, 404)
                with open(fp, "r", encoding="utf-8") as f:
                    return self._json({"ok": True, "text": f.read()})
            if path == "/api/runs":
                pid = (query.get("project_id") or [""])[0].strip()
                limit = (query.get("limit") or ["30"])[0]
                try:
                    limit = max(1, min(100, int(limit)))
                except ValueError:
                    limit = 30
                runs = list_runs(ROOT, pid, limit) if pid else list_all_runs(ROOT, limit)
                runs = [run for run in runs if not _project_deleted(run.get("project_id"))]
                return self._json({"ok": True, "runs": runs})
            if path == "/api/run":
                run_id = (query.get("id") or [""])[0].strip()
                if not run_id:
                    return self._json({"ok": False, "error": "缺少运行编号"}, 400)
                try:
                    review = _review_payload(run_id)
                except FileNotFoundError:
                    return self._json({"ok": False, "error": "运行记录不存在"}, 404)
                events = read_events(ROOT, run_id)
                review["ok"] = True
                review["events"] = events[-300:]
                review.update(_run_artifacts(run_id))
                return self._json(review)
            if path == "/api/doc-template":
                # 空白模板与生成/兜底/渲染/评审同源（doc_templates.blank_template）：
                # 用户在界面上下载到的就是系统要求填写的那一份，不会两处各写各的。
                try:
                    kind = (query.get("kind") or ["requirements"])[0]
                    product = (query.get("product") or [""])[0]
                    owner = (query.get("owner") or [""])[0]
                    date = (query.get("date") or [""])[0]
                    return self._json({"ok": True, **doc_templates.blank_template(
                        kind, product=product, owner=owner, date=date)})
                except ValueError as exc:
                    return self._json({"ok": False, "error": str(exc)}, 400)
            if path == "/api/design-spec":
                sid = (query.get("id") or [""])[0].strip()
                record = _read_design(sid) if sid else None
                if not record:
                    return self._json({"ok": True, "design": None})
                return self._json({"ok": True, "design": {
                    key: record.get(key) for key in
                    ("requirements_id", "markdown", "audit", "phase", "mode", "fallback", "note", "at", "approved_at",
                     "approved_rules", "stale", "stale_reason")}})
            if path == "/api/run/discussion-summary":
                # 作业1（ADR-006）：讨论复盘统计——收敛/交锋/防御/耗时，回放页数据源
                run_id = (query.get("id") or [""])[0].strip()
                if not run_id:
                    return self._json({"ok": False, "error": "缺少运行编号"}, 400)
                try:
                    load_run(ROOT, run_id)
                except FileNotFoundError:
                    return self._json({"ok": False, "error": "运行记录不存在"}, 404)
                summary = discussion_obs.discussion_summary(read_events(ROOT, run_id))
                return self._json({"ok": True, "run_id": run_id, "summary": summary})
            if path == "/api/review":
                run_id = (query.get("id") or [""])[0].strip()
                if not run_id:
                    return self._json({"ok": False, "error": "缺少运行编号"}, 400)
                try:
                    review = _review_payload(run_id)
                except FileNotFoundError:
                    return self._json({"ok": False, "error": "运行记录不存在"}, 404)
                review["ok"] = True
                return self._json(review)
            if path == "/favicon.ico":
                return self._send(204, b"", "image/x-icon")
            return self._json({"ok": False, "error": f"未知路径 {path}"}, 404)
        except FileNotFoundError:
            return self._json({"ok": False, "error": "任务或文件不存在"}, 404)
        except ValueError as e:
            return self._json({"ok": False, "error": str(e)}, 400)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            return self._json({"ok": False, "error": str(e)}, 500)

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        try:
            body = self._read_json()
        except ValueError as e:
            return self._json({"ok": False, "error": str(e)}, 400)
        # 记下请求体，供 _json 在 4xx 日志里带上到底是哪个会话号
        self._request_body = body

        try:
            if (path.startswith("/api/project") or path == "/api/workflow-session"
                    or path.startswith("/api/sandbox")) and not self._local_request():
                return self._json({"ok": False, "error": "请从本机任务页面操作"}, 403)
            if path == "/api/sandbox/deploy":
                # 沙盒部署：给已交付的交付会话起临时副本 + 真实进程 + 同源网关。
                try:
                    sid = body.get("id")
                    session = _read_session_for_sandbox(sid)
                    if session.get("kind") != "delivery" or session["state"].get("status") != "delivered":
                        return self._json({"ok": False, "error": "交付物审查通过并交付后才能启动沙盒预览"}, 409)
                    workspace = _session_path(sid) / "workspace"
                    if not workspace.is_dir():
                        return self._json({"ok": False, "error": "交付物工作区不存在，无法启动沙盒预览"}, 409)
                    return self._json(sandbox_deploy.deploy(sid, workspace))
                except FileNotFoundError as exc:
                    request_sid = body.get("id") if isinstance(body, dict) else None
                    # 会话记录还在、只是复制工作区时某个文件读不到（深层包路径超 260 字符）时，
                    # 不能说成"对话记录已经不在了"——那会让操作的人以为进度丢了，反复重开。
                    record = _read_json_file(str(_session_path(request_sid) / "state.json")) if isinstance(request_sid, str) and re.fullmatch(r"[0-9a-f]{32}", request_sid) else None
                    if record:
                        try:
                            os.makedirs(os.path.join(ROOT, "logs"), exist_ok=True)
                            with open(os.path.join(ROOT, "logs", "workflow-crash.log"), "a", encoding="utf-8") as fh:
                                fh.write("%s sandbox-deploy sid=%s\n%s\n" % (_now(), request_sid, traceback.format_exc()))
                        except OSError:
                            pass
                        return self._json({"ok": False, "recoverable": True, "reason": "sandbox_internal",
                                           "detail": str(exc),
                                           "error": "沙盒启动失败：复制交付物时有个文件读不到（"
                                                    + str(exc) + "）。会话进度没有丢，刷新后可以再点一次"
                                                    "「打开交付应用」。"}, 409)
                    return self._json(_session_missing_payload(
                        request_sid if isinstance(request_sid, str) else str(exc),
                        request_sid, str(exc)), 404)
                except sandbox_deploy.DeployError as exc:
                    return self._json({"ok": False, "error": str(exc)}, 409)
                except ValueError as exc:
                    return self._json({"ok": False, "error": str(exc)}, 400)
            if path == "/api/sandbox/stop":
                try:
                    sid = body.get("id")
                    if not isinstance(sid, str) or not re.fullmatch(r"[0-9a-f]{32}", sid):
                        raise ValueError("工作流会话编号无效")
                    return self._json(sandbox_deploy.stop(sid))
                except ValueError as exc:
                    return self._json({"ok": False, "error": str(exc)}, 400)
            if path == "/api/experts":
                # 写盘接口只接受本机来源：专家库是全局的，一个跨站请求就能把
                # 所有人的模型配置改成别的，而下次讨论会静默按新配置跑。
                if not self._local_request():
                    return self._json({"ok": False, "error": "请从本机页面管理专家库"}, 403)
                # 整库覆盖写，不做逐条增删：专家库是一个共享池，逐条接口更容易出现
                # 「两个页面各存一半」的不一致。前端每次提交完整清单 + 内置专家模型表。
                payload = {
                    "models": body.get("models") if isinstance(body.get("models"), dict) else {},
                    "custom": body.get("custom") if isinstance(body.get("custom"), list) else [],
                }
                saved = expert_library.save(ROOT, payload)
                return self._json({
                    "ok": True,
                    "custom": saved["custom"],
                    "models": saved["models"],
                    "experts": role_catalog.catalog(saved["custom"], saved["models"]),
                })
            if path == "/api/project/pick-directory":
                if not _DIRECTORY_PICKER_LOCK.acquire(blocking=False):
                    return self._json({"ok": False, "error": "文件夹选择器已打开"}, 409)
                try:
                    initial = body.get("initial_dir") or body.get("initial") or ""
                    return self._json({"ok": True, "path": local_workspace.choose_directory(initial)})
                finally:
                    _DIRECTORY_PICKER_LOCK.release()
            if path == "/api/workflow-session":
                try:
                    return self._json(_workflow_session(body))
                except FileNotFoundError as exc:
                    # 用请求里的会话号判定成因，异常消息只作为解释附在 detail 里：
                    # `_workflow_session` 内部还抛"任务已删除"这类中文提示，直接拿它
                    # 当编号会误报"编号无效"（会话其实是好的，下一步换个动作就正常）。
                    request_sid = body.get("id") if isinstance(body, dict) else None
                    # 落一份完整调用栈：这类崩溃只在真实会话上出现，光看一句消息反复猜位置
                    # 已经让同一个人撞了三次墙，下次直接看文件里的行号。
                    try:
                        os.makedirs(os.path.join(ROOT, "logs"), exist_ok=True)
                        with open(os.path.join(ROOT, "logs", "workflow-crash.log"), "a", encoding="utf-8") as fh:
                            fh.write("%s sid=%s action=%s\n%s\n" % (
                                _now(), request_sid,
                                (body or {}).get("action") if isinstance(body, dict) else "",
                                traceback.format_exc()))
                    except OSError:
                        pass
                    return self._json(_session_missing_payload(
                        request_sid if isinstance(request_sid, str) else str(exc),
                        request_sid, str(exc)), 404)
                except ValueError as exc:
                    return self._json({"ok": False, "error": str(exc)}, 400)
                except LLMError as exc:
                    return self._json({"ok": False, "error": str(exc)}, 502)

            if path == "/api/projects":
                name = str(body.get("name") or "").strip()[:80]
                if not name:
                    return self._json({"ok": False, "error": "任务名称不能为空"}, 400)
                release_key = local_profiles.normalize_profile_key(body.get("release_profile"))
                if release_key == local_profiles.LOCAL_WEB and not str(body.get("workspace_path") or "").strip():
                    return self._json({"ok": False, "error": "本地成品模式必须先选择一个空的工作区目录"}, 400)
                with _WORKSPACE_LOCK:
                    pid = uuid.uuid4().hex
                    root = _register_workspace(body, pid) if "workspace_path" in body else None
                    if release_key == local_profiles.LOCAL_WEB:
                        _require_local_workspace(local_profiles.get_profile(release_key), root)
                    os.makedirs(os.path.join(_project_dir(pid), "files"), exist_ok=False)
                    now = _now()
                    project = {"id": pid, "name": name, "created_at": now, "updated_at": now, "files": [], "messages": [],
                               # roles 空 = 还没定参会专家。新建任务可以顺带把「请了谁」带进来
                               # （前端先选人再建任务），没带就是空列表，等用户在页面上补选。
                               # 缺 roles 键会被当成老存档回退默认四专家，所以空也要显式写。
                               "entry": {"roles": _clean_roster(body.get("roles"))},
                               "release_profile": release_key}
                    if root:
                        project["workspace_path"] = _display_path(body.get("workspace_path"), root)
                    _save_project(project)
                return self._json({"ok": True, "project": _project_view(project)})

            if path == "/api/project/workspace":
                with _WORKSPACE_LOCK:
                    project = _read_project(body.get("project_id"))
                    root = _register_workspace(body, project["id"])
                    if project.get("release_profile") == local_profiles.LOCAL_WEB:
                        _require_local_workspace(local_profiles.get_profile(local_profiles.LOCAL_WEB), root)
                    bound = str(project.get("workspace_path") or "")
                    if bound:
                        # 已绑定 = 换绑。工作区选错了（绑到杂项目录、目录太大、换机器）本来就得能改，
                        # 否则只能去改 project.json。
                        # 旧工作区里属于本任务的产物要跟着走：只搬登记过的（baseline 里的已交付文件
                        # + 规格落盘），不搬用户自己的东西；目标已存在同名文件一律不覆盖。
                        # 同一个目录的两种写法（8.3 短名 / 目录联接 / 大小写）要当成「没变」，
                        # 否则只是换个写法也会触发一次换绑搬运。root 可能仍是用户给的原写法，两边都 resolve。
                        if os.path.normcase(str(Path(bound).resolve())) == os.path.normcase(str(Path(root).resolve())):
                            return self._json({"ok": True, "project": _project_view(project), "unchanged": True})
                        carried = _carry_artifacts(Path(bound), root,
                                                   list(project.get("baseline") or {}) + [local_workspace.SPEC_PATH])
                        project["workspace_path"] = _display_path(body.get("workspace_path"), root)
                        # baseline 重建为新目录里实际存在的那些文件，否则之后每次交付都会误判「文件被外部改过」
                        project["baseline"] = carried["baseline"]
                        project["workspace_previous"] = bound
                        project["workspace_rebound_at"] = _now()
                        project["updated_at"] = _now()
                        _save_project(project)
                        return self._json({"ok": True, "project": _project_view(project),
                                           "rebound": True, "previous": bound,
                                           "moved": carried["moved"], "skipped": carried["skipped"],
                                           "conflicts": carried["conflicts"]})
                    previous = Path(_project_dir(project["id"])) / "files"
                    files = [file.name for file in previous.iterdir() if file.is_file()] if previous.is_dir() else []
                    local_workspace.publish(root, previous, {}, files)
                    project.update(workspace_path=_display_path(body.get("workspace_path"), root), updated_at=_now())
                    _save_project(project)
                return self._json({"ok": True, "project": _project_view(project)})

            if path == "/api/project/external-suite":
                # 给项目挂外部卷子：指定一份独立测试目录，可顺手登记到指纹索引。
                # 登记之后，同规格的项目再进来就自动挂上了（人认一次，之后自动）。
                project = _read_project(body.get("project_id"))
                pid = project["id"]
                project_dir = Path(_project_dir(pid))
                adapters = Path(__file__).resolve().parent / "benchmarks" / "adapters"
                if str(adapters) not in sys.path:
                    sys.path.insert(0, str(adapters))
                import attach_suite
                source = str(body.get("suite_source") or "").replace("\\", "/").strip().strip("/")
                # 这三个在 `if source` 外初始化：下面无论有没有换卷子都要引用它们拼返回值。
                sid = str(body.get("session_id") or "").strip()
                staged = ""
                session_note = ""
                removed = ""
                if source:
                    repo = Path(__file__).resolve().parent
                    src = Path(source)
                    if not src.is_absolute():
                        src = repo / source
                    if not src.is_dir():
                        return self._json({"ok": False, "error": "卷子目录不存在：%s" % source}, 400)
                    if not any(item.is_file() for item in src.rglob("*")):
                        return self._json({"ok": False, "error": "卷子目录里没有任何文件：%s" % source}, 400)
                    target = str(body.get("suite_target") or "").strip()
                    if not target:
                        # 填 .../<任务名>/tests 时用任务名当卷子名，避免界面上显示成「已挂上 tests」
                        target = src.parent.name if src.name in ("tests", "test") else src.name
                    # 先把会话侧做完（同一条校验 + 真把目录搬进工作区），全部成功才落 project。
                    # 以前这里只写 project/state 里的字符串，工作区里没有对应目录，
                    # 于是界面报「已挂载」、审查却按「卷子目录不存在」判失败——
                    # 这种不一致只能靠人肉比对磁盘才发现，必须在写入端就堵掉。
                    if sid:
                        with _session_lock(sid):
                            session = _read_session_for_sandbox(sid)
                            if session.get("project_id") == pid:
                                state = session.setdefault("state", {})
                                release_key = str((state.get("release_profile") or {}).get("key") or "prototype")
                                try:
                                    delivery_workflow.validate_external_suite(target, release_key)
                                except ValueError as exc:
                                    return self._json({"ok": False, "error": str(exc)}, 400)
                                root = _session_path(sid) / "workspace"
                                staged, session_note = delivery_workflow.stage_external_suite(
                                    root, src, target, replace=True)
                                if not staged:
                                    return self._json({"ok": False, "error": session_note}, 400)
                                previous = str(state.get("external_suite") or "").strip()
                                if previous and previous != staged:
                                    old = (root / previous).resolve()
                                    if str(old).startswith(str(root.resolve()) + os.sep) and old.is_dir():
                                        shutil.rmtree(old, ignore_errors=True)
                                        removed = previous
                                state["external_suite"] = staged
                                state["external_baseline"] = None  # 换了卷子，旧基线作废
                                notes = state.setdefault("external_notes", [])
                                notes.append(session_note)
                                del notes[:-10]
                                _write_json(str(_session_path(sid) / "state.json"), session)
                    project["external_suite_source"] = source
                    project["external_suite"] = staged or target
                    project["updated_at"] = _now()
                    _save_project(project)
                else:
                    # 卸下卷子：清项目配置，同时撤掉指纹登记。
                    # 只清配置不够——编排开始时会按指纹自动挂回来，
                    # 人以为卸下了、下次一跑又挂上，比不给卸更糟。
                    had = str(project.get("external_suite_source") or "").strip()
                    project["external_suite"] = ""
                    project["external_suite_source"] = ""
                    project["updated_at"] = _now()
                    _save_project(project)
                    try:
                        dropped = attach_suite.unregister(project, project_dir=str(project_dir))
                    except Exception as exc:  # 索引损坏不该让卸载失败
                        dropped = {"status": "failed", "reason": str(exc)[:120]}
                    return self._json({"ok": True, "detached": True, "had_suite": had,
                                       "unregister": dropped,
                                       "suite_source": "", "suite_target": ""})
                fingerprint = attach_suite.spec_fingerprint(project, project_dir=str(project_dir))
                result = {"ok": True, "spec_fingerprint": fingerprint,
                          "suite_source": project.get("external_suite_source") or "",
                          "suite_target": project.get("external_suite") or ""}
                if body.get("register"):
                    result["register"] = attach_suite.register(project, project_dir=str(project_dir))
                applied = project.get("external_suite") if project.get("external_suite_source") else ""
                # 会话侧在上面的搬迁里已经写好（含 staged 目录名与作废旧基线），这里只回填结果，
                # 不再重复写一次 state——重复写会把 staged 覆盖回 project 的 target，等于白搬。
                if staged:
                    result["session_applied"] = sid
                    result["session_note"] = session_note
                    if removed:
                        result["removed_previous"] = removed
                workspace = _session_path(sid) / "workspace" if (sid and applied) else None
                result["external_suite_status"] = _external_suite_status(
                    {"project_id": pid}, {"external_suite": applied}, workspace=workspace)
                return self._json(result)

            if path == "/api/project/delete":
                pid = _project_id(body.get("project_id"))
                try:
                    with _WORKSPACE_LOCK:
                        _delete_project(pid)
                except FileNotFoundError:
                    return self._json({"ok": False, "error": "任务不存在"}, 404)
                return self._json({"ok": True})

            if path == "/api/project/files":
                pid = _project_id(body.get("project_id"))
                name = str(body.get("name") or "").strip()
                content = body.get("content")
                if not name or name in (".", "..") or not isinstance(content, str):
                    return self._json({"ok": False, "error": "文件名或内容无效"}, 400)
                if len(content.encode("utf-8")) > 1_000_000:
                    return self._json({"ok": False, "error": "单个文件不能超过 1 MB"}, 413)
                with _WORKSPACE_LOCK:
                    project = _read_project(pid)
                    fp = _project_file(project, name)
                    if project.get("workspace_path") and fp.exists():
                        raise ValueError("文件已存在，请在本地编辑或使用其他文件名")
                    fp.parent.mkdir(parents=True, exist_ok=True)
                    fp.write_text(content, encoding="utf-8", newline="")
                    project["files"] = [entry for entry in project["files"] if entry["name"] != name]
                    project["files"].append({"name": name, "size": len(content.encode("utf-8")), "updated_at": _now()})
                    project["updated_at"] = _now()
                    _save_project(project)
                return self._json({"ok": True, "project": _project_view(project)})

            if path == "/api/project/chat":
                pid = _project_id(body.get("project_id"))
                message = str(body.get("message") or "").strip()
                if not message:
                    return self._json({"ok": False, "error": "请输入消息"}, 400)
                project = _read_project(pid)
                wanted = set(body.get("context_files") or [])
                known = {x["name"] for x in _project_view(project)["files"]}
                if not wanted.issubset(known):
                    return self._json({"ok": False, "error": "所选上下文文件不存在"}, 400)
                context = []
                for name in sorted(wanted):
                    with _project_file(project, name).open(encoding="utf-8") as f:
                        context.append(f"--- {name} ---\n{f.read()[:30000]}")
                if not _LLM_CFG.available:
                    return self._json({"ok": False, "error": "任务聊天需要配置 DeepSeek API Key；任务文件和历史仍保存在本地。"}, 503)
                from llm import DeepSeekClient
                system = "你是任务工作区中的开发助手。优先依据用户明确选中的任务文件回答；没有提供文件时，不要声称看过任务资料。用中文清晰回答。"
                history = project.get("messages", [])[-12:]
                messages = [{"role": "system", "content": system}]
                if context:
                    messages.append({"role": "system", "content": "以下是用户本次明确选作上下文的文件内容：\n" + "\n\n".join(context)})
                messages.extend({"role": m["role"], "content": m["content"]} for m in history if m.get("role") in ("user", "assistant"))
                messages.append({"role": "user", "content": message})
                chat_trace = _new_trace("project_chat")
                t_chat = time.time()
                answer = DeepSeekClient(_LLM_CFG).chat(messages)
                _record_llm_call(chat_trace, "任务问答", _LLM_CFG.model, t_chat, True)
                _finish_trace(chat_trace, t_chat)
                _persist_trace(pid, chat_trace, {"chars": len(answer)})
                now = _now()
                with _WORKSPACE_LOCK:
                    project = _read_project(pid)
                    project.setdefault("messages", []).extend([
                        {"role": "user", "content": message, "created_at": now, "context_files": sorted(wanted)},
                        {"role": "assistant", "content": answer, "created_at": _now(), "context_files": []},
                    ])
                    project["messages"] = project["messages"][-100:]
                    project["updated_at"] = _now()
                    _save_project(project)
                return self._json({"ok": True, "project": _project_view(project)})

            if path == "/api/run":
                text = (body.get("spec_text") or "").strip()
                if not text:
                    return self._json({"ok": False, "error": "规格内容为空"}, 400)
                run_pid = str(body.get("project_id") or "")
                local_profile = None
                run_project = {}
                if run_pid:
                    try:
                        checked_pid = _project_id(run_pid)
                        run_project = _read_project(checked_pid)
                    except (ValueError, FileNotFoundError):
                        run_project = {}
                    else:
                        run_pid = checked_pid
                        local_profile = _project_local_profile(run_project)
                if local_profile:
                    if not body.get("requirements_id"):
                        return self._json({
                            "ok": False,
                            "error": "本地成品模式必须先完成并通过需求规格和设计规格，不能直接解析一段规格",
                        }, 400)
                    _require_local_model(local_profile, "delivery")
                    _check_local_spec(text, local_profile)
                    _require_local_workspace(local_profile, _bound_root(run_project))
                design = None
                approved_source = None
                run_pid = str(body.get("project_id") or "")
                # 走作业1→作业2 衔接时规格是讨论流程产出的已批准稿，不是用户自己给的文档，
                # 不能算「文档出处」；只有用户自带规格（粘贴/导入/读工作区）才算。
                doc_source = [] if body.get("requirements_id") else _user_documents(run_pid, text)
                if body.get("requirements_id"):
                    try:
                        text = _approved_spec(body["requirements_id"], text, body.get("project_id") or "")
                        # 第二道门：施工图评审通过，才允许把需求规格交给编排器。
                        design = _approved_design(body["requirements_id"], text)
                        # 已批准的需求规格单记一档出处：它由工作流起草、用户确认过，
                        # 既不是逐字原话，也不是用户自带文档；不给这一档会被判引文造假。
                        approved_source = [text]
                    except ValueError as exc:
                        return self._json({"ok": False, "error": str(exc)}, 400)
                if body.get("require_complete_spec"):
                    try:
                        parsed = parse_spec(text)
                    except ValueError as exc:
                        return self._json({"ok": False, "error": f"规格格式有误：{exc}"}, 400)
                    blocking = [q.to_dict() for q in parsed.questions if q.severity == "blocking"]
                    if blocking:
                        questions = "；".join(q["question"] for q in blocking)
                        return self._json({"ok": False, "error": "规格还缺少必要内容：" + questions, "questions": blocking}, 400)
                effective_body = {**body, "template": "web-app"} if local_profile else body
                tpl, dcfg, ocfg = _template_merged_cfgs(effective_body)
                manual_source = [str(x) for x in (body.get("manual_req_ids") or []) if str(x or "").strip()] \
                    if isinstance(body.get("manual_req_ids"), list) else []
                trace = _new_trace("decompose_orchestrate")
                started = time.time()
                rec = _start_run(
                    body.get("project_id"),
                    (tpl or {}).get("key") or str(body.get("template") or "web-app"),
                    {
                        "decompose": dcfg.to_dict(),
                        "orchestrate": ocfg.to_dict(),
                        "template_snapshot": template_snapshot(tpl),
                    },
                    "",
                )
                with _LOCK:
                    result = _PIPELINE.run(text, dcfg, ocfg, recorder=rec, design=design,
                                           user_source=_user_words(run_pid),
                                           document_source=doc_source,
                                           approved_source=approved_source,
                                           manual_source=manual_source,
                                           profile=local_profile)
                _finish_trace(trace, started)
                trace["tasks"] = len(result.get("tasks") or [])
                trace["strategy"] = ocfg.strategy
                result["trace"] = trace
                _persist_trace(body.get("project_id"), trace, {"strategy": ocfg.strategy})
                if rec is not None:
                    rec.label = str(((result.get("spec") or {}).get("product") or "")[:60] or "未命名规格")
                    _finish_run(rec, "ok" if result.get("ok") else "failed")
                    result["run_id"] = rec.run_id
                return self._json(result)

            if path == "/api/doc-template":
                try:
                    return self._json({"ok": True, **doc_templates.blank_template(
                        body.get("kind") or "requirements",
                        product=str(body.get("product") or ""),
                        owner=str(body.get("owner") or ""),
                        date=str(body.get("date") or ""))})
                except ValueError as exc:
                    return self._json({"ok": False, "error": str(exc)}, 400)

            if path == "/api/design-spec":
                try:
                    return self._json(_design_generate(body))
                except FileNotFoundError as exc:
                    return self._json({"ok": False, "error": str(exc)}, 404)
                except ValueError as exc:
                    return self._json({"ok": False, "error": str(exc)}, 400)

            if path == "/api/design-approve":
                try:
                    return self._json(_design_approve(body))
                except FileNotFoundError as exc:
                    return self._json({"ok": False, "error": str(exc)}, 404)
                except ValueError as exc:
                    return self._json({"ok": False, "error": str(exc)}, 400)

            if path == "/api/escalate":
                # 讨论吵不出结果时的三选一。账本状态在前端手里，服务端只做纯函数变换：
                # 收回报表 → 改状态 → 重算汇总 → 回新的表和 Markdown。
                report = body.get("report")
                if not isinstance(report, dict) or not report.get("points"):
                    return self._json({"ok": False, "error": "缺少决策点账本"}, 400)
                outcome = decision_ledger.apply_escalation(
                    str(body.get("choice") or ""),
                    report.get("points") or [],
                    note=str(body.get("note") or ""),
                    decider=str(body.get("decider") or "用户"),
                )
                if not outcome.get("ok"):
                    return self._json(outcome, 400)
                if outcome.get("continue"):
                    # 这个接口是纯函数：收一份报表、改状态、回新表。没有轮次游标，
                    # 「放宽预算再吵一轮」在这里无处落地——回一句"请重新发起讨论"
                    # 等于让用户去点一个不存在的东西，不如直接说清该去哪儿。
                    return self._json({
                        "ok": False,
                        "choice": outcome.get("choice"),
                        "error": "这里的讨论已收尾，没有可放宽的轮次；"
                                 "要再吵一轮请回到需求工作流的决策面板",
                    }, 400)
                updated = decision_ledger.refresh(report)
                return self._json({
                    **outcome,
                    "report": updated,
                    "markdown": decision_ledger.render_markdown(updated),
                })

            if path == "/api/idea-choices":
                """想法 → 可勾选的细化选项。不调模型、不等讨论，立即返回。

                单独做成一个接口，是因为选项必须出现在讨论**之前**：
                /api/draft-spec 要等讨论跑完（20–60 秒）才返回，选项挂在那里，
                用户就成了"先看一群人讨论完，再回头补需求"，顺序是反的。
                这里只按想法里的行业关键词给候选，一个都不选也能继续。
                """
                idea = str(body.get("idea") or "").strip()
                if len(idea) < 3:
                    return self._json({"ok": False, "error": "请至少用几个字描述你想做什么"}, 400)
                if len(idea) > 4000:
                    return self._json({"ok": False, "error": "想法太长，请缩短后再试"}, 400)
                profile = classify_idea(idea)
                return self._json({
                    "ok": True,
                    "choices": choice_questions(idea),
                    "context": profile["label"],
                })

            if path == "/api/draft-spec":
                idea = str(body.get("idea") or "")
                details = str(body.get("details") or "")
                proposal = str(body.get("proposal") or "")
                # 参会角色是这个项目先要定的事：没定就开会，等于让默认四角色
                # 替用户决定了「该由谁来看这件事」。先拦，并明确告诉他去哪儿选。
                draft_roles = None
                pid = body.get("project_id")
                if pid:
                    try:
                        project_for_roles = _read_project(_project_id(pid))
                    except FileNotFoundError:
                        project_for_roles = None
                    if project_for_roles:
                        draft_roles, unset = _project_roles(project_for_roles)
                        if unset:
                            return self._json({
                                "ok": False,
                                "need_roles": True,
                                "error": "这个任务还没定参会专家。先在「本次会议」里选 2–6 位，再开始讨论。",
                            }, 400)
                try:
                    draft = build_draft(idea, details, proposal=proposal, project_id=pid, template=get_template(body.get("template")), roles=draft_roles)
                    draft["preview"] = parse_spec(draft["draft_markdown"]).to_dict()
                    draft["roles"] = role_catalog.resolve(draft_roles)
                    return self._json(draft)
                except ValueError as exc:
                    return self._json({"ok": False, "error": str(exc)}, 400)

            if path == "/api/confirm-spec-draft":
                idea = str(body.get("idea") or "").strip()
                base_markdown = str(body.get("base_markdown") or "")
                selections = body.get("selections") or {}
                if not idea or not isinstance(selections, dict):
                    return self._json({"ok": False, "error": "想法或选项无效"}, 400)
                markdown = apply_choice_selections(
                    idea,
                    base_markdown,
                    selections,
                    body.get("choice_questions") if isinstance(body.get("choice_questions"), list) else None,
                )
                parsed = parse_spec(markdown)
                blocking = [q.to_dict() for q in parsed.questions if q.severity == "blocking"]
                return self._json({"ok": True, "draft_markdown": markdown, "preview": parsed.to_dict(), "can_confirm": not blocking, "blocking_questions": blocking})

            if path == "/api/spec/docx":
                import spec_document
                content = spec_document.word_document(body.get("spec_text"), body.get("version"))
                return self._send(200, content,
                                  "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                                  "requirements.docx")
            if path == "/api/spec/history":
                if not self._local_request():
                    return self._json({"ok": False, "error": "请从本机页面查看版本"}, 403)
                if body.get("id"):
                    owner = _read_session_for_sandbox(body["id"])
                    current = owner["state"].get("draft")
                else:
                    owner = _read_project(_project_id(body.get("project_id")))
                    current = (owner.get("entry") or {}).get("spec_text")
                snapshots = list(owner.get("spec_versions", []))
                if not snapshots and current:
                    snapshots.append({"text": current, "at": owner.get("updated_at", "")})
                return self._json({"ok": True, "versions": snapshots})

            if path == "/api/spec/compare":
                from spec_compare import compare_document
                import workflow_revision
                before, after = body.get("before"), body.get("after")
                if not all(isinstance(t, str) and len(t) <= 100_000 for t in (before, after)):
                    raise ValueError("比较内容无效")
                return self._json({"ok": True, "changes": spec_edit.compare_requirements(before, after),
                                   "diff": workflow_revision.difference(before, after),
                                   **compare_document(before, after)})

            if path == "/api/spec/revise":
                try:
                    before = str(body.get("before") or "")
                    draft = str(body.get("draft") or "").strip()
                    if not draft or max(len(draft), len(before)) > 100_000:
                        raise ValueError("规格内容不能为空或超过 100000 字")
                    draft = spec_edit.number_draft(before, draft)
                    spec = parse_spec(draft)
                    if not spec.requirements:
                        raise ValueError("请至少保留一条需求")
                    return self._json({"ok": True, "spec_text": draft, "spec": spec.to_dict(),
                                       "changes": spec_edit.compare_requirements(before, draft),
                                       "impact": spec_edit.impact(before, draft)})
                except ValueError as exc:
                    return self._json({"ok": False, "error": str(exc)}, 400)

            if path in ("/api/spec/quality", "/api/spec/coverage", "/api/spec/coverage/confirm",
                        "/api/spec/coverage/reset", "/api/spec/coverage/batch"):
                if (body.get("id") or body.get("project_id") or path != "/api/spec/quality") and not self._local_request():
                    return self._json({"ok": False, "error": "请从本机页面核对需求"}, 403)
                try:
                    result = _spec_review(path, body)
                except ValueError as exc:
                    return self._json({"ok": False, "error": str(exc)}, 400)
                return self._json(result)

            if path == "/api/spec/split":
                # 生成规格之前先给切句预览：让用户看清哪些句子会被当成需求，再交给模型。
                try:
                    return self._json(_spec_split(body))
                except ValueError as exc:
                    return self._json({"ok": False, "error": str(exc)}, 400)

            if path == "/api/spec/parse":
                # 对话确认改动后，把新 Markdown 重新解析成结构化规格，供自动重排使用。
                try:
                    parsed = parse_spec(str(body.get("spec_text") or ""))
                    return self._json({"ok": True, "spec": parsed.to_dict()})
                except Exception as exc:
                    return self._json({"ok": False, "error": str(exc)}, 400)

            if path == "/api/spec/edit":
                """需求规格的人工编辑：把页面上改的内容落到结构化规格上。

                不重跑整条流水线：只更新规格本身并返回新正文；如果已有任务，由前端
                接着调用 /api/reorchestrate 走同一套追溯门禁与新版本计划。
                """
                manual_ids = body.get("manual_req_ids")
                if not isinstance(manual_ids, list):
                    manual_ids = []
                try:
                    edit_pid = str(body.get("project_id") or "")
                    edit_tasks = []
                    if edit_pid:
                        try:
                            edit_tasks = (((_read_project(edit_pid).get("workflow") or {})
                                           .get("result") or {}).get("tasks") or [])
                        except (FileNotFoundError, ValueError, OSError, json.JSONDecodeError):
                            edit_tasks = []
                    return self._json({"ok": True, **spec_edit.apply_edits(
                        body.get("spec"), body.get("edits") or {}, manual_ids, tasks=edit_tasks)})
                except ValueError as exc:
                    return self._json({"ok": False, "error": str(exc)}, 400)

            if path == "/api/reorchestrate":
                ocfg = _orchestrate_cfg(body.get("orchestrate") or {})
                reo_pid = str(body.get("project_id") or "")
                manual_source = [str(x) for x in (body.get("manual_req_ids") or []) if str(x or "").strip()] \
                    if isinstance(body.get("manual_req_ids"), list) else []
                approved_source = None
                if body.get("requirements_id"):
                    session = _read_json_file(str(_session_path(str(body["requirements_id"])) / "state.json"))
                    st = (session or {}).get("state") or {}
                    if session and session.get("kind") == "requirements" and st.get("phase") == "approved":
                        approved_source = [str(st.get("draft") or "")]
                        if session.get("project_id") != reo_pid:
                            approved_source = None
                with _LOCK:
                    result = _PIPELINE.reorchestrate(body, ocfg,
                                                     user_source=_user_words(reo_pid),
                                                     document_source=_user_documents(reo_pid),
                                                     approved_source=approved_source,
                                                     manual_source=manual_source,
                                                     require_source_refs=_decompose_cfg(
                                                         body.get("decompose") or {}).require_source_refs)
                return self._json(result)

            if path == "/api/simulate":
                rec, run_id = _attach_run(body.get("run_id"))
                stage = open_span(rec, "execute", "executor").begin()
                result = simulate(body.get("tasks") or [], body.get("plan") or {}, body.get("fail_task_ids") or [], recorder=rec)
                stage.end(tasks=len(body.get("tasks") or []), failed=len(body.get("fail_task_ids") or []))
                if rec is not None:
                    _finish_run(rec, "ok")
                    result["run_id"] = run_id
                return self._json(result)

            if path == "/api/benchmark":
                if not self._local_request():
                    return self._json({"error": "请从本地页面启动评测"}, 403)
                from workflow_benchmark import evaluate
                return self._json(evaluate(body.get("case"), body.get("group"), _LLM_CFG))
            if path == "/api/execute":
                """真实执行：按计划逐任务生成代码文件并落盘，产出可运行项目。"""
                tasks = body.get("tasks") or []
                plan = body.get("plan") or {}
                if not tasks or not plan:
                    return self._json({"ok": False, "error": "缺少任务或计划，请先生成编排计划"}, 400)
                spec_text = _spec_text_of(body)
                rec, run_id = _attach_run(body.get("run_id"))
                client = None
                if _LLM_CFG.available and not _RULE_EXECUTE:
                    try:
                        from llm import DeepSeekClient
                        client = DeepSeekClient(_LLM_CFG)
                    except LLMError:
                        client = None
                pid = ""
                raw_pid = str(body.get("project_id") or "").strip()
                if raw_pid:
                    try:
                        pid = _project_id(raw_pid)
                    except ValueError:
                        return self._json({"ok": False, "error": "任务编号无效"}, 400)
                if pid:
                    if _project_deleted(pid):
                        return self._json({"ok": False, "error": "任务已删除"}, 404)
                    project = _read_project(pid)
                    if _project_local_profile(project):
                        return self._json({
                            "ok": False,
                            "error": "本地成品模式必须走交付会话和必需验收，不能使用旧的一键原型生成路径",
                        }, 400)
                    out_dir = os.path.join(_project_dir(pid), "build")
                else:
                    out_dir = os.path.join(PROJECTS, "_exec", uuid.uuid4().hex[:10])
                if rec is None:
                    rec = _start_run(pid or None, "execute", {}, "真实执行")
                    if rec is not None:
                        run_id = rec.run_id
                trace = _new_trace("execute")
                started = time.time()
                stage = open_span(rec, "execute", "real-executor").begin()
                result = execute_plan(
                    tasks, plan, spec_text, out_dir,
                    client=client, recorder=rec,
                    done_ids=body.get("done_task_ids") or [],
                    max_tasks=_int_or_zero(body.get("max_tasks")),
                    design=_design_of(body),
                    # 浏览器验收默认请求；非本机请求仍不允许触发，避免公共服务被拖住。
                    browser=body.get("browser") is not False and self._local_request(),
                    # 交付链路绑定的真实验收证据没有就留空，报告里会明确记为未完成。
                    evidence=body.get("evidence") if isinstance(body.get("evidence"), list) else None,
                    # 上一轮验证失败的证据：传入后注入写码 prompt，做定向返工。
                    feedback=body.get("feedback") if isinstance(body.get("feedback"), list) else None,
                )
                stage.end(tasks=len(tasks), failed=len(result["failed_task_ids"]))
                _finish_trace(trace, started)
                trace["llm_calls"] = [{"name": f"真实执行·{result['mode']}", "model": _LLM_CFG.model if client else "离线模板", "duration_ms": trace["duration_ms"], "ok": result["ok"]}]
                result["trace"] = trace
                result["project_id"] = pid
                if not pid:
                    result["build_id"] = os.path.basename(out_dir)
                if rec is not None:
                    _finish_run(rec, "ok" if result["ok"] else "failed")
                    result["run_id"] = run_id
                return self._json(result)

            if path == "/api/replan":
                ocfg = _orchestrate_cfg(body.get("orchestrate") or {})
                rec, run_id = _attach_run(body.get("run_id"))
                with _LOCK:
                    result = _PIPELINE.dynamic_replan(
                        body, ocfg, recorder=rec,
                        require_source_refs=_decompose_cfg(body.get("decompose") or {}).require_source_refs)
                if rec is not None:
                    _finish_run(rec, "ok")
                    result["run_id"] = run_id
                return self._json(result)

            if path == "/api/run/event":
                # 人工交互也入观测：闸门等待、确认、改任务、接管都走这里
                etype = str(body.get("type") or "").strip()
                if not any(etype.startswith(p) for p in ("human.", "gate.", "task.", "anomaly")):
                    return self._json({"ok": False, "error": "事件类型不允许"}, 400)
                rec, run_id = _attach_run(body.get("run_id"))
                if rec is None:
                    return self._json({"ok": False, "error": "运行记录不存在"}, 404)
                ev = rec.emit(
                    etype,
                    stage=str(body.get("stage") or ""),
                    actor=str(body.get("actor") or "human"),
                    status=str(body.get("status") or "ok"),
                    data=body.get("data") if isinstance(body.get("data"), dict) else {},
                )
                if body.get("finish"):
                    _finish_run(rec, "ok")
                return self._json({"ok": True, "seq": ev.get("seq"), "run_id": run_id})

            if path == "/api/export":
                # 计划导出：Markdown WBS + Mermaid 流程图（可直接贴进文档/PR/答辩材料）
                tasks = body.get("tasks")
                if not isinstance(tasks, list) or not tasks:
                    return self._json({"ok": False, "error": "没有可导出的任务"}, 400)
                data = export.export_all(body.get("spec") or {}, tasks, body.get("plan") or {})
                return self._json({"ok": True, **data})

            if path == "/api/project/workflow":
                pid = _project_id(body.get("project_id"))
                wf = body.get("workflow")
                if not isinstance(wf, dict):
                    return self._json({"ok": False, "error": "workflow 数据无效"}, 400)
                if len(json.dumps(wf, ensure_ascii=False).encode("utf-8")) > 4_000_000:
                    return self._json({"ok": False, "error": "工作流快照过大"}, 413)
                with _WORKSPACE_LOCK:
                    project = _read_project(pid)
                    project["workflow"] = wf
                    project["updated_at"] = _now()
                    _save_project(project)
                return self._json({"ok": True})

            if path == "/api/decision-answer":
                """待定决策点：用户补一句，缺口闭合，答案同时进规格。

                待定的含义是"全员都说需要更多信息，问过一轮还是缺"——缺的是
                用户口袋里的一件事，不是专家之间的分歧。所以补完不必再吵一轮，
                但答案必须落进规格：只留在讨论记录里，任务分解时照样没人知道，
                用户等于白答一次。
                """
                pid = _project_id(body.get("project_id"))
                with _WORKSPACE_LOCK:
                    project = _read_project(pid)
                    entry = project.get("entry") or {}
                    error, info = apply_decision_answer(
                        entry, body.get("point_index"), body.get("answer"))
                    if error:
                        code = 404 if "没有找到" in error else 400
                        return self._json({"ok": False, "error": error}, code)
                    project["entry"] = entry
                    project["updated_at"] = _now()
                    _save_project(project)
                    # 预览跟着返回：答复是写进规格的，界面上的模块/约束列表必须当场变，
                    # 否则用户看不到"我这句话去哪了"，只会觉得提交没生效。
                    preview = None
                    if info["draft_current"]:
                        preview = parse_spec(info["draft_current"]).to_dict()
                return self._json({"ok": True, "decision_points": info["decision_points"],
                                   "draft_current": info["draft_current"], "preview": preview})

            if path == "/api/workflow-point-answer":
                """工作流页的待定点补一句。

                和 /api/decision-answer 做的是同一件事，但账本在不同的地方：
                那条路读项目 entry，这里读会话 state。两个页面都能看到「待定」
                的点，若只有一个页面能补，用户会以为点坏了或者权限不同。
                """
                sid = str(body.get("id") or "").strip()
                if not sid:
                    return self._json({"ok": False, "error": "缺少会话编号"}, 400)
                try:
                    # 先校验编号格式再算锁：_session_lock 拿前 8 位当十六进制取模，
                    # 顺序反了就会把 "invalid literal for int()" 抛给用户。
                    session_file = _session_path(sid) / "state.json"
                    with _session_lock(sid):
                        session = _read_json_file(str(session_file))
                        if not session or _project_deleted(session.get("project_id")):
                            return self._json({"ok": False, "error": "工作流会话编号无效"}, 404)
                        if session["kind"] != "requirements":
                            return self._json({"ok": False, "error": "只有需求会话有待定点"}, 400)
                        requirements_workflow.answer_deferred_point(
                            session["state"], body.get("point_index"), body.get("answer"))
                        session["revision"] = int(session.get("revision") or 0) + 1
                        session["updated_at"] = _now()
                        _write_json(str(session_file), session)
                except ValueError as error:
                    code = 404 if "没有找到" in str(error) else 400
                    return self._json({"ok": False, "error": str(error)}, code)
                return self._json(_session_view(session))

            if path == "/api/project/entry":
                # 输入区草稿按项目存：切项目时各自恢复，互不覆盖
                pid = _project_id(body.get("project_id"))
                entry = body.get("entry")
                if not isinstance(entry, dict):
                    return self._json({"ok": False, "error": "entry 数据无效"}, 400)
                if len(json.dumps(entry, ensure_ascii=False).encode("utf-8")) > 2_000_000:
                    return self._json({"ok": False, "error": "输入草稿过大"}, 413)
                with _WORKSPACE_LOCK:
                    project = _read_project(pid)
                    # 老存档的 custom_roles 是那批自定义专家的唯一存世定义（新界面不再提交它）。
                    # 这里是整块覆盖，不显式保留就会把它抹掉——抹掉之后，历史任务里那几位
                    # 在会上说过话的人变成「查无此人」，讨论记录还在、投票人却对不上目录。
                    previous = project.get("entry") or {}
                    if "custom_roles" not in entry and previous.get("custom_roles"):
                        entry = {**entry, "custom_roles": previous["custom_roles"]}
                    previous_text = previous.get("spec_text") or ""
                    new_text = entry.get("spec_text") or ""
                    if new_text != previous_text and isinstance(new_text, str) and len(new_text) <= 100_000:
                        _record_spec(project, previous_text)
                        _record_spec(project, new_text)
                    project["entry"] = entry
                    project["updated_at"] = _now()
                    _save_project(project)
                return self._json({"ok": True})

            return self._json({"ok": False, "error": f"未知路径 {path}"}, 404)
        except (OSError, ValueError) as e:
            return self._json({"ok": False, "error": str(e)}, 400)
        except Exception as e:  # noqa: BLE001
            # stderr 在后台启动的服务上根本看不到，落到文件里才算留证据。
            try:
                os.makedirs(os.path.join(ROOT, "logs"), exist_ok=True)
                with open(os.path.join(ROOT, "logs", "workflow-crash.log"), "a", encoding="utf-8") as fh:
                    fh.write("%s %s %s\n%s\n" % (_now(), self.command, self.path, traceback.format_exc()))
            except OSError:
                traceback.print_exc()
            return self._json({"ok": False, "error": f"服务端异常：{e}"}, 500)

    def _serve_file(self, fp: str, ctype: str) -> None:
        if not os.path.isfile(fp):
            return self._json({"ok": False, "error": "文件不存在"}, 404)
        with open(fp, "rb") as f:
            # _send 自带 Cache-Control: no-store，页面迭代后刷新即生效
            self._send(200, f.read(), ctype)


def _spec_split(body):
    """把用户输入切成句子，标出哪些会被当作需求。不落盘，纯预览。"""
    text = str(body.get("text") or "")
    if not text.strip():
        raise ValueError("请先输入需求内容")
    if len(text) > 100_000:
        raise ValueError("需求内容不超过 100000 字")
    return {"ok": True, "preview": spec_coverage.preview([text], str(body.get("scope") or "scratch"))}


def _spec_review(path, body):
    """关联写入和对应的正文保存共用锁，读取不创建任何记录。"""
    sid, pid = body.get("id"), body.get("project_id")
    if sid and pid:
        raise ValueError("请选择单一需求来源")
    if sid:
        folder = _session_path(sid)
    elif pid:
        folder = Path(_project_dir(pid))
    else:
        folder = None
    if path.endswith(("/confirm", "/reset", "/batch")) and folder:
        with (_session_lock(sid) if sid else _WORKSPACE_LOCK):
            return _spec_review_result(path, body, folder)
    return _spec_review_result(path, body, folder)


def _spec_review_result(path, body, folder):
    from spec_risk import choose_baseline
    sid, pid = body.get("id"), body.get("project_id")
    writing = path.endswith(("/confirm", "/reset", "/batch"))
    if folder:
        if sid:
            owner = _read_session_for_sandbox(sid)
            if owner.get("kind", "requirements") != "requirements":
                raise ValueError("请选择需求会话")
            state = owner["state"]
            saved = state.get("draft")
            upstream = requirements_workflow._upstream_words(state)
        else:
            owner = _read_project(pid)
            upstream = _user_words(pid)
            saved = (owner.get("entry") or {}).get("spec_text")
        versions = owner.get("spec_versions", [])
        file = folder / "spec_coverage.json"
        store = json.loads(file.read_text(encoding="utf8")) if file.exists() else {}
        scope = ("session:" + sid) if sid else ("project:" + pid)
    else:
        saved = body.get("saved_text")
        previous = body.get("previous_text")
        versions = [{"text": previous}] if isinstance(previous, str) else []
        scope = "scratch"
        upstream = [body.get("idea_text")]
        store = body.get("scratch_store") or {}
    spec_coverage.validate_store(store)
    text = body.get("spec_text", saved)
    if writing and (not isinstance(saved, str) or not saved.strip() or not isinstance(text, str)
                    or saved.replace("\r\n", "\n") != text.replace("\r\n", "\n")):
        raise ValueError("正文尚未保存或已更新，请先保存或重新加载正文")
    baseline = choose_baseline(text, saved, versions)
    if baseline and not folder:
        baseline["source"] = "本页保存稿" if baseline["text"] == saved else "本页上一版本"
    report = spec_quality.inspect_spec(text, body.get("require_template", True), body.get("project_name"),
                                      baseline=baseline, upstream=upstream, scope=scope, store=store)
    coverage = report["coverage"]
    if writing:
        if path.endswith("/batch"):
            updated = spec_coverage.update_many(store, coverage, body, report["version"])
        else:
            updated = spec_coverage.update(store, coverage, body, report["version"], path.endswith("/reset"))
        if folder:
            _write_json(str(file), updated)
        return {"ok": True, "revision": updated["revision"], "scratch_store": None if folder else updated}
    if path == "/api/spec/coverage":
        return {"ok": True, "coverage": coverage, "spec_version": report["version"],
                "suggestions": spec_coverage.suggestions(coverage, body.get("source_id"))}
    if baseline and body.get("include_baseline"):
        report["baseline"]["text"] = baseline["text"]
    if body.get("include_report"):
        import spec_report
        report["formats"] = spec_report.formats(report)
    return {"ok": True, "report": report}


def _session_path(sid):
    if not isinstance(sid, str) or not re.fullmatch(r"[0-9a-f]{32}", sid):
        raise ValueError("工作流会话编号无效")
    return Path(PROJECTS) / "_workflow" / sid


def _read_session_for_sandbox(sid):
    """校验会话编号并读出会话记录；已删除项目或不存在一律按不存在处理。"""
    path = _session_path(sid)
    session = _read_json_file(str(path / "state.json"))
    if not session or _project_deleted(session.get("project_id")):
        raise FileNotFoundError(str(sid))
    return session


def _session_lock(sid):
    return _SESSION_LOCKS[int(sid[:8], 16) % len(_SESSION_LOCKS)]


def _design_path(sid):
    return _session_path(sid) / "design.json"


def _read_design(sid):
    """读施工图状态。文件不存在返回 None，不抛异常——「还没生成」是正常状态。

    「需求规格改过就作废」在这里按当前正文重算一次，而不是只信磁盘上的 phase：
    补待定答复、重新生成等入口未必记得调作废，漏一次就会出现「页面显示已通过、
    编排门禁却按指纹拦人」的错位。读的时候算，谁也躲不过。
    """
    path = _design_path(sid)
    if not path.is_file():
        return None
    record = _read_json_file(str(path))
    if not isinstance(record, dict):
        return record
    requirements_text = ""
    try:
        session = _read_json_file(str(_session_path(sid) / "state.json"))
        if session and session.get("kind") == "requirements":
            requirements_text = str((session.get("state") or {}).get("draft") or "")
    except ValueError:
        requirements_text = ""
    effective = design_spec.effective_phase(record, requirements_text)
    if effective["stale"] and not record.get("stale"):
        record["phase"] = "stale"
        record["stale"] = True
        record["stale_reason"] = effective["reason"]
        record["derived_stale"] = True
    return record


def _save_design(sid, data):
    _write_json(str(_design_path(sid)), data)


def _approved_design(sid, requirements_text):
    """第二道门：施工图必须评审通过，且对应的需求规格没被改过。

    只查「有没有通过」不够：需求规格改一个字，旧施工图就画的是另一栋楼。
    所以连内容指纹一起比——这和 `_approved_spec` 查「草稿有没有被改」是同一个道理。
    """
    design = _read_design(sid)
    if not design or not str(design.get("markdown") or "").strip():
        raise ValueError("还没有设计规格（施工图）。请先生成并通过可施工性评审，再进入编排")
    if design.get("phase") != "approved":
        raise ValueError("设计规格（施工图）尚未评审通过，不能进入编排")
    if design.get("requirements_digest") != design_spec.digest(requirements_text):
        raise ValueError("需求规格在施工图评审之后被修改过，请重新生成并评审设计规格")
    parsed = design_spec.parse(str(design["markdown"]))
    return {"markdown": str(design["markdown"]), "design": parsed,
            "audit": design.get("audit") or {}, "note": design.get("note") or ""}


def _design_generate(body):
    """需求规格（效果图）→ 设计规格（施工图）。模型可用走模型，否则退回骨架。"""
    sid = str(body.get("requirements_id") or "")
    if not sid:
        raise ValueError("缺少需求规格会话编号")
    session = _read_json_file(str(_session_path(sid) / "state.json"))
    if not session or session.get("kind") != "requirements":
        raise FileNotFoundError("需求规格会话不存在")
    if session["state"].get("phase") != "approved":
        raise ValueError("需求规格尚未审查通过，先过第一道门")
    requirements_text = str(session["state"].get("draft") or "")
    product = parse_spec(requirements_text).product
    local_profile = _local_profile_for_state(session.get("state") or {})
    if local_profile:
        _require_local_model(local_profile, "requirements")
        _check_local_spec(requirements_text, local_profile)
        if str(body.get("mode") or "auto") == "template":
            raise ValueError("本地成品模式必须由模型生成设计规格，不能退回离线骨架")
    mode = str(body.get("mode") or "auto")
    # 《产品设计规格书》头部的版本号/负责人/日期：默认取当天日期，负责人可空（写「未填写」）。
    meta = {
        "version": str(body.get("version") or "V1.0.0"),
        "owner": str(body.get("owner") or ""),
        "date": str(body.get("date") or datetime.date.today().isoformat()),
    }
    history = body.get("history") if isinstance(body.get("history"), list) else None
    fallback = ""
    generated = {"ok": False, "error": "", "markdown": ""}
    if mode != "template" and _LLM_CFG.available:
        generated = design_spec.generate(
            DeepSeekClient(_LLM_CFG), requirements_text, product=product,
            source=f"需求规格 {sid[:8]}", meta=meta, history=history, profile=local_profile)
        if not generated.get("ok"):
            # 模型失败不阻断：退回骨架，并在返回里说清降级原因，别让人以为这是模型画的。
            fallback = generated.get("error") or "模型生成失败"
            if local_profile:
                raise ValueError("本地成品设计规格生成失败：" + fallback)
    if not generated.get("ok"):
        if local_profile:
            raise ValueError("本地成品模式没有可用的设计规格生成结果")
        generated = {"ok": True, "error": "",
                     "markdown": design_spec.template(requirements_text, product=product,
                                                      meta=meta, history=history, profile=local_profile),
                     "mode": "template"}
    report = design_spec.review(requirements_text, generated["markdown"],
                                skeleton=generated.get("mode") == "template")
    record = {
        "requirements_id": sid,
        "project_id": session.get("project_id") or "",
        "requirements_digest": design_spec.digest(requirements_text),
        "markdown": generated["markdown"],
        "audit": report,
        "phase": "review" if report["ok"] else "draft",
        "mode": "template" if generated.get("mode") == "template" else "llm",
        "fallback": fallback,
        "note": "",
        "at": datetime.datetime.now().isoformat(timespec="seconds"),
    }
    _save_design(sid, record)
    return {"ok": True, **{key: record[key] for key in
                           ("phase", "markdown", "audit", "mode", "fallback", "requirements_id")}}


def _design_approve(body):
    """第二道门：机器给判据，人拍板。阻断项没清就不许通过，通过与否都留记录。"""
    sid = str(body.get("requirements_id") or "")
    record = _read_design(sid) if sid else None
    if not record:
        raise FileNotFoundError("还没有生成设计规格")
    if record.get("stale") or record.get("phase") == "stale":
        raise ValueError(str(record.get("stale_reason") or "需求规格已修改，旧施工图已作废，请先重新生成"))
    audit = record.get("audit") or {}
    if not audit.get("ok"):
        blocking = [item.get("detail") for item in audit.get("blocking") or []]
        raise ValueError("可施工性评审未通过，不能批准：" + "；".join(blocking[:3]))
    record["phase"] = "approved"
    record["note"] = str(body.get("note") or "")[:400]
    record["approved_at"] = datetime.datetime.now().isoformat(timespec="seconds")
    record["approved_rules"] = doc_templates.rules_stamp("design")
    _save_design(sid, record)
    return {"ok": True, "phase": "approved", "note": record["note"], "audit": audit,
            "approved_rules": record["approved_rules"]}


def _grant_paths(body):
    """解析前端"授权写入路径"输入（F-1 正门）：只收相对路径，挡绝对路径和 ..

    支持 contract_grants 数组，或 contract_grant 一个字符串（逗号/顿号/分号分隔）。
    """
    raw = body.get("contract_grants")
    if raw is None:
        raw = body.get("contract_grant")
    if isinstance(raw, str):
        items = re.split(r"[,，、;\s]+", raw)
    elif isinstance(raw, list):
        items = raw
    else:
        return []
    paths = []
    for item in items:
        if not isinstance(item, str):
            continue
        rel = item.strip().strip("。，,；;、").replace("\\", "/")
        while rel.startswith("./"):
            rel = rel[2:]
        rel = rel.lstrip("/")
        if (not rel or ".." in rel.split("/") or len(rel) > 200
                or ":" in rel or rel.endswith("/")
                or not ("/" in rel or re.search(r"\.[A-Za-z0-9]{1,8}$", rel))):
            continue
        if rel not in paths:
            paths.append(rel)
    return paths[:20]


def _session_view(session):
    state = session["state"]
    if session["kind"] == "requirements":
        local_profile = _local_profile_for_state(state)
        draft = str(state.get("draft") or "")
        if local_profile and draft.strip():
            # 视图按当前候选规则重算，避免规则修正后旧会话仍挂着已经失效的拦截项。
            state["release_blockers"] = _local_spec_blockers(draft, local_profile)
    if session["kind"] == "delivery":
        state = {key: value for key, value in state.items()
                 if key not in {"spec_text", "worker_drafts", "batch_outputs", "review_checkpoint", "acceptance_repair"}}
        if checkpoint := session["state"].get("review_checkpoint"):
            state["review_progress"] = {"completed": checkpoint["completed"], "remaining": len(checkpoint["pending"])}
        if repair := session["state"].get("acceptance_repair"):
            state["acceptance_remaining"] = len(repair["pending"])
        if state.get("model_retry_stage"):
            state["can_retry_model"] = True
        elif delivery_workflow.payment_retry_stage(state):
            state["can_retry_payment"] = True
            if not state.get("payment_retry_stage"):
                state["question"] = delivery_workflow.PAYMENT_QUESTION
        elif reason := delivery_workflow.review_retry_reason(state):
            state["can_retry_review"] = True
            state["question"] = f"本轮审查受{reason}影响。请重新审查已完成的产物。"
        elif delivery_workflow.can_resume_acceptance_review(session["state"]):
            state["can_resume_acceptance_review"] = True
            state["question"] = "可以保留已完成的任务，先核对并补登记验收证据。"
        elif delivery_workflow.can_retry_acceptance(state):
            state["can_retry_acceptance"] = True
            if state["question"] == "当前修复未通过。请补充处理意见以继续。":
                state["question"] = "上一批任务的验收参数无效，可以重试当前批次。"
        if state.get("paused"):
            state["can_resume"] = True
            state["pause_reason"] = state.get("pause_reason", "")
        elif state["status"] in {"execute", "review", "repair", "acceptance"}:
            state["can_pause"] = True
        # 自愈类等待（输出被长度上限截断、工具调用耗尽）：系统自己能拆小/重试，
        # 给前端一个「自动继续处理」入口，不用让人写处理意见。
        if (state["status"] == "waiting" and not state.get("waiting_for_tests")
                and state.get("issues")
                and not state.get("repair_cap_reached")
                and all(delivery_workflow._self_healing_issue(issue) for issue in state["issues"])):
            state["can_auto_continue"] = True
        # 签收门（ADR-007 S5）：delivered 但未签收时，前端给"签收"按钮并提示写回被拦截
        if delivery_workflow.requires_signoff(session["state"]):
            state["can_signoff"] = True
            state["signoff_hint"] = "交付已通过审查，签收后才会写回项目并允许打包下载"
        # 带已知问题交付（F-1/F-2 出口）：只有"卡在人工处理且有未解决问题"时才给这个入口，
        # 避免它变成绕过审查的通用按钮；放行后仍要过签收门。
        # F-5：阻断级问题（契约死局/篡改测试/规格漂移）一律不给出口，必须先修。
        if state["status"] == "waiting" and state.get("issues"):
            blocking = delivery_workflow.blocking_issues(session["state"])
            state["blocking_issue_count"] = len(blocking)
            state["can_deliver_with_issues"] = not blocking
        if state.get("known_issues"):
            state["known_issue_count"] = len(state["known_issues"])
        # 带提示交付（S5e）：降级不能是"看不见的放过"。这里把"这次是带着哪些提示交的"
        # 和"卷子到底覆盖了多少验收条件"一起给到前端，复盘能直接指着看。
        if state.get("soft_issues"):
            # 不截断：截断等于"带着 N 条提示交付"里有一半看不见，复盘时无法逐条核。
            # 前端用可滚动容器承载，长度问题交给展示层解决，不在这里丢信息。
            state["soft_issue_count"] = len(state["soft_issues"])
            state["soft_issues"] = list(state["soft_issues"])
        # 没配外部卷子的会话，历史里可能还留着旧版本写下的「覆盖不足」记录
        # （旧代码不管有没有卷子都追加一条，`_coverage_verdict(None)` 还给 ok=False）。
        # 那行字会一直挂在卡片下面，让人以为「卷子覆盖不足所以被阻断」，
        # 其实这个项目根本没用卷子 —— 这是它把返工拖到批次上限的直接原因。
        # 判据用记录本身的形状：没跑过卷子的记录一定是 collected=-1 且 ok=False；
        # 真跑通但数不出用例数的是 collected=-1 且 ok=True，那种要照常显示。
        # 卷子状态（为什么有/没有卷子）单独给一条，前端据此决定怎么说话。
        # 带上会话工作区：配置里有名字但目录不存在时要说 `attached_missing`，
        # 否则界面显示"已挂载"、审查按"卷子不存在"判失败，正好是最难自查的那种。
        # 会话编号不是合法 UUID 时（单测里的假会话、损坏记录）只当"没有工作区"，
        # 不能让它把整个会话视图带崩——视图是只读观测，缺路径最多少一条状态。
        try:
            scr_workspace = _session_path(session["id"]) / "workspace" if session.get("id") else None
        except ValueError:
            scr_workspace = None
        state["external_suite_status"] = _external_suite_status(session, state, workspace=scr_workspace)
        for round_info in reversed(session["state"].get("history") or []):
            coverage = next((entry for entry in round_info.get("evidence") or []
                             if entry.get("kind") == "external_coverage"
                             and not (entry.get("collected") == -1 and entry.get("ok") is False)),
                            None)
            if coverage:
                state["external_coverage"] = {
                    "ok": coverage.get("ok"), "collected": coverage.get("collected"),
                    "criteria": coverage.get("criteria"), "ratio": coverage.get("ratio"),
                    "min_ratio": coverage.get("min_ratio"),
                }
                break
        # 可预测性指标（ADR-007 D8）与"需要你决策"的差异视图（S3/L2 汇总层）。
        summary = metrics.flow_summary(session["state"])
        state["metrics"] = summary
        # 精简证据包（P1）：交付卡片与复盘共用同一份摘要，每条带 task_id / cycle 引用
        state["evidence"] = metrics.flow_evidence_packet(session["state"], max_items=6)
        warnings = []
        rate = summary.get("criterion_with_exec_check_rate")
        reviewed = bool(state.get("history")) or state.get("status") in {"review", "acceptance", "delivered"}
        if reviewed and rate is not None and rate < VERIFY_RATE_FLOOR:
            # 验证质量告警（ADR-007 S5 降级版）：验收只靠模型自述时，明确告诉用户结论不可全信
            warnings.append(f"可执行验收占比 {int(rate * 100)}%，低于 {int(VERIFY_RATE_FLOOR * 100)}%："
                            "多数验收只有文字结论，没有可复现命令支撑")
        state["diff_view"] = delivery_workflow.diff_view(session["state"], warnings=warnings)
        if state.get("status") == "waiting" or state.get("phase") in {"waiting", "clarification", "decision"}:
            state["guidance"] = delivery_workflow.waiting_guidance(state)
    result = {"ok": True, **{key: value for key, value in session.items() if key not in {"baseline", "conversation_draft", "spec_versions"}}, "state": state}
    draft = session.get("conversation_draft")
    if draft and draft.get("revision") == session["revision"]:
        result["conversation_preview"] = {key: value for key, value in draft.items() if key not in {"draft", "original"}}
    return result


def _workflow_history(pid):
    history = []
    for file in (Path(PROJECTS) / "_workflow").glob("*/state.json"):
        session = _read_json_file(str(file))
        if not session or session.get("project_id") != pid:
            continue
        state = session["state"]
        history.append({"id": session["id"], "kind": session["kind"], "run_id": session["run_id"],
                        "status": "publish" if session.get("publish_error") else state.get("phase") or state["status"],
                        "spec_version": state.get("spec_version"), "requirements_id": session.get("requirements_id"),
                        "updated_at": session.get("updated_at") or datetime.datetime.fromtimestamp(
                            file.stat().st_mtime, datetime.timezone.utc).isoformat()})
    return sorted(history, key=lambda item: item["updated_at"], reverse=True)


def _delivery_zip(path, state):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as zipped:
        for name, artifact in local_workspace.tracked_files(path / "workspace"):
            zipped.write(artifact, name)
        zipped.writestr(".se-workflow/verification.json", json.dumps(
            {key: state[key] for key in ("spec_version", "criteria", "checks", "history")}, ensure_ascii=False, indent=2))
    return stream.getvalue()


def _local_release_download(sid: str):
    """Build, self-check and return the local release for a signed-off session."""
    path = _session_path(sid)
    with _session_lock(sid):
        session = _read_json_file(str(path / "state.json"))
        if not session or _project_deleted(session.get("project_id")):
            raise FileNotFoundError(sid)
        if session.get("kind") != "delivery":
            raise ValueError("只有交付会话才能生成发布包")
        state = session["state"]
        profile = _local_profile_for_state(state)
        if not profile:
            raise ValueError("当前会话不是本地成品")
        if session.get("publish_error"):
            raise ValueError("工作区写回失败，不能生成发布包")
        if not session.get("publication"):
            raise ValueError("产品文件尚未成功写回工作区")
        reasons = local_release.gate_issues(state)
        reasons += local_release.protected_issues(path / "workspace", state.get("protected_files") or {})
        reasons += local_release.platform_check_issues(path / "workspace", state.get("platform_checks") or {})
        if reasons:
            raise ValueError("；".join(reasons))
        release = state.get("release") if isinstance(state.get("release"), dict) else {}
        filename = f"local-release-{sid[:8]}.zip"
        archive = path / "release" / filename
        if (release.get("ok") and archive.is_file()
                and release.get("sha256") and local_release._digest(archive) == release["sha256"]):
            return filename, archive.read_bytes()
        try:
            product = str((state.get("spec") or {}).get("product") or "本地应用")
            version = str((state.get("release") or {}).get("version") or "1.0.0")
            built = local_release.build_package(
                path / "workspace", archive, product=product, version=version,
                state=state, profile=profile)
            checked = local_release.verify_package(archive)
            if not checked.get("ok"):
                state["release"] = {
                    "ok": False, "filename": filename, "time": _now(),
                    "error": "发布包首次启动自检失败：" + str(checked.get("detail") or "")[-2000:],
                }
                _write_json(str(path / "state.json"), session)
                raise ValueError(state["release"]["error"])
            state["release"] = {
                "ok": True, "filename": filename, "sha256": built["sha256"],
                "size": built["size"], "time": _now(), "verified": True,
            }
            _write_json(str(path / "state.json"), session)
            return filename, archive.read_bytes()
        except (OSError, ValueError, zipfile.BadZipFile) as exc:
            archive.unlink(missing_ok=True)
            raise ValueError("发布包生成失败：" + str(exc)) from exc


def _approved_spec(sid, spec_text, pid, workspace=None):
    approved = _read_json_file(str(_session_path(sid) / "state.json"))
    if (not approved or approved["kind"] != "requirements" or approved["project_id"] != pid
            or approved["state"]["phase"] != "approved" or approved["state"]["draft"].strip() != spec_text):
        raise ValueError("设计规格尚未审查通过，或内容已修改")
    local = _local_profile_for_state(approved.get("state") or {})
    if workspace and approved.get("workspace_path") and not local:
        file = local_workspace.file_path(workspace, local_workspace.SPEC_PATH)
        if not approved.get("publication") or not file.is_file() or file.read_text(encoding="utf-8").strip() != spec_text:
            raise ValueError("工作区没有这版已审查规格。请先写回规格，或读取磁盘上的当前版本重新编排")
    return approved["state"]["draft"]


def revision_impact(state, impact):
    """Preserve unresolved items across confirmed conversation edits."""
    previous = state.get("conversation_impact") or {}
    return {kind: list({row["id"]: row for row in [*previous.get(kind, []), *impact[kind]]}.values())
            for kind in ("tasks", "tests")}


def _word_revision_workspace(session):
    workspace = Path(ROOT, "example5").resolve()
    return workspace if session.get("workspace_path") and Path(session["workspace_path"]).resolve() == workspace else None


def _word_revision_acceptance(workspace):
    try:
        result = subprocess.run([sys.executable, "-B", "-X", "utf8", str(Path(ROOT, "scripts", "word_acceptance.py")),
                                 str(workspace)], cwd=workspace, capture_output=True, encoding="utf-8", timeout=25)
        return json.loads(result.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        return {"ok": False, "error": str(error)[:500]}


def _record_spec(owner, text):
    if not isinstance(text, str) or not text.strip():
        return
    versions = owner.setdefault("spec_versions", [])
    if not versions or versions[-1]["text"].strip() != text.strip():
        versions.append({"text": text, "at": _now()})


def _save_spec_session(path, session):
    if session["kind"] == "requirements":
        _record_spec(session, session["state"].get("draft"))
    _write_json(str(path / "state.json"), session)


def _workflow_session(body):
    """入口兜底：只要会话本身还在，就不许把"内部某个文件读不到"说成"会话不存在"。

    `FileNotFoundError` 在整条链路里既可能是"会话目录/state.json 没了"，也可能是
    执行/审查阶段读到工作区里一个没写出来的产物。前者该报 404，后者只是这一轮没跑完。
    以前两者混在一起，人会看到"对话记录已经不在了"然后反复点继续，每次都被同一面墙挡住。
    这里把第二种降级成一条可见的问题说明 + 保留会话，让人还能继续操作。
    """
    try:
        return _workflow_session_impl(body)
    except FileNotFoundError as exc:
        sid = body.get("id") if isinstance(body, dict) else None
        if not isinstance(sid, str) or not sid:
            raise
        path = _session_path(sid)
        session = _read_json_file(str(path / "state.json"))
        if not session or _project_deleted(session.get("project_id")):
            raise  # 会话真的没了，交给上层报 404 并给出成因
        missing = getattr(exc, "filename", None) or str(exc)
        # 落一份完整调用栈：只记"哪个文件读不到"没法定位是哪段代码在读。
        try:
            os.makedirs(os.path.join(ROOT, "logs"), exist_ok=True)
            with open(os.path.join(ROOT, "logs", "workflow-crash.log"), "a", encoding="utf-8") as fh:
                fh.write("%s sid=%s degraded\n%s\n" % (_now(), sid, traceback.format_exc()))
        except OSError:
            pass
        message = ("这一轮没跑完：工作区里有个登记过的文件读不到（%s）。"
                   "可以再点一次继续，系统会在这一轮重新补齐；如果反复出现在同一处，把这句发给我。" % missing)
        issues = session["state"].setdefault("notices", [])
        if message not in issues:
            issues.append(message)
        try:
            _write_json(str(path / "state.json"), session)
        except OSError:
            pass
        try:
            view = _session_view(session)
        except Exception:  # 兜底里再挂一次就前功尽弃，宁可给一份最小视图
            view = {"id": sid, "kind": session.get("kind"), "revision": session.get("revision"),
                    "project_id": session.get("project_id"), "state": session.get("state") or {}}
        return {**view, "warning": message}


def _workflow_session_impl(body):
    if not isinstance(body, dict):
        raise ValueError("工作流输入应为 JSON 对象")
    sid = body.get("id") or uuid.uuid4().hex
    path = _session_path(sid)
    with _session_lock(sid):
        if body.get("id"):
            session = _read_json_file(str(path / "state.json"))
            if not session or _project_deleted(session.get("project_id")):
                raise FileNotFoundError(sid)
            if body.get("revision") != session["revision"]:
                return {**_session_view(session), "stale": True}
        else:
            kind = body.get("kind")
            pid = _project_id(body["project_id"]) if body.get("project_id") else ""
            project = _read_project(pid) if pid else {}
            workspace = _bound_root(project)
            requirements_id = body.get("requirements_id") or ""
            local_profile = _project_local_profile(project)
            baseline = {}
            if kind == "requirements":
                if local_profile:
                    _require_local_model(local_profile, "requirements")
                    _require_local_workspace(local_profile, workspace)
                state = requirements_workflow.start(str(body.get("idea") or ""), _int_or_zero(body.get("max_rounds", 2)) or 2, proposals=True)
                if local_profile:
                    state["release_profile"] = local_profiles.profile_snapshot(local_profile)
                    state["template"] = "web-app"
                elif workspace:
                    spec_file = local_workspace.file_path(workspace, local_workspace.SPEC_PATH)
                    baseline[local_workspace.SPEC_PATH] = local_workspace.digest(spec_file)
            elif kind == "delivery":
                spec_text = str(body.get("spec_text") or "").strip()
                if not spec_text or len(spec_text) > 100_000:
                    raise ValueError("请提交有效的设计规格")
                if local_profile:
                    if not requirements_id:
                        raise ValueError("本地成品模式必须先完成并通过需求规格和设计规格，不能直接粘贴规格")
                    if not (body.get("allow_tests") is True):
                        raise ValueError("本地成品模式必须允许运行构建、启动和测试命令，否则无法验收成品")
                    _require_local_model(local_profile, "delivery")
                    _require_local_workspace(local_profile, workspace)
                design = None
                approved_source = None
                if requirements_id:
                    spec_text = _approved_spec(requirements_id, spec_text, pid, workspace)
                    # 走作业1→作业2 的衔接就必须过第二道门；直接贴规格的路径不受影响
                    # （那是用户自带施工图的情形，本原型允许独立使用作业2）。
                    design = _approved_design(requirements_id, spec_text)
                    approved_source = [spec_text]
                if local_profile:
                    _check_local_spec(spec_text, local_profile)
                effective_body = {**body, "template": "web-app"} if local_profile else body
                tpl, dcfg, ocfg = _template_merged_cfgs(effective_body)
                web_product = True if local_profile else (tpl or {}).get("key", "web-app") == "web-app"
                with _LOCK:
                    words = _user_words(pid)
                    doc_source = [] if requirements_id else _user_documents(pid, spec_text)
                    if isinstance(body.get("tasks"), list) and body["tasks"]:
                        result = _PIPELINE.reorchestrate({"spec": parse_spec(spec_text).to_dict(),
                                                        "tasks": body["tasks"], "plan": body.get("plan")}, ocfg,
                                                       user_source=words, document_source=doc_source,
                                                       approved_source=approved_source)
                    else:
                        result = _PIPELINE.run(spec_text, dcfg, ocfg, design=design, user_source=words,
                                               document_source=doc_source, approved_source=approved_source,
                                               profile=local_profile)
                    if workspace and result.get("ok"):
                        result = delivery_workflow.add_product_verification(
                            result, _PIPELINE, ocfg, web_product, profile=local_profile)
                if not result.get("ok"):
                    raise ValueError(result.get("error") or "无法生成任务计划")
                # 外部卷子（配置传）：项目配置（project.json）里两个字段
                #   "external_suite": "exam"                                     ← 工作区内的目标目录
                #   "external_suite_source": "benchmarks/external/nl2repo/schema/tests"  ← 卷子来源
                # 只给来源时，用来源目录名当目标。来源给了就必须搬进工作区：审查找的是
                # 工作区相对路径，卷子留在仓库里只会得到"目录为空"然后判失败。
                suite_source = str(project.get("external_suite_source") or "").strip()
                suite_target = str(project.get("external_suite") or "").strip().strip("/")
                if not suite_source:
                    # 自动挂卷子：project.json 没配时查规格指纹登记表；查不到就是没有卷子，
                    # 不猜、不模糊匹配（猜错会让审查拿错卷子盖章，比不判更贵）。
                    suite_source, auto_target = _auto_external_suite(project, spec_text, path)
                    if suite_source:
                        project["external_suite_source"] = suite_source
                        suite_target = suite_target or auto_target
                if not suite_target and suite_source:
                    suite_target = Path(suite_source.replace("\\", "/")).name
                state = delivery_workflow.start(
                    spec_text, result, allow_tests=body.get("allow_tests") is True,
                    require_product_checks=bool(workspace), web_product=web_product,
                    gate_profile="course" if local_profile else body.get("gate_profile"),
                    external_suite=suite_target or None,
                    release_profile=local_profiles.profile_snapshot(local_profile) if local_profile else None,
                    required_check_kinds=(local_profile or {}).get("required_checks") if local_profile else None,
                    design=(design or {}).get("design") if design else None,
                )
                root = path / "workspace"
                root.mkdir(parents=True)
                if suite_source:
                    staged, note = delivery_workflow.stage_external_suite(root, suite_source, suite_target)
                    if not staged:
                        raise ValueError(note)
                    state["external_suite"] = staged
                    state.setdefault("external_notes", []).append(note)
                if local_profile:
                    try:
                        product_name = str(result["spec"].get("product") or project.get("name") or "本地应用")
                        copied = local_scaffold.materialize(
                            root, product_name, project_id=pid, profile=local_profile)
                        state["files"] = {name: [] for name in copied}
                        state["platform_files"] = list(copied)
                        state["protected_files"] = local_release.protected_hashes(root)
                        state["platform_checks"] = local_release.platform_check_signatures(root)
                        spec_rel = local_workspace.SPEC_PATH
                        spec_path = root / spec_rel
                        spec_path.parent.mkdir(parents=True, exist_ok=True)
                        spec_path.write_text(spec_text + "\n", encoding="utf-8", newline="")
                        state["files"].setdefault(spec_rel, [])
                        state["platform_files"].append(spec_rel)
                        state["spec_relative"] = spec_rel
                    except (OSError, ValueError):
                        shutil.rmtree(path)
                        raise
                elif workspace:
                    try:
                        with _WORKSPACE_LOCK:
                            baseline, state["files"] = local_workspace.snapshot(workspace, root)
                    except (OSError, ValueError):
                        shutil.rmtree(path)
                        raise
                    current_spec = root / local_workspace.SPEC_PATH
                    matches = (local_workspace.SPEC_PATH in state["files"]
                               and current_spec.read_text(encoding="utf-8").strip() == spec_text.strip())
                    state["spec_relative"] = local_workspace.SPEC_PATH if matches else local_workspace.DELIVERY_SPEC_PATH
                    rel = state["spec_relative"]
                    spec_copy = local_workspace.file_path(root, rel)
                    spec_copy.parent.mkdir(parents=True, exist_ok=True)
                    if rel != local_workspace.SPEC_PATH:
                        spec_copy.write_text(spec_text + "\n", encoding="utf-8", newline="")
                    state["files"][rel] = []
                elif pid:
                    source_dir = Path(_project_dir(pid)) / "files"
                    if source_dir.is_dir():
                        for source in source_dir.iterdir():
                            if source.is_file() and not source.is_symlink() and not source.name.startswith("."):
                                rel, target = delivery_workflow._path(root, source.name)
                                target.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
                                state["files"][rel] = []
                state["orchestrate"] = ocfg.to_dict()
            else:
                raise ValueError("工作流类型无效")
            if kind == "requirements":
                state["template"] = "web-app" if local_profile else (body.get("template") or "")
            if _project_deleted(pid):
                raise FileNotFoundError("任务已删除")
            rec = _start_run(pid, str(body.get("template") or kind), {}, kind)
            session = {"id": sid, "project_id": pid, "kind": kind, "revision": 0, "state": state,
                       "run_id": rec.run_id if rec else "", "requirements_id": requirements_id,
                       "workspace_path": str(workspace) if workspace else "", "baseline": baseline, "updated_at": _now()}
            _save_spec_session(path, session)
            if kind == "delivery":
                if rec:
                    rec.save_artifact("delivery-spec.json", {"version": state["spec_version"], "text": spec_text})
                    rec.save_artifact("tasks.json", state["tasks"])
                    rec.save_artifact(f'plan_v{state["plan"]["version"]}.json', state["plan"])
                return _session_view(session)
        state = session["state"]
        answer = str(body.get("answer") or "").strip()
        if len(answer) > 100_000:
            raise ValueError("答复过长")
        rec, _ = _attach_run(session["run_id"])
        action = str(body.get("action") or "").strip().lower()
        if session["kind"] == "requirements":
            _record_spec(session, state.get("draft"))
            if action == "restore-spec":
                index = body.get("index")
                versions = session.get("spec_versions", [])
                if type(index) is not int or not 0 <= index < len(versions):
                    raise ValueError("规格版本不存在")
                draft = versions[index]["text"]
                if draft.strip() == state.get("draft", "").strip():
                    raise ValueError("已是当前版本")
                problems = requirements_workflow._review_issues(draft, state.get("template_required"))
                if problems:
                    raise ValueError("此版本未通过规格检查：" + "；".join(problems))
                body = {"draft": draft}
                action = "edit-spec"
        if action == "takeover":
            if session["kind"] != "delivery":
                raise ValueError("仅交付会话支持任务接管")
            summary = delivery_workflow.takeover(state, path / "workspace", body.get("task_id"),
                                                 body.get("files"), note=str(body.get("note") or ""),
                                                 checks=body.get("checks"), recorder=rec)
            session["revision"] += 1
            session["updated_at"] = _now()
            _save_spec_session(path, session)
            _emit_run(rec, "workflow.step", stage=session["kind"],
                      data={"phase": "takeover", "revision": session["revision"]})
            return {**_session_view(session), "takeover": summary}
        if action == "draft-spec-edit":
            if session["kind"] != "requirements" or not state.get("draft"):
                raise ValueError("请先生成需求规格")
            if not answer or len(answer) > 6000:
                raise ValueError("请输入不超过 6000 字的消息")
            import workflow_revision as revision
            pending = session.get("conversation_draft") or {}
            following = body.get("previous_token") == pending.get("token") and bool(pending)
            project = _read_project(session["project_id"]) if session.get("project_id") else {}
            tasks = ((project.get("workflow") or {}).get("result") or {}).get("tasks") or []
            design = _read_design(sid)
            client = DeepSeekClient(_LLM_CFG) if _LLM_CFG.available else None
            plan = {}
            history = body.get("history")
            history = [{"role": entry["role"], "content": entry["content"][:2000]}
                       for entry in history[-12:] if isinstance(entry, dict)
                       and entry.get("role") in {"user", "assistant"} and isinstance(entry.get("content"), str)
                       ] if isinstance(history, list) else []
            # 本地确定性路径优先：写明 R-xxx / 章节 / 明确动作的请求不用等模型，
            # 既能秒回，也避免模型把「改成」理解成别的意思。看不懂的再交给模型。
            pending_items = attention.pending(session.get("project_id"), Path(PROJECTS) / "_workflow") \
                if session.get("project_id") else []
            base = pending["draft"] if following and pending.get("target") == "requirements" else state["draft"]
            scope_change = revision.is_document_scope_change(answer)
            if revision.is_advice_question(answer):
                if not client:
                    return {"action": "reply", "revision": session["revision"],
                            "reply": chat_offline.answer(answer, base, tasks, pending_items, design)[:6000]}
            elif not scope_change:
                quick = chat_offline.try_answer(answer, base, tasks, pending_items, design)
                if quick:
                    return {"action": "reply", "revision": session["revision"], "reply": quick[:6000]}
                offline = chat_offline.plan_edit(answer, base, body.get("page"))
                if isinstance(offline, dict):
                    if offline.get("action") == "reply":
                        return {"action": "reply", "revision": session["revision"],
                                "reply": str(offline.get("reply") or "")[:6000]}
                    plan = offline
            if client and not plan:
                try:
                    if revision.is_advice_question(answer):
                        reply = revision.answer_question(client, answer, state["draft"], history, pending if following else {})
                        if reply:
                            return {"action": "reply", "reply": reply[:6000], "revision": session["revision"]}
                        raise ValueError("模型没有返回回答，请重试")
                    proposed = revision.plan_edit(client, answer, body.get("page"), state["draft"],
                        (design or {}).get("markdown", ""), tasks, state.get("conversation_test_cases", ""),
                        pending.get("target") if following else None, history,
                        {key: pending[key] for key in ("target", "diff") if key in pending} if following else None)
                    if isinstance(proposed, dict):
                        plan = proposed
                except LLMError as exc:
                    if revision.is_advice_question(answer):
                        raise ValueError("模型未能回答：" + str(exc)) from exc
            if not scope_change and isinstance(plan.get("question"), str) and plan["question"].strip():
                return {"action": "reply", "reply": plan["question"][:600], "revision": session["revision"]}
            if not scope_change and plan.get("action") == "reply" and isinstance(plan.get("reply"), str) and plan["reply"].strip():
                return {"action": "reply", "reply": plan["reply"][:6000], "revision": session["revision"]}
            target = "requirements" if scope_change else plan.get("target")
            if not isinstance(target, str) or target not in revision.LABELS:
                target = revision.target_for(answer, body.get("page"), pending.get("target") if following else None)
            locations = plan.get("locations")
            locations = [item[:500] for item in locations[:12] if isinstance(item, str)] if isinstance(locations, list) else []
            task_id = ""
            if target == "design":
                if not design or design.get("stale"):
                    raise ValueError("请先生成与当前需求对应的设计规格")
                original = design["markdown"]
            elif target == "tasks":
                if re.search(r"拆分|合并|新增|删除|依赖", answer):
                    raise ValueError("对话目前支持修改任务说明。拆分、删除和改变依赖请在任务分解页处理。")
                match = re.search(r"\bT-?\d+\b", answer, re.I)
                task_id = match[0].upper() if match else str(plan.get("task_id") or (pending.get("task_id") if following else "") or "").upper()
                task = next((item for item in tasks if item["task_id"].replace("-", "").upper() == task_id.replace("-", "")), None)
                if not task:
                    raise ValueError("请在对话中写明需要修改的任务编号，例如 T-07")
                task_id = task["task_id"]
                original = task.get("description") or task["title"]
            elif target == "tests":
                original = state.get("conversation_test_cases") or ""
            else:
                original = state["draft"]
            current = pending["draft"] if following and pending["target"] == target and pending.get("task_id") == task_id else original
            if len(current) > 100_000:
                raise ValueError("规格内容过长")
            instructions = {
                "requirements": "编辑需求规格，保留未涉及的需求和编号，同步修改直接受影响的验收条件。",
                "design": "编辑设计规格，遵守当前需求规格并保留未涉及的章节和编号。",
                "tasks": "修改指定开发任务的说明，只返回完整任务说明。任务编号、依赖和验收条件由工作流管理。",
                "tests": "编辑项目验收用例清单。每个用例写明名称、操作和预期结果，保留未涉及的用例。",
            }
            if scope_change:
                locations = list(dict.fromkeys([*locations, "上传与格式范围", "文本解析与拒绝条件",
                                               "引用及原文回查", "验收标准与回归样本"]))
                instructions["requirements"] += (
                    "这是一条明确的文档支持范围变更。按语义定位条款并同步修改上传格式、文本解析及限制、"
                    "引用定位与原文回查、验收标准及回归样本。保留现有安全限制和未涉及的要求。"
                    "用户未指定 Word 的页码或段落策略时，保留现有的定位口径，不擅自决定。"
                )
            draft = None
            if not client and target == "requirements":
                draft = plan.get("draft") if isinstance(plan.get("draft"), str) else None
                if draft is None:
                    draft = revision.document_format_edit(current, answer)
            if draft is None and not client:
                if target != "requirements":
                    return {"action": "reply", "revision": session["revision"],
                            "reply": "没有配置模型时，对话修改先支持需求规格；设计规格、任务说明和测试用例请在对应页面手动修改。"}
                return {"action": "reply", "revision": session["revision"],
                        "reply": chat_offline.answer(answer, current, tasks,
                                                     attention.pending(session.get("project_id"),
                                                                       Path(PROJECTS) / "_workflow"),
                                                     design)[:6000]}
            try:
                if draft is None:
                    messages = [
                        {"role": "system", "content": instructions[target] + "核对并同步正文中所有与变更有关的重复和冲突表述。只返回修改后的完整正文。"},
                        {"role": "user", "content": json.dumps({"artifact": current, "requirements": state["draft"] if target != "requirements" else "", "requested_change": answer, "locations": locations}, ensure_ascii=False)},
                    ]
                    draft = client.chat(messages).strip()
                    if draft == current.strip():
                        messages.append({"role": "user", "content": "上一轮没有修改。请逐项核对原文是否已满足修改要求。若存在缺漏或冲突，修改所有对应段落后返回完整正文。"})
                        draft = client.chat(messages).strip()
            except LLMError as exc:
                raise ValueError("无法生成修订草案：" + str(exc)) from exc
            fence = re.fullmatch(r"```(?:markdown|md)?\s*\n(.*)\n```", draft, re.S | re.I)
            if fence:
                draft = fence[1].strip()
            if not draft or len(draft) > 100_000:
                raise ValueError("修改草案为空或过长")
            if target == "requirements":
                candidate = dict(state, user_edits=list(state.get("user_edits") or []))
                requirements_workflow.apply_spec_edit(candidate, draft)
                draft = candidate["draft"]
            impact = revision.impact_for(target, original, draft, tasks)
            task_ids = plan.get("task_ids")
            if isinstance(task_ids, list) and target in {"requirements", "design"}:
                known = {item["id"] for item in impact["tasks"]}
                linked = [task for task in tasks if task["task_id"] in task_ids and task["task_id"] not in known]
                impact["tasks"].extend({"id": task["task_id"], "title": task["title"]} for task in linked)
                impact["tests"].extend({"id": task["task_id"] + ":" + str(index), "title": criterion}
                                       for task in linked for index, criterion in enumerate(task.get("acceptance_criteria", []), 1))
            if target == "tasks":
                impact = {"tasks": [{"id": task_id, "title": task["title"]}],
                          "tests": [{"id": task_id + ":" + str(i), "title": text}
                                    for i, text in enumerate(task.get("acceptance_criteria", []), 1)]}
            elif target == "tests":
                impact["tests"] = [{"id": "acceptance-list", "title": "修订后的项目验收用例"}]
            diff = revision.difference(original, draft)
            if not diff:
                return {"action": "reply", "reply": plan.get("reply") or "我核对了当前内容，这次没有需要应用的差异。",
                        "revision": session["revision"]}
            preview = {"token": uuid.uuid4().hex, "target": target, "label": revision.LABELS[target],
                       "task_id": task_id, "draft": draft, "original": original, "diff": diff,
                       "impact": impact, "locations": locations, "revision": session["revision"],
                       "reply": plan.get("reply") if isinstance(plan.get("reply"), str) else ""}
            session["conversation_draft"] = preview
            _save_spec_session(path, session)
            return {key: value for key, value in preview.items() if key not in {"draft", "original"}}
        if action == "confirm-conversation-edit":
            pending = session.get("conversation_draft") or {}
            if not pending or pending["token"] != body.get("token") or pending["revision"] != session["revision"] or not pending["diff"]:
                raise ValueError("草案已过期，请重新生成")
            target = pending["target"]
            if target == "requirements":
                body = {**body, "draft": pending["draft"]}
                action = "edit-spec"
            else:
                if target == "design":
                    design = _read_design(sid)
                    if not design or design["markdown"] != pending["original"] or design.get("stale"):
                        raise ValueError("设计规格已更新，请重新生成草案")
                    audit = design_spec.review(state["draft"], pending["draft"])
                    design.update(markdown=pending["draft"], audit=audit, phase="review" if audit["ok"] else "draft")
                    _save_design(sid, design)
                elif target == "tasks":
                    with _WORKSPACE_LOCK:
                        project = _read_project(session["project_id"])
                        result = ((project.get("workflow") or {}).get("result") or {})
                        task = next((item for item in result.get("tasks", []) if item["task_id"] == pending["task_id"]), None)
                        if not task or (task.get("description") or task["title"]) != pending["original"]:
                            raise ValueError("任务已更新，请重新生成草案")
                        task["description"] = pending["draft"]
                        _save_project(project)
                else:
                    state["conversation_test_cases"] = pending["draft"]
                state["conversation_impact"] = revision_impact(state, pending["impact"])
                session.pop("conversation_draft", None)
                session["revision"] += 1
                session["updated_at"] = _now()
                _save_spec_session(path, session)
                return {**_session_view(session), "edited_target": target}
        if action == "confirm-word-linkage":
            pending = state.get("word_linkage_preview") or {}
            workspace = _word_revision_workspace(session)
            if (session["kind"] != "requirements" or not workspace or not pending
                    or pending["token"] != body.get("token") or pending["revision"] != session["revision"]):
                raise ValueError("联动草案已过期，请重新确认需求变更")
            if session.get("publish_error"):
                raise ValueError("请先解决需求规格写回冲突")
            with _WORKSPACE_LOCK:
                project = _read_project(session["project_id"])
                tasks = ((project.get("workflow") or {}).get("result") or {}).get("tasks") or []
                by_id = {task["task_id"]: task for task in tasks}
                design = _read_design(sid) or {}
                if design.get("markdown", "") != pending["design_before"] or any(
                    item["id"] not in by_id or (by_id[item["id"]].get("description") or "") != item["before"]
                    for item in pending["tasks"]
                ):
                    raise ValueError("设计或任务已改变，请重新生成联动草案")
                audit = design_spec.review(state["draft"], pending["design_after"])
                for item in pending["tasks"]:
                    by_id[item["id"]]["description"] = item["after"]
                _save_project(project)
                design.update(requirements_id=sid, project_id=session["project_id"], markdown=pending["design_after"],
                              requirements_digest=design_spec.digest(state["draft"]), audit=audit,
                              stale=False, phase="review" if audit["ok"] else "draft", mode="revision", fallback="")
                _save_design(sid, design)
            state["word_linkage_cases"] = pending["cases"]
            state.pop("word_linkage_preview", None)
            session["revision"] += 1
            session["updated_at"] = _now()
            _save_spec_session(path, session)
            verification = _word_revision_acceptance(workspace)
            state["word_revision_acceptance"] = {**verification, "revision": session["revision"], "test_ids": pending["test_ids"]}
            _save_spec_session(path, session)
            return _session_view(session)
        if action == "edit-spec":
            # 需求规格（效果图）的人工修改：这里是「已生成的需求规格」的正门——
            # 用户发现写歪了、漏了、多了，直接改正文，而不是回到最前面重新生成。
            if session["kind"] != "requirements":
                raise ValueError("仅需求会话支持修改需求规格")
            # 乐观锁：前端带着它看到的 revision 来改。中间被推进过（比如上一轮请求
            # 刚返回、草稿被重算）就不能闷头写回去，否则用户刚改的字被无声覆盖。
            try:
                sent_revision = int(body.get("revision")) if body.get("revision") is not None else None
            except (TypeError, ValueError):
                sent_revision = None
            if sent_revision is not None and sent_revision != session["revision"]:
                raise ValueError("会话已被推进（第 %d 版），请刷新后再改规格，避免覆盖新内容" % session["revision"])
            old_draft = str(state.get("draft") or "")
            result = requirements_workflow.apply_spec_edit(state, body.get("draft"))
            if body.get("token"):
                state["conversation_impact"] = revision_impact(state, session["conversation_draft"]["impact"])
            session.pop("conversation_draft", None)
            if state.get("phase") == "approved" and session.get("workspace_path") and session.get("publication"):
                # 已批准时规格会写回工作区：改了正文也要同步，但用户手工动过的文件不覆盖。
                try:
                    with _WORKSPACE_LOCK:
                        if _project_deleted(session.get("project_id")):
                            raise FileNotFoundError("任务已删除")
                        root = _bound_root(session)
                        staged = path / "workspace"
                        target = staged / local_workspace.SPEC_PATH
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_text(state["draft"].strip() + "\n", encoding="utf-8", newline="")
                        disk = root / local_workspace.SPEC_PATH
                        expected = old_draft.strip() + "\n"
                        if disk.is_file() and disk.read_text(encoding="utf-8") != expected:
                            raise ValueError(
                                "工作区里的 " + local_workspace.SPEC_PATH + " 已被改动过，没有自动覆盖；"
                                "请先合并或还原这个文件，再重新保存")
                        current_digest = local_workspace.digest(disk) if disk.is_file() else None
                        local_workspace.publish(root, staged, {local_workspace.SPEC_PATH: current_digest},
                                                [local_workspace.SPEC_PATH])
                        session.setdefault("baseline", {})[local_workspace.SPEC_PATH] = local_workspace.digest(target)
                        session["publication"] = {"files": [local_workspace.SPEC_PATH], "time": _now()}
                    session.pop("publish_error", None)
                except (OSError, ValueError) as exc:
                    session["publish_error"] = str(exc)
            # 施工图是按旧正文画的：正文一变，旧施工图立即作废，必须重新生成并通过评审才能送入编排。
            design = _read_design(sid)
            if design and design.get("phase") != "stale" and design.get("requirements_digest") != design_spec.digest(state["draft"]):
                design["phase"] = "stale"
                design["stale"] = True
                design["stale_reason"] = "需求规格已修改，旧施工图作废，请重新生成并通过评审"
                _save_design(sid, design)
            session["revision"] += 1
            session["updated_at"] = _now()
            state.pop("word_linkage_preview", None)
            if body.get("token") and not session.get("publish_error"):
                if _word_revision_workspace(session):
                    import word_revision_linkage
                    project = _read_project(session["project_id"])
                    tasks = ((project.get("workflow") or {}).get("result") or {}).get("tasks") or []
                    preview = word_revision_linkage.preview(old_draft, state["draft"], design, tasks,
                                                           state.get("word_linkage_cases") or {})
                    if preview:
                        state["word_linkage_preview"] = {**preview, "token": uuid.uuid4().hex,
                                                         "revision": session["revision"]}
            _save_spec_session(path, session)
            _emit_run(rec, "workflow.step", stage="requirements",
                      data={"phase": "edit-spec", "revision": session["revision"]})
            return {**_session_view(session), "edit": result}
        if action in {"pause", "resume"} and session["kind"] != "delivery":
            raise ValueError("仅交付会话支持暂停与继续")
        local_profile = _local_profile_for_state(state)
        if local_profile and action not in {"signoff", "pause", "resume"}:
            _require_local_model(local_profile, "delivery" if session["kind"] == "delivery" else "requirements")
        available = _LLM_CFG.available and (session["kind"] == "requirements" or not _RULE_EXECUTE)
        client = DeepSeekClient(_LLM_CFG) if available else None
        plan_available = _PLAN_CFG.available and not _RULE_EXECUTE
        plan_client = DeepSeekClient(_PLAN_CFG) if plan_available else None
        review_client = DeepSeekClient(_REVIEW_CFG) if (_REVIEW_CFG.available and not _RULE_EXECUTE) else plan_client
        if session["kind"] == "requirements":
            # 作业1（ADR-006 §8）：状态差分观测——advance 前后对比发细粒度讨论事件
            before_state = json.loads(json.dumps(state, ensure_ascii=False))
            # 覆盖表的裁决记录单独存在会话目录里。审批门禁要按"已经人工处理过"来算，
            # 否则用户点完「人工关联」再去审批，仍会被同一条拦一次。
            # 只注入内存、用完即弃：覆盖表写入不回写会话状态（只读接口不写盘的约定）。
            coverage_file = Path(path) / "spec_coverage.json"
            if coverage_file.exists():
                try:
                    state["coverage_records"] = (json.loads(coverage_file.read_text(encoding="utf8"))
                                                 or {}).get("records") or {}
                except (OSError, ValueError, json.JSONDecodeError):
                    state["coverage_records"] = {}
                # 记录按 source_id 存，而 source_id = digest(scope + 原文)。
                # 这里不把 scope 一起给状态机，审批侧算出来的 id 全是另一套，
                # 记录一条也命不中——表现就是"我明明全关联了，还拦我"。
                state["coverage_scope"] = "session:" + str(session["id"])
            try:
                requirements_workflow.advance(state, client, answer)
            finally:
                state.pop("coverage_records", None)
                state.pop("coverage_scope", None)
            discussion_obs.emit_requirements_diff(rec, before_state, state)
            # 澄清够了就由这里跑辩论：需求模块不持有模型编排能力，硬塞进去会
            # 把 build_draft 的一整串依赖拖进状态机文件。
            if state.get("phase") == "proposals":
                project = _read_project(session["project_id"]) if session.get("project_id") else {}
                role_specs, _unset_roles = _project_roles(project) if project else (None, [])
                local_profile = _local_profile_for_state(state)
                details = local_profiles.constraints_text(local_profile) if local_profile else ""
                debate = build_draft(
                    requirements_workflow.debate_idea(state), details,
                    project_id=session.get("project_id") or None,
                    template=get_template(state.get("template")), roles=role_specs)
                requirements_workflow.attach_debate(state, debate)
                if local_profile:
                    state["draft"] = local_profiles.apply_profile_constraints(state.get("draft") or "", local_profile)
                    blockers = _local_spec_blockers(state.get("draft") or "", local_profile)
                    state["release_blockers"] = blockers
            phase = state["phase"]
            local_profile = _local_profile_for_state(state)
            if local_profile and phase != "proposals":
                state["release_blockers"] = _local_spec_blockers(state.get("draft") or "", local_profile)
            if phase == "approved" and rec:
                rec.save_artifact("approved-spec.json", {"version": state["spec_version"], "text": state["draft"]})
        else:
            def _checkpoint(_state=None):
                _save_spec_session(path, session)
            try:
                delivery_workflow.advance(state, path / "workspace", Pipeline(_PLAN_CFG), _orchestrate_cfg(state["orchestrate"]),
                                          client, rec, answer, allow_tests=body.get("allow_tests") is True,
                                          on_checkpoint=_checkpoint, plan_client=plan_client, action=action,
                                          review_client=review_client, grants=_grant_paths(body))
            finally:
                # 长批次中断或抛错时，已落地的成功任务也要持久化，避免整批进度丢失。
                _checkpoint()
            phase = state["status"]
        # 签收门（ADR-007 S5）：course/serious 档的 delivered 必须先人工签收，才允许写回项目工作区
        blocked = session["kind"] == "delivery" and delivery_workflow.requires_signoff(state)
        if blocked:
            session["publish_blocked"] = "等待人工签收：签收后才写回项目并允许打包下载"
        else:
            session.pop("publish_blocked", None)
        local_state_profile = _local_profile_for_state(state)
        skip_requirements_publish = (session["kind"] == "requirements" and phase == "approved"
                                     and bool(local_state_profile))
        if phase in {"approved", "delivered"} and not blocked and not skip_requirements_publish and session.get("workspace_path") and not session.get("publication"):
            try:
                with _WORKSPACE_LOCK:
                    if _project_deleted(session.get("project_id")):
                        raise FileNotFoundError("任务已删除")
                    root = _bound_root(session)
                    if phase == "approved":
                        staged = path / "workspace"
                        file = staged / local_workspace.SPEC_PATH
                        file.parent.mkdir(parents=True, exist_ok=True)
                        file.write_text(state["draft"].strip() + "\n", encoding="utf-8", newline="")
                        names = [local_workspace.SPEC_PATH]
                        # V1.3：冻结讨论结论，下游可用 sha256 复核，漂移不再靠口头状态判断
                        if rec is not None:
                            freeze = discussion_obs.freeze_manifest(
                                state["draft"], spec_version=state.get("spec_version") or "",
                                issues=len(state.get("history") or []), cycle=state.get("cycle") or 1,
                            )
                            rec.save_artifact("spec-freeze.json", freeze)
                            _emit_run(rec, "artifact.produced", stage="requirements", actor="pm-agent",
                                      data={"kind": "spec-freeze", "ref": "artifacts/spec-freeze.json",
                                            "sha256": freeze["sha256"]})
                            if not discussion_obs.verify_spec_freeze(
                                file.read_text(encoding="utf-8"), freeze
                            ):
                                discussion_obs.emit_defense(
                                    rec, "SPEC_DRIFT", "冻结哈希与落盘正文不一致", "block", "approved"
                                )
                    else:
                        staged = path / "workspace"
                        names = sorted({name for name, owners in state["files"].items() if owners}
                                       | set(state.get("platform_files") or [])
                                       | {state["spec_relative"]})
                    local_workspace.publish(root, staged, session["baseline"], names)
                session.pop("publish_error", None)
                session["publication"] = {"files": names, "time": _now()}
            except (OSError, ValueError) as exc:
                session["publish_error"] = str(exc)
                phase = "publish"
        session["revision"] += 1
        session["updated_at"] = _now()
        _save_spec_session(path, session)
        _emit_run(rec, "workflow.step", stage=session["kind"], data={"phase": phase, "revision": session["revision"]})
        if phase in {"approved", "delivered"}:
            _finish_run(rec, "ok")
        return _session_view(session)


def _now() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def _project_id(value) -> str:
    pid = str(value or "")
    if not re.fullmatch(r"[0-9a-f]{32}", pid):
        raise ValueError("任务编号无效")
    return pid


def _project_dir(pid: str) -> str:
    return os.path.join(PROJECTS, _project_id(pid))


def _list_workflow_sessions(pid=None, kind=None, limit=20):
    """列出可恢复的会话（按更新时间倒序）。

    只列读得出来的：项目已被删除的会话不列——它打不开，列出来只会再撞一次墙。
    """
    base = Path(PROJECTS) / "_workflow"
    rows = []
    if not base.is_dir():
        return rows
    for folder in base.iterdir():
        if not folder.is_dir() or not re.fullmatch(r"[0-9a-f]{32}", folder.name):
            continue
        session = _read_json_file(str(folder / "state.json"))
        if not isinstance(session, dict) or not session:
            continue
        if pid and session.get("project_id") != pid:
            continue
        if kind and session.get("kind") != kind:
            continue
        if _project_deleted(session.get("project_id")):
            continue
        state = session.get("state") or {}
        rows.append({
            "id": folder.name,
            "kind": session.get("kind"),
            "status": state.get("status") or state.get("phase"),
            "cycle": state.get("cycle"),
            "revision": session.get("revision"),
            "updated_at": session.get("updated_at"),
            "project_id": session.get("project_id"),
            "question": str(state.get("question") or "")[:120],
            "delivered": bool(state.get("status") == "delivered"),
        })
    rows.sort(key=lambda row: str(row.get("updated_at") or ""), reverse=True)
    return rows[:limit]


def _session_missing_payload(sid, requested=None, detail=""):
    """会话打不开时给出成因，而不是一句"工作流会话不存在"就没了下文。

    三种成因完全不同，用户能做的事也不同：
    - 项目被删（记录已归档到 projects/_deleted）：会话本身还在，但它归属的项目没了，
      列表里也看不到这个项目，只能回到现存项目里重开；
    - 会话记录本身不见了（目录被清理、换机器没带过来）：同样只有重开一条路，
      但要说清是记录丢了，否则人会以为是服务坏了、反复点继续；
    - 请求本身带的是一个会话号，但事务里读不到它引用的项目（`_read_project` 抛的
      "任务不存在"，不是会话号）——这跟"会话记录丢了"完全是两件事，不能混着报。

    `detail` 是上层异常的原话。它**不能**拿来当会话号用：`_workflow_session` 内部
    抛的 FileNotFoundError 消息可能是"任务已删除""还没有生成设计规格"，一旦当成
    编号去校验，就会被误判成"编号无效"，而真正的会话号其实是好的（现场踩过：
    同一个 id 先能提交、下一步就报编号无效）。
    """
    try:
        session_path = _session_path(sid) / "state.json"
    except ValueError:
        session_path = None
    looked = _read_json_file(str(session_path)) if session_path else None
    looked = looked or {}
    if not looked and session_path is not None and session_path.is_file():
        # 文件在、但重试后仍读不出来：多半是另一个请求正在写它。
        # 这不是"记录丢了"，等这次执行结束再点就能继续。
        return {"ok": False, "recoverable": True, "reason": "session_busy",
                "requested": requested,
                "error": "这个会话的记录现在读不出来，通常是它正在被另一个操作写盘。"
                         "等这次执行停下来，刷新页面再点一次继续即可，进度没有丢。"}
    pid = looked.get("project_id")
    text = str(sid or "")
    if not looked and not re.fullmatch(r"[0-9a-f]{32}", text):
        if text == "任务不存在":
            # 抛上来的不是会话号，而是 `_read_project` 的“任务不存在”：
            # 会话引用的项目读不到，与“会话记录被清理”是两件事。
            return {"ok": False, "recoverable": True, "reason": "project_missing",
                    "requested": requested,
                    "error": "这个会话引用的项目已经找不到了（项目可能被删除过）。"
                             "先在左侧选一个还存在的项目，再重新开始一次。"}
        # 上层校验一般会先给出 400，走到这里的多是旧版页面或手工调用。
        return {"ok": False, "recoverable": True, "reason": "invalid_id",
                "requested": requested,
                "error": "这个请求带的会话编号不是有效的编号。"
                         "刷新页面后，在当前项目里重新开始一次。"}
    if pid and _project_deleted(pid):
        return {"ok": False, "recoverable": True, "reason": "project_deleted",
                "error": "这个会话所属的项目已被删除，所以打不开了。项目列表里也已经没有它；"
                         "要继续做，就在当前项目里重新开始一次。"}
    if looked:
        # 记录读得到（还能走到这里说明是内部异常冒上来的），就绝不能反过来说"记录不在了"。
        return {"ok": False, "recoverable": True, "reason": "internal_error",
                "requested": requested, "detail": detail,
                "error": "这一轮没跑完（内部异常），会话进度没有丢，刷新后可以再点一次继续。"
                         + (f"（内部提示：{detail}）" if detail else "")}
    return {"ok": False, "recoverable": True, "reason": "session_missing",
            "requested": requested,
            "detail": detail,
            "error": "这个会话的对话记录已经不在了（被清理过，或换机器时没带过来）。"
                     "要继续做，就在当前项目里重新开始一次。"
                     + (f"（内部提示：{detail}）" if detail else "")}


def _project_deleted(pid) -> bool:
    return bool(isinstance(pid, str) and re.fullmatch(r"[0-9a-f]{32}", pid)
                and (Path(PROJECTS) / "_deleted" / pid).is_dir())


def _delete_project(pid):
    pid = _project_id(pid)
    if _project_deleted(pid):
        return
    root = Path(PROJECTS).resolve()
    project = root / pid
    archive = root / "_deleted"
    if project.resolve() != project or archive.resolve() != archive:
        raise ValueError("平台任务数据目录路径无效")
    _read_project(pid)
    archive.mkdir(exist_ok=True)
    project.rename(archive / pid)


def _register_workspace(body, pid):
    root = local_workspace.directory(body.get("workspace_path"), create=False) if not body.get("create_workspace") else None
    candidate = root or Path(str(body.get("workspace_path") or "")).resolve()
    internal = Path(PROJECTS).resolve()
    if local_workspace.within(candidate, internal) or local_workspace.within(internal, candidate):
        raise ValueError("请选择独立于平台数据目录的任务文件夹")
    for project in _list_projects():
        if project["id"] == pid or not project.get("workspace_path"):
            continue
        other = Path(project["workspace_path"])
        if local_workspace.within(candidate, other) or local_workspace.within(other, candidate):
            raise ValueError("该目录与另一个任务的工作区重叠")
    root = root or local_workspace.directory(body.get("workspace_path"), create=True)
    # 校验用 resolve() 后的真实目录，返回给调用方的保持用户给的那个写法：
    # 短名/目录联接在重启后仍有效，把它换成展开后的长路径会让「绑的是这个目录」对不上号。
    return Path(_display_path(body.get("workspace_path"), root))


def _display_path(value, root):
    """用户给的哪个写法就存哪个写法。

    directory() 返回的是 resolve() 之后的真实路径，直接写进 project.json 会让
    「我绑的是这个目录」对不上号：GitHub runner 的临时目录形如
    C:\\Users\\RUNNER~1\\AppData\\Local\\Temp\\...（8.3 短名），resolve() 会展开成
    runneradmin，于是存档路径、用户给的路径、断言用的路径三个字符串互不相等。
    短名和目录联接都是稳定的，存原样即可；只要它 resolve 后确实指向同一个目录就当合法。
    """
    raw = str(value or "").strip()
    if raw:
        try:
            if Path(raw).resolve() == root:
                return str(Path(raw))
        except OSError:
            pass
    return str(root)


def _carry_artifacts(old_root, new_root, names):
    """换绑工作区时，把本任务已交付的产物搬到新工作区。

    names 是相对路径清单（baseline 里登记过的已交付文件 + 规格落盘路径）。
    只搬这些：新工作区是用户自己的文件夹，平台没有理由往里搬别的。
    目标已有同名文件时不覆盖——内容一致就当已就位，不一致就报冲突让人自己看。
    """
    moved, skipped, conflicts, baseline = [], [], [], {}
    for rel in sorted({str(item) for item in names if str(item or "").strip()}):
        try:
            source = local_workspace.file_path(old_root, rel)
            target = local_workspace.file_path(new_root, rel)
        except ValueError:
            conflicts.append(rel)
            continue
        if not local_workspace.is_file(source):
            continue                      # 旧工作区本来就没有这份（例如从没交付过），不算失败
        here = local_workspace.digest(source)
        there = local_workspace.digest(target)
        if there is not None:
            if there == here:
                baseline[rel] = there
                skipped.append(rel)
            else:
                conflicts.append(rel)
            continue
        os.makedirs(local_workspace.io_path(target.parent), exist_ok=True)
        shutil.move(local_workspace.io_path(source), local_workspace.io_path(target))
        baseline[rel] = local_workspace.digest(target) or here
        moved.append(rel)
    return {"moved": moved, "skipped": skipped, "conflicts": conflicts, "baseline": baseline}


def _bound_root(project):
    stored = project.get("workspace_path")
    if not stored:
        return None
    root = local_workspace.directory(stored)
    # 两边都必须先解析再比：directory() 返回 resolve() 后的真实路径，而 stored 可能是
    # 8.3 短名形式（GitHub runner 的 C:\Users\RUNNER~1\AppData\Local\Temp\... 就是），
    # 直接和原字符串比会把同一个目录判成两个，抛「工作区路径已指向其他目录」，
    # 于是发布、换绑、删项目全部连带失败。normcase 用来吃掉盘符大小写差异。
    expected = os.path.normcase(str(Path(stored.strip()).resolve()))
    if os.path.normcase(str(root)) != expected:
        raise ValueError("工作区路径已指向其他目录")
    return root


def _project_file(project, name):
    root = _bound_root(project) or Path(_project_dir(project["id"])) / "files"
    return local_workspace.file_path(root, name)


def _project_view(project):
    project = {k: v for k, v in project.items() if k != "spec_versions"}
    root = _bound_root(project)
    if not root:
        return project
    files = []
    for name, file in local_workspace.tracked_files(root):
        if len(files) >= 500:
            break
        size = file.stat().st_size
        if size > 1_000_000:
            continue
        try:
            if "\0" not in file.read_text(encoding="utf-8"):
                files.append({"name": name, "size": size})
        except UnicodeDecodeError:
            continue
    return {**project, "files": files}


def _int_or_zero(value) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _spec_text_of(body: dict) -> str:
    """执行引擎用的规格摘要：优先取前端传来的原文；否则由规格 dict 拼最小摘要。"""
    text = str(body.get("spec_text") or "").strip()
    if text:
        return text
    spec = body.get("spec") or {}
    parts = []
    if spec.get("product"):
        parts.append(f"# {spec['product']}")
    for r in spec.get("requirements") or []:
        if isinstance(r, dict):
            parts.append(f"- [{r.get('req_id') or ''}] {r.get('text') or ''}")
    return "\n".join(parts)


def _design_of(body: dict) -> dict:
    """执行引擎用的施工图（讨论/设计阶段的结论）。

    优先用前端直接传来的 design dict；否则按 design_id 读已存施工图并解析；
    都没有就返回空字典——执行器对空 design 保持旧行为，不影响老调用方。
    """
    direct = body.get("design")
    if isinstance(direct, dict) and direct:
        return direct
    sid = str(body.get("design_id") or "").strip()
    if not sid:
        return {}
    try:
        record = _read_design(sid)
        if record and str(record.get("markdown") or "").strip():
            return design_spec.parse(str(record["markdown"]))
    except Exception:  # 施工图读取失败不阻断执行，退回无施工图模式
        return {}
    return {}


def _write_json(path: str, data: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temp = path + ".tmp"
    with open(temp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(temp, path)


def _save_project(project: dict) -> None:
    _write_json(os.path.join(_project_dir(project["id"]), "project.json"), project)


def _clean_roster(raw) -> list:
    """请求里的参会名单 → 专家库里真实存在的 key（去重、保序、截到上限）。

    只认库里有的 key。放任未知 key 进 `entry.roles`，那位会在讨论时被静默丢掉：
    页面上显示请了 4 位，实际只有 3 位发言，而账本不会报错。
    """
    known = [e["key"] for e in expert_library.catalog(ROOT)]
    picked, seen = [], set()
    for item in raw or []:
        key = str(item or "").strip()
        if key in known and key not in seen:
            seen.add(key)
            picked.append(key)
    return picked[:role_catalog.MAX_ROLES]


def _project_roles(project: dict) -> tuple:
    """任务选定的讨论专家 → (专家规格列表, 是否「还没选」)。

    两件事必须分开，否则老任务一律被打死：
    - `entry` 里没有 `roles` 键：老存档，回退默认四专家，**不算没选**；
    - 有 `roles` 但是空列表：新建任务就是这个状态，说明用户还没定参会者，要拦。

    定义现在住在全局专家库（`data/experts.json`），任务只存「请了谁」。
    但老存档里还有 `entry.custom_roles` 那批定义，不迁移、也不丢：作为兜底
    传下去，库里没有的 key 用旧定义补上——历史任务照常能开会。
    """
    entry = (project or {}).get("entry") or {}
    fallback = entry.get("custom_roles")
    if "roles" not in entry:
        return expert_library.default_specs(ROOT, fallback), False
    raw = entry.get("roles") or []
    if not raw:
        return [], True
    return expert_library.specs(raw, ROOT, fallback), False


def _read_project(pid: str) -> dict:
    path = os.path.join(_project_dir(pid), "project.json")
    if _project_deleted(pid) or not os.path.isfile(path):
        raise FileNotFoundError("任务不存在")
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _user_words(pid: str) -> list:
    """拼出用户自己说过的话：想法原文、补充、勾选过的选项、决策理由。

    只用用户亲手输入或亲手勾选的内容。规格文本不进语料——那是 AI 起草、用户点了
    「已确认」的稿子，把它的内容当成用户原话，门禁就退化成「AI 给自己发合格证」，
    而这正是需要被拦住的那种情况。
    """
    if not pid:
        return []
    try:
        project = _read_project(pid)
    except (FileNotFoundError, ValueError, OSError, json.JSONDecodeError):
        return []
    entry = project.get("entry") or {}
    words = []
    for key in ("idea_text", "details"):
        value = entry.get(key)
        if isinstance(value, str) and value.strip():
            words.append(value)
    selections = entry.get("choice_selections")
    if isinstance(selections, dict):
        for value in selections.values():
            if isinstance(value, str):
                words.append(value)
            elif isinstance(value, list):
                words.extend(str(item) for item in value if isinstance(item, str))
    decisions = entry.get("decisions")
    if isinstance(decisions, list):
        for item in decisions:
            if isinstance(item, dict) and isinstance(item.get("reason"), str):
                words.append(item["reason"])
    # 单条主流程里，用户补充的信息落在需求会话的 answers 里，而不是 entry。
    # 这些是用户亲手写/亲手选的原话，追溯门禁必须看得到；否则它会把
    # 规格里引用的真实澄清答复误判成「用户从没这样说过」。
    workflow_dir = Path(PROJECTS) / "_workflow"
    if workflow_dir.is_dir():
        for file in sorted(workflow_dir.glob("*/state.json")):
            session = _read_json_file(str(file))
            if (not session or session.get("project_id") != pid
                    or session.get("kind") != "requirements"):
                continue
            state = session.get("state") or {}
            for item in state.get("answers") or []:
                if isinstance(item, dict):
                    answer = item.get("answer")
                    if isinstance(answer, str) and answer.strip():
                        words.append(answer)
            for item in state.get("user_decisions") or []:
                if isinstance(item, dict):
                    answer = item.get("answer")
                    if isinstance(answer, str) and answer.strip():
                        words.append(answer)
    # 选择本地成品模式本身就是用户对固定交付约束的确认；这些约束是平台注入的
    # 权威来源，不是模型自行发明的功能，需参与原话核对。
    if project.get("release_profile") == local_profiles.LOCAL_WEB:
        profile = local_profiles.get_profile(local_profiles.LOCAL_WEB)
        if profile:
            words.extend(profile.get("constraints") or [])
    seen, unique = set(), []
    for word in words:
        clean = str(word or "").strip()
        if clean and clean not in seen:
            seen.add(clean)
            unique.append(clean)
    return unique


# 用户自己提供/指定的规格文档来源。导入本地文件、粘贴、读工作区、选示例都算；
# 已知的 AI 来源（确认后的讨论草稿）不算。
_SPEC_DOC_ORIGINS = ("user", "workspace", "example")


def _user_documents(pid: str, spec_text: str = "") -> list:
    """用户自己提供/指定的规格文档原文，供追溯核验「出自文档」这一档。

    走「我已有设计规格」时用户给的是一份文档而不是口语原话，需求里带的是文档的
    措辞（`｜原话：…` 就是照着文档抄的）；只拿 _user_words 去核对，条条都会被
    判成引文不实。文档出处单记一档 documented（带行号），不并进 sourced。
    AI 起草、用户点确认的草稿（spec_origin=draft，或老存档里规格与讨论草稿相同）
    不收：草稿里的原话标记是模型按提示词补的，把草稿当出处等于让门禁替模型自己
    签合格证。与 `_user_words` 的分工就在这里。
    """
    if not pid:
        return []
    try:
        project = _read_project(pid)
    except (FileNotFoundError, ValueError, OSError, json.JSONDecodeError):
        return []
    entry = project.get("entry") or {}
    text = str(spec_text or entry.get("spec_text") or "").strip()
    if not text:
        return []
    origin = str(entry.get("spec_origin") or "").strip()
    if not origin:
        # 老存档没有来源标记：mode=spec 且规格与讨论草稿不同，才认作用户提供的文档。
        draft = str(entry.get("draft_current") or entry.get("draft_markdown") or "").strip()
        if str(entry.get("mode") or "") == "spec" and text != draft:
            origin = "user"
    if origin not in _SPEC_DOC_ORIGINS:
        return []
    return [text]


def _list_projects() -> list:
    result = []
    if not os.path.isdir(PROJECTS):
        return result
    for pid in os.listdir(PROJECTS):
        try:
            project = _read_project(pid)
            result.append({k: project.get(k) for k in
                           ("id", "name", "created_at", "updated_at", "workspace_path", "release_profile",
                            # 卷子字段必须跟着列表走：界面顶部那条「外部卷子」拿列表项渲染，
                            # 以前白名单漏了它，挂完卷子刷新页面又显示「未挂」。
                            "external_suite", "external_suite_source")})
        except (ValueError, OSError, json.JSONDecodeError):
            continue
    return sorted(result, key=lambda x: x.get("updated_at") or "", reverse=True)


def _decompose_cfg(d: dict) -> DecomposeConfig:
    cfg = DecomposeConfig()
    for key in ("granularity", "role_pool", "max_estimate_days", "min_estimate_days", "require_source_refs", "split_non_functional", "auto_test_task", "auto_review_task"):
        if key in d:
            setattr(cfg, key, d[key])
    if cfg.granularity not in GRANULARITY_PRESETS:
        cfg.granularity = "medium"
    try:
        cfg.max_estimate_days = max(0.5, min(2.0, float(cfg.max_estimate_days)))
        cfg.min_estimate_days = max(0.5, min(cfg.max_estimate_days, float(cfg.min_estimate_days)))
    except (TypeError, ValueError):
        cfg.min_estimate_days, cfg.max_estimate_days = 0.5, 2.0
    return cfg


def _orchestrate_cfg(d: dict) -> OrchestrateConfig:
    cfg = OrchestrateConfig()
    for key in ("strategy", "max_parallel", "per_role_wip_limit", "respect_priority", "profile"):
        if key in d:
            setattr(cfg, key, d[key])
    if cfg.strategy not in STRATEGIES:
        cfg.strategy = "dependency_first"
    if str(cfg.profile) not in ("auto", "small", "large"):
        cfg.profile = "auto"
    try:
        cfg.max_parallel = max(1, min(8, int(cfg.max_parallel)))
        cfg.per_role_wip_limit = max(0, min(8, int(cfg.per_role_wip_limit)))
    except (TypeError, ValueError):
        cfg.max_parallel, cfg.per_role_wip_limit = 3, 2
    return cfg


def main() -> None:
    ap = argparse.ArgumentParser(description="通用 SE workflow 原型：design spec → 任务分解 → 编排 → 可视化")
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", str(SERVER_PORT))))
    ap.add_argument("--host", default="127.0.0.1")
    args = ap.parse_args()

    cfg = load_llm_config(ROOT)
    version = ".".join(str(n) for n in sys.version_info[:3])
    print("=" * 66)
    print(" SE Workflow 原型 · design spec → PM 任务分解 → 编排 → 可视化")
    print("=" * 66)
    print(f" LLM  : {'已接入 ' + cfg.model if cfg.available else '未配置 API Key，走规则分解（离线可演示）'}")
    print(f" 解释器: Python {version} · {sys.executable}")
    # 产品只支持 Python 3.10 及以上。3.8/3.9 缺 Path.write_text(newline=) 这类
    # 参数，能启动也会在交付阶段抛 TypeError，用户看到的只是页面上一个看不懂的弹窗。
    # 与其让人带着坏解释器跑到一半再炸，不如在启动横幅这里当场说清并退出。
    if sys.version_info < (3, 10):
        print(f" 停止 : 本产品需要 Python 3.10 或更高版本，当前是 {version}。")
        print("        3.8 / 3.9 不受支持；请安装 3.10+ 后用 py -3 app.py 启动。")
        raise SystemExit(2)
    print(f" 地址 : http://{args.host}:{args.port}")
    print("=" * 66)

    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        srv.server_close()
        sandbox_deploy.shutdown_all()


if __name__ == "__main__":
    main()
