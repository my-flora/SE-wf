"""缺陷台账的口径约束。

盯的是「台账到底能证明什么」，不是复述实现：
同一条缺陷跨轮必须是同一条、关掉要有可复核的依据、关了又开与同文件一关一开要被识别成振荡、
以及"仅因这一轮没再报出"不能被当成核销。
"""
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import defect_ledger as ledger
import delivery_workflow as flow


def issue(message, path="app.js", criterion="", task_ids=("T1",), reason=""):
    item = {"message": message, "path": path, "criterion": criterion, "task_ids": list(task_ids)}
    if reason:
        item["reason"] = reason
    return item


def check(criterion="", path="", ok=True, method="unit_tests", test_id=""):
    item = {"kind": "acceptance", "ok": ok, "method": method, "criterion": criterion}
    if path:
        item["path"] = path
    if test_id:
        item["matched_test_id"] = test_id
    return item


def record(cycle, issues, evidence=()):
    return {"cycle": cycle, "issues": list(issues), "evidence": list(evidence)}


class IdentityTest(unittest.TestCase):
    """身份：跨轮稳定的才算同一条，否则台账会把每次复述都算成新缺陷。"""

    def test_fingerprint_matches_delivery_workflow(self):
        # 两边各写一份是为了不互相依赖，口径漂移必须当场红。
        sample = issue("首页白屏", path="a/b.js", criterion="C3", task_ids=("T2", "T1"))
        self.assertEqual(ledger.fingerprint_parts(sample), flow._issue_fingerprint(sample))

    def test_whitespace_and_case_do_not_split_identity(self):
        a = issue("Homepage   Blank")
        b = issue("homepage blank")
        self.assertEqual(ledger.key(a), ledger.key(b))

    def test_different_message_is_different_item(self):
        self.assertNotEqual(ledger.key(issue("白屏")), ledger.key(issue("按钮错位")))

    def test_different_path_is_different_item(self):
        self.assertNotEqual(ledger.key(issue("白屏", path="a.js")), ledger.key(issue("白屏", path="b.js")))

    def test_key_is_plain_string(self):
        # 事件流与前端都直接把它当 key，不能是 tuple。
        self.assertIsInstance(ledger.key(issue("白屏")), str)


class LifecycleTest(unittest.TestCase):
    """状态：开、关、关而复开。"""

    def test_first_appearance_is_open(self):
        data = ledger.build([record(1, [issue("白屏")])])
        self.assertEqual(len(data["items"]), 1)
        item = data["items"][0]
        self.assertEqual(item["status"], ledger.STATUS_OPEN)
        self.assertEqual(item["opened_cycle"], 1)

    def test_same_issue_across_cycles_stays_one_item(self):
        data = ledger.build([record(1, [issue("白屏")]), record(2, [issue("白屏 ")])])
        self.assertEqual(len(data["items"]), 1)
        self.assertEqual(data["items"][0]["last_seen_cycle"], 2)

    def test_disappearance_closes_at_that_cycle(self):
        data = ledger.build([record(1, [issue("白屏")]), record(2, [])])
        item = data["items"][0]
        self.assertEqual(item["status"], ledger.STATUS_CLOSED)
        self.assertEqual(item["closed_cycle"], 2)

    def test_reopen_is_counted(self):
        data = ledger.build([record(1, [issue("白屏")]), record(2, []), record(3, [issue("白屏")])])
        item = data["items"][0]
        self.assertEqual(item["status"], ledger.STATUS_OPEN)
        self.assertEqual(item["reopened_count"], 1)
        self.assertEqual(item["reopened_at"], [3])
        self.assertEqual(item["closed_cycle"], 0)

    def test_reopen_keeps_original_opened_cycle(self):
        data = ledger.build([record(1, [issue("白屏")]), record(2, []), record(4, [issue("白屏")])])
        self.assertEqual(data["items"][0]["opened_cycle"], 1)

    def test_history_is_ordered_independently_of_input_order(self):
        # history 由流程追加，天然有序；这里只保证不给乱序输入产出乱序结论。
        data = ledger.build([record(2, []), record(1, [issue("白屏")])])
        self.assertEqual(data["cycles"], 2)


class ClosureEvidenceTest(unittest.TestCase):
    """结案依据：有证据和没证据必须分开报，不能都算核销。"""

    def test_criterion_check_verifies_closure(self):
        data = ledger.build([
            record(1, [issue("提交后没有提示", criterion="C7")]),
            record(2, [], [check(criterion="C7", test_id="test_submit")]),
        ])
        closure = data["items"][0]["closure"]
        self.assertEqual(closure["strength"], ledger.CLOSURE_VERIFIED)
        self.assertEqual(closure["matched_by"], "criterion")
        self.assertEqual(closure["check"]["matched_test_id"], "test_submit")

    def test_path_check_verifies_closure(self):
        data = ledger.build([
            record(1, [issue("语法错误", path="src/a.js")]),
            record(2, [], [check(path="src/a.js", method="syntax")]),
        ])
        closure = data["items"][0]["closure"]
        self.assertEqual(closure["strength"], ledger.CLOSURE_VERIFIED)
        self.assertEqual(closure["matched_by"], "path")

    def test_silence_alone_is_unverified(self):
        # 这条是本模块最要紧的口径：没再报出 ≠ 修好了。
        data = ledger.build([record(1, [issue("提交后没有提示", criterion="C7")]), record(2, [])])
        item = data["items"][0]
        self.assertEqual(item["status"], ledger.STATUS_CLOSED)
        self.assertEqual(item["closure"]["strength"], ledger.CLOSURE_UNVERIFIED)
        self.assertIn("没再报出", item["closure"]["why"])

    def test_failed_check_does_not_verify(self):
        data = ledger.build([
            record(1, [issue("提交后没有提示", criterion="C7")]),
            record(2, [], [check(criterion="C7", ok=False)]),
        ])
        self.assertEqual(data["items"][0]["closure"]["strength"], ledger.CLOSURE_UNVERIFIED)

    def test_summary_separates_verified_from_unverified(self):
        data = ledger.build([
            record(1, [issue("A 缺证据", path="a.js"), issue("B 有证据", criterion="C7")]),
            record(2, [], [check(criterion="C7")]),
        ])
        stats = ledger.summary(data)
        self.assertEqual(stats["closed"], 2)
        self.assertEqual(stats["verified_closed"], 1)
        self.assertEqual(stats["unverified_closed"], 1)


class MixedDefectTest(unittest.TestCase):
    """混合缺陷：一轮里同时有硬失败、验收缺口、账本错误，不能只看总数。"""

    def setUp(self):
        self.data = ledger.build([
            record(1, [
                issue("语法错误：第 12 行", path="src/a.js"),
                issue("提交后没有提示", criterion="C7"),
                issue("验收引用指向不存在的测试", criterion="C9", reason="acceptance_registration"),
                issue("工作区被修改", reason="test_tampered"),
                issue("按钮文案建议统一", path="src/b.js"),
            ]),
        ])

    def test_total_counts_every_item(self):
        self.assertEqual(ledger.summary(self.data)["total"], 5)

    def test_blocking_uses_metrics_severity(self):
        # 阻断口径统一走 metrics，不在台账里另立一套：否则"能不能交付"会出现两个答案。
        stats = ledger.summary(self.data)
        self.assertEqual(stats["open"], 5)
        self.assertEqual(stats["blocking_open"], 1)
        labels = {item["message"]: item["severity"] for item in self.data["items"]}
        self.assertEqual(labels["工作区被修改"], "blocking")
        self.assertEqual(labels["按钮文案建议统一"], "warning")
        self.assertEqual(labels["语法错误：第 12 行"], "warning")

    def test_clusters_group_by_path_and_tasks(self):
        clusters = ledger.cluster(self.data)
        paths = [c["path"] for c in clusters]
        self.assertEqual(len(paths), len(set(paths) | {""}) - 1 if "" in paths else len(paths))
        self.assertTrue(any(c["path"] == "src/a.js" for c in clusters))

    def test_clusters_carry_blocking_flag(self):
        blocked = [c for c in ledger.cluster(self.data) if c["blocking"]]
        self.assertTrue(blocked)

    def test_cluster_ignores_closed_items(self):
        data = ledger.build([record(1, [issue("白屏")]), record(2, [])])
        self.assertEqual(ledger.cluster(data), [])

    def test_open_task_ids_collects_only_open(self):
        data = ledger.build([
            record(1, [issue("白屏", task_ids=("T1",)), issue("错位", task_ids=("T2",))]),
            record(2, [issue("错位", task_ids=("T2",))]),
        ])
        self.assertEqual(ledger.open_task_ids(data), ["T2"])


class OscillationTest(unittest.TestCase):
    """振荡：停滞检测看"没动"，这里看"一直在动但不收敛"。"""

    def test_same_issue_reopening_is_oscillation(self):
        data = ledger.build([record(1, [issue("白屏")]), record(2, []), record(3, [issue("白屏")])])
        result = ledger.oscillation(data)
        self.assertTrue(result["is_oscillating"])
        self.assertEqual(len(result["reopened"]), 1)
        self.assertIn("白屏", result["hint"])

    def test_reopen_far_outside_window_is_not_oscillation(self):
        data = ledger.build([record(1, [issue("白屏")]), record(2, []), record(9, [issue("白屏")])])
        self.assertFalse(ledger.oscillation(data)["is_oscillating"])

    def test_close_one_open_another_on_same_file_is_churn(self):
        # 改一处坏一处的典型形状：同一文件这轮关掉一条、又新开一条。
        data = ledger.build([
            record(1, [issue("变量名拼错")]),
            record(2, [issue("空指针")]),
        ])
        result = ledger.oscillation(data)
        self.assertTrue(result["is_oscillating"])
        self.assertEqual(len(result["churn"]), 1)
        self.assertEqual(result["churn"][0]["path"], "app.js")

    def test_different_files_are_not_churn(self):
        data = ledger.build([
            record(1, [issue("变量名拼错", path="a.js")]),
            record(2, [issue("空指针", path="b.js")]),
        ])
        self.assertEqual(ledger.oscillation(data)["churn"], [])

    def test_steady_progress_is_not_oscillation(self):
        data = ledger.build([
            record(1, [issue("A"), issue("B")]),
            record(2, [issue("B")]),
            record(3, []),
        ])
        self.assertFalse(ledger.oscillation(data)["is_oscillating"])

    def test_empty_ledger_is_calm(self):
        self.assertFalse(ledger.oscillation(ledger.build([]))["is_oscillating"])


class RenderTest(unittest.TestCase):
    """呈现：台账要被复盘和人工裁决直接读到。"""

    def test_markdown_lists_items_and_stats(self):
        data = ledger.build([record(1, [issue("白屏", path="src/a.js")]), record(2, [])])
        text = ledger.render_markdown(data)
        self.assertIn("缺陷台账", text)
        self.assertIn("白屏", text)
        self.assertIn("仅未再报", text)

    def test_markdown_on_empty_history(self):
        self.assertIn("没有审查记录", ledger.render_markdown(ledger.build([])))

    def test_ledger_is_json_serializable(self):
        data = ledger.build([record(1, [issue("白屏")]), record(2, [])])
        self.assertIsInstance(json.dumps(data, ensure_ascii=False), str)

    def test_missing_keys_do_not_crash(self):
        # 老会话的 history 可能缺 evidence 或缺 cycle，台账是旁路观测，不许拖死流程。
        data = ledger.build([{"issues": [{"message": "白屏"}]}])
        self.assertEqual(len(data["items"]), 1)
        self.assertEqual(data["cycles"], 1)


def _minimal_result():
    """最小可用分解结果：一个任务、一条需求、一条验收。只为了让 state 能起得来。"""
    spec = {
        "spec_id": "SPEC-LOCAL", "product": "账目工具", "goal": "记录账目", "version": "1.0",
        "modules": [], "constraints": [], "acceptance": ["能保存账目"],
        "questions": [], "source_format": "markdown", "raw_chars": 0,
        "requirements": [{"req_id": "R1", "text": "保存账目", "module": "账目", "kind": "functional",
                          "priority": "P1", "section": "功能", "line": 1}],
    }
    tasks = [{
        "task_id": "T1", "title": "实现账目存储", "description": "写入 JSON", "module": "账目",
        "kind": "backend", "deliverable": "ledger/storage.py", "acceptance_criteria": ["能保存账目"],
        "depends_on": [], "suggested_role": "backend", "estimate_days": 1.0, "priority": "P1",
        "source_refs": [{"req_id": "R1", "section": "功能", "line": 1, "quote": "保存账目"}],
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


class WiringTest(unittest.TestCase):
    """接线：审查分支要把台账写进 state，并在振荡时停下来交人，而不是继续返工。"""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.state = flow.start("# 规格原文", _minimal_result(), allow_tests=True)

    def _review_round(self, issues, evidence=(), digest="d1"):
        """跑一轮 review 分支。只替换审查结果与工作区摘要，其余走真实代码。"""
        self.state["status"] = "review"
        with mock.patch.object(flow, "_review", return_value=(list(issues), list(evidence))), \
                mock.patch.object(flow, "_workspace_digest", return_value=digest):
            flow.advance(self.state, self.root, None, None, allow_tests=True)

    def test_review_writes_ledger_into_state(self):
        self._review_round([issue("白屏", path="src/a.js")])
        data = self.state["defect_ledger"]
        self.assertEqual(len(data["items"]), 1)
        self.assertEqual(data["summary"]["open"], 1)

    def test_ledger_accumulates_across_rounds(self):
        self._review_round([issue("白屏", path="src/a.js")], digest="d1")
        self.state["cycle"] = 2
        self._review_round([issue("白屏", path="src/a.js")], digest="d2")
        self.assertEqual(len(self.state["defect_ledger"]["items"]), 1)
        self.assertEqual(self.state["defect_ledger"]["items"][0]["last_seen_cycle"], 2)

    def test_steady_issue_goes_to_repair_not_waiting(self):
        self._review_round([issue("白屏", path="src/a.js")])
        self.assertEqual(self.state["status"], "repair")

    def test_oscillation_stops_for_human(self):
        # 第 1 轮报 A，第 2 轮 A 消失、同文件冒出新问题 B：改一处坏一处的形状。
        self._review_round([issue("变量名拼错", path="src/a.js")], digest="d1")
        self.state["cycle"] = 2
        self._review_round([issue("空指针", path="src/a.js")], digest="d2")
        self.assertEqual(self.state["status"], "waiting")
        self.assertIn("原地来回", self.state["question"])

    def test_oscillation_off_keeps_repairing(self):
        with mock.patch.object(flow, "OSCILLATION_TO_HUMAN", False):
            self._review_round([issue("变量名拼错", path="src/a.js")], digest="d1")
            self.state["cycle"] = 2
            self._review_round([issue("空指针", path="src/a.js")], digest="d2")
        self.assertEqual(self.state["status"], "repair")

    def test_clean_review_marks_delivered(self):
        self._review_round([])
        self.assertEqual(self.state["status"], "delivered")
        self.assertEqual(self.state["defect_ledger"]["summary"]["total"], 0)


if __name__ == "__main__":
    unittest.main()