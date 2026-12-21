"""流程二可预期性（ADR-007 Round 2, T6–T8）。

- T6 上下文预算：分层丢弃 + 统计留痕
- T7 可预测性指标：flow_summary 读 state 不算命
- T8 差异视图：只把需要人决策/异常的行捞出来

全部不调模型，只构造 state。
"""
import json
import tempfile
import unittest
from pathlib import Path

import delivery_workflow as dw
import metrics


def minimal_result(requirements=None):
    spec = {
        "spec_id": "SPEC-LOCAL", "product": "账目工具", "goal": "记录账目", "version": "1.0",
        "modules": [], "constraints": [], "acceptance": ["能保存账目"],
        "questions": [], "source_format": "markdown", "raw_chars": 0,
        "requirements": requirements or [
            {"req_id": "R1", "text": "保存账目到 JSON 文件", "module": "账目",
             "kind": "functional", "priority": "P1", "section": "功能", "line": 1}],
    }
    tasks = [{
        "task_id": "T1", "title": "实现账目存储", "description": "写入 JSON", "module": "账目",
        "kind": "backend", "deliverable": "ledger/storage.py", "acceptance_criteria": ["保存账目到 JSON 文件"],
        "depends_on": [], "suggested_role": "backend", "estimate_days": 1.0, "priority": "P1",
        "source_refs": [{"req_id": "R1", "section": "功能", "line": 1, "quote": "保存账目到 JSON 文件"}],
        "status": "ready", "pending_reason": "", "origin": "llm",
    }]
    plan = {
        "plan_id": "PLAN-01", "spec_version": "v1", "strategy": "max_parallel",
        "batches": [{"batch_index": 1, "parallel_limit": 2, "task_ids": ["T1"], "rationale": "单任务单批"}],
        "parallel_groups": [["T1"]], "critical_path": ["T1"], "blocked": [], "rationale": [],
        "stats": {}, "generated_at": "2026-12-06T00:00:00+00:00", "valid": True, "errors": [],
        "version": 1, "supersedes": {}, "config_fingerprint": "abc1234567",
    }
    return {"spec": spec, "tasks": tasks, "plan": plan}


def many_requirements(count, text_len):
    return [{"req_id": f"R{i:03d}", "text": "需" * text_len, "module": "账目", "kind": "functional",
             "priority": "P1", "section": "功能", "line": i} for i in range(1, count + 1)]


class ContextBudgetTest(unittest.TestCase):
    """T6：上下文按层级组织，超限才裁剪，且统计可查。"""

    def setUp(self):
        self.state = dw.start("# 规格", minimal_result())

    def test_context_no_longer_embeds_full_spec(self):
        self.assertNotIn("specification", dw._context(self.state))

    def test_small_context_is_untouched(self):
        context = dw._context(self.state)
        before = json.dumps(context, ensure_ascii=False)
        dw._fit_context(self.state, context)
        self.assertEqual(json.dumps(context, ensure_ascii=False), before)
        self.assertEqual(self.state["context_stats"]["truncated"], 0)

    def test_oversized_context_is_trimmed_under_budget(self):
        self.state["spec"]["requirements"] = many_requirements(90, 400)
        context = dw._context(self.state)
        self.assertGreater(dw._context_chars(context), dw.MAX_CONTEXT_CHARS)
        fitted = dw._fit_context(self.state, context)
        self.assertLessEqual(dw._context_chars(fitted), dw.MAX_CONTEXT_CHARS)
        stats = self.state["context_stats"]
        self.assertEqual(stats["truncated"], 1)
        self.assertIn("requirements:200", stats["steps"])
        self.assertEqual(stats["budget"], dw.MAX_CONTEXT_CHARS)

    def test_requirements_and_files_are_capped_before_truncation(self):
        self.state["spec"]["requirements"] = many_requirements(40, 10)
        context = dw._context(self.state)
        self.assertEqual(len(context["requirements"]), 40)
        self.assertLessEqual(len(context["workspace_files"]), 200)

    def test_issues_are_capped_at_ten(self):
        self.state["issues"] = [{"message": f"问题{i}", "task_ids": ["T1"]} for i in range(15)]
        self.assertEqual(len(dw._context(self.state)["issues"]), 10)


class FlowMetricsTest(unittest.TestCase):
    """T7：会话级指标只读 state，缺数据给 None。"""

    def setUp(self):
        self.state = dw.start("# 规格", minimal_result())

    def test_first_cycle_without_issues_is_first_pass(self):
        summary = metrics.flow_summary(self.state)
        self.assertTrue(summary["first_pass"])
        self.assertEqual(summary["repair_rounds"], 0)
        self.assertEqual(summary["scope_violations"], 0)

    def test_repair_rounds_and_tamper_are_counted(self):
        self.state["cycle"] = 3
        self.state["issues"] = [{"message": "测试被改", "reason": "test_tampered"},
                                {"message": "没依据", "ungrounded": True}]
        summary = metrics.flow_summary(self.state)
        self.assertFalse(summary["first_pass"])
        self.assertEqual(summary["repair_rounds"], 2)
        self.assertEqual(summary["test_tampered"], 1)
        self.assertEqual(summary["ungrounded_issues"], 1)

    def test_files_per_task_median(self):
        self.state["changes"] = {"T1": {"files": ["a.py", "b.py"]}, "T2": {"files": ["c.py"]},
                                 "T3": {"files": []}}
        self.assertEqual(metrics.flow_summary(self.state)["files_per_task_median"], 1.0)

    def test_exec_check_rate_distinguishes_methods(self):
        self.state["checks"] = {
            "T1-AC1": [{"method": "unit_test", "path": "tests/test_a.py"}],
            "T1-AC2": [{"method": "contains", "path": "a.py"}],
        }
        self.assertEqual(metrics.flow_summary(self.state)["criterion_with_exec_check_rate"], 0.5)

    def test_missing_data_returns_none(self):
        summary = metrics.flow_summary({})
        self.assertIsNone(summary["files_per_task_median"])
        self.assertIsNone(summary["criterion_with_exec_check_rate"])
        self.assertIsNone(summary["context_chars_max"])


class DiffViewTest(unittest.TestCase):
    """T8：只暴露需要人决策与异常的条目，超过上限折叠。"""

    def setUp(self):
        self.state = dw.start("# 规格", minimal_result())

    def test_clean_state_has_no_rows(self):
        view = dw.diff_view(self.state)
        self.assertEqual(view["total"], 0)
        self.assertEqual(view["rows"], [])

    def test_question_becomes_decision_row(self):
        self.state["status"] = "waiting"
        self.state["question"] = "是否允许运行项目测试？"
        view = dw.diff_view(self.state)
        self.assertEqual(view["rows"][0]["kind"], "decision")
        self.assertIn("是否允许", view["rows"][0]["text"])

    def test_issues_are_hidden_while_workflow_is_auto_working(self):
        # 执行/返工途中系统正在自己处理，不把中间态问题算成"需要你处理"。
        self.state["status"] = "repair"
        self.state["issues"] = [{"message": "checks[0].id 必须引用已有验收条件", "task_ids": ["T-20"]}]
        self.assertEqual(dw.diff_view(self.state)["total"], 0)

    def test_unverified_criterion_is_listed(self):
        self.state["status"] = "review"
        for criterion in self.state["criteria"]:
            criterion["verified"] = False
        view = dw.diff_view(self.state)
        self.assertTrue(any(row["kind"] == "unverified" for row in view["rows"]))

    def test_unverified_criterion_is_hidden_while_still_executing(self):
        for criterion in self.state["criteria"]:
            criterion["verified"] = False
        self.assertEqual(dw.diff_view(self.state)["total"], 0)

    def test_unverified_criteria_hidden_when_paused_before_any_review(self):
        # 执行失败后停在 waiting、一条审查都没跑过：未验证只是"还没跑到"，
        # 不能算进待处理条数，否则会把"需要你处理 121 条"这种噪音糊到人眼前。
        self.state["status"] = "waiting"
        self.state["question"] = "请补充处理意见以继续。"
        self.state["issues"] = [{"message": "模型输出达到长度上限，内容被截断", "task_ids": ["T-01-S2-S1"]}]
        for criterion in self.state["criteria"]:
            criterion["verified"] = False
        view = dw.diff_view(self.state)
        self.assertEqual([row["kind"] for row in view["rows"]], ["decision", "issue"])

    def test_rows_are_capped_and_hidden_counted(self):
        self.state["status"] = "waiting"
        self.state["issues"] = [{"message": f"问题{i}", "task_ids": ["T1"]} for i in range(20)]
        view = dw.diff_view(self.state, limit=12)
        self.assertEqual(view["total"], 20)
        self.assertEqual(len(view["rows"]), 12)
        self.assertEqual(view["hidden"], 8)

    def test_duplicate_issues_are_collapsed(self):
        self.state["status"] = "waiting"
        self.state["issues"] = [{"message": "同一问题", "task_ids": ["T1"]} for _ in range(3)]
        self.assertEqual(dw.diff_view(self.state)["total"], 1)


class WaitingGuidanceTest(unittest.TestCase):
    """等待态指引：把系统口吻的问题翻成"卡在哪 / 要你做什么 / 可以怎么回"。"""

    def setUp(self):
        self.state = dw.start("# 规格", minimal_result())
        self.state["status"] = "waiting"

    def test_generic_repair_failure_lists_issues_and_reply_drafts(self):
        self.state.update(
            question="当前修复未通过。请补充处理意见以继续。",
            issues=[{"message": "首页按钮没有响应点击", "task_ids": ["T1"]}])
        guide = dw.waiting_guidance(self.state)
        self.assertEqual(guide["title"], "自动修复没有通过审查")
        self.assertIn("T1", guide["detail"])
        self.assertIn("首页按钮没有响应点击", guide["detail"])
        self.assertIn("写", guide["needs"])
        self.assertGreaterEqual(len(guide["suggestions"]), 2)
        self.assertTrue(all(isinstance(item, str) and item for item in guide["suggestions"]))

    def test_acceptance_evidence_missing_explains_three_ways_out(self):
        self.state.update(
            question="部分验收条件没有可直接匹配的证据，已暂停自动返工。请补充验证或修正引用后继续。",
            issues=[{"message": "验收条件 SPEC-AC2 暂无可匹配的通过证据，需要补充测试或指定正确引用。",
                     "task_ids": ["T1"], "criterion": "SPEC-AC2"}])
        guide = dw.waiting_guidance(self.state)
        self.assertIn("验收条件", guide["title"])
        self.assertIn("SPEC-AC2", guide["detail"])
        joined = " ".join(guide["suggestions"])
        self.assertIn("测试", joined)
        self.assertIn("放宽", joined)

    def test_auto_healable_wait_tells_user_not_to_type(self):
        self.state.update(question="模型输出被截断",
                          issues=[{"message": "模型输出达到长度上限，内容被截断", "task_ids": ["T1"]}],
                          can_auto_continue=True)
        guide = dw.waiting_guidance(self.state)
        self.assertIn("自己继续", guide["title"])
        self.assertIn("不用写", guide["needs"])

    def test_payment_wait_says_how_to_retry(self):
        self.state.update(question=dw.PAYMENT_QUESTION, payment_retry_stage="execute", can_retry_payment=True)
        guide = dw.waiting_guidance(self.state)
        self.assertIn("模型账户", guide["title"])
        self.assertIn("重试当前阶段", guide["needs"])

    def test_test_authorization_wait_points_to_checkbox(self):
        self.state.update(question="请确认是否允许运行本次工作区的项目命令和测试。", waiting_for_tests=True)
        guide = dw.waiting_guidance(self.state)
        self.assertIn("授权", guide["title"])
        self.assertIn("信任本次代码并允许构建、启动和测试", guide["needs"])

    def test_session_view_exposes_guidance_only_when_waiting(self):
        import app

        session = {"id": "s1", "kind": "delivery", "state": self.state,
                   "created_at": "2026-12-12T00:00:00+00:00", "revision": 1}
        self.state.update(question="请补充阻塞任务的依赖、出处或验收条件。",
                          issues=[{"message": "缺少依赖", "task_ids": ["T1"]}],
                          plan={"blocked": [{"task_id": "T1", "reason": "缺少依赖"}]})
        view = app._session_view(session)["state"]
        self.assertIn("guidance", view)
        self.assertIn("执行计划", view["guidance"]["title"])
        running = {"id": "s2", "kind": "delivery", "state": {**self.state, "status": "execute"},
                   "created_at": "2026-12-12T00:00:00+00:00", "revision": 1}
        self.assertNotIn("guidance", app._session_view(running)["state"])


class SessionViewMountTest(unittest.TestCase):
    """T7/T8 挂载到会话视图（只读展示，不改状态）。"""

    def test_session_view_exposes_metrics_and_diff_view(self):
        import app

        root = Path(tempfile.mkdtemp())
        state = dw.start("# 规格", minimal_result())
        session = {"id": "s1", "kind": "delivery", "state": state,
                   "created_at": "2026-12-12T00:00:00+00:00", "revision": 1}
        view = app._session_view(session)["state"]
        self.assertIn("metrics", view)
        self.assertIn("diff_view", view)
        self.assertEqual(view["metrics"]["task_count"], 1)
        self.assertEqual(view["diff_view"]["total"], 0)
        self.assertTrue(root.exists())


if __name__ == "__main__":
    unittest.main()