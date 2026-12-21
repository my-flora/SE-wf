"""外部卷子通道（ADR-008 Step 1）。

覆盖五件事，全部不调模型：
- 只读基线：外部卷子新增、修改、删除都算动卷（比 tests/ 更严，tests/ 允许新增）
- 写入拒绝：路径落在外部卷子目录内即拒写，不适用"授权放开"
- 判负：卷子里有失败用例时，审查产出阻断级 issue，交付被拦
- 空卷子：一条用例都没收集到必须算失败——否则"把卷子删空"就是最省力的通过方式
- 没装执行器：明确提示，不混进"测试失败"

写保护那一处只在函数层验证（`_in_external_suite`）：写入分支的三行 if 由
`test_local_review_reports_blocking` 与 `test_flow2_contract_closure` 一起兜住。
"""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import delivery_workflow as dw
import metrics


def minimal_result():
    spec = {
        "spec_id": "SPEC-LOCAL", "product": "账目工具", "goal": "记录账目", "version": "1.0",
        "modules": [], "constraints": [], "acceptance": ["能保存账目"],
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


class ExternalSuiteBase(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.state = dw.start("# 规格原文", minimal_result(), external_suite="exam")
        self.state["done"] = ["T1"]
        self.suite = self.root / "exam"

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path


class ExternalBaselineTest(ExternalSuiteBase):
    """只读基线：新增也算动卷，这是与 tests/ 的唯一差别。"""

    def test_without_suite_no_baseline(self):
        state = dw.start("# 规格原文", minimal_result())
        self.assertEqual(dw._external_baseline(state, self.root), ({}, []))
        self.assertIsNone(state["external_baseline"])

    def test_first_review_freezes_snapshot(self):
        self.write("exam/test_a.py", "import unittest\n")
        snapshot, changed = dw._external_baseline(self.state, self.root)
        self.assertEqual(changed, [])
        self.assertEqual(list(snapshot), ["exam/test_a.py"])

    def test_modified_suite_detected(self):
        path = self.write("exam/test_a.py", "import unittest\n")
        dw._external_baseline(self.state, self.root)
        path.write_text("import unittest  # 放松了一点\n", encoding="utf-8")
        _, changed = dw._external_baseline(self.state, self.root)
        self.assertEqual(changed, ["exam/test_a.py"])

    def test_added_suite_file_detected(self):
        self.write("exam/test_a.py", "import unittest\n")
        dw._external_baseline(self.state, self.root)
        self.write("exam/test_b.py", "import unittest\n")
        _, changed = dw._external_baseline(self.state, self.root)
        self.assertEqual(changed, ["exam/test_b.py"])

    def test_deleted_suite_file_detected(self):
        path = self.write("exam/test_a.py", "import unittest\n")
        dw._external_baseline(self.state, self.root)
        path.unlink()
        _, changed = dw._external_baseline(self.state, self.root)
        self.assertEqual(changed, ["exam/test_a.py"])

    def test_runner_cache_is_not_tamper(self):
        # 执行器跑一次卷子就会写 __pycache__。那是它自己的垃圾，不是"动了卷子"——
        # 不排除的话，第一次审查过了、第二次审查自己把自己判成篡改。
        self.write("exam/test_a.py", "import unittest\n")
        dw._external_baseline(self.state, self.root)
        self.write("exam/__pycache__/test_a.cpython-313.pyc", "\0")
        self.write("exam/.pytest_cache/CACHEDIR.TAG", "Signature: 8a477f597d28d172789f06886806bc55\n")
        _, changed = dw._external_baseline(self.state, self.root)
        self.assertEqual(changed, [])


class ExternalStageTest(unittest.TestCase):
    """配置传卷子：题库躺在仓库里，必须搬进工作区才有判分依据。"""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.source = Path(tempfile.mkdtemp()) / "schema"
        (self.source / "tests").mkdir(parents=True)
        (self.source / "tests" / "test_a.py").write_text("import unittest\n", encoding="utf-8")

    def test_stages_source_into_workspace(self):
        name, note = dw.stage_external_suite(self.root, str(self.source / "tests"), "exam")
        self.assertEqual(name, "exam")
        self.assertTrue((self.root / "exam" / "test_a.py").is_file())
        self.assertIn("1 个文件", note)

    def test_target_defaults_to_source_name(self):
        cases = self.source / "cases"
        cases.mkdir()
        (cases / "test_a.py").write_text("import unittest\n", encoding="utf-8")
        name, _ = dw.stage_external_suite(self.root, str(cases))
        self.assertEqual(name, "cases")
        self.assertTrue((self.root / "cases" / "test_a.py").is_file())

    def test_rejects_path_escape(self):
        name, note = dw.stage_external_suite(self.root, str(self.source), "../evil")
        self.assertIsNone(name)
        self.assertIn("不合法", note)
        self.assertFalse((self.root.parent / "evil").exists())

    def test_keeps_existing_suite(self):
        target = self.root / "exam"
        target.mkdir()
        (target / "test_a.py").write_text("import unittest  # 上次的\n", encoding="utf-8")
        name, note = dw.stage_external_suite(self.root, str(self.source / "tests"), "exam")
        self.assertEqual(name, "exam")
        self.assertIn("未覆盖", note)
        self.assertIn("上次的", (target / "test_a.py").read_text(encoding="utf-8"))

    def test_missing_source_is_reported(self):
        name, note = dw.stage_external_suite(self.root, str(self.source / "nope"), "exam")
        self.assertIsNone(name)
        self.assertIn("不存在", note)

    def test_rejects_tests_as_target(self):
        # 卷子放 tests/ 会和「测试不可变」基线撞车：两层写保护叠起来，
        # 模型连自己的测试都写不进去（F-1 那种无收敛死锁）。
        name, note = dw.stage_external_suite(self.root, str(self.source / "tests"), "tests")
        self.assertIsNone(name)
        self.assertIn("不能叫 tests", note)

    def test_rejects_tests_target_spelling_variants(self):
        for variant in ("tests\\nl2repo", "Tests", "TESTS/", "tests"):
            name, note = dw.stage_external_suite(self.root, str(self.source / "tests"), variant)
            self.assertIsNone(name, variant)
            self.assertIn("不能叫", note, variant)

    def test_cache_dirs_are_not_copied(self):
        cache = self.source / "tests" / "__pycache__"
        cache.mkdir()
        (cache / "test_a.cpython-313.pyc").write_bytes(b"\0")
        dw.stage_external_suite(self.root, str(self.source / "tests"), "exam")
        self.assertFalse((self.root / "exam" / "__pycache__").exists())


class ExternalEntryTest(unittest.TestCase):
    """入口校验：StageTest 拦的是"配置传"那条路，这里拦"直接传参 / 环境变量"那条。

    光在 stage 里挡等于掩耳盗铃——题库适配器、脚本都是直接调 start()，
    绕开 stage 一样能把卷子放进 tests/、或跟本地成品模式叠在一起。
    """

    def test_start_rejects_tests_suite(self):
        with self.assertRaises(ValueError) as ctx:
            dw.start("# 规格原文", minimal_result(), external_suite="tests")
        self.assertIn("不能放在 tests", str(ctx.exception))

    def test_start_rejects_tests_subdir_suite(self):
        with self.assertRaises(ValueError):
            dw.start("# 规格原文", minimal_result(), external_suite="tests/nl2repo")

    def test_start_rejects_backslash_and_case_variants(self):
        # Windows 上 tests\ 就是 tests/，Tests 和 tests 是同一个目录——改写法不能绕过。
        for variant in ("tests\\nl2repo", "Tests", "TESTS/nl2repo", "tests/"):
            with self.assertRaises(ValueError, msg=variant):
                dw.start("# 规格原文", minimal_result(), external_suite=variant)

    def test_start_rejects_env_suite(self):
        os.environ[dw.EXTERNAL_SUITE_ENV] = "tests"
        try:
            with self.assertRaises(ValueError):
                dw.start("# 规格原文", minimal_result())
        finally:
            os.environ.pop(dw.EXTERNAL_SUITE_ENV, None)

    def test_start_rejects_local_web_with_suite(self):
        # 本地成品 + 外部卷子：index.html 是 Jinja 模板（file:// 断言必假失败），
        # 且本地成品的 unit 是 pytest -q 在工作区根跑，会把卷子一起收集。
        with self.assertRaises(ValueError) as ctx:
            dw.start("# 规格原文", minimal_result(), external_suite="exam",
                     release_profile={"key": "local-web"})
        self.assertIn("本地成品模式不能同时挂外部卷子", str(ctx.exception))

    def test_start_accepts_prototype_with_suite(self):
        state = dw.start("# 规格原文", minimal_result(), external_suite="exam")
        self.assertEqual(state["external_suite"], "exam")
        self.assertEqual(state["release_profile"]["key"], "prototype")

    def test_start_accepts_local_web_without_suite(self):
        state = dw.start("# 规格原文", minimal_result(), release_profile={"key": "local-web"})
        self.assertEqual(state["external_suite"], "")
        self.assertEqual(state["release_profile"]["key"], "local-web")


class ExternalWriteGuardTest(ExternalSuiteBase):
    """写入保护：判分依据不能被答题人改。"""

    def test_paths_inside_suite_are_protected(self):
        self.assertTrue(dw._in_external_suite(self.state, "exam/test_a.py"))
        self.assertTrue(dw._in_external_suite(self.state, "exam\\test_a.py"))
        self.assertTrue(dw._in_external_suite(self.state, "exam"))
        self.assertFalse(dw._in_external_suite(self.state, "exam2/test_a.py"))
        self.assertFalse(dw._in_external_suite(self.state, "src/app.py"))

    def test_no_suite_protects_nothing(self):
        state = dw.start("# 规格原文", minimal_result())
        self.assertFalse(dw._in_external_suite(state, "whatever.py"))


class ExternalRunTest(ExternalSuiteBase):
    """判分只看退出码，空卷子算失败。"""

    def test_missing_suite_fails(self):
        evidence = dw._run_external_suite(self.root, "exam")
        self.assertFalse(evidence["ok"])
        self.assertEqual(evidence["files"], 0)

    def test_empty_suite_fails(self):
        self.suite.mkdir()
        evidence = dw._run_external_suite(self.root, "exam")
        self.assertFalse(evidence["ok"])
        self.assertIn("为空或不存在", evidence["detail"])

    def test_zero_collected_counts_as_failure(self):
        # 直接把"退出码 0 但一条用例都没收集到"的输入喂给归一化函数：
        # 这是空卷子能骗过放行的入口，必须在规则层就判负。
        evidence = dw._suite_evidence("exam", 1, [sys.executable, "-m", "unittest"], 0,
                                      "----------------------------------------------------------------------\n"
                                      "Ran 0 tests in 0.000s\n\nOK\n", False)
        self.assertFalse(evidence["ok"])
        self.assertIn("没有收集到任何用例", evidence["detail"])

    def test_failing_suite_fails(self):
        self.write("exam/test_math.py", "import unittest\n\n\n"
                                        "class MathTest(unittest.TestCase):\n"
                                        "    def test_add(self):\n"
                                        "        self.assertEqual(1 + 1, 3)\n")
        evidence = dw._run_external_suite(self.root, "exam")
        self.assertFalse(evidence["ok"])

    def test_passing_suite_passes(self):
        self.write("exam/test_math.py", "import unittest\n\n\n"
                                        "class MathTest(unittest.TestCase):\n"
                                        "    def test_add(self):\n"
                                        "        self.assertEqual(1 + 1, 2)\n")
        evidence = dw._run_external_suite(self.root, "exam")
        self.assertTrue(evidence["ok"], evidence["detail"])
        self.assertGreaterEqual(evidence["collected"], 1)

    def test_nested_suite_is_loaded(self):
        # 真实题库都是 exam/tests/xxx 这种嵌套布局，且目录里不会有 __init__.py：
        # 降级加载必须能递归，否则"没装 pytest"就等于"卷子跑不了"。
        self.write("exam/tests/test_math.py", "import unittest\n\n\n"
                                              "class MathTest(unittest.TestCase):\n"
                                              "    def test_add(self):\n"
                                              "        self.assertEqual(1 + 1, 2)\n")
        evidence = dw._run_external_suite(self.root, "exam")
        self.assertTrue(evidence["ok"], evidence["detail"])


class ExternalReviewTest(ExternalSuiteBase):
    """审查接线：卷子不过 → 阻断级 issue；卷子被改 → 篡改 issue。"""

    def test_local_review_reports_blocking(self):
        self.write("exam/test_math.py", "import unittest\n\n\n"
                                        "class MathTest(unittest.TestCase):\n"
                                        "    def test_add(self):\n"
                                        "        self.assertEqual(1 + 1, 3)\n")
        issues, evidence = dw._local_review(self.state, self.root)
        failed = [issue for issue in issues if issue.get("reason") == "external_suite_failed"]
        self.assertTrue(failed)
        self.assertEqual(metrics.issue_severity(failed[0]), "blocking")
        self.assertTrue(any(item.get("kind") == "external" for item in evidence))

    def test_local_review_reports_tamper(self):
        path = self.write("exam/test_math.py", "import unittest\n")
        dw._local_review(self.state, self.root)
        path.write_text("import unittest  # 改过\n", encoding="utf-8")
        issues, _ = dw._local_review(self.state, self.root)
        tampered = [issue for issue in issues if issue.get("reason") == "external_tampered"]
        self.assertTrue(tampered)
        self.assertEqual(metrics.issue_severity(tampered[0]), "blocking")

    def test_no_suite_no_external_evidence(self):
        state = dw.start("# 规格原文", minimal_result())
        _, evidence = dw._local_review(state, self.root)
        self.assertFalse(any(item.get("kind") == "external" for item in evidence))


class LiteralCheckSofteningTest(ExternalSuiteBase):
    """字面匹配检查在卷子通过时只留提示（S5 money 第 2 次真跑取证）。

    S5 真跑：模型写了带 docstring 的等价实现，外部卷子 5/5 全过，但 contains 要求
    源码里原样出现 `Decimal(amount.strip())` 这种片段，于是判负、反复返工交付不了。
    口径是"卷子通过才降级"：卷子没过时这仍是有效判据，不能一起废掉。
    """

    def _literal_case(self, suite_passes):
        self.write("exam/test_math.py", "import unittest\n\n\n"
                                        "class MathTest(unittest.TestCase):\n"
                                        "    def test_add(self):\n"
                                        f"        self.assertEqual(1 + 1, {2 if suite_passes else 3})\n")
        self.write("ledger/storage.py", "def round_money(amount, ndigits):\n"
                                        "    return round(amount, ndigits)\n")
        criterion = self.state["criteria"][0]["id"]
        self.state["checks"] = {criterion: [{"criterion": criterion, "task_id": "T1",
                                             "path": "ledger/storage.py", "method": "contains",
                                             "expected": "Decimal(amount.strip())"}]}
        return criterion

    def test_softened_when_suite_passes(self):
        criterion = self._literal_case(True)
        issues, evidence = dw._local_review(self.state, self.root)
        soft = [issue for issue in issues if issue.get("reason") == "acceptance_literal_mismatch"]
        self.assertEqual(len(soft), 1, issues)
        self.assertEqual(metrics.issue_severity(soft[0]), "warning")
        # 不能走登记阻断那条路，否则 _review 前置分支照样会把它变成返工
        self.assertFalse([issue for issue in issues if issue.get("reason") == "acceptance_registration"
                          and issue.get("criterion") == criterion])
        self.assertTrue(self.state["criteria"][0]["verified"])
        # 失败事实仍然留痕，不是"没检查过"
        acceptance = [item for item in evidence if item.get("kind") == "acceptance"]
        self.assertFalse(acceptance[0]["ok"])

    def test_still_blocks_when_suite_fails(self):
        criterion = self._literal_case(False)
        issues, _ = dw._local_review(self.state, self.root)
        self.assertFalse([issue for issue in issues if issue.get("reason") == "acceptance_literal_mismatch"])
        registration = [issue for issue in issues if issue.get("reason") == "acceptance_registration"
                        and issue.get("criterion") == criterion]
        self.assertTrue(registration)
        self.assertFalse(self.state["criteria"][0]["verified"])

    def _self_test_case(self, suite_passes):
        # 自写测试故意写反（期待 3），规格与外部卷子都是 2
        self.write("tests/test_self.py", "import unittest\n\n\n"
                                         "class SelfTest(unittest.TestCase):\n"
                                         "    def test_add(self):\n"
                                         "        self.assertEqual(1 + 1, 3)\n")
        self.write("exam/test_math.py", "import unittest\n\n\n"
                                        "class MathTest(unittest.TestCase):\n"
                                        "    def test_add(self):\n"
                                        f"        self.assertEqual(1 + 1, {2 if suite_passes else 4})\n")
        self.state["files"]["tests/test_self.py"] = ["T1"]
        self.state["allow_tests"] = True

    def test_self_test_conflict_softened_when_suite_passes(self):
        # S5 money：自写 test_below_half_unit_truncates 期待截断、规格要 HALF_UP，
        # 于是自写单测红、外部卷子 5/5 绿。卷子算数，自写测试的错不该拦住交付。
        self._self_test_case(True)
        issues, _ = dw._local_review(self.state, self.root)
        soft = [issue for issue in issues if issue.get("reason") == "self_test_conflict"]
        self.assertTrue(soft, issues)
        self.assertEqual(metrics.issue_severity(soft[0]), "warning")

    def test_self_test_still_blocks_when_suite_fails(self):
        # 卷子也没过：这时自写单测红是有效判据，不能顺手放过
        self._self_test_case(False)
        issues, _ = dw._local_review(self.state, self.root)
        self.assertFalse([issue for issue in issues if issue.get("reason") == "self_test_conflict"])
        hard = [issue for issue in issues if issue.get("reason") not in dw.SOFT_ISSUE_REASONS]
        self.assertTrue(hard, issues)

    def test_soft_reasons_never_blocking(self):
        self.assertFalse(dw.SOFT_ISSUE_REASONS & dw.BLOCKING_REASONS)
        for reason in sorted(dw.SOFT_ISSUE_REASONS):
            self.assertEqual(metrics.issue_severity({"reason": reason, "message": "x"}), "warning")


class GroundedOpinionGateTest(unittest.TestCase):
    """卷子过了以后，什么样的审查意见还算数（ADR-008 原则 1 的第二层）。

    S5 真跑 todo：外部卷子 6/6 全过，模型审查仍报"AC5 空清单未验证"，外加一堆
    "第 104 行这种写法有问题"的位置指向，且它们的 reason 都是空的——空 reason 在旧
    `_review` 里一律算硬，于是流程被一条没法复现的意见顶在原地，返工也修不掉。
    口径：卷子通过时，只有"能跑起来的复现"能否决它；只给位置指向的降为提示。
    反过来，卷子没过时一律照旧算硬，判据不能被架空。
    """

    def _round(self, issues, external_ok, digest="d1", coverage=None):
        """只替换审查结果与工作区摘要，其余走真实 advance。"""
        evidence = [{"kind": "external", "ok": external_ok, "suite": "exam"}]
        if coverage is not None:
            evidence.append({"kind": "external_coverage", **coverage})
        self.state["status"] = "review"
        with mock.patch.object(dw, "_review", return_value=(list(issues), evidence)), \
                mock.patch.object(dw, "_workspace_digest", return_value=digest):
            dw.advance(self.state, self.root, None, None, allow_tests=True)

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.state = dw.start("# 规格原文", minimal_result(), allow_tests=True)

    def test_executable_repro_detection(self):
        for text in ("py -3 -m pytest tests/test_x.py -q",
                     "python tool.py --in 0.005",
                     "pytest -k test_round",
                     "npm test",
                     "node check.js",
                     "powershell -File check.ps1",
                     "bash run.sh",
                     "curl http://127.0.0.1:8000"):
            self.assertTrue(dw._repro_executable(text), text)
        for text in ("", None, "第 104 行写法有问题", "AC5 空清单未验证", "见 187 行"):
            self.assertFalse(dw._repro_executable(text), text)

    def test_position_pointer_is_not_hard_when_suite_passes(self):
        # 真实链路里模型没给 repro 的意见会被标 ungrounded=True（见 _review 落地那段）
        issue = {**dw._issue("第 104 行写法有问题", ["T1"], path="ledger/storage.py"), "ungrounded": True}
        self.assertFalse(dw._is_hard_issue(issue, True))
        self.assertTrue(dw._is_hard_issue(issue, False))

    def test_executable_repro_still_hard_when_suite_passes(self):
        issue = dw._issue("传入 0.005 时结果不对", ["T1"], path="ledger/storage.py")
        issue["repro"] = "py -3 -c \"from storage import round_money; print(round_money(0.005))\""
        self.assertTrue(dw._is_hard_issue(issue, True))

    def test_objective_failure_without_repro_still_hard(self):
        # 语法/单测/命令类问题是平台自己跑出来的，没有 repro 字段也必须算硬
        issue = dw._issue("test_counter 运行失败：AssertionError", ["T1"])
        self.assertTrue(dw._is_hard_issue(issue, True))

    def test_soft_reasons_never_hard_either_way(self):
        for reason in sorted(dw.SOFT_ISSUE_REASONS):
            issue = {**dw._issue("x", ["T1"]), "reason": reason}
            self.assertFalse(dw._is_hard_issue(issue, True))
            self.assertFalse(dw._is_hard_issue(issue, False))

    def test_delivers_with_soft_issues_kept_in_trace(self):
        # 卷子过 + 只有位置指向：必须真的交付出去，并且留下"带着什么提示交的"
        pointer = {**dw._issue("第 104 行写法有问题", ["T1"], path="ledger/storage.py"), "ungrounded": True}
        self._round([pointer], True)
        self.assertEqual(self.state["status"], "delivered")
        self.assertEqual(len(self.state["soft_issues"]), 1)
        self.assertIn("第 104 行", self.state["soft_issues"][0]["message"])

    def test_repro_still_drives_repair(self):
        issue = dw._issue("传入 0.005 时结果不对", ["T1"], path="ledger/storage.py")
        issue["repro"] = "py -3 -m pytest tests/test_money.py -q"
        self._round([issue], True)
        self.assertEqual(self.state["status"], "repair")
        self.assertNotIn("soft_issues", self.state)

    def test_suite_failure_keeps_old_behaviour(self):
        # 卷子没过：位置指向的老意见照样返工，不能因为"没 repro"就放过
        self._round([dw._issue("第 104 行写法有问题", ["T1"], path="ledger/storage.py")], False)
        self.assertEqual(self.state["status"], "repair")

    def test_unclosed_evidence_chain_never_delivers(self):
        # 提示级里 acceptance_registration / review_required 属于"证据链没闭合"，
        # 降级只表示"不驱动返工"，不代表可以直接交出去
        issue = {**dw._issue("验收矩阵未登记", ["T1"]), "reason": "acceptance_registration"}
        self._round([issue], True)
        self.assertEqual(self.state["status"], "repair")
        offline = {**dw._issue("离线模板产物需要独立代码审查", ["T1"]), "reason": "review_required"}
        self.state["cycle"] = 2
        self._round([offline], True, digest="d2")
        self.assertEqual(self.state["status"], "repair")


class ExternalCoverageGuardTest(unittest.TestCase):
    """卷子覆盖兜底：只过两条断言，不能放过十条验收条件。

    S5 的降级靠"卷子真跑通过"发否决权，但卷子本身可能很薄（玩具题只有 5–6 条）。
    这里用最粗也算得出来的口径（收集用例数 / 验收条件数）按比例卡一道下限。
    """

    def test_coverage_ratio_verdict(self):
        # 分母取规格里的验收条件数（spec.acceptance），不是 criteria 的两层登记
        state = {"spec": {"acceptance": ["a", "b", "c", "d", "e", "f"]},
                 "criteria": [{"id": f"C{i}"} for i in range(1, 13)]}
        thin = dw._coverage_verdict({"kind": "external", "ok": True, "collected": 2}, state)
        self.assertFalse(thin["ok"])
        self.assertEqual(thin["ratio"], 0.33)
        enough = dw._coverage_verdict({"kind": "external", "ok": True, "collected": 5}, state)
        self.assertTrue(enough["ok"])
        self.assertEqual(enough["ratio"], 0.83)

    def test_falls_back_to_criteria_when_spec_has_no_acceptance(self):
        state = {"spec": {"acceptance": []}, "criteria": [{"id": "C1"}, {"id": "C2"}]}
        verdict = dw._coverage_verdict({"kind": "external", "ok": True, "collected": 2}, state)
        self.assertEqual(verdict["criteria"], 2)
        self.assertTrue(verdict["ok"])

    def test_unknown_collected_is_not_penalised(self):
        # 数不出用例数（-1）时不能当成"没覆盖"，否则本来正常的题会被判死
        state = {"criteria": [{"id": inner} for inner in ("C1", "C2", "C3", "C4")]}
        verdict = dw._coverage_verdict({"kind": "external", "ok": True, "collected": -1}, state)
        self.assertTrue(verdict["ok"])
        self.assertIsNone(verdict["ratio"])

    def test_failed_suite_never_grants_veto(self):
        state = {"criteria": [{"id": "C1"}]}
        self.assertFalse(dw._coverage_verdict({"kind": "external", "ok": False, "collected": 9},
                                              state)["ok"])

    def test_evidence_allows_veto(self):
        ok = {"kind": "external", "ok": True}
        short = {"kind": "external_coverage", "ok": False, "collected": 1, "criteria": 6, "ratio": 0.17}
        enough = {"kind": "external_coverage", "ok": True, "collected": 6, "criteria": 6, "ratio": 1.0}
        self.assertFalse(dw._evidence_allows_veto([ok, short]))
        self.assertTrue(dw._evidence_allows_veto([ok, enough]))
        # 老会话没有覆盖记录：按旧行为放行，不能凭一条缺失记录把题判死
        self.assertTrue(dw._evidence_allows_veto([ok]))
        self.assertFalse(dw._evidence_allows_veto([{"kind": "external", "ok": False}, enough]))
        self.assertFalse(dw._evidence_allows_veto([]))

    def test_real_pytest_run_reports_thin_coverage(self):
        """真跑一次薄卷子：collected 是从执行器输出里数出来的，兜底据此拒绝降级。

        补的是"覆盖兜底只在构造数据里验过"这个口子——不烧模型额度，跑的是本地
        pytest（本机没有 pytest 时走 unittest 递归加载，`Ran N test` 一样数得出）。
        """
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        exam = root / "exam"
        exam.mkdir()
        (exam / "test_thin.py").write_text(
            "def test_one():\n    assert True\n\ndef test_two():\n    assert True\n",
            encoding="utf-8")
        external = dw._run_external_suite(root, "exam")
        self.assertTrue(external["ok"], external.get("detail"))
        self.assertEqual(external["collected"], 2)
        # 规格有 4 条验收条件、卷子只收 2 条 → 0.5 < 0.6，卷子不许给无据意见发否决权
        coverage = dw._coverage_verdict(external, {"spec": {"acceptance": ["a", "b", "c", "d"]}})
        self.assertFalse(coverage["ok"])
        self.assertEqual(coverage["ratio"], 0.5)
        self.assertFalse(dw._evidence_allows_veto(
            [external, {"kind": "external_coverage", **coverage}]))

    def test_pointer_stays_hard_when_coverage_short(self):
        short = {"ok": False, "collected": 1, "criteria": 6, "ratio": 0.17, "min_ratio": 0.6}
        pointer = {**dw._issue("第 104 行写法有问题", ["T1"], path="ledger/storage.py"), "ungrounded": True}
        state = dw.start("# 规格原文", minimal_result(), allow_tests=True)
        state["status"] = "review"
        evidence = [{"kind": "external", "ok": True, "suite": "exam"},
                    {"kind": "external_coverage", **short}]
        with mock.patch.object(dw, "_review", return_value=([pointer], evidence)), \
                mock.patch.object(dw, "_workspace_digest", return_value="d1"):
            dw.advance(state, Path(tempfile.mkdtemp()), None, None, allow_tests=True)
        self.assertEqual(state["status"], "repair")


class NoExternalSuiteCoverageTest(unittest.TestCase):
    """没配卷子时不能留「覆盖不足」记录。

    原先 `_local_review` 无条件追加 external_coverage，而 `_coverage_verdict(None)`
    返回 ok=False，于是**所有**普通项目（课程作业、原型）都被判
    「外部卷子覆盖 未知 → 仍按阻断处理」，`soften_ok` 恒为 False，
    「无据意见」永不降级，返工一路空转到批次上限。dc 的点餐链就是这么卡住的。
    """

    def test_no_coverage_record_without_suite(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        state = dw.start("# 规格原文", minimal_result(), allow_tests=False)
        self.assertFalse(state.get("external_suite"))
        _, evidence = dw._local_review(state, root)
        self.assertNotIn("external_coverage", [e.get("kind") for e in evidence])

    def test_coverage_record_still_written_when_suite_configured(self):
        # 反向守住：真配了卷子就还要判覆盖，别把这道门一起拆了
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        (root / "exam").mkdir()
        (root / "exam" / "test_ok.py").write_text("def test_one():\n    assert True\n",
                                                  encoding="utf-8")
        state = dw.start("# 规格原文", minimal_result(), allow_tests=False)
        state["external_suite"] = "exam"
        _, evidence = dw._local_review(state, root)
        self.assertIn("external_coverage", [e.get("kind") for e in evidence])


class AcceptanceRegistrationLabelTest(unittest.TestCase):
    """缺证据的提示必须说清是哪一条，别让人猜（S5 money 就卡在这句话上）。"""

    def test_missing_criterion_is_named_in_message(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        state = dw.start("# 规格原文", minimal_result(), allow_tests=True)
        state["done"] = ["T1"]
        state["allow_tests"] = True
        key = state["criteria"][0]["id"]
        text = state["criteria"][0]["text"]
        issues, _ = dw._local_review(state, root)
        missing = [issue for issue in issues if issue.get("reason") == "acceptance_registration"]
        self.assertTrue(missing)
        self.assertIn(key, missing[0]["message"])
        self.assertIn(text, missing[0]["message"])


class UngroundedFindingPriorityTest(unittest.TestCase):
    """无据意见 vs 外部卷子：谁的结论算数（ADR-008 原则 1）。

    这不是纯逻辑洁癖——S5 真跑 calc 时出现过：外部卷子 5/5 通过，模型审查仍报三条
    "除法没保留 6 位小数（第 1 行）"这类无 repro 的意见并拒绝批准，流程于是原地返工
    40 批也交付不了。根因就是下面这两行的优先级。
    """

    def test_kept_when_reviewer_rejects_without_external_verdict(self):
        # 没有卷子 / 卷子没过：不批准是唯一信号，必须留
        self.assertTrue(dw._keep_ungrounded(False, False))
        self.assertTrue(dw._keep_ungrounded(None, False))

    def test_dropped_when_external_suite_passed(self):
        # 卷子已经真跑通过：读代码猜出来的"不批准"不能推翻它
        self.assertFalse(dw._keep_ungrounded(False, True))

    def test_dropped_when_reviewer_did_not_reject(self):
        # 连"不批准"都没说，本来就没有决策信号
        self.assertFalse(dw._keep_ungrounded(True, False))
        self.assertFalse(dw._keep_ungrounded(True, True))


if __name__ == "__main__":
    unittest.main()
