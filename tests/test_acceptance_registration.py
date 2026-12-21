"""验收检查登记的确定性纠错与失败样例回灌。

钉住的几件事：
- 业务目录里的同置测试（test_*.py）能被识别、被发现、能通过 unit_test 验收；
- 模型手写的完整 ID 如果缺模块前缀但唯一匹配，自动补全；对不上时把可选 ID 列出来；
- 被拒的原始提交会留在 transcript 里回灌给下一轮（previous_rejected_checks / valid_check_targets），
  不再只给一句没有上下文的错误；
- 同置测试文件也进测试基线，返工期间改松会被判篡改。
"""
import copy
import json
import tempfile
import unittest
from pathlib import Path

import delivery_workflow as delivery
from spec_parser import parse_spec

SPEC = """# 产品：资料上传
## 项目目标
按课程上传资料
## 功能模块
### 资料
- 支持上传 PPT/PDF/Word 并返回 file_id
## 验收条件
- 上传成功返回 file_id
"""

TEST_SOURCE = (
    "import unittest\n"
    "\n"
    "class UploadApiTest(unittest.TestCase):\n"
    "    def test_upload_ppt(self):\n"
    "        self.assertTrue(True)\n"
    "    def test_missing_course(self):\n"
    "        self.assertTrue(True)\n"
)

TEST_PATH = "backend/materials/test_upload_api.py"
FULL_ID = "backend.materials.test_upload_api.UploadApiTest.test_upload_ppt"


class Client:
    def __init__(self, respond):
        self.respond = respond

    def chat_json(self, system, context):
        return self.respond(system, json.loads(context))


def delivery_result():
    spec = parse_spec(SPEC).to_dict()
    first = spec["requirements"][0]
    task = {
        "task_id": "T-01", "title": "上传接口", "description": "按课程上传资料", "module": "资料", "kind": "backend",
        "suggested_role": "backend", "deliverable": "上传接口与测试", "estimate_days": 1, "status": "ready",
        "acceptance_criteria": ["支持上传并返回 file_id"], "depends_on": [],
        "files_allowed": ["backend/materials/**"], "files_forbidden": [],
        "source_refs": [{"req_id": first["req_id"], "section": "", "line": 0, "quote": first["text"]}],
    }
    return {"spec": spec, "tasks": [task],
            "plan": {"plan_id": "P1", "version": 1, "batches": [{"batch_index": 1, "task_ids": ["T-01"]}], "blocked": []}}


class TestModuleMappingTest(unittest.TestCase):
    def test_tests_dir_keeps_legacy_prefix_and_colocated_uses_full_dotted_name(self):
        self.assertEqual(delivery._test_module("tests/test_home.py"), "test_home")
        self.assertEqual(delivery._test_module("tests/api/test_home.py"), "api.test_home")
        self.assertEqual(delivery._test_module(TEST_PATH), "backend.materials.test_upload_api")
        self.assertIsNone(delivery._test_module("backend/materials/upload_api.py"))
        self.assertIsNone(delivery._test_module("backend/materials/test_upload_api.txt"))
        self.assertIsNone(delivery._test_module("backend/my-dir/test_upload_api.py"))

    def test_test_files_lists_tests_dir_and_colocated_files(self):
        names = {"tests/test_a.py": [], "tests/helper.py": [], "backend/materials/test_upload_api.py": [],
                 "backend/materials/upload_api.py": [], "docs/test_notes.md": []}
        self.assertEqual(delivery._test_files(names),
                         ["backend/materials/test_upload_api.py", "tests/test_a.py"])


class WorkerChecksTest(unittest.TestCase):
    def setUp(self):
        self.state = delivery.start(SPEC, delivery_result())
        self.task = self.state["tasks"][0]

    def test_colocated_check_normalizes_unambiguous_suffix(self):
        files = {TEST_PATH: TEST_SOURCE}
        action = {"id": "T-01-AC1", "path": TEST_PATH, "check": "unit_test",
                  "expected": "test_upload_api.UploadApiTest.test_upload_ppt"}
        checks = delivery._worker_checks(self.state, self.task, Path("."), [action], files)
        self.assertEqual(checks[0]["expected"], FULL_ID)
        self.assertEqual(checks[0]["method"], "unit_test")
        self.assertEqual(checks[0]["path"], TEST_PATH)

    def test_tests_prefix_in_expected_is_normalized_automatically(self):
        # 模型把 tests/ 目录前缀也写进模块名时自动归一化，不再打回整批提交等用户处理。
        path = "tests/e2e/test_acceptance.py"
        source = ("import unittest\nclass E2eAcceptanceTest(unittest.TestCase):\n"
                  "    def test_upload(self):\n        self.assertTrue(True)\n")
        action = {"id": "T-01-AC1", "path": path, "check": "unit_test",
                  "expected": "tests.e2e.test_acceptance.E2eAcceptanceTest.test_upload"}
        checks = delivery._worker_checks(self.state, self.task, Path("."), [action], {path: source})
        self.assertEqual(checks[0]["expected"], "e2e.test_acceptance.E2eAcceptanceTest.test_upload")

    def test_colocated_check_rejects_unknown_method_but_lists_available_ids(self):
        files = {TEST_PATH: TEST_SOURCE}
        action = {"id": "T-01-AC1", "path": TEST_PATH, "check": "unit_test",
                  "expected": "UploadApiTest.test_does_not_exist"}
        with self.assertRaises(delivery.InvalidAcceptanceCheck) as caught:
            delivery._worker_checks(self.state, self.task, Path("."), [action], files)
        message = str(caught.exception)
        self.assertIn("可选 ID", message)
        self.assertIn(FULL_ID, message)
        self.assertIn("backend.materials.test_upload_api.UploadApiTest.test_missing_course", message)

    def test_ambiguous_suffix_lists_options_instead_of_guessing(self):
        source = TEST_SOURCE + "\nclass OtherTest(unittest.TestCase):\n    def test_upload_ppt(self):\n        pass\n"
        files = {TEST_PATH: source}
        action = {"id": "T-01-AC1", "path": TEST_PATH, "check": "unit_test", "expected": "test_upload_ppt"}
        with self.assertRaises(delivery.InvalidAcceptanceCheck) as caught:
            delivery._worker_checks(self.state, self.task, Path("."), [action], files)
        message = str(caught.exception)
        self.assertIn(FULL_ID, message)
        self.assertIn("backend.materials.test_upload_api.OtherTest.test_upload_ppt", message)

    def test_unit_test_path_must_be_test_file(self):
        files = {"backend/materials/upload_api.py": "def f():\n    return 1\n"}
        action = {"id": "T-01-AC1", "path": "backend/materials/upload_api.py", "check": "unit_test",
                  "expected": "backend.materials.upload_api.UploadApiTest.test_x"}
        with self.assertRaises(delivery.InvalidAcceptanceCheck) as caught:
            delivery._worker_checks(self.state, self.task, Path("."), [action], files)
        self.assertIn("test_*.py", str(caught.exception))

    def test_unknown_id_with_text_is_registered_as_supplementary_criterion(self):
        # 模型给补充验收自拟 id（如 T-20-AC1b）+ text 时不应整单拒绝，按新增条件收下。
        files = {"workflow-checks.json": json.dumps({"commands": [
            {"id": "smoke", "kind": "smoke", "argv": ["python", "app.py"]}]})}
        action = {"id": "T-01-AC1b", "text": "补充：启动脚本可用于冒烟", "path": "workflow-checks.json",
                  "check": "project_command", "expected": "smoke"}
        checks = delivery._worker_checks(self.state, self.task, Path("."), [action], files)
        self.assertEqual(checks[0]["criterion"]["task_id"], "T-01")
        self.assertEqual(checks[0]["criterion"]["origin"], "executor")
        self.assertEqual(checks[0]["expected"], "smoke")
        self.assertTrue(checks[0]["criterion"]["id"].startswith("T-01-EXEC-"))

    def test_unknown_id_without_text_is_auto_registered_with_generated_label(self):
        # 引用不存在的条件 ID 又没给说明时，系统自动按新增验收条件收下并生成可读标签，
        # 不再把整批提交打回、耗尽额度后停下来问用户。
        action = {"id": "T-01-AC9", "path": "tests/test_counter.py", "check": "syntax", "expected": "syntax"}
        files = {"tests/test_counter.py": "import unittest\n"}
        checks = delivery._worker_checks(self.state, self.task, Path("."), [action], files)
        self.assertEqual(checks[0]["criterion"]["task_id"], "T-01")
        self.assertEqual(checks[0]["criterion"]["origin"], "executor")
        self.assertTrue(checks[0]["criterion"]["id"].startswith("T-01-EXEC-"))
        self.assertIn("tests/test_counter.py", checks[0]["criterion"]["text"])
        self.assertEqual(checks[0]["expected"], "syntax")

    def test_manifest_command_mismatch_lists_declared_ids(self):
        manifest = json.dumps({"commands": [
            {"id": "unit", "kind": "unit", "argv": ["python", "-m", "unittest", "discover", "-s", "tests"]},
            {"id": "smoke", "kind": "smoke", "argv": ["python", "app.py"]},
        ]})
        files = {"workflow-checks.json": manifest}
        bad = {"id": "T-01-AC1", "path": "workflow-checks.json", "check": "project_command", "expected": "missing"}
        with self.assertRaises(delivery.InvalidAcceptanceCheck) as caught:
            delivery._worker_checks(self.state, self.task, Path("."), [bad], files)
        message = str(caught.exception)
        self.assertIn("可选 ID", message)
        self.assertIn("smoke", message)
        ok = {**bad, "expected": "smoke"}
        checks = delivery._worker_checks(self.state, self.task, Path("."), [ok], files)
        self.assertEqual(checks[0]["expected"], "smoke")

    def test_uncheckable_syntax_target_is_skipped_not_rejecting_the_batch(self):
        # 小程序页面是 .wxml/.wxss，没有语法命令。以前会 raise 把整批打回，
        # 模型下一轮再交同一条，任务就卡在同一个报错上反复重试。
        files = {"miniprogram/pages/menu/menu.js": "Page({data:{}})"}
        submitted = [
            {"id": "T-01-AC1", "path": "miniprogram/pages/menu/menu.js", "check": "contains",
             "expected": "Page("},
            {"id": "T-01-AC1", "path": "miniprogram/pages/menu/menu.wxml", "check": "syntax",
             "expected": "syntax"},
        ]
        skipped = []
        checks = delivery._worker_checks(self.state, self.task, Path("."), submitted, files, [], skipped)
        self.assertEqual(len(checks), 1)
        self.assertEqual(len(skipped), 1)
        self.assertIn(".wxml", skipped[0])
        self.assertIn("unit_test", skipped[0])

    def test_syntax_expected_written_as_language_name_is_normalized(self):
        files = {"app.js": "const a = 1;"}
        action = {"id": "T-01-AC1", "path": "app.js", "check": "syntax", "expected": "node"}
        checks = delivery._worker_checks(self.state, self.task, Path("."), [action], files)
        self.assertEqual(checks[0]["expected"], "syntax")

    def test_criterion_id_variant_is_resolved_instead_of_rejected(self):
        # AC1 / T-01-AC1 指的同一个条件；只因写法不同就打回整批等于白烧一轮。
        state = self._design_bound_state()
        files = {"app.js": "const a = 1;"}
        for written in ("AC1", "t01ac1", "T-01-AC1"):
            action = {"id": written, "path": "app.js", "check": "contains", "expected": "const"}
            checks = delivery._worker_checks(state, self.task, Path("."), [action], files)
            self.assertEqual(checks[0]["criterion"]["id"], "T-01-AC1", written)

    def test_unresolvable_criterion_id_is_skipped_when_collecting(self):
        state = self._design_bound_state()
        files = {"app.js": "const a = 1;"}
        action = {"id": "T-01-AC99", "path": "app.js", "check": "contains", "expected": "const"}
        skipped = []
        checks = delivery._worker_checks(state, self.task, Path("."), [action], files, [], skipped)
        self.assertEqual(checks, [])
        self.assertIn("T-01-AC99", skipped[0])
        # 只读入口（没有收集列表）仍要严格报错，不能悄悄放过。
        with self.assertRaises(delivery.InvalidAcceptanceCheck):
            delivery._worker_checks(state, self.task, Path("."), [action], files)

    def _design_bound_state(self):
        """施工图已绑定验收映射的形态：此时 Worker 只能引用已批准条件。"""
        state = copy.deepcopy(self.state)
        state["design"] = {"ok": True}
        state["criteria"] = [
            {"id": "DESIGN-AC1", "task_id": "", "origin": "design", "text": "全局设计约束"},
            {"id": "T-01-AC1", "task_id": "T-01", "origin": "design", "text": "上传成功返回 file_id"},
            {"id": "T-01-AC2", "task_id": "T-01", "origin": "design", "text": "非法类型被拒绝"},
        ]
        return state


class UnitTestDiscoveryTest(unittest.TestCase):
    def test_run_unit_tests_discovers_colocated_test_modules(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            package = root / "backend" / "materials"
            package.mkdir(parents=True)
            (package / "__init__.py").write_text("", encoding="utf-8")
            (package / "upload_api.py").write_text("def status():\n    return 200\n", encoding="utf-8")
            (package / "test_upload_api.py").write_text(
                "import unittest\nfrom backend.materials.upload_api import status\n"
                "class UploadApiTest(unittest.TestCase):\n"
                "    def test_status(self):\n        self.assertEqual(status(), 200)\n",
                encoding="utf-8",
            )
            files = {"backend/materials/__init__.py": [], "backend/materials/upload_api.py": [],
                     "backend/materials/test_upload_api.py": []}
            result = delivery._run_unit_tests(root, files)
        self.assertTrue(result["ok"], result["detail"])
        self.assertEqual(result["passed"], ["backend.materials.test_upload_api.UploadApiTest.test_status"])

    def test_colocated_tests_are_frozen_in_baseline(self):
        state = delivery.start(SPEC, delivery_result())
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "backend" / "materials").mkdir(parents=True)
            target = root / TEST_PATH
            target.write_text(TEST_SOURCE, encoding="utf-8")
            state["files"] = {TEST_PATH: ["T-01"]}
            _, tampered = delivery._tests_baseline(state, root)
            self.assertEqual(tampered, [])
            target.write_text(TEST_SOURCE.replace("assertTrue(True)", "pass"), encoding="utf-8")
            _, tampered = delivery._tests_baseline(state, root)
        self.assertEqual(tampered, [TEST_PATH])


class CheckFeedbackTest(unittest.TestCase):
    def test_rejected_checks_are_fed_back_with_valid_targets(self):
        state = delivery.start(SPEC, delivery_result())
        task = state["tasks"][0]
        seen = {}

        def response(prompt, context):
            step = context["actions_used"]
            if step == 0:
                return {"action": "write", "path": TEST_PATH, "content": TEST_SOURCE}
            if step == 1:
                return {"action": "criteria", "checks": [{
                    "id": "T-01-AC1", "path": TEST_PATH, "check": "unit_test",
                    "expected": "UploadApiTest.test_does_not_exist",
                }]}
            if step == 2:
                seen["error"] = context.get("previous_check_error", "")
                seen["rejected"] = context.get("previous_rejected_checks")
                seen["targets"] = context.get("valid_check_targets")
                return {"action": "finish", "checks": [{
                    "id": "T-01-AC1", "path": TEST_PATH, "check": "unit_test",
                    "expected": "UploadApiTest.test_upload_ppt",
                }]}
            raise AssertionError("unexpected extra call")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files, checks, transcript = delivery._run_worker(
                state, task, root, Client(response), 1, [], {}, [], delivery.TOOL_CALL_LIMIT)
        self.assertEqual(files[TEST_PATH], TEST_SOURCE)
        self.assertIn("可选 ID", seen["error"])
        self.assertEqual(seen["rejected"][0]["expected"], "UploadApiTest.test_does_not_exist")
        self.assertEqual(seen["targets"]["unit_test_paths"][0]["path"], TEST_PATH)
        self.assertIn(FULL_ID, seen["targets"]["unit_test_paths"][0]["ids"])
        self.assertEqual([c["expected"] for c in checks], [FULL_ID])
        self.assertTrue(any(entry.get("rejected_checks") for entry in transcript))

    def test_resumed_draft_keeps_previous_error_and_offers_targets(self):
        state = delivery.start(SPEC, delivery_result())
        task = state["tasks"][0]
        previous_error = "checks[0].expected 须填写与 path 对应的完整 unittest ID"
        rejected = [{"id": "T-01-AC1", "path": TEST_PATH, "check": "unit_test",
                     "expected": "test_upload_api.UploadApiTest.test_upload_ppt"}]
        transcript = [{"action": {"action": "criteria"}, "rejected_checks": rejected,
                       "result": {"error": previous_error}, "check_error": previous_error}]
        seen = {}

        def response(prompt, context):
            step = context["actions_used"]
            if step == 1:
                seen["error"] = context.get("previous_check_error", "")
                seen["rejected"] = context.get("previous_rejected_checks")
                seen["targets"] = context.get("valid_check_targets")
                return {"action": "finish", "checks": rejected}
            raise AssertionError("unexpected extra call")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files, checks, _ = delivery._run_worker(
                state, task, root, Client(response), 1, transcript, {TEST_PATH: TEST_SOURCE}, [], delivery.TOOL_CALL_LIMIT)
        self.assertEqual(seen["error"], previous_error)
        self.assertEqual(seen["rejected"], rejected)
        self.assertIn(FULL_ID, seen["targets"]["unit_test_paths"][0]["ids"])
        self.assertEqual([c["expected"] for c in checks], [FULL_ID])


if __name__ == "__main__":
    unittest.main()
