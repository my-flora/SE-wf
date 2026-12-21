import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app
import delivery_workflow
import design_spec
import product_checks
import requirements_workflow
from config import DecomposeConfig, LLMConfig
from pm_agent import PMAgent
from spec_parser import parse_spec


IDEA = "个人开支记录\n目标：只在本机记自己的账\n功能：新增支出记录、按月汇总\n验收：新增后仍可查询"


class ProductChecksLocalTest(unittest.TestCase):
    def _write_manifest(self, root, kinds):
        commands = [
            {"id": kind, "kind": kind, "argv": ["project_python", "-c", "print(1)"]}
            for kind in kinds
        ]
        (root / product_checks.MANIFEST).write_text(
            json.dumps({"commands": commands}, ensure_ascii=False), encoding="utf-8")

    def test_project_python_is_resolved_only_inside_the_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(ValueError):
                product_checks._project_python(root)
            script = root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            script.parent.mkdir(parents=True)
            script.write_text("stub", encoding="utf-8")
            resolved = product_checks._project_python(root)
            self.assertEqual(Path(resolved[0]).resolve(), script.resolve())
            argv = product_checks._argv(["project_python", "-m", "pytest"], root=root)
            self.assertEqual(Path(argv[0]).resolve(), script.resolve())

    def test_manifest_keeps_timeout_and_required_kinds(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_manifest(root, ["setup", "build", "unit", "smoke", "browser"])
            commands = product_checks._manifest(
                root, True, required_kinds=["setup", "build", "unit", "smoke", "browser"])
            self.assertEqual(len(commands), 5)
            data = json.loads((root / product_checks.MANIFEST).read_text(encoding="utf-8"))
            data["commands"][0]["timeout"] = 200
            (root / product_checks.MANIFEST).write_text(json.dumps(data), encoding="utf-8")
            self.assertEqual(product_checks._manifest(root, False)[0]["timeout"], 200)
            data["commands"][0]["timeout"] = -1
            (root / product_checks.MANIFEST).write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaises(ValueError):
                product_checks._manifest(root, False)

    def test_missing_required_check_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_manifest(root, ["unit", "smoke", "browser"])
            with self.assertRaises(ValueError):
                product_checks._manifest(root, True, required_kinds=["setup", "build", "unit", "smoke", "browser"])

    def test_oversized_file_is_refused_with_readable_reason(self):
        """超大文件不许硬拷：直接给可读原因，别让 MemoryError 打断整条流程。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            big = root / "big.bin"
            with big.open("wb") as handle:
                handle.truncate(product_checks.MAX_STAGE_FILE_BYTES + 1)
            result = product_checks.run_worker_command(root, {}, ["project_python", "-c", "print(1)"])
            self.assertFalse(result["ok"])
            self.assertIn("文件过大", result["detail"])
            self.assertIn("big.bin", result["detail"])

    def test_memory_error_becomes_failure_not_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.txt").write_text("x", encoding="utf-8")
            with patch.object(product_checks, "_copy", side_effect=MemoryError()):
                result = product_checks.run_worker_command(root, {}, ["project_python", "-c", "print(1)"])
            self.assertFalse(result["ok"])
            self.assertIn("内存不足", result["detail"])


class LocalFlowTest(unittest.TestCase):
    def setUp(self):
        self.profile = app._project_local_profile({"release_profile": "local-web"})
        self.assertTrue(self.profile)

    def test_empty_workspace_is_required(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app._require_local_workspace(self.profile, root)
            (root / "existing.txt").write_text("x", encoding="utf-8")
            with self.assertRaises(ValueError):
                app._require_local_workspace(self.profile, root)

    def test_model_is_required_for_local_mode(self):
        with patch.object(app, "_LLM_CFG", LLMConfig(api_key="", enabled=False)):
            with self.assertRaises(ValueError):
                app._require_local_model(self.profile, "requirements")
        with patch.object(app, "_LLM_CFG", LLMConfig(api_key="x", enabled=True)), \
                patch.object(app, "_PLAN_CFG", LLMConfig(api_key="x", enabled=True)), \
                patch.object(app, "_RULE_DECOMPOSE", False), \
                patch.object(app, "_RULE_EXECUTE", False):
            app._require_local_model(self.profile, "delivery")

    def test_unsupported_features_block_the_profile(self):
        with self.assertRaises(ValueError):
            app._check_local_spec("## 功能模块\n### 登录\n- [P0] 支持用户登录\n", self.profile)
        app._check_local_spec("## 功能模块\n### 记账\n- [P0] 记录一笔支出和支付方式\n", self.profile)

    def test_requirements_context_carries_fixed_constraints(self):
        state = requirements_workflow.start(IDEA)
        state["release_profile"] = app.local_profiles.profile_snapshot(self.profile)
        context = requirements_workflow._context(state)
        self.assertEqual(context["release_profile"]["key"], "local-web")
        self.assertTrue(context["release_profile"]["constraints"])

    def test_design_template_forces_fixed_stack(self):
        design = design_spec.template(
            "# 产品：测试\n## 功能模块\n### 记账\n- 记录支出\n", product="测试", profile=self.profile)
        self.assertIn("FastAPI", design)
        self.assertNotIn("技术栈：待定", design)

    def test_pm_payload_receives_scaffold_and_stack(self):
        captured = {}

        class FakeClient:
            def chat_json(self, system, context):
                captured["payload"] = json.loads(context)
                return {"tasks": []}

        spec = parse_spec("# 产品：测试\n## 功能模块\n### 记账\n- 记录支出\n")
        PMAgent(FakeClient(), DecomposeConfig()).decompose(spec, profile=self.profile)
        payload = captured["payload"]["spec"]
        self.assertEqual(payload["delivery_profile"]["key"], "local-web")
        self.assertIn("start.bat", payload["project_scaffold"]["files"])

    def test_local_signoff_cannot_be_bypassed_by_demo_profile(self):
        state = {"status": "delivered", "release_profile": {"key": "local-web"},
                 "gate_profile": "demo"}
        self.assertTrue(delivery_workflow.requires_signoff(state))
        with self.assertRaises(ValueError):
            delivery_workflow.deliver_with_issues({"release_profile": {"key": "local-web"}})

    def test_local_requirements_start_keeps_workspace_empty(self):
        # 这条验的是"启动需求会话时，用户绑定目录必须还是空的"。
        # 原来它只把 _LLM_CFG 换成 api_key="test-key"，advance() 于是真的拿这把假钥匙
        # 去请求百炼，返回 401「api key: ****-key is invalid」——报的错跟被测行为毫无关系，
        # 换谁的真 key 都救不了。advance 在这里打桩，测试回到零联网、零额度。
        with tempfile.TemporaryDirectory() as tmp, patch.object(app, "PROJECTS", str(Path(tmp) / "registry")), \
                patch.object(app, "_start_run", return_value=None), \
                patch.object(requirements_workflow, "advance", return_value=None), \
                patch.object(app, "_LLM_CFG", LLMConfig(api_key="test-key", enabled=True)):
            pid = "c" * 32
            root = Path(tmp) / "empty-product"
            root.mkdir()
            app._save_project({"id": pid, "name": "记账", "workspace_path": str(root),
                               "release_profile": "local-web", "entry": {"roles": []}})
            session = app._workflow_session({"kind": "requirements", "project_id": pid, "idea": IDEA})
            self.assertEqual(session["state"]["release_profile"]["key"], "local-web")
            self.assertEqual(session["state"]["template"], "web-app")
            self.assertEqual(list(root.iterdir()), [])

    def test_local_requirements_need_a_workspace_and_model(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(app, "PROJECTS", str(Path(tmp) / "registry")), \
                patch.object(app, "_start_run", return_value=None), \
                patch.object(app, "_LLM_CFG", LLMConfig(api_key="", enabled=False)):
            pid = "d" * 32
            root = Path(tmp) / "empty-product"
            root.mkdir()
            app._save_project({"id": pid, "name": "记账", "workspace_path": str(root),
                               "release_profile": "local-web", "entry": {"roles": []}})
            with self.assertRaises(ValueError):
                app._workflow_session({"kind": "requirements", "project_id": pid, "idea": IDEA})

    def test_local_delivery_refuses_a_pasted_spec(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(app, "PROJECTS", str(Path(tmp) / "registry")), \
                patch.object(app, "_start_run", return_value=None), \
                patch.object(app, "_LLM_CFG", LLMConfig(api_key="test-key", enabled=True)):
            pid = "e" * 32
            root = Path(tmp) / "empty-product"
            root.mkdir()
            app._save_project({"id": pid, "name": "记账", "workspace_path": str(root),
                               "release_profile": "local-web", "entry": {"roles": []}})
            with self.assertRaises(ValueError) as caught:
                app._workflow_session({"kind": "delivery", "project_id": pid, "spec_text": "## 功能模块",
                                       "allow_tests": True})
            self.assertIn("需求规格和设计规格", str(caught.exception))

    def test_user_words_include_clarification_answers_and_local_constraints(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(app, "PROJECTS", str(Path(tmp) / "registry")):
            pid = "f" * 32
            app._save_project({"id": pid, "name": "记账", "release_profile": "local-web",
                               "entry": {"idea_text": "个人开支记录", "roles": []}})
            sid = "1" * 32
            app._write_json(str(app._session_path(sid) / "state.json"), {
                "id": sid, "kind": "requirements", "project_id": pid,
                "state": {
                    "answers": [
                        {"question": "金额规则？", "answer": "金额以元为单位，支持两位小数，输入时自动校验必须为正数"},
                        {"question": "分类？", "answer": "固定预设一组常用分类，并允许用户自行新增和删除分类"},
                    ],
                    "user_decisions": [],
                },
            })
            words = app._user_words(pid)
            self.assertIn("金额以元为单位，支持两位小数，输入时自动校验必须为正数", words)
            self.assertIn("固定预设一组常用分类，并允许用户自行新增和删除分类", words)
            self.assertTrue(any("服务只监听 127.0.0.1" in word for word in words))

    def test_ui_exposes_local_mode_and_release_download(self):
        text = Path("web/index.html").read_text(encoding="utf-8")
        for marker in ("releaseProfile", "data-workflow-release", "本地成品", "/api/release-profiles"):
            self.assertIn(marker, text)


class ContractGrantParserTest(unittest.TestCase):
    """授权栏只接收路径；整句自然语言不能变成一次“授权”。"""

    def test_only_paths_survive_from_a_sentence(self):
        parsed = app._grant_paths({
            "contract_grants": "允许修改 app/models.py 和 migrations/versions/0001_initial.py。"
        })
        self.assertEqual(parsed, ["app/models.py", "migrations/versions/0001_initial.py"])

    def test_globs_are_accepted(self):
        self.assertEqual(app._grant_paths({"contract_grants": "tests/**"}), ["tests/**"])

    def test_prose_absolute_and_parent_paths_are_rejected(self):
        self.assertEqual(app._grant_paths({"contract_grants": "允许修改 和 。"}), [])
        self.assertEqual(app._grant_paths({"contract_grants": r"C:\proj\app\models.py"}), [])
        self.assertEqual(app._grant_paths({"contract_grants": "../secret.py"}), [])


if __name__ == "__main__":
    unittest.main()
