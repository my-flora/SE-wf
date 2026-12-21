"""适配器本身的单测（S3 / S4）：只验翻译和搭台，不起浏览器、不联网、不调模型。

真跑一次题目属于 S5（会烧额度），这里只保证"卷子进来、舞台搭好、结果读得懂"这三件事
没被下次改动悄悄弄坏。
"""
import csv
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
ADAPTERS = ROOT / "benchmarks" / "adapters"
if str(ADAPTERS) not in sys.path:
    sys.path.insert(0, str(ADAPTERS))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import arena  # noqa: E402
import driver  # noqa: E402
import e2edev  # noqa: E402
import nl2repo  # noqa: E402


class ArenaOutcomeTest(unittest.TestCase):
    def test_reads_pytest_counts(self):
        got = arena.outcome({"detail": "198 passed, 3 skipped in 1.01s"})
        self.assertEqual((got["passed"], got["failed"]), (198, 0))

    def test_reads_behave_counts(self):
        got = arena.outcome({"detail": "1 scenario passed, 0 failed, 0 skipped"})
        self.assertEqual(got["passed"], 1)

    def test_reads_single_feature_summary(self):
        got = arena.outcome({"detail": "1 feature passed, 0 failed, 0 skipped"})
        self.assertEqual(got["passed"], 1)

    def test_reads_failures_without_passes(self):
        got = arena.outcome({"detail": "2 failed, 116 passed"})
        self.assertEqual((got["passed"], got["failed"]), (116, 2))

    def test_unreadable_output_is_none(self):
        self.assertIsNone(arena.outcome({"detail": "Took 0min 9.7s"}))


class ArenaRecordTest(unittest.TestCase):
    def test_header_once_and_order_fixed(self):
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / "records" / "score.csv"
            arena.append_record(path, {"run_id": "a", "benchmark": "nl2repo"})
            arena.append_record(path, {"run_id": "b", "benchmark": "e2edev"})
            with path.open(encoding="utf-8-sig") as handle:
                rows = list(csv.reader(handle))
        self.assertEqual(rows[0], list(arena.RECORD_COLUMNS))
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[1][0], "a")

    def test_unknown_column_is_refused(self):
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / "score.csv"
            with self.assertRaises(SystemExit):
                arena.append_record(path, {"run_id": "a", "不存在的字段": 1})


class ArenaWorkspaceTest(unittest.TestCase):
    def test_copy_tree_flattens_and_skips(self):
        with tempfile.TemporaryDirectory() as scratch:
            src = Path(scratch) / "src"
            (src / "info").mkdir(parents=True)
            (src / "a.txt").write_text("a", encoding="utf-8")
            (src / "info" / "b.txt").write_text("b", encoding="utf-8")
            dst = Path(scratch) / "dst"
            copied = arena.copy_tree(src, dst, skip=("info",))
            self.assertEqual(copied, 1)
            self.assertTrue((dst / "a.txt").is_file())
            self.assertFalse((dst / "info").exists())

    def test_workspace_removes_itself(self):
        with arena.workspace("test-") as root:
            (root / "x.txt").write_text("x", encoding="utf-8")
        self.assertFalse(root.exists())

    def test_release_tolerates_missing_path(self):
        with tempfile.TemporaryDirectory() as scratch:
            self.assertTrue(arena.release(Path(scratch) / "已经没了"))


class Nl2RepoTest(unittest.TestCase):
    @staticmethod
    def _make_task(root, module="six"):
        task = Path(root) / module
        (task / "tests").mkdir(parents=True)
        (task / "tests" / "test_x.py").write_text("def test_x():\n    assert True\n", encoding="utf-8")
        (task / "start.md").write_text("题面", encoding="utf-8")
        (task / "test_files.json").write_text('["test_x.py"]', encoding="utf-8")
        (task / "test_commands.json").write_text('["pytest test_x.py"]', encoding="utf-8")
        (task / "reference").mkdir()
        (task / "reference" / ("%s.py" % module)).write_text("VALUE = 1\n", encoding="utf-8")
        return task

    def test_load_task_reports_missing_files(self):
        with tempfile.TemporaryDirectory() as scratch:
            task = self._make_task(scratch)
            (task / "start.md").unlink()
            with self.assertRaises(SystemExit) as ctx:
                nl2repo.load_task(task)
        self.assertIn("start.md", str(ctx.exception))

    def test_stage_puts_suite_and_implementation_side_by_side(self):
        with tempfile.TemporaryDirectory() as scratch:
            task = self._make_task(scratch)
            root = Path(scratch) / "work"
            root.mkdir()
            suite = nl2repo.stage(root, task, task / "reference")
            self.assertEqual(suite, "exam")
            self.assertTrue((root / "exam" / "test_x.py").is_file())
            self.assertTrue((root / "six.py").is_file())

    def test_contamination_is_none_for_unknown_module(self):
        """宿主没装的包必须判"干净"；判反了，负控就永远失效。"""
        with tempfile.TemporaryDirectory() as scratch:
            task = self._make_task(scratch, module="six")
            self.assertIsNone(nl2repo.contamination(task, "这个包一定没装_zzz_9"))

    def test_contamination_reports_installed_module(self):
        with tempfile.TemporaryDirectory() as scratch:
            task = self._make_task(scratch, module="json")
            # json 是标准库：空工作区也能 import，必须被认成污染，而不是"判负成立"
            self.assertTrue(nl2repo.contamination(task, "json"))


class E2EDevRewriteTest(unittest.TestCase):
    def test_rewrites_absolute_paths_and_sleep(self):
        code = (
            'file_path = "/Users/lingyao/proj/index.html"\n'
            'driver.get(f"file:///Users/lingyao/proj/index.html")\n'
            "time.sleep(3)\n"
        )
        out = e2edev.rewrite_paths(code, "file:///D:/tmp/work/index.html")
        self.assertNotIn("/Users/lingyao", out)
        self.assertEqual(out.count("file:///D:/tmp/work/index.html"), 2)
        self.assertIn("time.sleep(0.5)", out)

    def test_does_not_touch_assertions(self):
        out = e2edev.rewrite_paths("assert value == '1'\n", "file:///D:/x/index.html")
        self.assertEqual(out, "assert value == '1'\n")


class E2EDevStageTest(unittest.TestCase):
    @staticmethod
    def _make_project(root):
        project = Path(root) / "E2ESD_Bench_99"
        source = project / "source_projcet"
        (source / "annotation" / "1").mkdir(parents=True)
        (source / "index.html").write_text("<html><body>hi</body></html>", encoding="utf-8")
        (source / "script.js").write_text("var a = 1;\n", encoding="utf-8")
        (source / "info").mkdir()
        (source / "info" / "info.txt").write_text("info", encoding="utf-8")
        (source / "annotation" / "1" / "feature_1.feature").write_text(
            "Feature: f\n  Scenario: s\n    Given x\n", encoding="utf-8")
        (source / "annotation" / "1" / "step_1.py").write_text(
            'from selenium import webdriver\nfile_path = "/Users/a/index.html"\n', encoding="utf-8")
        (project / "requirment_with_tests.json").write_text(
            '{"summary": {"overview": "示例"}, "finegrained_rewith_test": {"1": {}}}',
            encoding="utf-8")
        return project

    def test_scenarios_prefer_annotation_originals(self):
        with tempfile.TemporaryDirectory() as scratch:
            project = self._make_project(scratch)
            cases = e2edev.scenarios(project, "1")
        self.assertEqual([c["name"] for c in cases], ["feature_1"])
        self.assertIn("/Users/a/index.html", cases[0]["steps"])

    def test_stage_writes_features_and_hooks(self):
        with tempfile.TemporaryDirectory() as scratch:
            project = self._make_project(scratch)
            root = Path(scratch) / "work"
            root.mkdir()
            case = e2edev.scenarios(project, "1")[0]
            suite = e2edev.stage(root, project, case)
            self.assertEqual(suite, "features")
            self.assertTrue((root / "features" / "feature_1.feature").is_file())
            self.assertTrue((root / "features" / "steps" / "feature_1.py").is_file())
            hooks = (root / "features" / "environment.py").read_text(encoding="utf-8")
            self.assertIn("SE_OFFLINE", hooks)
            self.assertIn("driver.quit()", hooks)
            self.assertFalse((root / "info").exists())
            steps = (root / "features" / "steps" / "feature_1.py").read_text(encoding="utf-8")
            self.assertNotIn("/Users/a/index.html", steps)

    def test_blank_page_removes_the_ui(self):
        with tempfile.TemporaryDirectory() as scratch:
            project = self._make_project(scratch)
            root = Path(scratch) / "work"
            root.mkdir()
            case = e2edev.scenarios(project, "1")[0]
            e2edev.stage(root, project, case, blank_page=True)
            page = (root / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("hi", page)

    def test_prepare_driver_passes_dir_and_offline_flag(self):
        sentinel = (Path("x") / "chromedriver.exe", "说明")
        with mock.patch.dict(os.environ, {"CHROMEDRIVER_DIR": "D:/somewhere"}, clear=False):
            with mock.patch.object(e2edev.driver, "ensure_driver", return_value=sentinel) as call:
                got = e2edev.prepare_driver()
        self.assertEqual(got, sentinel)
        self.assertTrue(call.call_args.kwargs["allow_download"])

    def test_prepare_driver_respects_offline_switch(self):
        with mock.patch.dict(os.environ, {"SE_DRIVER_OFFLINE": "1"}, clear=False):
            with mock.patch.object(e2edev.driver, "ensure_driver",
                                   return_value=(None, "不许下")) as call:
                self.assertEqual(e2edev.prepare_driver(), (None, "不许下"))
        self.assertFalse(call.call_args.kwargs["allow_download"])


class MissingModulesTest(unittest.TestCase):
    def test_installed_module_is_not_missing(self):
        self.assertEqual(arena.missing_modules(("json",)), [])

    def test_unknown_module_is_reported(self):
        self.assertEqual(arena.missing_modules(("这个包一定没装_zzz_9",)), ["这个包一定没装_zzz_9"])

    def test_nl2repo_refuses_when_pytest_absent(self):
        with tempfile.TemporaryDirectory() as scratch:
            task = Nl2RepoTest._make_task(scratch)
            with mock.patch.object(arena, "missing_modules", return_value=["pytest"]):
                code = nl2repo.check(task)
        self.assertEqual(code, 2)

    def test_e2edev_refuses_when_behave_absent(self):
        with tempfile.TemporaryDirectory() as scratch:
            project = E2EDevStageTest._make_project(scratch)
            with mock.patch.object(arena, "missing_modules", return_value=["behave"]):
                code = e2edev.check(project, "1")
        self.assertEqual(code, 2)


class DriverTest(unittest.TestCase):
    """驱动解析：版本对得上才用，对不上要么下、要么明确说不行。"""

    def test_parse_and_major(self):
        self.assertEqual(driver.parse_version("ChromeDriver 158.0.8127.91 (abc)"), "158.0.8127.91")
        self.assertEqual(driver.parse_version("Google Chrome 158.0.8127.108"), "158.0.8127.108")
        self.assertIsNone(driver.parse_version("no digits here"))
        self.assertEqual(driver.major_of("158.0.1.1"), 158)
        self.assertIsNone(driver.major_of(None))

    def test_pick_version_prefers_major_then_exact(self):
        versions = ["157.0.1.1", "158.0.1.1", "158.0.9.9", "159.0.1.1"]
        self.assertEqual(driver.pick_version(versions, 158), "158.0.9.9")
        self.assertEqual(driver.pick_version(versions, 158, exact="158.0.1.1"), "158.0.1.1")
        self.assertIsNone(driver.pick_version(versions, 200))

    def test_matching_driver_is_reused_without_download(self):
        with tempfile.TemporaryDirectory() as scratch:
            exe = Path(scratch) / driver.driver_name()
            exe.write_bytes(b"")
            old_path = os.environ.get("PATH", "")
            try:
                with mock.patch.object(driver, "chrome_version", return_value="158.0.9.9"), \
                        mock.patch.object(driver, "driver_version", return_value="158.0.1.1"), \
                        mock.patch.object(driver, "download") as download:
                    found, note = driver.ensure_driver(scratch)
                self.assertEqual(found, exe)
                self.assertIn("主版本一致", note)
                self.assertTrue(os.environ["PATH"].startswith(str(Path(scratch))))
                download.assert_not_called()
            finally:
                os.environ["PATH"] = old_path

    def test_mismatched_driver_refuses_when_offline(self):
        with tempfile.TemporaryDirectory() as scratch:
            (Path(scratch) / driver.driver_name()).write_bytes(b"")
            with mock.patch.object(driver, "chrome_version", return_value="152.0.1.1"), \
                    mock.patch.object(driver, "driver_version", return_value="158.0.1.1"):
                found, note = driver.ensure_driver(scratch, allow_download=False)
        self.assertIsNone(found)
        self.assertIn("禁止下载", note)
        self.assertIn("158.0.1.1", note)

    def test_mismatched_driver_downloads_the_right_major(self):
        with tempfile.TemporaryDirectory() as scratch:
            old_path = os.environ.get("PATH", "")
            exe = Path(scratch) / "158.0.9.9" / driver.driver_name()
            exe.parent.mkdir(parents=True)
            exe.write_bytes(b"")
            try:
                with mock.patch.object(driver, "chrome_version", return_value="158.0.9.9"), \
                        mock.patch.object(driver, "driver_version", return_value="152.0.1.1"), \
                        mock.patch.object(driver, "cache_root", return_value=Path(scratch)), \
                        mock.patch.object(driver, "list_versions", return_value=["157.0.1.1", "158.0.9.9"]), \
                        mock.patch.object(driver, "download", return_value=exe) as download:
                    found, note = driver.ensure_driver(scratch, allow_download=True)
                self.assertEqual(found, exe)
                self.assertIn("下载", note)
                download.assert_called_once()
            finally:
                os.environ["PATH"] = old_path


class AttachSuiteTest(unittest.TestCase):
    """自动挂卷子：人配一次（登记），之后同规格自动命中；查不到就报，不猜。"""

    SPEC = "# 产品：账目小工具\n## 目标\n把记录写进 JSON 并读回。"

    @staticmethod
    def _project(spec=None, suite_source=""):
        project = {"name": "账目小工具", "entry": {"spec_text": spec if spec is not None else AttachSuiteTest.SPEC}}
        if suite_source:
            project["external_suite_source"] = suite_source
        return project

    def test_fingerprint_ignores_blank_lines_but_not_content(self):
        import attach_suite as attach_mod
        base = self._project()
        spaced = self._project("# 产品：账目小工具\n\n\n## 目标\n  把记录写进 JSON 并读回。  \n")
        changed = self._project("# 产品：账目小工具\n## 目标\n把记录写进 JSON 并读回来。")
        self.assertEqual(attach_mod.spec_fingerprint(base), attach_mod.spec_fingerprint(spaced))
        self.assertNotEqual(attach_mod.spec_fingerprint(base), attach_mod.spec_fingerprint(changed))

    def test_unregistered_spec_is_reported_not_guessed(self):
        import attach_suite as attach_mod
        with tempfile.TemporaryDirectory() as scratch:
            result = attach_mod.attach(self._project(), {"version": 1, "specs": {}},
                                       project_dir=Path(scratch))
        self.assertEqual(result["status"], "unregistered")
        self.assertEqual(len(result["fingerprint"]), 12)

    def test_register_then_attach_same_spec(self):
        import attach_suite as attach_mod
        with tempfile.TemporaryDirectory() as scratch:
            index_path = Path(scratch) / "index.json"
            source = "benchmarks/toys/money/tests"
            registered = attach_mod.register(self._project(suite_source=source),
                                             instance="money", index_path=index_path)
            self.assertEqual(registered["status"], "registered")

            fresh = self._project()  # 新项目、同一份规格
            result = attach_mod.attach(fresh, attach_mod.load_index(index_path), project_dir=Path(scratch))
            self.assertEqual(result["status"], "attached")
            self.assertEqual(fresh["external_suite_source"], source)
            self.assertEqual(fresh["external_suite"], "money")

    def test_manual_config_is_never_overwritten(self):
        import attach_suite as attach_mod
        project = self._project(suite_source="benchmarks/external/nl2repo/schema/tests")
        result = attach_mod.attach(project, {"version": 1, "specs": {}}, project_dir=None)
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(project["external_suite_source"], "benchmarks/external/nl2repo/schema/tests")

    def test_registered_suite_that_vanished_is_reported(self):
        import attach_suite as attach_mod
        fingerprint = attach_mod.spec_fingerprint(self._project())
        index = {"version": 1, "specs": {fingerprint: {"suite_source": "benchmarks/external/ghost/tests"}}}
        result = attach_mod.attach(self._project(), index)
        self.assertEqual(result["status"], "broken")
        self.assertEqual(result["reason"], "suite_missing")

    def test_register_refuses_without_configured_suite(self):
        import attach_suite as attach_mod
        with tempfile.TemporaryDirectory() as scratch:
            result = attach_mod.register(self._project(), index_path=Path(scratch) / "index.json")
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason"], "no_suite_configured")

    def test_discover_suites_finds_toys_and_external(self):
        import attach_suite as attach_mod
        suites = attach_mod.discover_suites()
        paths = {suite["path"] for suite in suites}
        self.assertIn("benchmarks/toys/money/tests", paths)
        self.assertTrue(any("nl2repo" in path for path in paths))
        self.assertTrue(all(suite["cases"] > 0 for suite in suites))


if __name__ == "__main__":
    unittest.main()
