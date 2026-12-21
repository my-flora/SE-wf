"""原话→需求这一段：切句预览、出处标注、批量裁决、审批门禁、冲突与影响面。"""
import unittest

import requirements_workflow as rw
import spec_coverage as trace
import spec_edit
from spec_quality import inspect_spec
from tests.test_spec_quality import CLEAN


IDEA = ("食堂点餐小程序\n目标：上班族 3 分钟点完餐\n功能：浏览菜单；支持微信支付\n"
        "验收：下单后 5 分钟内出餐")


class PreviewTest(unittest.TestCase):
    """生成规格之前的切句预览：先让人看清哪几句会被当成需求。"""

    def test_marks_sections_and_requirements(self):
        rows = {row["source"]: row for row in trace.preview([IDEA])["rows"]}
        self.assertEqual(rows["食堂点餐小程序"]["category"], "项目名称")
        self.assertEqual(rows["目标：上班族 3 分钟点完餐"]["category"], "项目目标")
        self.assertEqual(rows["验收：下单后 5 分钟内出餐"]["category"], "验收条件")
        self.assertTrue(rows["支持微信支付"]["is_requirement"])
        self.assertTrue(rows["功能：浏览菜单"]["is_requirement"])

    def test_single_line_input_is_never_a_title(self):
        """只有多行输入的第一行才可能是产品名，单行整段都是需求原文。"""
        preview = trace.preview(["用户点餐"])
        self.assertEqual(preview["rows"][0]["category"], "需求句")
        self.assertEqual(preview["requirements"], 1)

    def test_empty_input_yields_nothing(self):
        self.assertEqual(trace.preview([""])["rows"], [])


class OriginTest(unittest.TestCase):
    """每条原话记着它是哪来的：原话 / A-01 / D-01。"""

    def test_answer_label_reaches_coverage_row(self):
        state = dict(idea="快速点餐", answers=[{"question": "怎么备注", "answer": "能备注口味"}],
                     draft=CLEAN)
        coverage = trace.build(*self._parts(), rw._upstream_words(state))
        origin = {row["source"]: row["origin"] for row in coverage["rows"]}
        self.assertEqual(origin["快速点餐"], "原话")
        self.assertEqual(origin["能备注口味"], "A-01")

    def test_decision_label_is_distinct(self):
        state = dict(idea="快速点餐", user_decisions=[{"question": "支付", "answer": "要能开发票"}])
        coverage = trace.build(*self._parts(), rw._upstream_words(state))
        origin = {row["source"]: row["origin"] for row in coverage["rows"]}
        self.assertEqual(origin["要能开发票"], "D-01")

    def _parts(self):
        from spec_parser import parse_spec
        import spec_risk
        spec = parse_spec(CLEAN)
        return spec, spec_risk.inventory(CLEAN, spec)


class BatchTest(unittest.TestCase):
    """批量裁决：要么全部写进去，要么一条都不写。"""

    def setUp(self):
        report = inspect_spec(CLEAN, upstream=["快速点餐", "用户自选点餐"])
        self.report = report
        self.coverage = report["coverage"]
        self.pending = [row["source_id"] for row in self.coverage["rows"] if row["pending"]]
        self.assertGreaterEqual(len(self.pending), 1)
        self.body = dict(spec_version=report["version"], revision=0, status="本期不涉及", reason="下一期")

    def test_batch_writes_all_rows(self):
        store = trace.update_many({}, self.coverage, dict(self.body, items=[
            {"source_id": sid} for sid in self.pending]), self.report["version"])
        self.assertEqual(len(store["records"]), len(self.pending))
        self.assertEqual(store["revision"], len(self.pending))

    def test_bad_item_rejects_whole_batch(self):
        with self.assertRaises(ValueError):
            trace.update_many({}, self.coverage, dict(self.body, items=[
                {"source_id": self.pending[0]}, {"source_id": "not-a-source"}]), self.report["version"])

    def test_empty_and_oversized_batches_are_rejected(self):
        with self.assertRaises(ValueError):
            trace.update_many({}, self.coverage, dict(self.body, items=[]), self.report["version"])
        with self.assertRaises(ValueError):
            trace.update_many({}, self.coverage, dict(self.body, items=[{}] * 201), self.report["version"])


class MatchKeyTest(unittest.TestCase):
    """「功能：浏览菜单」和规格里的「浏览菜单」是同一句话。"""

    def test_prefixed_sentence_still_links(self):
        coverage = inspect_spec(CLEAN, upstream=["功能：快速点餐"])["coverage"]
        self.assertEqual(coverage["rows"][0]["ids"], ["R-001"])
        self.assertFalse(coverage["rows"][0]["pending"])

    def test_prefixed_acceptance_does_not_block(self):
        coverage = inspect_spec(CLEAN, upstream=["验收：下单后 5 分钟内出餐"])["coverage"]
        self.assertEqual(coverage["pending"], 0)


class ApprovalGateTest(unittest.TestCase):
    """审批前的覆盖门禁：有句子没着落就不放行。"""

    def test_gap_blocks_when_sentence_uncovered(self):
        state = dict(idea="快速点餐\n还想加个会员积分", draft=CLEAN)
        self.assertIn("没有落到任何需求上", rw._coverage_gap(state))

    def test_no_gap_when_every_word_lands(self):
        state = dict(idea="快速点餐\n能备注口味", draft=CLEAN)
        self.assertIsNone(rw._coverage_gap(state))

    def test_manual_records_clear_the_gap(self):
        state = dict(idea="快速点餐\n还想加个会员积分", draft=CLEAN)
        gap = rw._coverage_gap(state)
        self.assertTrue(gap)
        coverage = inspect_spec(CLEAN, upstream=["快速点餐", "还想加个会员积分"])["coverage"]
        row = next(r for r in coverage["rows"] if r["pending"])
        state["coverage_records"] = {row["source_id"]: dict(
            source_id=row["source_id"], source_text=row["source"], status="本期不涉及",
            requirement_ids=[], reason="本期不做", revision=1, confirmed_at="",
            spec_version="", content_hashes={}, originals={})}
        self.assertIsNone(rw._coverage_gap(state))

    def test_records_only_count_under_the_same_scope(self):
        """覆盖记录按 scope 生成 id：审批侧换了命名空间就一条也命不中。

        这是真实踩过的坑——用户在面板里把 10 句全关联完，审批仍报「还有 10 句」，
        因为写记录用 session:<id>，审批时 build() 用了空 scope。
        """
        words = ["快速点餐", "还想加个会员积分"]
        state = dict(idea="快速点餐\n还想加个会员积分", draft=CLEAN)
        scoped = inspect_spec(CLEAN, upstream=words, scope="session:s1")["coverage"]
        row = next(r for r in scoped["rows"] if r["pending"])
        state["coverage_records"] = {row["source_id"]: dict(
            source_id=row["source_id"], source_text=row["source"], status="本期不涉及",
            requirement_ids=[], reason="本期不做", revision=1, confirmed_at="",
            spec_version="", content_hashes={}, originals={})}
        # 没带 scope：记录命中不了，仍然拦
        self.assertIn("没有落到任何需求上", rw._coverage_gap(state))
        # 带上同一 scope：放行
        state["coverage_scope"] = "session:s1"
        self.assertIsNone(rw._coverage_gap(state))


class ConflictTest(unittest.TestCase):
    """同一模块里一个允许、一个禁止，要报出来让人裁决。"""

    def _spec(self, lines):
        return CLEAN.replace(
            "- [P0] R-001 用户可浏览当日菜单并加入购物车｜原话：快速点餐\n"
            "- [P1] R-002 用户可备注少辣不要香菜｜原话：能备注口味", "\n".join(lines))

    def test_opposite_requirements_are_flagged(self):
        text = self._spec(["- [P0] R-001 支持微信支付并自动开具电子发票",
                           "- [P1] R-002 禁止微信支付"])
        rules = [i["rule_id"] for i in inspect_spec(text)["issues"]]
        self.assertIn("QC-20", rules)

    def test_unrelated_requirements_are_quiet(self):
        text = self._spec(["- [P0] R-001 支持微信支付并自动开具电子发票",
                           "- [P1] R-002 禁止修改已提交订单"])
        rules = [i["rule_id"] for i in inspect_spec(text)["issues"]]
        self.assertNotIn("QC-20", rules)


class ImpactTest(unittest.TestCase):
    """改需求之前先知道会废掉哪些任务。"""

    def test_removed_requirement_hits_its_task(self):
        after = CLEAN.replace("- [P1] R-002 用户可备注少辣不要香菜｜原话：能备注口味\n", "")
        tasks = [dict(task_id="T-02", source_refs=[dict(req_id="R-002")],
                      criteria=[dict(id="T-02-AC1")])]
        result = spec_edit.impact(CLEAN, after, tasks)
        self.assertEqual(result["removed"], ["R-002"])
        self.assertEqual(result["tasks"], ["T-02"])
        self.assertEqual(result["criteria"], ["T-02-AC1"])
        self.assertIn("1 个任务要重做", result["summary"])

    def test_untouched_requirement_hits_nothing(self):
        after = CLEAN.replace("高峰时段下单响应小于 2 秒", "高峰时段下单响应小于 3 秒")
        result = spec_edit.impact(CLEAN, after, [dict(task_id="T-01", source_refs=[dict(req_id="R-001")])])
        self.assertEqual(result["changed"], ["R-004"])
        self.assertEqual(result["tasks"], [])


if __name__ == "__main__":
    unittest.main()
