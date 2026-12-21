"""挂卷接口 + 结构化验收的接线。

这三处是同一种毛病的三个面：**状态说一套、磁盘是另一套**。
1. `POST /api/project/external-suite` 以前只改 project/state 里的字符串，不把卷子
   搬进工作区 → 界面「已挂载」、审查「卷子目录不存在」判失败。
2. `_external_suite_status` 只要有名字就报 attached → 把上面那种不一致藏起来。
3. `start()` 的 SPEC-AC 只读拍平后的 `spec["acceptance"]`，第 8 章表格的
   「验证方式 / 优先级」在进入执行链路的一刻就丢了。

测试全部不调模型。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "benchmarks", "adapters"))

import app  # noqa: E402
import attach_suite  # noqa: E402
import delivery_workflow as dw  # noqa: E402

PID = "a" * 32
SID = "b" * 32


def minimal_result(acceptance=None, acceptance_items=None):
    spec = {
        "spec_id": "SPEC-LOCAL", "product": "账目工具", "goal": "记录账目", "version": "1.0",
        "modules": [], "constraints": [], "acceptance": acceptance or ["能保存账目"],
        "acceptance_items": acceptance_items or [],
        "questions": [], "source_format": "markdown", "raw_chars": 0,
        "requirements": [{"req_id": "R1", "text": "保存账目到 JSON 文件", "module": "账目",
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


class SuiteMountBase(unittest.TestCase):
    """临时 PROJECTS：一个项目 + 一个已开的执行会话（含工作区）。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self._patcher = patch.object(app, "PROJECTS", str(self.base / "registry"))
        self._patcher.start()
        self.projects = Path(app.PROJECTS)
        self.workspace = self.projects / "_workflow" / SID / "workspace"
        self.workspace.mkdir(parents=True)
        (self.workspace / "server").mkdir()
        (self.workspace / "server" / "app.py").write_text("print('hi')\n", encoding="utf-8")
        (self.projects / PID).mkdir(parents=True)
        (self.projects / PID / "project.json").write_text(json.dumps({
            "id": PID, "name": "t", "workspace_path": str(self.base / "user"),
            "files": {}, "messages": [], "entry": {}, "workflow": {},
        }, ensure_ascii=False), encoding="utf-8")
        self._write_session({"status": "waiting", "external_suite": "", "release_profile": {"key": "prototype"}})
        self.source = ROOT + "/benchmarks/suites/ordering-contract/tests"

    def tearDown(self):
        self._patcher.stop()
        self._tmp.cleanup()

    def _write_session(self, state):
        path = self.projects / "_workflow" / SID / "state.json"
        path.write_text(json.dumps({
            "id": SID, "project_id": PID, "kind": "delivery", "revision": 1,
            "state": state, "workspace_path": str(self.base / "user"),
        }, ensure_ascii=False), encoding="utf-8")

    def _state(self):
        return json.loads((self.projects / "_workflow" / SID / "state.json").read_text(encoding="utf-8"))["state"]

    def mount(self, payload):
        request = Mock(path="/api/project/external-suite")
        request._read_json.return_value = payload
        request._local_request.return_value = True
        request._json = Mock(side_effect=lambda body, code=200: {"code": code, "body": body})
        with patch.object(attach_suite, "spec_fingerprint", return_value="0" * 12):
            app.Handler.do_POST(request)
        args, kwargs = request._json.call_args
        return args, args[0]


class SuiteMountTest(SuiteMountBase):
    def test_mount_copies_suite_into_workspace(self):
        """以前只写字符串：这一条钉住"真的把目录搬进去"。"""
        _, body = self.mount({"project_id": PID, "session_id": SID, "suite_source": self.source})
        self.assertTrue(body["ok"], body)
        self.assertEqual(body["suite_target"], "ordering-contract")
        self.assertEqual(body["session_applied"], SID)
        target = self.workspace / "ordering-contract"
        self.assertTrue(target.is_dir())
        self.assertTrue((target / "test_public_contract.py").is_file())
        state = self._state()
        self.assertEqual(state["external_suite"], "ordering-contract")
        self.assertIsNone(state["external_baseline"], "换了卷子，旧基线必须作废")
        project = json.loads((self.projects / PID / "project.json").read_text(encoding="utf-8"))
        self.assertEqual(project["external_suite"], "ordering-contract")

    def test_mount_replaces_previous_suite(self):
        """换卷子：旧目录要清掉，不能两个卷子并排留着让人猜哪个在判分。"""
        old = self.workspace / "exam"
        old.mkdir()
        (old / "test_old.py").write_text("def test_old():\n    assert False\n", encoding="utf-8")
        self._write_session({"status": "waiting", "external_suite": "exam",
                            "release_profile": {"key": "prototype"}})
        _, body = self.mount({"project_id": PID, "session_id": SID, "suite_source": self.source})
        self.assertTrue(body["ok"], body)
        self.assertEqual(body.get("removed_previous"), "exam")
        self.assertFalse(old.exists(), "旧卷子目录应当被清掉")
        self.assertTrue((self.workspace / "ordering-contract").is_dir())

    def test_mount_rejects_reserved_target(self):
        """卷子不能叫 tests/：那是测试不可变基线，两层写保护会让模型一条测试都写不了。"""
        _, body = self.mount({"project_id": PID, "session_id": SID,
                              "suite_source": self.source, "suite_target": "tests"})
        self.assertFalse(body["ok"])
        self.assertIn("测试不可变", body["error"])
        self.assertFalse((self.workspace / "tests").exists())
        project = json.loads((self.projects / PID / "project.json").read_text(encoding="utf-8"))
        self.assertNotIn("external_suite", project, "校验失败时 project 不能被写入")

    def test_mount_rejects_local_web_profile(self):
        """本地成品 + 外部卷子同开是死局（Jinja 脚手架 + unit 会收集卷子），入口就拒。"""
        self._write_session({"status": "waiting", "external_suite": "",
                            "release_profile": {"key": "local-web"}})
        _, body = self.mount({"project_id": PID, "session_id": SID, "suite_source": self.source})
        self.assertFalse(body["ok"])
        self.assertIn("本地成品", body["error"])
        self.assertFalse((self.workspace / "ordering-contract").exists())


class SuiteStatusTest(unittest.TestCase):
    """配置与磁盘不一致时，状态必须说出来，而不是报「已挂载」。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.workspace = Path(self._tmp.name) / "workspace"
        self.workspace.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def status(self, target, create=False):
        if create:
            (self.workspace / target).mkdir()
        with patch.object(app, "_project_dir", return_value=str(Path(self._tmp.name) / "none")):
            return app._external_suite_status({"project_id": PID}, {"external_suite": target},
                                              workspace=self.workspace)

    def test_missing_directory_is_reported(self):
        self.assertEqual(self.status("ordering-contract")["state"], "attached_missing")

    def test_present_directory_is_attached(self):
        self.assertEqual(self.status("ordering-contract", create=True)["state"], "attached")

    def test_no_target_and_no_project_is_none(self):
        self.assertEqual(self.status("")["state"], "none")


class StageReplaceTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "workspace"
        self.root.mkdir()
        self.source = ROOT + "/benchmarks/suites/ordering-contract/tests"

    def tearDown(self):
        self._tmp.cleanup()

    def test_default_does_not_overwrite(self):
        dest = self.root / "ordering-contract"
        dest.mkdir()
        (dest / "keep.txt").write_text("old", encoding="utf-8")
        name, note = dw.stage_external_suite(self.root, self.source, "ordering-contract")
        self.assertEqual(name, "ordering-contract")
        self.assertIn("未覆盖", note)
        self.assertTrue((dest / "keep.txt").is_file())

    def test_replace_swaps_content(self):
        dest = self.root / "ordering-contract"
        dest.mkdir()
        (dest / "keep.txt").write_text("old", encoding="utf-8")
        name, note = dw.stage_external_suite(self.root, self.source, "ordering-contract", replace=True)
        self.assertEqual(name, "ordering-contract")
        self.assertIn("已替换", note)
        self.assertFalse((dest / "keep.txt").exists())
        self.assertTrue((dest / "test_public_contract.py").is_file())


class StructuredAcceptanceWiringTest(unittest.TestCase):
    """第 8 章表格：验证方式与优先级要跟着进 criteria，不能只留在文档里。"""

    ITEM = {"id": "AC-1", "precondition": "存在未支付订单", "action": "提交并支付",
            "expected": "订单进入待接单", "verify": "接口", "priority": "P0",
            "raw": "| AC-1 | 存在未支付订单 | 提交并支付 | 订单进入待接单 | 接口 | P0 |"}

    def test_spec_criteria_carry_verify_and_priority(self):
        state = dw.start("# 规格", minimal_result(acceptance_items=[self.ITEM]))
        spec = [c for c in state["criteria"] if c["origin"] == "spec"]
        self.assertEqual(len(spec), 1)
        self.assertEqual(spec[0]["id"], "SPEC-AC1")
        self.assertEqual(spec[0]["method"], "接口")
        self.assertEqual(spec[0]["priority"], "P0")
        self.assertEqual(spec[0]["spec_item_id"], "AC-1")
        self.assertEqual(spec[0]["precondition"], "存在未支付订单")
        self.assertIn("验证：接口", spec[0]["text"])

    def test_legacy_bullets_still_use_flat_acceptance(self):
        state = dw.start("# 规格", minimal_result(acceptance=["能保存账目"]))
        spec = [c for c in state["criteria"] if c["origin"] == "spec"]
        self.assertEqual([c["id"] for c in spec], ["SPEC-AC1"])
        self.assertEqual(spec[0]["method"], "审查证据")


class CourseCheckKindsTest(unittest.TestCase):
    """课程档的强制检查类型要显式落进 state；demo 档保持空。"""

    def test_course_defaults_to_wide_checklist(self):
        state = dw.start("# 规格", minimal_result(), gate_profile="course")
        self.assertEqual(state["gate_profile"], "course")
        self.assertEqual(list(state["required_check_kinds"]), list(dw.DEFAULT_COURSE_CHECKS))
        self.assertEqual(set(dw.DEFAULT_COURSE_CHECKS), {"unit", "smoke", "browser"})

    def test_demo_keeps_empty(self):
        state = dw.start("# 规格", minimal_result(), gate_profile="demo")
        self.assertEqual(state["required_check_kinds"], [])

    def test_explicit_kinds_win(self):
        state = dw.start("# 规格", minimal_result(), gate_profile="course", required_check_kinds=["unit"])
        self.assertEqual(state["required_check_kinds"], ["unit"])


class SuiteCaseCountTest(unittest.TestCase):
    def test_counts_test_functions_not_files(self):
        tests, features = attach_suite._suite_files(
            Path(ROOT) / "benchmarks" / "suites" / "ordering-contract" / "tests")
        self.assertEqual(len(tests), 1, "文件确实只有一个")
        self.assertGreater(attach_suite.count_cases(tests, features), 1, "但用例不止一条")

    def test_discover_suites_reports_cases_and_files(self):
        suites = attach_suite.discover_suites()
        target = [s for s in suites if s["path"].endswith("ordering-contract/tests")]
        self.assertEqual(len(target), 1)
        self.assertIn("files", target[0])
        self.assertGreaterEqual(target[0]["cases"], target[0]["files"])


if __name__ == "__main__":
    unittest.main()
