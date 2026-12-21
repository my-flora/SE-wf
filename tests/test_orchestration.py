"""编排层专项自测：DAG、批次、关键路径、计划版本快照。

这些用例只依赖 graph.py / orchestrator.py / contracts.py，不走 Pipeline，
目的是让"编排"这一层单独跑、单独红，不被流程层的端到端用例淹没。
"""
from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

os.environ["SE_WORKFLOW_OFFLINE"] = "1"

from config import DecomposeConfig, OrchestrateConfig  # noqa: E402
from contracts import (  # noqa: E402
    Batch, BlockedTask, DesignSpec, ExecutionPlan, Requirement, SourceRef, Task, normalize_task_status,
)
from graph import TaskGraph  # noqa: E402
from orchestrator import _by_greedy, orchestrate  # noqa: E402
from pipeline import Pipeline, _tasks_from_payload, diff_plans, plan_delta  # noqa: E402


def _spec() -> DesignSpec:
    return DesignSpec(
        spec_id="SPEC-ORCH",
        product="编排自测",
        requirements=[Requirement(req_id="R-1", text="任务必须可追溯")],
    )


def _task(task_id, deps=(), days=1.0, role="backend", priority="P1") -> Task:
    return Task(
        task_id=task_id,
        title=task_id,
        depends_on=list(deps),
        estimate_days=days,
        suggested_role=role,
        priority=priority,
        deliverable=f"{task_id}.txt",
        acceptance_criteria=[f"{task_id} 可验收"],
        source_refs=[SourceRef(req_id="R-1")],
    )


def _plan(strategy, batches, blocked=(), critical_path=()) -> ExecutionPlan:
    return ExecutionPlan(
        plan_id="PLAN-TEST",
        spec_version="1.0",
        strategy=strategy,
        batches=[Batch(index + 1, 3, list(ids)) for index, ids in enumerate(batches)],
        blocked=list(blocked),
        critical_path=list(critical_path),
    )


class TestOrchestration(unittest.TestCase):
    def test_dag_levels_cycles_and_isolated(self):
        acyclic = TaskGraph([
            _task("A"),
            _task("B", ["A"]),
            _task("C", ["B"]),
            _task("D", ["A"]),
            _task("Q"),
        ])
        self.assertEqual(acyclic.topological_order()[0], "A")
        self.assertEqual(acyclic.levels(), {"A": 1, "B": 2, "C": 3, "D": 2, "Q": 1})
        self.assertEqual(acyclic.isolated(), ["Q"])

        cyclic = TaskGraph([
            _task("X", ["Y"]),
            _task("Y", ["X"]),
            _task("Z"),
        ])
        self.assertEqual(cyclic.cycle_groups(), [["X", "Y"]])
        self.assertEqual(cyclic.cycle_members(), ["X", "Y"])

    def test_missing_dependencies_exposed_in_summary(self):
        graph = TaskGraph([
            _task("A", ["X", "Y"]),
            _task("B", ["X"]),
            _task("C"),
        ])
        expected = {"A": ["X", "Y"], "B": ["X"]}
        self.assertEqual(graph.missing_dependencies(), expected)
        self.assertEqual(graph.summary()["missing_dependencies"], expected)

    def test_critical_path_and_slack(self):
        graph = TaskGraph([
            _task("A", days=2.0),
            _task("B", ["A"], days=3.0),
            _task("C", days=1.0),
            _task("D", ["A"], days=1.0),
        ])
        path, days = graph.critical_path()
        self.assertEqual(path, ["A", "B"])
        self.assertEqual(days, 5.0)
        slack = graph.slack()
        self.assertEqual(slack["A"], 0.0)
        self.assertEqual(slack["B"], 0.0)
        self.assertEqual(slack["C"], 4.0)

    def test_all_critical_paths_when_tied(self):
        graph = TaskGraph([
            _task("A", days=2.0),
            _task("B", ["A"], days=3.0),
            _task("C", days=2.0),
            _task("D", ["C"], days=3.0),
        ])
        paths, days = graph.critical_paths()
        self.assertEqual(paths, [["A", "B"], ["C", "D"]])
        self.assertEqual(days, 5.0)

    def test_deep_chain_does_not_hit_recursion_limit(self):
        size = 2000
        tasks = [
            _task(f"T{i:04d}", [f"T{i - 1:04d}"] if i else [])
            for i in range(size)
        ]
        graph = TaskGraph(tasks)
        self.assertEqual(graph.find_cycle(), [])
        self.assertEqual(len(graph.slack()), size)
        self.assertEqual(graph.redundant_edges(), [])
        path, _ = graph.critical_path()
        self.assertEqual(len(path), size)
        paths, _ = graph.critical_paths()
        self.assertEqual(len(paths), 1)
        self.assertEqual(len(paths[0]), size)

    def test_batches_follow_strategy(self):
        spec = _spec()
        dependency = orchestrate(
            [_task("A"), _task("B", ["A"], role="frontend"), _task("C"), _task("E", role="qa")],
            spec,
            OrchestrateConfig(strategy="dependency_first", max_parallel=3, per_role_wip_limit=0),
        )
        parallel = orchestrate(
            [_task("A"), _task("B", ["A"], role="frontend"), _task("C"), _task("E", role="qa")],
            spec,
            OrchestrateConfig(strategy="max_parallel", max_parallel=3, per_role_wip_limit=1),
        )
        self.assertTrue(dependency.valid, dependency.errors)
        self.assertEqual(dependency.batches[0].task_ids, ["A", "C", "E"])
        self.assertEqual(dependency.critical_path, ["A", "B"])
        # max_parallel 受角色 WIP 限制，第一批不会把两个 backend 同时塞进去
        self.assertEqual(parallel.batches[0].task_ids, ["A", "E"])

    def test_role_wip_limit_applies_to_all_strategies(self):
        spec = _spec()
        roles = {"A": "backend", "B": "backend", "C": "qa"}
        for strategy in ("dependency_first", "role_batch"):
            plan = orchestrate(
                [_task("A", role="backend"), _task("B", role="backend"), _task("C", role="qa")],
                spec,
                OrchestrateConfig(strategy=strategy, max_parallel=3, per_role_wip_limit=1),
            )
            self.assertTrue(plan.valid, plan.errors)
            for batch in plan.batches:
                counts: dict[str, int] = {}
                for tid in batch.task_ids:
                    role = roles[tid]
                    counts[role] = counts.get(role, 0) + 1
                self.assertLessEqual(
                    max(counts.values(), default=0), 1,
                    f"{strategy} 第 {batch.batch_index} 批违反角色 WIP：{batch.task_ids}",
                )

    def test_plan_version_snapshot(self):
        plan = orchestrate(
            [_task("A"), _task("B", ["A"])],
            _spec(),
            OrchestrateConfig(),
            plan_seq=7,
            version=3,
            supersedes={"plan_id": "PLAN-06", "version": 2},
            config_fingerprint="fp-123",
        )
        data = plan.to_dict()
        self.assertEqual(plan.plan_id, "PLAN-07")
        self.assertEqual(data["version"], 3)
        self.assertEqual(data["supersedes"], {"plan_id": "PLAN-06", "version": 2})
        self.assertEqual(data["config_fingerprint"], "fp-123")

    def test_plan_delta_structured_diff(self):
        old = _plan(
            "dependency_first",
            [["A", "B", "D"], ["C"]],
            critical_path=["A", "C"],
        )
        new = _plan(
            "max_parallel",
            [["A", "C", "E"], ["B"]],
            blocked=[BlockedTask("F", "测试阻塞")],
            critical_path=["A", "B"],
        )
        delta = plan_delta(old, new, done_ids={"D"})
        self.assertTrue(delta["changed"])
        self.assertTrue(delta["strategy"]["changed"])
        self.assertEqual(delta["removed"], [{"task_id": "D", "from_batch": 1, "reason": "done"}])
        self.assertEqual(delta["added"], [{"task_id": "E", "batch": 1}])
        self.assertEqual(
            delta["moved"],
            [
                {"task_id": "B", "from_batch": 1, "to_batch": 2},
                {"task_id": "C", "from_batch": 2, "to_batch": 1},
            ],
        )
        self.assertEqual(delta["blocked"]["added"], ["F"])
        self.assertTrue(delta["critical_path"]["changed"])
        self.assertFalse(delta["batch_count"]["changed"])

    def test_diff_plans_keeps_legacy_text(self):
        old = _plan("dependency_first", [["A", "B"], ["C"]], critical_path=["A", "C"])
        new = _plan("max_parallel", [["A"], ["B", "C"]], critical_path=["A", "B"])
        lines = diff_plans(old, new, done_ids={"D"})
        self.assertIn("编排策略：dependency_first → max_parallel", lines)
        self.assertIn("B 由第 1 批调整为第 2 批", lines)
        self.assertEqual(diff_plans(old, old), ["计划内容与上一版一致"])

    def test_diff_plans_reports_critical_path_change(self):
        old = _plan("dependency_first", [["A"]], critical_path=["A", "C"])
        new = _plan("dependency_first", [["A"]], critical_path=["A", "B"])
        self.assertIn("关键路径：[A → C] → [A → B]", diff_plans(old, new))

    def test_require_source_refs_flag_controls_only_missing_source(self):
        spec = _spec()
        loose = _task("A")
        loose.source_refs = []
        incomplete = _task("B")
        incomplete.source_refs = []
        incomplete.deliverable = ""

        normalize_task_status([loose], spec, require_source_refs=True)
        self.assertEqual(loose.status, "pending")
        self.assertIn("无规格出处", loose.pending_reason)

        normalize_task_status([loose], spec, require_source_refs=False)
        self.assertEqual(loose.status, "ready")

        normalize_task_status([incomplete], spec, require_source_refs=False)
        self.assertEqual(incomplete.status, "pending")
        self.assertIn("缺交付物", incomplete.pending_reason)

    def test_payload_tasks_respect_require_source_refs(self):
        raw = [{"task_id": "A", "title": "A", "deliverable": "a.txt", "acceptance_criteria": ["可验收"]}]
        self.assertEqual(_tasks_from_payload(raw, _spec(), require_source_refs=False)[0].status, "ready")
        self.assertEqual(_tasks_from_payload(raw, _spec())[0].status, "pending")

    def test_critical_paths_exposed_in_plan_stats(self):
        plan = orchestrate(
            [
                _task("A", days=2.0),
                _task("B", ["A"], days=3.0),
                _task("C", days=2.0),
                _task("D", ["C"], days=3.0),
            ],
            _spec(),
            OrchestrateConfig(),
        )
        self.assertEqual(plan.stats["critical_paths"], [["A", "B"], ["C", "D"]])

    def test_missing_dependencies_exposed_in_plan_stats(self):
        plan = orchestrate(
            [_task("A", ["X"]), _task("B")],
            _spec(),
            OrchestrateConfig(),
        )
        self.assertEqual(plan.stats["missing_dependencies"], {"A": ["X"]})

    def test_pipeline_result_carries_plan_delta(self):
        with open(os.path.join(ROOT, "examples", "spec_case_a.md"), encoding="utf-8") as source:
            spec_text = source.read()
        result = Pipeline().run(spec_text, DecomposeConfig(), OrchestrateConfig())
        self.assertTrue(result["ok"])
        delta = result["plan_delta"]
        self.assertTrue(delta["changed"])
        self.assertTrue(delta["added"])

    def test_greedy_reports_unplaceable_tasks(self):
        tasks = [_task("A", ["B"]), _task("B", ["A"])]
        batches, fallback = _by_greedy(
            tasks, {"A": 1, "B": 1}, OrchestrateConfig(), set(), False, []
        )
        self.assertEqual(fallback, ["A", "B"])
        self.assertEqual([b.task_ids for b in batches], [["A"], ["B"]])
        self.assertTrue(all("兜底" in batch.rationale for batch in batches))

    def test_greedy_fallback_marks_plan_invalid(self):
        with mock.patch("orchestrator._by_greedy", return_value=([Batch(1, 3, ["A"])], ["A"])):
            plan = orchestrate([_task("A")], _spec(), OrchestrateConfig(strategy="max_parallel"))
        self.assertFalse(plan.valid)
        self.assertTrue(any("兜底批次" in message for message in plan.errors))
        self.assertTrue(any("兜底批次" in line for line in plan.rationale))

    def test_empty_task_list_is_invalid(self):
        plan = orchestrate([], _spec(), OrchestrateConfig())
        self.assertFalse(plan.valid)
        self.assertEqual(plan.batches, [])
        self.assertTrue(any("没有可编排的任务" in message for message in plan.errors))

    def test_all_done_tasks_remain_valid(self):
        task = _task("A")
        task.status = "done"
        plan = orchestrate([task], _spec(), OrchestrateConfig())
        self.assertTrue(plan.valid)
        self.assertEqual(plan.batches, [])


if __name__ == "__main__":
    unittest.main()
