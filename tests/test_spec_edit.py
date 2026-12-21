"""需求规格人工编辑的测试。

覆盖四层：
- spec_edit：改/删/增需求保持编号稳定，Markdown 渲染能被 parse_spec 原样解析回来；
- traceability：用户亲手改过/新增的需求单记 `manual` 档，不再判「引文不实」，但漏做照样拦；
- pipeline.reorchestrate：改了规格但任务保留，只重走追溯门禁与新版本计划；
- app / 会话：/api/spec/edit、requirements 会话的 edit-spec 动作、施工图过期与工作区写回；
- 前端契约：编辑入口与接口字段对得上。
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import app
import design_spec
import requirements_workflow
import spec_edit
import traceability
from config import LLMConfig, OrchestrateConfig
from pipeline import Pipeline
from spec_parser import parse_spec

SAMPLE = """# 产品：点餐小程序
## 任务目标
让上班族快速点餐
## 功能模块
### 点餐
- [P0] 用户可以查看菜单｜原话：快速点餐
- [P0] 用户可以下单｜原话：用户可以下单
### 支付
- [P1] 支持微信支付｜原话：支持微信支付
## 非功能要求
- [P1] 响应时间小于 2 秒
## 约束
- 仅微信端
## 验收条件
- 下单后 5 分钟内出餐
"""

ROOT = Path(__file__).resolve().parent.parent
HTML = (ROOT / "web" / "index.html").read_text(encoding="utf-8")


def _between(start: str, end: str) -> str:
    a = HTML.index(start)
    b = HTML.index(end, a)
    return HTML[a:b]


class SpecEditTest(unittest.TestCase):
    def setUp(self):
        self.spec = parse_spec(SAMPLE).to_dict()
        self.ids = [r["req_id"] for r in self.spec["requirements"]]
        self.assertEqual(self.ids, ["R-001", "R-002", "R-003", "R-004"])

    def test_edit_text_keeps_id_and_marks_manual(self):
        out = spec_edit.apply_edits(self.spec, {"requirements": [
            {"req_id": "R-002", "text": "用户可以下单并选择口味"}]}, [])
        self.assertEqual(out["manual"], ["R-002"])
        self.assertEqual(out["changes"], {"added": [], "changed": ["R-002"], "removed": []})
        req = next(r for r in out["spec"]["requirements"] if r["req_id"] == "R-002")
        self.assertEqual(req["text"], "用户可以下单并选择口味")
        self.assertEqual(req["priority"], "P0")
        self.assertEqual([r["req_id"] for r in out["spec"]["requirements"]], self.ids)

    def test_unchanged_requirement_is_not_marked_manual(self):
        out = spec_edit.apply_edits(self.spec, {"requirements": [
            {"req_id": "R-002", "text": "用户可以下单", "module": "点餐", "priority": "P0"}]}, [])
        self.assertEqual(out["manual"], [])
        self.assertEqual(out["changes"]["changed"], [])

    def test_added_requirement_gets_next_id(self):
        out = spec_edit.apply_edits(self.spec, {"requirements": [
            {"text": "支持导出订单 PDF", "module": "点餐", "priority": "P2", "kind": "functional"}]}, [])
        self.assertEqual(out["changes"]["added"], ["R-005"])
        self.assertIn("R-005", out["manual"])
        self.assertEqual(out["manual"], ["R-005"])
        new = out["spec"]["requirements"][-1]
        self.assertEqual((new["req_id"], new["module"], new["priority"], new["section"]), ("R-005", "点餐", "P2", "人工补充"))

    def test_removed_keeps_following_ids_and_rebuilds_modules(self):
        out = spec_edit.apply_edits(self.spec, {"removed": ["R-002"]}, [])
        self.assertEqual(out["changes"]["removed"], ["R-002"])
        self.assertEqual([r["req_id"] for r in out["spec"]["requirements"]], ["R-001", "R-003", "R-004"])
        order = [m["name"] for m in out["spec"]["modules"]]
        self.assertEqual(order, ["点餐", "支付"])
        pay = next(m for m in out["spec"]["modules"] if m["name"] == "支付")
        self.assertEqual(pay["requirement_ids"], ["R-003"])

    def test_removed_module_drops_when_empty(self):
        out = spec_edit.apply_edits(self.spec, {"removed": ["R-003"]}, [])
        self.assertEqual([m["name"] for m in out["spec"]["modules"]], ["点餐"])

    def test_roundtrip_markdown_preserves_ids_and_fields(self):
        out = spec_edit.apply_edits(self.spec, {
            "requirements": [
                {"req_id": "R-001", "text": "用户可以浏览并搜索菜单", "quote": "快速点餐"},
                {"text": "支持导出订单 PDF", "module": "支付", "priority": "P2"},
            ],
            "removed": ["R-002"],
        }, [])
        md = out["spec_text"]
        # 保留原编号，不会因为删掉 R-002 就把 R-003 顶成 R-002
        self.assertIn("R-001 用户可以浏览并搜索菜单｜原话：快速点餐", md)
        self.assertIn("R-003 支持微信支付", md)
        self.assertIn("R-005 支持导出订单 PDF", md)
        reparsed = parse_spec(md)
        ids = sorted(r.req_id for r in reparsed.requirements)
        self.assertEqual(ids, sorted(r["req_id"] for r in out["spec"]["requirements"]))
        kept = next(r for r in reparsed.requirements if r.req_id == "R-001")
        self.assertEqual((kept.text, kept.quote, kept.priority), ("用户可以浏览并搜索菜单", "快速点餐", "P0"))
        self.assertEqual(reparsed.acceptance, ["下单后 5 分钟内出餐"])
        self.assertEqual(reparsed.constraints, ["仅微信端"])
        self.assertEqual(out["spec"]["raw_chars"], len(md))

    def test_product_goal_and_lists_edit(self):
        out = spec_edit.apply_edits(self.spec, {
            "product": "点餐小程序 Pro", "goal": "让上班族 3 分钟点完餐",
            "acceptance": ["下单后 5 分钟内出餐", "支付失败可重试"], "constraints": []}, [])
        self.assertEqual(out["spec"]["product"], "点餐小程序 Pro")
        self.assertEqual(out["spec"]["goal"], "让上班族 3 分钟点完餐")
        self.assertEqual(out["spec"]["acceptance"], ["下单后 5 分钟内出餐", "支付失败可重试"])
        self.assertEqual(out["spec"]["constraints"], [])
        self.assertIn("# 需求规格说明书 · 点餐小程序 Pro", out["spec_text"])
        self.assertEqual(out["spec"]["spec_id"][:5], "SPEC-")
        self.assertIn("约束", [q["target"] for q in out["spec"]["questions"]])

    def test_validation_errors(self):
        bad = [
            {"requirements": [{"req_id": "R-002", "text": "   "}]},
            {"requirements": [{"req_id": "R-002", "text": "下单", "priority": "P9"}]},
            {"requirements": [{"req_id": "R-002", "text": "下单", "kind": "unknown"}]},
            {"requirements": [{"req_id": "R-999", "text": "下单"}]},
            {"requirements": [{"req_id": "R-002", "text": "下单｜原话：编的"}]},
            {"removed": ["R-002"], "requirements": [{"req_id": "R-002", "text": "下单"}]},
            {"product": "   "},
            {"acceptance": "not-a-list"},
        ]
        for edits in bad:
            with self.subTest(edits=edits), self.assertRaises(ValueError):
                spec_edit.apply_edits(self.spec, edits, [])

    def test_previous_manual_ids_kept_but_removed_ones_dropped(self):
        out = spec_edit.apply_edits(self.spec, {"requirements": [
            {"req_id": "R-001", "text": "用户可以查看并筛选菜单"}]}, ["R-002", "R-003"])
        self.assertEqual(out["manual"], ["R-002", "R-003", "R-001"])
        out2 = spec_edit.apply_edits(out["spec"], {"removed": ["R-002"]}, out["manual"])
        self.assertEqual(out2["manual"], ["R-003", "R-001"])

    def test_questions_follow_edits(self):
        self.assertNotIn("验收条件", [q["target"] for q in self.spec["questions"]])
        out = spec_edit.apply_edits(self.spec, {"acceptance": []}, [])
        self.assertIn("验收条件", [q["target"] for q in out["spec"]["questions"]])


class ExplicitIdParseTest(unittest.TestCase):
    def test_explicit_ids_are_honoured(self):
        text = "# 产品：X\n## 任务目标\ng\n## 功能模块\n### A\n- [P0] R-007 第一条\n- [P1] 第二条\n"
        spec = parse_spec(text)
        self.assertEqual([r.req_id for r in spec.requirements], ["R-007", "R-008"])
        self.assertEqual(spec.requirements[0].text, "第一条")

    def test_plain_lines_starting_with_r_are_not_ids(self):
        text = "# 产品：X\n## 任务目标\ng\n## 功能模块\n### A\n- R2D2 是机器人名字\n"
        spec = parse_spec(text)
        self.assertEqual(spec.requirements[0].req_id, "R-001")
        self.assertEqual(spec.requirements[0].text, "R2D2 是机器人名字")


class TraceManualTest(unittest.TestCase):
    def setUp(self):
        self.spec = spec_edit.apply_edits(parse_spec(SAMPLE).to_dict(), {"requirements": [
            {"req_id": "R-002", "text": "用户可以下单并选择口味", "quote": "用户没说过这句"}]}, [])["spec"]
        self.tasks = [{"task_id": "T-01", "title": "点餐下单", "status": "ready",
                       "source_refs": [{"req_id": rid} for rid in ("R-001", "R-002", "R-003")],
                       "acceptance_criteria": ["可以下单"]}]

    def test_manual_source_is_not_invented(self):
        report = traceability.build(self.spec, self.tasks, user_source=["快速点餐", "用户可以下单", "支持微信支付"], manual_source=["R-002"])
        row = next(r for r in report["rows"] if r["req_id"] == "R-002")
        self.assertEqual(row["source"], "manual")
        self.assertEqual(row["source_label"], "你亲手修改")
        self.assertEqual(report["stats"]["manual"], 1)
        self.assertTrue(report["source_checked"])
        self.assertFalse(report["ok"])  # R-004 非功能没有任务承接，另算
        codes = {i["code"] for i in report["issues"]}
        self.assertNotIn("trace.invented_source", codes)
        self.assertNotIn("trace.no_source", {i["code"] for i in report["issues"] if i.get("req_id") == "R-002"})

    def test_manual_requirement_still_needs_task(self):
        edited = spec_edit.apply_edits(self.spec, {"requirements": [
            {"text": "支持导出订单 PDF", "module": "点餐"}]}, [])
        added = edited["changes"]["added"][0]
        report = traceability.build(edited["spec"], self.tasks, user_source=["快速点餐", "用户可以下单", "支持微信支付"], manual_source=edited["manual"])
        gate = traceability.gate(report)
        self.assertTrue(gate["blocked"])
        self.assertIn("trace.uncovered", gate["codes"])
        uncovered = [i for i in report["issues"] if i["code"] == "trace.uncovered"]
        self.assertIn(added, [i["req_id"] for i in uncovered])

    def test_without_manual_flag_behaviour_unchanged(self):
        report = traceability.build(self.spec, self.tasks, user_source=["快速点餐", "用户可以下单", "支持微信支付"])
        row = next(r for r in report["rows"] if r["req_id"] == "R-002")
        self.assertEqual(row["source"], "invented")

    def test_markdown_reports_manual(self):
        report = traceability.build(self.spec, self.tasks, user_source=["快速点餐", "用户可以下单", "支持微信支付"], manual_source=["R-002"])
        md = traceability.render_markdown(report, "点餐小程序")
        self.assertIn("你亲手修改", md)
        self.assertIn("条由你亲手修改", md)


class PipelineManualTest(unittest.TestCase):
    def setUp(self):
        self.pipe = Pipeline(LLMConfig(enabled=False))
        self.result = self.pipe.run(SAMPLE, user_source=["快速点餐", "用户可以下单", "支持微信支付"])
        self.assertTrue(self.result["spec"]["requirements"])

    def _payload(self, spec):
        return {"spec": spec, "tasks": self.result["tasks"], "plan": self.result.get("plan")}

    def test_reorchestrate_accepts_manual_edit_and_reports_manual(self):
        edited = spec_edit.apply_edits(self.result["spec"], {"requirements": [
            {"req_id": "R-002", "text": "用户可以下单并选择口味", "quote": "用户没说过这句"}]}, [])
        res = self.pipe.reorchestrate(self._payload(edited["spec"]), OrchestrateConfig(),
                                      user_source=["快速点餐", "用户可以下单", "支持微信支付"], manual_source=edited["manual"])
        self.assertTrue(res["ok"], res.get("message"))
        row = next(r for r in res["traceability"]["rows"] if r["req_id"] == "R-002")
        self.assertEqual(row["source"], "manual")
        self.assertEqual(res["spec"]["requirements"][1]["text"], "用户可以下单并选择口味")

    def test_added_requirement_blocks_until_a_task_covers_it(self):
        edited = spec_edit.apply_edits(self.result["spec"], {"requirements": [
            {"text": "支持导出订单 PDF", "module": "点餐"}]}, [])
        res = self.pipe.reorchestrate(self._payload(edited["spec"]), OrchestrateConfig(),
                                      user_source=["快速点餐", "用户可以下单", "支持微信支付"], manual_source=edited["manual"])
        self.assertFalse(res["ok"])
        self.assertEqual(res["blocked"], "traceability")
        self.assertIsNone(res["plan"])
        self.assertIn("trace.uncovered", res["trace_gate"]["codes"])


class SpecEditApiTest(unittest.TestCase):
    def post(self, body):
        request = Mock(path="/api/spec/edit")
        request._read_json.return_value = body
        app.Handler.do_POST(request)
        return request

    def test_edit_returns_new_spec_and_markdown(self):
        spec = parse_spec(SAMPLE).to_dict()
        request = self.post({"spec": spec, "edits": {"requirements": [
            {"req_id": "R-002", "text": "用户可以下单并选择口味"}]}, "manual_req_ids": []})
        payload = request._json.call_args.args[0]
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["manual"], ["R-002"])
        self.assertIn("R-002 用户可以下单并选择口味", payload["spec_text"])
        self.assertEqual(payload["changes"]["changed"], ["R-002"])

    def test_invalid_edit_returns_400(self):
        spec = parse_spec(SAMPLE).to_dict()
        request = self.post({"spec": spec, "edits": {"requirements": [
            {"req_id": "R-002", "text": ""}]}})
        self.assertEqual(request._json.call_args.args[-1], 400)
        self.assertFalse(request._json.call_args.args[0]["ok"])


class WorkflowSpecEditTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sid = "c" * 32
        self.base = Path(self.tmp.name) / "_workflow" / self.sid
        self.base.mkdir(parents=True)
        self.project_patch = patch.object(app, "PROJECTS", self.tmp.name)
        self.project_patch.start()
        self.addCleanup(self.project_patch.stop)

    def write_session(self, phase="approved", draft=SAMPLE, **extra):
        state = {"idea": "点餐", "phase": phase, "draft": draft, "cycle": 1, "issues": [], "history": [],
                 "feedback": [], "ledger": [], "stage": {"name": "idle", "round": 0, "cursor": 0},
                 "spec_version": app.discussion_obs.spec_fingerprint(draft), "template": ""}
        state["spec_version"] = app.discussion_obs.spec_fingerprint(draft)
        session = {"id": self.sid, "project_id": "", "kind": "requirements", "revision": 0, "state": state,
                   "run_id": "", "requirements_id": "", "workspace_path": "", "baseline": {}, "updated_at": ""}
        session.update(extra)
        (self.base / "state.json").write_text(json.dumps(session, ensure_ascii=False), encoding="utf-8")
        return session

    def edit(self, draft, revision=0):
        return app._workflow_session({"id": self.sid, "revision": revision, "action": "edit-spec", "draft": draft})

    def test_approved_session_edit_updates_draft_and_version(self):
        self.write_session()
        new = SAMPLE.replace("用户可以下单", "用户可以下单并选择口味")
        out = self.edit(new)
        self.assertTrue(out["ok"])
        self.assertEqual(out["state"]["phase"], "approved")
        self.assertEqual(out["state"]["draft"], new.strip())
        self.assertTrue(out["state"]["user_edited"])
        self.assertEqual(out["state"]["spec_version"], app.discussion_obs.spec_fingerprint(new))
        self.assertEqual(out["edit"]["issues"], [])
        saved = json.loads((self.base / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["state"]["draft"], new.strip())
        self.assertEqual(saved["revision"], 1)

    def test_approved_session_rejects_edit_that_breaks_review(self):
        self.write_session()
        bad = SAMPLE.replace("## 验收条件\n- 下单后 5 分钟内出餐\n", "")
        with self.assertRaises(ValueError) as ctx:
            self.edit(bad)
        self.assertIn("验收条件", str(ctx.exception))
        saved = json.loads((self.base / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["state"]["draft"], SAMPLE)
        self.assertEqual(saved["revision"], 0)

    def test_draft_session_saves_but_records_feedback(self):
        self.write_session(phase="proposal_pick")
        bad = SAMPLE.replace("## 验收条件\n- 下单后 5 分钟内出餐\n", "")
        out = self.edit(bad)
        self.assertEqual(out["state"]["phase"], "proposal_pick")
        self.assertTrue(out["state"]["feedback"])
        self.assertTrue(any("验收条件" in item for item in out["state"]["feedback"]))

    def test_unparseable_draft_is_rejected(self):
        self.write_session()
        with self.assertRaises(ValueError):
            self.edit("# 产品：空\n## 任务目标\n没有需求\n")
        with self.assertRaises(ValueError):
            self.edit("   ")

    def test_edit_marks_design_stale_and_blocks_approval(self):
        self.write_session()
        record = {"requirements_id": self.sid, "project_id": "", "requirements_digest": design_spec.digest(SAMPLE),
                  "markdown": "# 设计\n", "audit": {"ok": True}, "phase": "approved", "mode": "template",
                  "fallback": "", "note": "", "at": ""}
        (self.base / "design.json").write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        new = SAMPLE.replace("支持微信支付", "支持微信支付与支付宝")
        self.edit(new)
        design = json.loads((self.base / "design.json").read_text(encoding="utf-8"))
        self.assertEqual(design["phase"], "stale")
        self.assertTrue(design["stale"])
        self.assertIn("作废", design["stale_reason"])
        with self.assertRaises(ValueError) as ctx:
            app._design_approve({"requirements_id": self.sid})
        self.assertIn("作废", str(ctx.exception))

    def test_published_spec_is_rewritten_and_external_change_is_not_overwritten(self):
        root = Path(self.tmp.name) / "workspace"
        (root / "docs").mkdir(parents=True)
        spec_file = root / "docs" / "design-spec.md"
        spec_file.write_text(SAMPLE.strip() + "\n", encoding="utf-8")
        staged = self.base / "workspace" / "docs"
        staged.mkdir(parents=True)
        (staged / "design-spec.md").write_text(SAMPLE.strip() + "\n", encoding="utf-8")
        self.write_session(workspace_path=str(root), publication={"files": ["docs/design-spec.md"], "time": ""})
        new = SAMPLE.replace("用户可以下单", "用户可以下单并选择口味")
        out = self.edit(new)
        self.assertNotIn("publish_error", out)
        self.assertEqual(spec_file.read_text(encoding="utf-8"), new.strip() + "\n")

        # 用户在外面手工改了工作区文件：编辑规格不覆盖它，如实报冲突
        spec_file.write_text("外部改动\n", encoding="utf-8")
        new2 = SAMPLE.replace("用户可以下单", "用户可以下单并选择规格")
        out2 = self.edit(new2, revision=1)
        self.assertIn("publish_error", out2)
        self.assertEqual(spec_file.read_text(encoding="utf-8"), "外部改动\n")


class WebSpecEditContractTest(unittest.TestCase):
    def test_edit_button_and_editor_rendered(self):
        self.assertIn('id="editSpecBtn"', HTML)
        fn = _between("function renderSpecEditor", "async function saveSpecEdit")
        for marker in ("data-spec-add", "saveSpecEditBtn", "cancelSpecEditBtn", "data-se-remove"):
            self.assertIn(marker, fn, marker)
        render = _between("function renderSpec()", "function requirementImpact")
        self.assertIn("specEditing", render)
        self.assertIn("renderSpecEditor", render)

    def test_save_calls_spec_edit_and_replans(self):
        fn = _between("async function saveSpecEdit", "/* ---------------- 规格面板")
        self.assertIn("/api/spec/edit", fn)
        self.assertIn("manual_req_ids", fn)
        self.assertIn("state.spec = data.spec", fn)
        self.assertIn("rePlan()", fn)
        self.assertIn("source_refs", fn)  # 删需求时对齐任务引用

    def test_manual_ids_flow_through_report_and_export(self):
        reo = _between("async function rePlan", "function renderPlan")
        self.assertIn("manual_req_ids", reo)
        run_fn = _between("async function run(", "function readOrchestrate")
        self.assertIn("manual_req_ids", run_fn)
        spec_fn = _between("function renderSpec()", "function requirementImpact")
        self.assertIn("manualTag", spec_fn)
        export_fn = _between("function buildSpecMarkdown", "function exportSpec")
        self.assertIn('manual: "你亲手修改"', export_fn)

    def test_manual_ids_persist_in_entry(self):
        entry_fn = _between("function collectEntry", "function scheduleEntrySave")
        self.assertIn("spec_manual", entry_fn)
        restore_fn = _between("function restoreEntry", "/* ---------------- 项目工作区")
        self.assertIn("spec_manual", restore_fn)

    def test_draft_panel_has_markdown_editor(self):
        panel = _between('id="ideaDraftPanel"', 'id="specPanel"')
        for marker in ("editIdeaDraftBtn", "ideaDraftText", "ideaDraftSaveBtn", "ideaDraftCancelBtn"):
            self.assertIn(marker, panel, marker)
        fn = _between("async function saveIdeaDraftEdit", "function confirmIdeaDraft")
        self.assertIn("/api/confirm-spec-draft", fn)
        self.assertIn("ideaDraftBase = ideaDraftCurrent", fn)
        self.assertIn("ideaDraftPreviewData = data.preview", fn)

    def test_workflow_session_spec_edit_action(self):
        self.assertIn('data-workflow-action="spec-edit-open"', HTML)
        self.assertIn('data-workflow-action="spec-edit-save"', HTML)
        self.assertIn('data-spec-draft-input', HTML)
        fn = _between("async function saveWorkflowSpecEdit", "function showWorkflowSession")
        self.assertIn("action: \"edit-spec\"", fn)
        self.assertIn("showWorkflowSession(container, updated)", fn)

    def test_design_stale_state_shown_and_approve_disabled(self):
        fn = _between("function designMarkup", "async function generateDesign")
        self.assertIn("stale", fn)
        self.assertIn("已过期", fn)
        self.assertIn("canApprove", fn)


class DegradedDebateKeepsUserDraftTest(unittest.TestCase):
    """模型没回来时的空壳草稿不能盖掉用户已经补好的正文。

    现场：澄清答完 → 提案阶段模型超时 → 退回「快速模板」，功能章只有占位语；
    用户手工把第 3 章补齐后，只要再过一次提案/选方案，attach_debate 原来会
    用空壳整篇覆盖，用户看到的就是「写好了又变回去」。
    """

    SKELETON = ("# 需求规格说明书 · 点餐\n## 3 功能需求\n### 3.1 待补充功能\n\n"
                "（请在这里填写模块名称和明确的功能需求；当前草稿不会替你编造功能）\n"
                "## 8 验收标准\n\n（待补充）\n")

    def _state(self):
        return {"idea": "点餐小程序", "answers": [], "draft": SAMPLE,
                "user_edited": True, "phase": "proposals", "ledger": []}

    def test_degraded_draft_does_not_overwrite_user_text(self):
        state = self._state()
        requirements_workflow.attach_debate(state, {
            "mode": "快速模板（模型降级）",
            "warning": "模型生成失败，已退回快速模板：模型请求超时",
            "draft_markdown": self.SKELETON,
            "proposals": [{"name": "方案 A"}, {"name": "方案 B"}],
        })
        self.assertTrue(state["draft_kept"])
        self.assertEqual(state["draft"], SAMPLE)
        self.assertTrue(parse_spec(state["draft"]).requirements)
        self.assertEqual(state["phase"], "proposal_pick")

    def test_normal_model_draft_still_replaces(self):
        state = self._state()
        requirements_workflow.attach_debate(state, {
            "mode": "模型", "draft_markdown": self.SKELETON,
            "proposals": [{"name": "方案 A"}],
        })
        self.assertFalse(state["draft_kept"])
        self.assertEqual(state["draft"], self.SKELETON)

    def test_degraded_draft_still_fills_when_user_never_edited(self):
        state = self._state()
        state["user_edited"] = False
        requirements_workflow.attach_debate(state, {
            "mode": "快速模板（模型降级）", "warning": "超时",
            "draft_markdown": self.SKELETON, "proposals": [{"name": "方案 A"}],
        })
        self.assertFalse(state["draft_kept"])
        self.assertEqual(state["draft"], self.SKELETON)


if __name__ == "__main__":
    unittest.main()
