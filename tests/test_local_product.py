import copy
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from local_product import profiles, release, scaffold


SPEC = """# 产品：个人开支记录
## 项目目标
只在本机记录个人开支
## 功能模块
### 记账
- [P0] 记录一笔支出和支付方式
- [P0] 按月份统计
## 约束
- 数据必须保存在本机
## 验收条件
- 可以新增记录并查看月度汇总
"""


def checked_state():
    checks = ["setup", "build", "unit", "smoke", "browser"]
    return {
        "status": "delivered",
        "release_profile": {"key": "local-web"},
        "signoff": {"by": "human", "at": "now"},
        "allow_tests": True,
        "tasks": [{"task_id": "T-01"}, {"task_id": "T-02"}],
        "done": ["T-01", "T-02"],
        "history": [{
            "issues": [],
            "evidence": [
                {"kind": "project_command", "command_kind": kind, "command_id": kind, "ok": True}
                for kind in checks
            ],
        }],
        "criteria": [{"id": "T-01-AC1", "verified": True}, {"id": "T-02-AC1", "verified": True}],
        "checks": {},
        "spec_version": "v1",
    }


class ProfileTest(unittest.TestCase):
    def test_profile_is_loaded(self):
        profile = profiles.get_profile("local-web")
        self.assertEqual(profile["key"], "local-web")
        self.assertEqual(profile["required_checks"],
                         ["setup", "build", "unit", "smoke", "browser"])
        self.assertIn("FastAPI", profile["stack"]["framework"])
        self.assertTrue(profiles.get_profile("missing") is None)

    def test_profile_key_defaults_and_rejects_unknown(self):
        self.assertEqual(profiles.normalize_profile_key(""), "prototype")
        self.assertEqual(profiles.normalize_profile_key("prototype"), "prototype")
        self.assertEqual(profiles.normalize_profile_key("local-web"), "local-web")
        with self.assertRaises(ValueError):
            profiles.normalize_profile_key("unknown")

    def test_snapshot_has_stable_fields(self):
        profile = profiles.get_profile("local-web")
        snapshot = profiles.profile_snapshot(profile)
        self.assertEqual(snapshot["key"], "local-web")
        self.assertIn("constraints", snapshot)
        self.assertEqual(snapshot["required_checks"], profile["required_checks"])
        self.assertEqual(profiles.profile_snapshot(None)["key"], "prototype")


class ProfileConstraintsTest(unittest.TestCase):
    def test_constraints_are_injected_into_spec_without_changing_requirements(self):
        profile = profiles.get_profile("local-web")
        before = len(SPEC.splitlines())
        result = profiles.apply_profile_constraints(SPEC, profile)
        from spec_parser import parse_spec
        parsed = parse_spec(result)
        self.assertEqual(len(parse_spec(SPEC).requirements), len(parsed.requirements))
        self.assertTrue(any(item.startswith("本地成品模式：") for item in parsed.constraints))
        self.assertEqual(result, profiles.apply_profile_constraints(result, profile))

    def test_unsupported_features_are_detected(self):
        profile = profiles.get_profile("local-web")
        spec = SPEC.replace("## 约束", "- [P1] 支持用户登录\n- [P1] 支持云端同步\n\n## 约束")
        found = profiles.spec_violations(spec, profile)
        self.assertTrue(any(item["term"] == "登录" for item in found))
        self.assertTrue(any(item["term"] == "云端同步" for item in found))
        # Locally recording a payment method is data, not an online payment feature.
        self.assertFalse(any(item["term"] in {"支付", "支付方式"} for item in found))

    def test_negated_requirements_are_not_violations_but_auth_gates_are(self):
        profile = profiles.get_profile("local-web")
        spec = SPEC.replace(
            "## 约束",
            "- [P1] 页面样式、脚本和字体由发布包本地提供，不引用 CDN\n"
            "- [P1] 不需要登录\n"
            "- [P1] 不支持扫码登录\n"
            "- [P1] 不允许未登录用户访问\n"
            "- [P1] 支持用户登录\n\n## 约束",
        )
        found = profiles.spec_violations(spec, profile)
        login_texts = [item["text"] for item in found if item["term"] == "登录"]
        self.assertTrue(any("不允许未登录用户访问" in text for text in login_texts))
        self.assertTrue(any("支持用户登录" in text for text in login_texts))
        self.assertFalse(any("不需要登录" in text for text in login_texts))
        self.assertFalse(any("不支持扫码登录" in text for text in login_texts))
        self.assertFalse(any(item["term"] == "CDN" for item in found))

    def test_negated_list_of_external_services_is_not_flagged(self):
        profile = profiles.get_profile("local-web")
        spec = SPEC.replace(
            "## 约束",
            "- [P1] 单用户运行应用时，系统不请求 CDN、外部 API、短信、支付、地图或云端同步服务。\n\n## 约束",
        )
        self.assertEqual(profiles.spec_violations(spec, profile), [])
        positive = SPEC.replace(
            "## 约束",
            "- [P1] 系统请求 CDN 或云端同步服务。\n\n## 约束",
        )
        terms = {item["term"] for item in profiles.spec_violations(positive, profile)}
        self.assertTrue({"CDN", "云端同步"} <= terms)

    def test_injected_constraints_do_not_trigger_the_gate(self):
        profile = profiles.get_profile("local-web")
        result = profiles.apply_profile_constraints(SPEC, profile)
        self.assertEqual(profiles.spec_violations(result, profile), [])


class ScaffoldTest(unittest.TestCase):
    def test_materialize_into_empty_directory(self):
        profile = profiles.get_profile("local-web")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "product"
            root.mkdir()
            copied = scaffold.materialize(root, "测试账本", project_id="a" * 32, profile=profile)
            self.assertIn("start.bat", copied)
            batch = (root / "start.bat").read_bytes()
            self.assertTrue(batch.startswith(b"@echo off\r\n"))
            self.assertIn(b"\r\n", batch)
            self.assertNotIn(b"\n", batch.replace(b"\r\n", b""))
            self.assertFalse(batch.startswith(b"\xef\xbb\xbf"))
            self.assertIn("launcher.py", copied)
            self.assertIn("workflow-checks.json", copied)
            self.assertTrue((root / "app" / "main.py").is_file())
            self.assertGreater((root / "app" / "static" / "htmx.min.js").stat().st_size, 10000)
            product = json.loads((root / "product.json").read_text(encoding="utf-8"))
            self.assertEqual(product["name"], "测试账本")
            self.assertEqual(product["slug"], scaffold.app_slug("测试账本", "a" * 32))
            self.assertNotIn("__PRODUCT_NAME__", (root / "README.md").read_text(encoding="utf-8"))
            checks = json.loads((root / "workflow-checks.json").read_text(encoding="utf-8"))
            kinds = {entry["kind"] for entry in checks["commands"]}
            self.assertEqual(kinds, {"setup", "build", "unit", "smoke", "browser"})
            self.assertTrue(any("project_python" in entry["argv"] for entry in checks["commands"]))

    def test_nonempty_target_is_refused(self):
        profile = profiles.get_profile("local-web")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "product"
            root.mkdir()
            (root / "existing.txt").write_text("x", encoding="utf-8")
            with self.assertRaises(ValueError):
                scaffold.materialize(root, "测试", profile=profile)


class ReleaseTest(unittest.TestCase):
    def test_gate_passes_only_for_complete_signed_verified_state(self):
        self.assertEqual(release.gate_issues(checked_state()), [])
        checks = [
            ("signoff", lambda s: s.pop("signoff"), "尚未人工签收"),
            ("status", lambda s: s.update(status="review"), "尚未通过独立审查"),
            ("done", lambda s: s["done"].pop(), "仍有任务未完成"),
            ("allow_tests", lambda s: s.update(allow_tests=False), "未授权执行项目命令"),
            ("check", lambda s: s["history"][0]["evidence"].pop(), "缺少通过的检查"),
            ("criteria", lambda s: s["criteria"][0].update(verified=False), "验收条件没有证据"),
            ("known", lambda s: s.update(known_issues=[{"message": "x"}]), "带已知问题交付"),
        ]
        for name, mutate, expected in checks:
            with self.subTest(name=name):
                state = copy.deepcopy(checked_state())
                mutate(state)
                self.assertTrue(any(expected in reason for reason in release.gate_issues(state)))

    def test_package_excludes_runtime_data_secrets_and_cache(self):
        profile = profiles.get_profile("local-web")
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "product"
            workspace.mkdir()
            scaffold.materialize(workspace, "测试账本", project_id="b" * 32, profile=profile)
            (workspace / ".env").write_text("secret", encoding="utf-8")
            (workspace / ".env.example").write_text("APP_DATA_DIR=", encoding="utf-8")
            (workspace / ".venv").mkdir()
            (workspace / ".venv" / "x").write_text("x", encoding="utf-8")
            (workspace / "data").mkdir()
            (workspace / "data" / "app.db").write_bytes(b"db")
            (workspace / "logs").mkdir()
            (workspace / "logs" / "a.log").write_text("log", encoding="utf-8")
            (workspace / "docs").mkdir()
            (workspace / "docs" / "design-spec.md").write_text("# 测试规格\n", encoding="utf-8")
            (workspace / "__pycache__").mkdir()
            (workspace / "__pycache__" / "x.pyc").write_bytes(b"x")
            relative = {path.relative_to(workspace).as_posix() for path in release.release_files(workspace)}
            self.assertIn(".gitignore", relative)
            self.assertIn(".env.example", relative)
            self.assertNotIn(".env", relative)
            self.assertFalse(any(name.startswith(".venv/") for name in relative))
            self.assertFalse(any(name.startswith("data/") for name in relative))
            self.assertFalse(any(name.startswith("logs/") for name in relative))
            self.assertFalse(any("__pycache__" in name for name in relative))
            self.assertEqual(release.package_issues(workspace), [])
            state = checked_state()
            archive = Path(tmp) / "release.zip"
            built = release.build_package(workspace, archive, product="测试账本", version="1.0.0",
                                          state=state, profile=profile)
            self.assertTrue(archive.is_file())
            self.assertEqual(built["sha256"], release._digest(archive))
            with zipfile.ZipFile(archive) as zipped:
                names = set(zipped.namelist())
                self.assertIn("start.bat", names)
                self.assertTrue(zipped.read("start.bat").startswith(b"@echo off\r\n"))
                self.assertIn("release-manifest.json", names)
                self.assertIn(".se-workflow/verification.json", names)
                self.assertNotIn(".env", names)
                self.assertFalse(any(name.startswith("data/") for name in names))
                manifest = json.loads(zipped.read("release-manifest.json").decode("utf-8"))
                self.assertEqual(manifest["product"], "测试账本")
                self.assertEqual(manifest["profile"]["key"], "local-web")
                self.assertIn("checks", manifest)

    def test_protected_files_cannot_be_rewritten(self):
        profile = profiles.get_profile("local-web")
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "product"
            workspace.mkdir()
            scaffold.materialize(workspace, "测试", profile=profile)
            hashes = release.protected_hashes(workspace)
            self.assertEqual(release.protected_issues(workspace, hashes), [])
            (workspace / "launcher.py").write_text("# changed", encoding="utf-8")
            self.assertTrue(release.protected_issues(workspace, hashes))

    def test_required_platform_checks_can_be_extended_but_not_removed(self):
        profile = profiles.get_profile("local-web")
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "product"
            workspace.mkdir()
            scaffold.materialize(workspace, "测试", profile=profile)
            manifest = workspace / "workflow-checks.json"
            signatures = release.platform_check_signatures(workspace)
            self.assertEqual(release.platform_check_issues(workspace, signatures), [])
            data = json.loads(manifest.read_text(encoding="utf-8"))
            data["commands"].append({"id": "extra", "kind": "unit", "argv": ["project_python", "-c", "print(1)"]})
            manifest.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            self.assertEqual(release.platform_check_issues(workspace, signatures), [])
            data["commands"] = [entry for entry in data["commands"] if entry["id"] != "browser"]
            manifest.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            self.assertTrue(any("browser" in item for item in release.platform_check_issues(workspace, signatures)))

    def test_unsafe_zip_path_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "bad.zip"
            with zipfile.ZipFile(archive, "w") as zipped:
                zipped.writestr("../escape.txt", "x")
            with self.assertRaises(ValueError):
                release._safe_extract(archive, Path(tmp) / "out")


if __name__ == "__main__":
    unittest.main()
