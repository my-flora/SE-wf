"""需求追溯矩阵测试。

`traceability.build` 的价值全在"能不能真的抓出断链"，所以每条用例都构造一种
真实出现过的断法（需求没人接、任务没验收、验收没人认领、证据对不上），
断言的是判据本身，而不是统计数字好不好看。
"""
from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import traceability  # noqa: E402


def _spec(requirements, acceptance=None):
    return {
        "spec_id": "spec-1",
        "product": "校园二手教材流转",
        "requirements": requirements,
        "acceptance": acceptance or [],
    }


def _req(rid, text, module="教材发布", priority="P0"):
    return {"req_id": rid, "text": text, "module": module, "priority": priority}


def _task(tid, refs, criteria=None, status="ready", title="教材发布接口"):
    return {
        "task_id": tid,
        "title": title,
        "status": status,
        "source_refs": [{"req_id": r} for r in refs],
        "acceptance_criteria": criteria if criteria is not None else ["接口返回 200 且字段齐全"],
    }


class TraceabilityBuildTest(unittest.TestCase):
    def test_full_chain_passes(self):
        report = traceability.build(
            _spec([_req("R1", "卖家可上传教材封面")]),
            [_task("T-01", ["R1"])],
        )
        self.assertTrue(report["ok"])
        self.assertEqual(report["error_count"], 0)
        self.assertEqual(report["rows"][0]["status"], "covered")
        self.assertEqual(report["stats"]["coverage_ratio"], 1.0)
        self.assertEqual(report["stats"]["criteria_ratio"], 1.0)

    def test_requirement_without_task_is_error(self):
        report = traceability.build(
            _spec([_req("R1", "卖家可上传教材封面"), _req("R2", "买家可按校区筛选")]),
            [_task("T-01", ["R1"])],
        )
        self.assertFalse(report["ok"])
        codes = [i["code"] for i in report["issues"]]
        self.assertIn("trace.uncovered", codes)
        uncovered = next(r for r in report["rows"] if r["req_id"] == "R2")
        self.assertEqual(uncovered["status"], "uncovered")
        self.assertEqual(report["stats"]["coverage_ratio"], 0.5)

    def test_task_without_criteria_is_error(self):
        report = traceability.build(
            _spec([_req("R1", "卖家可上传教材封面")]),
            [_task("T-01", ["R1"], criteria=[])],
        )
        self.assertFalse(report["ok"])
        self.assertEqual(report["rows"][0]["status"], "no_criteria")
        self.assertIn("trace.no_criteria", [i["code"] for i in report["issues"]])

    def test_pending_only_is_warning_not_blocker(self):
        report = traceability.build(
            _spec([_req("R1", "卖家可上传教材封面")]),
            [_task("T-01", ["R1"], status="pending")],
        )
        self.assertTrue(report["ok"])
        self.assertEqual(report["rows"][0]["status"], "pending_only")
        self.assertEqual(report["warning_count"], 1)

    def test_orphan_reference_is_error(self):
        report = traceability.build(
            _spec([_req("R1", "卖家可上传教材封面")]),
            [_task("T-01", ["R9"])],
        )
        self.assertFalse(report["ok"])
        codes = [i["code"] for i in report["issues"]]
        self.assertIn("trace.orphan_ref", codes)
        self.assertIn("trace.uncovered", codes)

    def test_delivery_criteria_and_evidence(self):
        spec = _spec([_req("R1", "卖家可上传教材封面")])
        tasks = [_task("T-01", ["R1"], criteria=["接口返回 200"])]
        criteria = [{"id": "T-01-AC1", "task_id": "T-01", "text": "接口返回 200", "origin": "plan"}]
        evidence = [{"criterion": "T-01-AC1", "ok": True, "kind": "unit_tests"}]
        report = traceability.build(spec, tasks, criteria=criteria, evidence=evidence)
        self.assertEqual(report["stats"]["with_evidence"], 1)
        self.assertEqual(report["stats"]["evidence_ratio"], 1.0)
        self.assertNotIn("trace.no_evidence", [i["code"] for i in report["issues"]])

    def test_failed_evidence_is_warning(self):
        spec = _spec([_req("R1", "卖家可上传教材封面")])
        tasks = [_task("T-01", ["R1"], criteria=["接口返回 200"])]
        criteria = [{"id": "T-01-AC1", "task_id": "T-01", "text": "接口返回 200", "origin": "plan"}]
        evidence = [{"criterion": "T-01-AC1", "ok": False, "kind": "unit_tests"}]
        report = traceability.build(spec, tasks, criteria=criteria, evidence=evidence)
        self.assertTrue(report["ok"])
        self.assertIn("trace.no_evidence", [i["code"] for i in report["issues"]])
        self.assertEqual(report["stats"]["with_evidence"], 0)

    def test_spec_acceptance_claimed_back_to_requirements(self):
        spec = _spec(
            [_req("R1", "卖家可上传教材封面")],
            acceptance=["卖家上传教材封面后，买家可见该教材"],
        )
        report = traceability.build(spec, [_task("T-01", ["R1"], title="教材封面上传", criteria=["封面可见"])])
        row = report["acceptance"][0]
        self.assertEqual(row["status"], "claimed")
        self.assertIn("T-01", row["claimed_by"])
        self.assertEqual(row["req_ids"], ["R1"])

    def test_spec_acceptance_unclaimed_is_warning(self):
        spec = _spec(
            [_req("R1", "卖家可上传教材封面")],
            acceptance=["系统在断网时仍可离线浏览历史订单"],
        )
        report = traceability.build(spec, [_task("T-01", ["R1"], title="教材封面上传", criteria=["封面可见"])])
        self.assertEqual(report["acceptance"][0]["status"], "unclaimed")
        self.assertIn("trace.acceptance_unclaimed", [i["code"] for i in report["issues"]])

    def test_empty_spec_does_not_crash(self):
        report = traceability.build({}, [])
        self.assertTrue(report["ok"])
        self.assertEqual(report["stats"]["requirements"], 0)
        self.assertEqual(report["stats"]["coverage_ratio"], 0.0)


class TraceabilityMarkdownTest(unittest.TestCase):
    def test_markdown_contains_matrix_and_gaps(self):
        spec = _spec([_req("R1", "卖家可上传教材封面"), _req("R2", "买家可按校区筛选")])
        tasks = [_task("T-01", ["R1"])]
        report = traceability.build(spec, tasks)
        md = traceability.render_markdown(report, "校园二手教材流转")
        self.assertIn("# 需求追溯矩阵 · 校园二手教材流转", md)
        self.assertIn("| 需求 | 摘要 | 用户原话 | 支撑任务 | 验收条件 | 已通过证据 | 状态 |", md)
        self.assertIn("R2", md)
        self.assertIn("未覆盖", md)
        self.assertIn("`trace.uncovered`", md)

    def test_markdown_without_gaps(self):
        spec = _spec([_req("R1", "卖家可上传教材封面")])
        report = traceability.build(spec, [_task("T-01", ["R1"])])
        md = traceability.render_markdown(report)
        self.assertIn("无缺口", md)
        self.assertNotIn("**[阻断]**", md)


class TraceabilityGateTest(unittest.TestCase):
    """门禁口径：只拦「证明这份计划是错的」两类，其余留提醒。

    判据分级的理由写在 traceability 模块头：把「还没验完」也做成阻断，
    等于用假门禁挡住正常流程；反过来全都只报不拦，报告再显眼也拦不住漏做。
    """

    def test_uncovered_requirement_blocks(self):
        report = traceability.build(
            _spec([_req("R1", "卖家可上传教材封面"), _req("R2", "买家可按校区筛选")]),
            [_task("T-01", ["R1"])],
        )
        gate = traceability.gate(report)
        self.assertTrue(gate["blocked"])
        self.assertIn("trace.uncovered", gate["codes"])
        self.assertEqual(len(gate["reasons"]), 1)
        self.assertIn("R2", gate["reasons"][0]["message"])

    def test_orphan_reference_blocks(self):
        report = traceability.build(
            _spec([_req("R1", "卖家可上传教材封面")]),
            [_task("T-01", ["R1"]), _task("T-02", ["R9"], title="凭空冒出的任务")],
        )
        gate = traceability.gate(report)
        self.assertTrue(gate["blocked"])
        self.assertIn("trace.orphan_ref", gate["codes"])

    def test_missing_criteria_only_advises(self):
        """任务缺验收标准先被降级为待确认、不进计划，所以不该拦整个流程。

        同一件事 `validate_coverage_gate` 给的是警告，这里升级成阻断，
        同一种缺陷两个严重级别、严的那个还负责拦流程，最难解释。
        """
        report = traceability.build(
            _spec([_req("R1", "卖家可上传教材封面")]),
            [_task("T-01", ["R1"], criteria=[])],
        )
        self.assertFalse(report["ok"], "报告本身仍应标出断链")
        gate = traceability.gate(report)
        self.assertFalse(gate["blocked"])
        self.assertIn("trace.no_criteria", [item["code"] for item in gate["advisory"]])

    def test_acceptance_warnings_do_not_block(self):
        report = traceability.build(
            _spec([_req("R1", "卖家可上传教材封面")], acceptance=["上传后 3 秒内出现封面预览"]),
            [_task("T-01", ["R1"])],
        )
        gate = traceability.gate(report)
        self.assertFalse(gate["blocked"])
        self.assertGreaterEqual(gate["advisory_count"], 1)

    def test_clean_chain_passes(self):
        report = traceability.build(
            _spec([_req("R1", "卖家可上传教材封面")]),
            [_task("T-01", ["R1"])],
        )
        gate = traceability.gate(report)
        self.assertFalse(gate["blocked"])
        self.assertEqual(gate["reasons"], [])


class RequirementSourceTest(unittest.TestCase):
    """向上那一环：需求是不是用户要的。

    「需求→任务→验收→证据」全绿只能证明「说到的都做到了」。AI 自己发明一条需求、
    自己给它安排任务，这条链的每一格都填得满，覆盖率 100%——而用户根本没提过。
    所以每条功能需求都要能指回一句用户原话，指不回去就不许编排。
    """

    WORDS = ["我想做一个单店点餐小程序，顾客扫桌上的码就能点，能用手机号登录就行"]

    def _spec(self, requirements):
        return {"spec_id": "s", "product": "点餐", "requirements": requirements}

    def _tasks(self, rids):
        return [_task(f"T-{rid}", [rid]) for rid in rids]

    def test_requirement_without_quote_blocks(self):
        spec = self._spec([{"req_id": "R-001", "text": "人脸识别进店", "kind": "functional"}])
        report = traceability.build(spec, self._tasks(["R-001"]), user_source=self.WORDS)
        codes = [i["code"] for i in report["issues"]]
        self.assertIn("trace.no_source", codes)
        self.assertTrue(traceability.gate(report)["blocked"])

    def test_fabricated_quote_blocks(self):
        """原话写了，但用户从没说过——这是引文造假，比没写更严重。"""
        spec = self._spec([{"req_id": "R-001", "text": "人脸识别进店", "kind": "functional",
                            "quote": "我一进店就要刷脸"}])
        report = traceability.build(spec, self._tasks(["R-001"]), user_source=self.WORDS)
        codes = [i["code"] for i in report["issues"]]
        self.assertIn("trace.invented_source", codes)
        self.assertTrue(traceability.gate(report)["blocked"])

    def test_quote_matches_ignoring_punctuation_and_space(self):
        """核的是「这句话是不是他说的」，不是标点是否一致。"""
        spec = self._spec([{"req_id": "R-001", "text": "手机号登录", "kind": "functional",
                            "quote": "能用手机号登录就行。"}])
        report = traceability.build(spec, self._tasks(["R-001"]), user_source=self.WORDS)
        self.assertEqual(report["issues"], [])
        self.assertEqual(report["rows"][0]["source"], "sourced")

    def test_non_functional_requirement_is_not_checked(self):
        """非功能/约束/验收条件本来就是工程侧补的，门禁管「做不做」，不管「做到什么程度」。

        出处仍然要可见：用户没提过的非功能需求会被点名，但不阻断交付——
        它证明不了这份计划是错的，只说明这一条可能需要人确认。
        """
        spec = self._spec([{"req_id": "R-001", "text": "单次加载不超过 2 秒", "kind": "non_functional"}])
        report = traceability.build(spec, self._tasks(["R-001"]), user_source=self.WORDS)
        self.assertEqual([i["code"] for i in report["issues"]], ["trace.nonfunctional_no_source"])
        self.assertEqual(report["rows"][0]["source"], "n/a")
        self.assertFalse(traceability.gate(report)["blocked"])

    def test_missing_corpus_warns_but_does_not_block(self):
        """没拿到原话是「没法判断」，不是「判断为错」——只提醒。"""
        spec = self._spec([{"req_id": "R-001", "text": "手机号登录", "kind": "functional"}])
        report = traceability.build(spec, self._tasks(["R-001"]), user_source=[])
        self.assertIn("trace.source_unknown", [i["code"] for i in report["issues"]])
        self.assertFalse(traceability.gate(report)["blocked"])

    def test_omitting_corpus_entirely_skips_the_check(self):
        """不传 user_source = 调用方没有语料（单测/脚本），不该冒出一条提醒。"""
        spec = self._spec([{"req_id": "R-001", "text": "手机号登录", "kind": "functional"}])
        report = traceability.build(spec, self._tasks(["R-001"]))
        self.assertEqual(report["issues"], [])
        self.assertFalse(report["source_checked"])

    def test_stats_report_source_ratio(self):
        spec = self._spec([
            {"req_id": "R-001", "text": "手机号登录", "kind": "functional", "quote": "能用手机号登录就行"},
            {"req_id": "R-002", "text": "人脸识别进店", "kind": "functional"},
        ])
        report = traceability.build(spec, self._tasks(["R-001", "R-002"]), user_source=self.WORDS)
        self.assertEqual(report["stats"]["sourced"], 1)
        self.assertEqual(report["stats"]["source_checked_count"], 2)
        self.assertEqual(report["stats"]["source_ratio"], 0.5)


class DocumentSourceTest(unittest.TestCase):
    """「我已有设计规格」这条路：用户给的是一份文档，不是口语原话。

    只拿 user_source 对，规格里每条「｜原话：…」都会被判引文不实（实测 28/28 全断，
    计划被拦死）。文档出处单记一档 documented（带行号），与 sourced（亲口说过）
    分开计数——它证明的是「这份文档里写着」，不是「用户说过」。
    """

    WORDS = ["我想做一个类似小红书那样的APP"]
    DOC = (
        "# 产品：生活方式图文社区\n"
        "\n"
        "## 功能模块\n"
        "### 图文笔记\n"
        "- [P0] 运营账号发布笔记并在列表展示。｜原话：发布功能由运营账号统一发布\n"
        "- [P0] 普通用户点赞收藏评论。｜原话：浏览、点赞、收藏、评论\n"
    )

    def _spec(self, requirements):
        return {"spec_id": "s", "product": "社区", "requirements": requirements}

    def _tasks(self, rids):
        return [_task(f"T-{rid}", [rid]) for rid in rids]

    def test_quote_from_user_document_is_documented_not_invented(self):
        spec = self._spec([{"req_id": "R-001", "text": "运营账号发布笔记", "kind": "functional",
                            "quote": "发布功能由运营账号统一发布"}])
        report = traceability.build(spec, self._tasks(["R-001"]),
                                    user_source=self.WORDS, document_source=[self.DOC])
        self.assertEqual(report["issues"], [])
        row = report["rows"][0]
        self.assertEqual(row["source"], "documented")
        self.assertEqual(row["source_label"], "出自文档")
        self.assertEqual(row["doc_line"], 5)
        self.assertFalse(traceability.gate(report)["blocked"])

    def test_documented_is_not_counted_as_user_sourced(self):
        spec = self._spec([{"req_id": "R-001", "text": "点赞收藏评论", "kind": "functional",
                            "quote": "浏览、点赞、收藏、评论"}])
        report = traceability.build(spec, self._tasks(["R-001"]),
                                    user_source=self.WORDS, document_source=[self.DOC])
        self.assertEqual(report["stats"]["sourced"], 0)
        self.assertEqual(report["stats"]["documented"], 1)
        self.assertEqual(report["stats"]["source_ratio"], 0.0)
        self.assertEqual(report["rows"][0]["doc_line"], 6)

    def test_quote_in_neither_words_nor_document_still_blocks(self):
        spec = self._spec([{"req_id": "R-001", "text": "人脸识别进店", "kind": "functional",
                            "quote": "我一进店就要刷脸"}])
        report = traceability.build(spec, self._tasks(["R-001"]),
                                    user_source=self.WORDS, document_source=[self.DOC])
        self.assertIn("trace.invented_source", [i["code"] for i in report["issues"]])
        self.assertTrue(traceability.gate(report)["blocked"])
        self.assertEqual(report["rows"][0]["source"], "invented")
        # 有文档时告诉用户「文档里也没有」，不然改起来无从下手。
        self.assertIn("你提供的文档里都找不到", report["issues"][0]["message"])

    def test_user_words_still_win_over_document(self):
        """同一句既是你说的又在文档里：按更强的「有原话」记，不降级成文档。"""
        spec = self._spec([{"req_id": "R-001", "text": "做一个类似小红书", "kind": "functional",
                            "quote": "类似小红书那样的APP"}])
        report = traceability.build(spec, self._tasks(["R-001"]),
                                    user_source=self.WORDS, document_source=[self.DOC])
        self.assertEqual(report["rows"][0]["source"], "sourced")
        self.assertEqual(report["stats"]["documented"], 0)

    def test_requirement_text_in_document_counts_without_quote(self):
        """文档没有 ｜原话 标记时，需求正文本身就在文档第 N 行——按文档出处算，不按无出处拦。"""
        spec = self._spec([{"req_id": "R-001", "text": "普通用户点赞收藏评论", "kind": "functional"}])
        report = traceability.build(spec, self._tasks(["R-001"]),
                                    user_source=self.WORDS, document_source=[self.DOC])
        self.assertEqual(report["issues"], [])
        self.assertEqual(report["rows"][0]["source"], "documented")
        self.assertEqual(report["rows"][0]["doc_line"], 6)

    def test_document_only_without_user_words_warns_but_does_not_block(self):
        spec = self._spec([{"req_id": "R-001", "text": "点赞收藏评论", "kind": "functional",
                            "quote": "浏览、点赞、收藏、评论"}])
        report = traceability.build(spec, self._tasks(["R-001"]), user_source=[], document_source=[self.DOC])
        self.assertIn("trace.source_document_only", [i["code"] for i in report["issues"]])
        self.assertFalse(traceability.gate(report)["blocked"])

    def test_markdown_reports_document_source_and_line(self):
        spec = self._spec([{"req_id": "R-001", "text": "运营账号发布笔记", "kind": "functional",
                            "quote": "发布功能由运营账号统一发布"}])
        report = traceability.build(spec, self._tasks(["R-001"]),
                                    user_source=self.WORDS, document_source=[self.DOC])
        md = traceability.render_markdown(report, "社区")
        self.assertIn("出自文档 L5", md)
        self.assertIn("另有 1 条出自你提供的文档", md)

    def test_without_document_source_behaviour_is_unchanged(self):
        """不传 document_source 时，原有判据（无原话即无出处）不受影响。"""
        spec = self._spec([{"req_id": "R-001", "text": "点赞收藏评论", "kind": "functional",
                            "quote": "浏览、点赞、收藏、评论"}])
        report = traceability.build(spec, self._tasks(["R-001"]), user_source=self.WORDS)
        self.assertIn("trace.invented_source", [i["code"] for i in report["issues"]])
        self.assertEqual(report["stats"]["documented"], 0)


class SpecDocumentOriginTest(unittest.TestCase):
    """app._user_documents：只有用户自己提供/指定的规格才算「文档出处」。"""

    DOC = "# 产品：x\n## 功能模块\n### A\n- [P0] 用户登录｜原话：用户可以登录"

    def _call(self, entry, spec_text=""):
        from unittest import mock
        import app as app_mod
        with mock.patch.object(app_mod, "_read_project", return_value={"entry": entry}):
            return app_mod._user_documents("p1", spec_text)

    def test_user_import_and_paste_count(self):
        self.assertEqual(self._call({"mode": "spec", "spec_origin": "user", "spec_text": self.DOC}), [self.DOC])

    def test_workspace_and_example_count(self):
        for origin in ("workspace", "example"):
            self.assertEqual(self._call({"mode": "spec", "spec_origin": origin, "spec_text": self.DOC}),
                             [self.DOC], origin)

    def test_ai_confirmed_draft_does_not_count(self):
        """AI 起草、用户点确认的草稿不是「文档出处」——草稿里的原话标记是模型补的。"""
        self.assertEqual(self._call({"mode": "spec", "spec_origin": "draft", "spec_text": self.DOC}), [])

    def test_legacy_entry_equal_to_draft_does_not_count(self):
        entry = {"mode": "spec", "spec_text": self.DOC, "draft_current": self.DOC}
        self.assertEqual(self._call(entry), [])

    def test_legacy_entry_different_from_draft_counts_as_user_doc(self):
        entry = {"mode": "spec", "spec_text": self.DOC, "draft_current": "# 产品：另一份草稿\n"}
        self.assertEqual(self._call(entry), [self.DOC])

    def test_explicit_spec_text_wins_for_the_current_run(self):
        """正文刚改完还没来得及落盘时，用的应是这次真正提交的规格文本。"""
        newer = self.DOC + "\n- [P0] 新增一条"
        entry = {"mode": "spec", "spec_origin": "user", "spec_text": self.DOC}
        self.assertEqual(self._call(entry, newer), [newer.strip()])

    def test_empty_or_unknown_returns_empty(self):
        self.assertEqual(self._call({"mode": "spec", "spec_origin": "user", "spec_text": "   "}), [])
        self.assertEqual(self._call({"mode": "idea", "spec_text": self.DOC}), [])
        from unittest import mock
        import app as app_mod
        with mock.patch.object(app_mod, "_read_project", side_effect=FileNotFoundError):
            self.assertEqual(app_mod._user_documents("p1"), [])


class ApprovedSpecSourceTest(unittest.TestCase):
    """「想法→讨论→需求规格」这条路：规格是工作流起草、用户确认批准过的稿子。

    规格里的「｜原话：…」是模型按需求措辞补的，既不是用户逐字原话，也不是用户自带文档。
    只拿 user_source 对，28 条需求全判引文不实，任务分解完仍被拦死。
    """

    WORDS = ["我想做一个类似小红书那样的APP"]
    APPROVED = (
        "# 产品：生活方式图文社区\n"
        "## 功能模块\n"
        "### 图文笔记\n"
        "- [P0] 运营账号发布图文笔记｜原话：发布功能由运营账号统一发布\n"
        "- [P0] 普通用户点赞收藏评论｜原话：浏览、点赞、收藏、评论\n"
    )

    def _spec(self, requirements):
        return {"spec_id": "s", "product": "社区", "requirements": requirements}

    def _tasks(self, rids):
        return [_task(f"T-{rid}", [rid]) for rid in rids]

    def _build(self, spec):
        return traceability.build(spec, self._tasks([r["req_id"] for r in spec["requirements"]]),
                                  user_source=self.WORDS, approved_source=[self.APPROVED])

    def test_quote_from_approved_spec_is_approved_not_invented(self):
        spec = self._spec([{"req_id": "R-001", "text": "运营账号发布图文笔记", "kind": "functional",
                            "quote": "发布功能由运营账号统一发布"}])
        report = self._build(spec)
        self.assertEqual(report["error_count"], 0)
        row = report["rows"][0]
        self.assertEqual(row["source"], "approved")
        self.assertEqual(row["source_label"], "已批准规格")
        self.assertFalse(traceability.gate(report)["blocked"])
        self.assertEqual(report["stats"]["approved"], 1)
        self.assertEqual(report["stats"]["sourced"], 0)

    def test_approved_only_warns_that_it_is_not_verbatim_words(self):
        spec = self._spec([{"req_id": "R-001", "text": "点赞收藏评论", "kind": "functional",
                            "quote": "浏览、点赞、收藏、评论"}])
        report = self._build(spec)
        codes = [i["code"] for i in report["issues"]]
        self.assertIn("trace.source_approved", codes)
        self.assertFalse(traceability.gate(report)["blocked"])

    def test_quote_not_even_in_approved_spec_still_blocks(self):
        spec = self._spec([{"req_id": "R-001", "text": "人脸识别进店", "kind": "functional",
                            "quote": "我一进店就要刷脸"}])
        report = self._build(spec)
        self.assertIn("trace.invented_source", [i["code"] for i in report["issues"]])
        self.assertTrue(traceability.gate(report)["blocked"])
        self.assertIn("你已批准的规格里都找不到", report["issues"][0]["message"])

    def test_user_words_still_win_over_approved(self):
        spec = self._spec([{"req_id": "R-001", "text": "做一个类似小红书", "kind": "functional",
                            "quote": "类似小红书那样的APP"}])
        report = self._build(spec)
        self.assertEqual(report["rows"][0]["source"], "sourced")
        self.assertEqual(report["stats"]["approved"], 0)

    def test_markdown_reports_approved_source(self):
        spec = self._spec([{"req_id": "R-001", "text": "运营账号发布图文笔记", "kind": "functional",
                            "quote": "发布功能由运营账号统一发布"}])
        md = traceability.render_markdown(self._build(spec), "社区")
        self.assertIn("出自已批准规格", md)
        self.assertIn("另有 1 条出自你已批准的需求规格", md)

    def test_without_approved_source_behaviour_is_unchanged(self):
        spec = self._spec([{"req_id": "R-001", "text": "运营账号发布图文笔记", "kind": "functional",
                            "quote": "发布功能由运营账号统一发布"}])
        report = traceability.build(spec, self._tasks(["R-001"]), user_source=self.WORDS)
        self.assertIn("trace.invented_source", [i["code"] for i in report["issues"]])


if __name__ == "__main__":
    unittest.main()
