"""决策点账本测试。

价值全在"能不能把分歧和缺口分开、能不能拒绝假共识"，所以每条用例都构造一种
真实出现过的表决现场：缺票、弃权、有保留、全员不确定、改立场。
断言的是闭合判据本身，不是统计数字好不好看。
"""
from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import discussion  # noqa: E402

VOTERS = ["商业分析", "用户体验", "技术挑刺", "架构与方案"]


def _point(title="支付方式", stances=None, index="D1", status="open"):
    return {
        "index": index,
        "title": title,
        "question": title,
        "options": [],
        "raised_by": "",
        "status": status,
        "stances": stances or {},
    }


def _stance(level, choice="", reason=""):
    return {"level": level, "choice": choice, "reason": reason, "round": 1}


def _all(level):
    return {voter: _stance(level) for voter in VOTERS}


class LevelNormalizeTest(unittest.TestCase):
    def test_accepts_int_and_label(self):
        self.assertEqual(discussion.normalize_level(1), 1)
        self.assertEqual(discussion.normalize_level("支持"), 1)
        self.assertEqual(discussion.normalize_level("5"), 5)
        self.assertEqual(discussion.normalize_level("反对"), 5)

    def test_unknown_returns_none_not_support(self):
        """认不出来必须是"未表态"，不能默认成支持——这是假共识最常见的来路。"""
        for value in ("", None, "随便", 9, 0, True, [], {}):
            self.assertIsNone(discussion.normalize_level(value), msg=repr(value))

    def test_synonyms(self):
        self.assertEqual(discussion.normalize_level("同意"), 1)
        self.assertEqual(discussion.normalize_level("有保留"), 2)
        self.assertEqual(discussion.normalize_level("信息不足"), 4)
        self.assertEqual(discussion.normalize_level("block"), 5)


class PointAgreedTest(unittest.TestCase):
    def test_all_support_agrees(self):
        self.assertTrue(discussion.point_agreed(_point(stances=_all(1)), "no_objection", VOTERS))

    def test_missing_vote_never_agrees(self):
        """三票支持、一人没说话：不算通过。少了这道门，点会自己"一致"。"""
        stances = {voter: _stance(1) for voter in VOTERS[:3]}
        self.assertFalse(discussion.point_agreed(_point(stances=stances), "no_objection", VOTERS))
        self.assertFalse(discussion.point_agreed(_point(stances=stances), "unanimous", VOTERS))

    def test_no_voters_is_not_agreement(self):
        self.assertFalse(discussion.point_agreed(_point(stances=_all(1)), "no_objection", []))

    def test_oppose_blocks_under_both_rules(self):
        stances = _all(1)
        stances["技术挑刺"] = _stance(5, reason="没有对账机制")
        point = _point(stances=stances)
        self.assertFalse(discussion.point_agreed(point, "no_objection", VOTERS))
        self.assertFalse(discussion.point_agreed(point, "unanimous", VOTERS))

    def test_need_info_blocks_no_objection(self):
        stances = _all(1)
        stances["用户体验"] = _stance(4, reason="不知道用户量级")
        self.assertFalse(discussion.point_agreed(_point(stances=stances), "no_objection", VOTERS))

    def test_abstain_does_not_block_no_objection(self):
        stances = _all(1)
        stances["商业分析"] = _stance(3, reason="不在我的视角")
        self.assertTrue(discussion.point_agreed(_point(stances=stances), "no_objection", VOTERS))

    def test_abstain_blocks_unanimous(self):
        stances = _all(1)
        stances["商业分析"] = _stance(3, reason="不在我的视角")
        self.assertFalse(discussion.point_agreed(_point(stances=stances), "unanimous", VOTERS))

    def test_reserved_counts_as_support_under_both_rules(self):
        stances = _all(1)
        stances["架构与方案"] = _stance(2, reason="能跑，但扩展性一般")
        point = _point(stances=stances)
        self.assertTrue(discussion.point_agreed(point, "no_objection", VOTERS))
        self.assertTrue(discussion.point_agreed(point, "unanimous", VOTERS))


class SettleTest(unittest.TestCase):
    def test_agreed_is_written_back(self):
        point = _point(stances=_all(1))
        result = discussion.settle([point], rule="no_objection", voters=VOTERS)
        self.assertEqual(result["agreed"], ["D1"])
        self.assertEqual(point["status"], "agreed")

    def test_all_need_info_becomes_deferred_after_exchanges(self):
        """全员"需更多信息"是信息缺口，交锋用尽后转待定，不再空转轮次。"""
        point = _point(stances=_all(4))
        result = discussion.settle([point], rule="no_objection", voters=VOTERS,
                                   exchanges={"D1": 2}, exchanges_per_point=2)
        self.assertEqual(result["deferred"], ["D1"])
        self.assertEqual(point["status"], "deferred")

    def test_need_info_stays_open_before_exchanges_used_up(self):
        point = _point(stances=_all(4))
        result = discussion.settle([point], rule="no_objection", voters=VOTERS,
                                   exchanges={"D1": 0}, exchanges_per_point=2)
        self.assertEqual(result["open"], ["D1"])
        self.assertEqual(point["status"], "open")

    def test_opposition_stays_open(self):
        stances = _all(1)
        stances["技术挑刺"] = _stance(5, reason="会丢数据")
        point = _point(stances=stances)
        result = discussion.settle([point], rule="no_objection", voters=VOTERS,
                                   exchanges={"D1": 5}, exchanges_per_point=2)
        self.assertEqual(result["open"], ["D1"])
        self.assertEqual(point["status"], "open")

    def test_settled_points_are_not_recounted(self):
        point = _point(stances=_all(1), status="agreed")
        result = discussion.settle([point], rule="no_objection", voters=VOTERS)
        self.assertEqual(result["agreed"], [])
        self.assertEqual(result["open"], [])

    def test_unknown_rule_falls_back_to_default(self):
        point = _point(stances=_all(1))
        result = discussion.settle([point], rule="谁嗓门大听谁的", voters=VOTERS)
        self.assertEqual(result["rule"], discussion.DEFAULT_RULE)


class MergePointsTest(unittest.TestCase):
    def test_first_round_adds_points_with_index(self):
        ledger = discussion.merge_points([{"title": "支付方式"}, {"title": "登录方式"}])
        self.assertEqual([p["index"] for p in ledger], ["D1", "D2"])
        self.assertEqual([p["title"] for p in ledger], ["支付方式", "登录方式"])

    def test_same_title_is_not_duplicated(self):
        ledger = discussion.merge_points([{"title": "支付方式"}, {"title": "支付方式。"}])
        self.assertEqual(len(ledger), 1)

    def test_later_rounds_do_not_add(self):
        ledger = discussion.merge_points([{"title": "新点"}], existing=[], round_no=2)
        self.assertEqual(ledger, [])

    def test_cap_at_max_points(self):
        raw = [{"title": f"点{i}"} for i in range(20)]
        ledger = discussion.merge_points(raw)
        self.assertLessEqual(len(ledger), discussion.MAX_POINTS)

    def test_per_round_quota(self):
        raw = [{"title": f"点{i}"} for i in range(6)]
        ledger = discussion.merge_points(raw)
        self.assertEqual(len(ledger), discussion.NEW_POINTS_PER_ROUND)

    def test_point_without_title_is_dropped(self):
        ledger = discussion.merge_points([{"question": ""}, "", None, {"title": "有效点"}])
        self.assertEqual([p["title"] for p in ledger], ["有效点"])

    def test_existing_points_keep_status(self):
        existing = [{"index": "D1", "title": "旧点", "status": "agreed", "stances": {"a": _stance(1)}}]
        ledger = discussion.merge_points([{"title": "新点"}], existing=existing)
        self.assertEqual(ledger[0]["status"], "agreed")
        self.assertEqual(ledger[1]["index"], "D2")


class ApplyStancesTest(unittest.TestCase):
    def test_writes_by_index(self):
        ledger = [discussion.normalize_point({"title": "支付方式"}, 1)]
        summary = discussion.apply_stances(ledger, voter="技术挑刺",
                                           stances=[{"index": "D1", "level": 5, "reason": "没有对账"}])
        self.assertEqual(summary["written"], ["D1"])
        self.assertEqual(discussion.level_of(ledger[0], "技术挑刺"), 5)

    def test_falls_back_to_title(self):
        ledger = [discussion.normalize_point({"title": "支付方式"}, 1)]
        summary = discussion.apply_stances(ledger, voter="用户体验",
                                           stances=[{"title": "支付方式", "level": 1}])
        self.assertEqual(summary["written"], ["D1"])

    def test_unknown_index_is_reported_not_dropped(self):
        ledger = [discussion.normalize_point({"title": "支付方式"}, 1)]
        summary = discussion.apply_stances(ledger, voter="商业分析",
                                           stances=[{"index": "D9", "level": 1}])
        self.assertEqual(summary["written"], [])
        self.assertEqual(summary["ignored"], ["D9"])

    def test_level_change_is_recorded_with_reason(self):
        """改立场必须留痕：谁从哪一级改到哪一级、因为什么。"""
        ledger = [discussion.normalize_point({"title": "支付方式"}, 1)]
        discussion.apply_stances(ledger, voter="技术挑刺",
                                 stances=[{"index": "D1", "level": 5, "reason": "会丢数据"}])
        summary = discussion.apply_stances(
            ledger, voter="技术挑刺", round_no=2,
            stances=[{"index": "D1", "level": 1, "reason": "补充了幂等设计，接受"}])
        self.assertEqual(len(summary["changed"]), 1)
        change = summary["changed"][0]
        self.assertEqual((change["from"], change["to"]), (5, 1))
        self.assertIn("幂等", change["reason"])

    def test_same_level_is_not_a_change(self):
        ledger = [discussion.normalize_point({"title": "支付方式"}, 1)]
        discussion.apply_stances(ledger, voter="技术挑刺", stances=[{"index": "D1", "level": 1}])
        summary = discussion.apply_stances(ledger, voter="技术挑刺", round_no=2,
                                           stances=[{"index": "D1", "level": 1}])
        self.assertEqual(summary["changed"], [])


class BuildLedgerTest(unittest.TestCase):
    def test_counts_three_states_separately(self):
        # build_ledger 只汇总，不结算：状态由 settle 写过之后才有意义
        ledger = [
            _point("支付方式", _all(1), "D1", status="agreed"),
            _point("登录方式", _all(4), "D2", status="deferred"),
            _point("数据导出", {v: _stance(5) for v in VOTERS}, "D3"),
        ]
        report = discussion.build_ledger(ledger, rule="no_objection", voters=VOTERS)
        self.assertEqual(report["stats"]["points"], 3)
        self.assertEqual(report["stats"]["agreed"], 1)
        self.assertEqual(report["stats"]["deferred"], 1)
        self.assertEqual(report["stats"]["open"], 1)
        self.assertFalse(report["converged"])

    def test_converged_requires_no_open_point(self):
        ledger = [
            _point("支付方式", _all(1), "D1", status="agreed"),
            _point("登录方式", _all(4), "D2", status="deferred"),
        ]
        report = discussion.build_ledger(ledger, voters=VOTERS)
        self.assertTrue(report["converged"], "待定不算未了结：缺口已经交代清楚")

    def test_missing_voter_is_listed(self):
        stances = {voter: _stance(1) for voter in VOTERS[:2]}
        report = discussion.build_ledger([_point(stances=stances)], voters=VOTERS)
        self.assertEqual(sorted(report["points"][0]["missing"]), sorted(VOTERS[2:]))

    def test_empty_ledger_is_not_converged(self):
        report = discussion.build_ledger([], voters=VOTERS)
        self.assertFalse(report["converged"])
        self.assertEqual(report["stats"]["points"], 0)

    def test_markdown_lists_every_point(self):
        ledger = [_point("支付方式", _all(1), "D1"), _point("登录方式", _all(5), "D2")]
        report = discussion.build_ledger(ledger, voters=VOTERS)
        text = discussion.render_markdown(report, "校园二手教材流转")
        self.assertIn("D1", text)
        self.assertIn("D2", text)
        self.assertIn("已了结", text)
        self.assertIn("未了结", text)


class ExchangeTest(unittest.TestCase):
    """交锋记录：没有编号就没法归因，没有归因的"收敛"只是表态。"""

    def test_exchange_gets_sequential_seq(self):
        ledger = [_point("支付方式", _all(4), "D1")]
        first = discussion.add_exchange(ledger, point_index="D1", speaker="技术挑刺",
                                        kind="challenge", content="校园场景没有支付资质", target="商业分析")
        second = discussion.add_exchange(ledger, point_index="D1", speaker="商业分析",
                                         kind="respond", content="可以先走线下现金结算", target="技术挑刺")
        self.assertEqual(first["seq"], "D1-E1")
        self.assertEqual(second["seq"], "D1-E2")
        self.assertEqual(ledger[0]["exchanges"][1]["kind_label"], "回应")

    def test_empty_content_is_rejected(self):
        ledger = [_point("支付方式", _all(4), "D1")]
        self.assertIsNone(discussion.add_exchange(ledger, point_index="D1", speaker="技术挑刺", content="   "))
        self.assertEqual(ledger[0].get("exchanges"), None)

    def test_unknown_point_is_rejected(self):
        ledger = [_point("支付方式", _all(4), "D1")]
        self.assertIsNone(discussion.add_exchange(ledger, point_index="D9", speaker="技术挑刺", content="？"))
        self.assertIsNone(discussion.add_exchange(ledger, point_index="", speaker="技术挑刺", content="？"))

    def test_speaking_to_self_is_rejected(self):
        ledger = [_point("支付方式", _all(4), "D1")]
        self.assertIsNone(discussion.add_exchange(
            ledger, point_index="D1", speaker="技术挑刺", content="自言自语", target="技术挑刺"))

    def test_unknown_kind_falls_back_to_claim(self):
        ledger = [_point("支付方式", _all(4), "D1")]
        record = discussion.add_exchange(ledger, point_index="D1", speaker="用户体验",
                                         kind="吐槽", content="流程太长")
        self.assertEqual(record["kind"], "claim")
        self.assertEqual(record["kind_label"], "主张")

    def test_point_lookup_falls_back_to_title(self):
        ledger = [_point("支付方式", _all(4), "D1")]
        record = discussion.add_exchange(ledger, point_index="支付方式", speaker="用户体验", content="太长")
        self.assertEqual(record["seq"], "D1-E1")

    def test_counts_only_points_with_exchanges(self):
        ledger = [_point("支付方式", _all(4), "D1"), _point("登录方式", _all(1), "D2", status="agreed")]
        discussion.add_exchange(ledger, point_index="D1", speaker="技术挑刺", content="a")
        discussion.add_exchange(ledger, point_index="D1", speaker="用户体验", content="b")
        self.assertEqual(discussion.exchange_counts(ledger), {"D1": 2})

    def test_exchange_records_which_round_it_came_from(self):
        """轮次要记在论据上：不记的话多轮讨论在界面上只能按追加顺序平铺，
        "第 2 轮说了什么"无从分辨，也不该由前端去猜。"""
        ledger = [_point("支付方式", _all(4), "D1")]
        first = discussion.add_exchange(ledger, point_index="D1", speaker="技术挑刺",
                                        content="第一轮的话", round_no=1)
        second = discussion.add_exchange(ledger, point_index="D1", speaker="商业分析",
                                         content="第二轮的话", round_no=2)
        self.assertEqual(first["round"], 1)
        self.assertEqual(second["round"], 2)

    def test_round_defaults_to_zero_when_caller_omits_it(self):
        """0 表示"调用方没给"，不是"第 0 轮"——单轮场景和旧数据都走这里。"""
        ledger = [_point("支付方式", _all(4), "D1")]
        record = discussion.add_exchange(ledger, point_index="D1", speaker="技术挑刺", content="单轮")
        self.assertEqual(record["round"], 0)

    def test_round_survives_into_the_ledger_report(self):
        """报告是前端唯一的数据来源，字段在 build_ledger 掉了等于没记。"""
        ledger = [_point("支付方式", _all(4), "D1")]
        discussion.add_exchange(ledger, point_index="D1", speaker="技术挑刺", content="a", round_no=1)
        discussion.add_exchange(ledger, point_index="D1", speaker="商业分析", content="b", round_no=2)
        report = discussion.build_ledger(ledger, voters=list(_all(4)))
        self.assertEqual([row["round"] for row in report["points"][0]["exchanges"]], [1, 2])


class RoundPlanTest(unittest.TestCase):
    """停止条件写死，否则"多轮"会退化成"一直聊到模型不想聊"。"""

    def test_stops_when_nothing_open(self):
        ledger = [_point("支付方式", _all(1), "D1", status="agreed")]
        plan = discussion.round_plan(ledger, VOTERS, round_no=1)
        self.assertTrue(plan["stop"])
        self.assertIn("没有未了结", plan["reason"])

    def test_stops_at_round_limit(self):
        ledger = [_point("支付方式", _all(5), "D1")]
        plan = discussion.round_plan(ledger, VOTERS, round_no=3, max_rounds=2)
        self.assertTrue(plan["stop"])
        self.assertIn("上限", plan["reason"])

    def test_asks_once_before_giving_up_on_info_gaps(self):
        """全员缺信息不等于立刻放弃：`answer` 类交锋就是用来填缺口的，先给一轮问的机会。"""
        ledger = [_point("支付方式", _all(4), "D1")]
        plan = discussion.round_plan(ledger, VOTERS, round_no=1)
        self.assertFalse(plan["stop"], "还没问过就不该停，否则缺口永远填不上")
        self.assertEqual(plan["points"], ["D1"])

    def test_stops_when_info_gaps_already_asked(self):
        ledger = [_point("支付方式", _all(4), "D1")]
        for speaker in ("用户体验", "技术挑刺"):
            discussion.add_exchange(ledger, point_index="D1", speaker=speaker, content="问过了")
        plan = discussion.round_plan(ledger, VOTERS, round_no=2)
        self.assertTrue(plan["stop"], "问过两轮仍是全员缺信息，再吵也闭不了")
        self.assertIn("信息缺口", plan["reason"])

    def test_stops_when_no_dissent(self):
        stances = {VOTERS[0]: _stance(3), VOTERS[1]: _stance(3),
                   VOTERS[2]: _stance(2), VOTERS[3]: _stance(2)}
        ledger = [_point("支付方式", stances, "D1")]
        # unanimous 规则下「弃权」不算通过，但也没有可吵的分歧
        plan = discussion.round_plan(ledger, VOTERS, round_no=1)
        self.assertTrue(plan["stop"])
        self.assertIn("无可交锋", plan["reason"])

    def test_continues_when_someone_objects(self):
        stances = {VOTERS[0]: _stance(1), VOTERS[1]: _stance(2),
                   VOTERS[2]: _stance(5, reason="没有支付资质"), VOTERS[3]: _stance(1)}
        ledger = [_point("支付方式", stances, "D1"), _point("登录方式", _all(1), "D2", status="agreed")]
        plan = discussion.round_plan(ledger, VOTERS, round_no=1)
        self.assertFalse(plan["stop"])
        self.assertEqual(plan["points"], ["D1"], "只吵有异议的点，已了结的不再翻出来")

    def test_info_gap_points_get_debated_before_deferred(self):
        """信息缺口的点也要进第一轮交锋——它可能是别人一句话就能回答的问题。"""
        stances_open = {VOTERS[0]: _stance(1), VOTERS[1]: _stance(1),
                        VOTERS[2]: _stance(5, reason="方案不可行"), VOTERS[3]: _stance(1)}
        ledger = [
            _point("支付方式", stances_open, "D1"),
            _point("登录方式", _all(4), "D2"),
        ]
        plan = discussion.round_plan(ledger, VOTERS, round_no=1)
        self.assertFalse(plan["stop"])
        self.assertEqual(plan["points"], ["D1", "D2"],
                         "有异议的和缺信息的都要问，只是缺信息的问完还不闭就转待定")


class StanceChangeTest(unittest.TestCase):
    """改立场必须写明因哪条交锋，否则"收敛"和"随大流"分不开。"""

    def test_change_records_from_to_and_because(self):
        ledger = [_point("支付方式", _all(4), "D1")]
        discussion.add_exchange(ledger, point_index="D1", speaker="技术挑刺",
                                kind="challenge", content="校园场景没有支付资质")
        result = discussion.apply_stances(
            ledger, voter="商业分析", round_no=2,
            stances=[{"index": "D1", "level": 1, "reason": "改为线下现金结算",
                      "because": "D1-E1"}],
        )
        self.assertEqual(len(result["changed"]), 1)
        record = ledger[0]["changes"][0]
        self.assertEqual(record["from"], 4)
        self.assertEqual(record["to"], 1)
        self.assertEqual(record["because"], "D1-E1")
        self.assertEqual(record["voter"], "商业分析")
        self.assertEqual(record["round"], 2)

    def test_unchanged_stance_writes_no_history(self):
        ledger = [_point("支付方式", _all(5), "D1")]
        result = discussion.apply_stances(ledger, voter="技术挑刺", round_no=2,
                                          stances=[{"index": "D1", "level": 5, "reason": "仍然反对"}])
        self.assertEqual(result["changed"], [])
        self.assertEqual(ledger[0].get("changes"), None)

    def test_stance_keeps_because_on_the_stance(self):
        ledger = [_point("支付方式", _all(4), "D1")]
        discussion.apply_stances(ledger, voter="用户体验", round_no=2,
                                 stances=[{"index": "D1", "level": 1, "because": "D1-E3"}])
        self.assertEqual(ledger[0]["stances"]["用户体验"]["because"], "D1-E3")

    def test_report_exposes_changes(self):
        ledger = [_point("支付方式", _all(4), "D1")]
        discussion.add_exchange(ledger, point_index="D1", speaker="技术挑刺", content="没资质")
        discussion.apply_stances(ledger, voter="商业分析", round_no=2,
                                 stances=[{"index": "D1", "level": 1, "because": "D1-E1",
                                           "reason": "被资质约束说服"}])
        report = discussion.build_ledger(ledger, voters=VOTERS)
        self.assertEqual(report["stats"]["changed_stances"], 1)
        self.assertEqual(report["stats"]["exchanges"], 1)
        self.assertEqual(report["points"][0]["exchange_count"], 1)
        self.assertEqual(report["changes"][0]["because"], "D1-E1")

    def test_markdown_renders_exchanges_and_changes(self):
        ledger = [_point("支付方式", _all(4), "D1")]
        discussion.add_exchange(ledger, point_index="D1", speaker="技术挑刺",
                                kind="challenge", content="校园场景没有支付资质")
        discussion.apply_stances(ledger, voter="商业分析", round_no=2,
                                 stances=[{"index": "D1", "level": 1, "because": "D1-E1",
                                           "reason": "改为线下结算"}])
        text = discussion.render_markdown(discussion.build_ledger(ledger, voters=VOTERS), "二手教材")
        self.assertIn("## 交锋记录", text)
        self.assertIn("D1-E1", text)
        self.assertIn("## 立场变化", text)
        self.assertIn("需更多信息 → 支持", text)


class SettleDeferralTest(unittest.TestCase):
    """缺口转待定的时机：问过才转，没问过不转。

    这条判据决定了"待定"到底代表什么。转早了，本来一句话能问清的事被推给用户；
    转晚了，报告里堆一堆"未了结"，看着像分歧其实只是缺资料。
    """

    def test_info_gap_stays_open_before_being_asked(self):
        ledger = [_point("支付方式", _all(4), "D1")]
        result = discussion.settle(ledger, voters=VOTERS, exchanges={})
        self.assertEqual(result["deferred"], [])
        self.assertEqual(result["open"], ["D1"], "还没问过就转待定，等于把能问清的事推给用户")
        self.assertEqual(ledger[0]["status"], "open")

    def test_info_gap_becomes_deferred_after_being_asked(self):
        ledger = [_point("支付方式", _all(4), "D1")]
        result = discussion.settle(ledger, voters=VOTERS, exchanges={"D1": 2})
        self.assertEqual(result["deferred"], ["D1"])
        self.assertEqual(ledger[0]["status"], "deferred", "问过两轮仍全员缺信息，才该转人工")

    def test_objection_never_defers_itself(self):
        """反对不能靠"吵够了"自动转待定：它需要人裁决，不是缺资料。"""
        stances = {VOTERS[0]: _stance(1), VOTERS[1]: _stance(1),
                   VOTERS[2]: _stance(5, reason="没有支付资质"), VOTERS[3]: _stance(1)}
        ledger = [_point("支付方式", stances, "D1")]
        result = discussion.settle(ledger, voters=VOTERS, exchanges={"D1": 9})
        self.assertEqual(result["deferred"], [])
        self.assertEqual(result["open"], ["D1"])


    def test_reports_exhausted_not_no_dissent(self):
        """问够了和没分歧是两件事：前者等人工裁决，后者本就无需裁决。

        混成一句"无可交锋"，报告就会把一个还有 1 票缺信息的点说成"没人有异议"。
        """
        stances = {VOTERS[0]: _stance(1), VOTERS[1]: _stance(2),
                   VOTERS[2]: _stance(4, reason="缺支付资质信息"), VOTERS[3]: _stance(2)}
        ledger = [_point("支付方式", stances, "D1")]
        for speaker in ("技术挑刺", "用户体验"):
            discussion.add_exchange(ledger, point_index="D1", speaker=speaker, content="问过了")
        plan = discussion.round_plan(ledger, VOTERS, round_no=2)
        self.assertTrue(plan["stop"])
        self.assertIn("问过", plan["reason"])
        self.assertNotIn("无可交锋", plan["reason"])


class EscalationTest(unittest.TestCase):
    """吵完之后的三选一：允许带分歧往下走，不允许分歧消失。"""

    def _open_ledger(self):
        stances = {VOTERS[0]: _stance(1), VOTERS[1]: _stance(1),
                   VOTERS[2]: _stance(5, reason="没有支付资质"), VOTERS[3]: _stance(5, reason="合规风险")}
        ledger = [_point("支付方式", stances, "D1")]
        report = discussion.build_ledger(ledger, voters=VOTERS)
        return ledger, report

    def test_not_needed_when_everything_settled(self):
        ledger = [_point("支付方式", _all(1), "D1")]
        discussion.settle(ledger, voters=VOTERS)
        report = discussion.build_ledger(ledger, voters=VOTERS)
        plan = discussion.escalation(report)
        self.assertFalse(plan["needed"])
        self.assertEqual(plan["points"], [])

    def test_offers_three_options_with_default(self):
        _, report = self._open_ledger()
        plan = discussion.escalation(report, rounds_used=2)
        keys = [option["key"] for option in plan["options"]]
        self.assertEqual(keys, ["merge_with_dissent", "continue_debate", "facilitator_rules"])
        self.assertEqual(plan["default"], "merge_with_dissent")
        self.assertEqual([p["index"] for p in plan["points"]], ["D1"])

    def test_continue_option_disappears_at_round_cap(self):
        """到顶之后「再吵一轮」必须从选项里消失。

        留着它就是一个永远能点、点了却没用的按钮：上限封顶后游标照样往前走，
        round_plan 立刻以「轮次用尽」再停一次，于是同一个提问无限重复，
        账本一步都不动——用户只会以为界面卡了。
        """
        _, report = self._open_ledger()
        plan = discussion.escalation(
            report,
            rounds_used=discussion.MAX_DEBATE_ROUNDS_CAP,
            max_rounds=discussion.MAX_DEBATE_ROUNDS_CAP,
        )
        self.assertEqual([option["key"] for option in plan["options"]],
                         ["merge_with_dissent", "facilitator_rules"])
        self.assertFalse(plan["continue_available"])

    def test_continue_option_shows_remaining_budget(self):
        """按钮得说清点一下换来多少预算，否则用户不知道该不该点。"""
        _, report = self._open_ledger()
        plan = discussion.escalation(report, rounds_used=2, max_rounds=2)
        option = [item for item in plan["options"] if item["key"] == "continue_debate"][0]
        self.assertIn("2/2", option["note"])
        self.assertIn("3 轮", option["note"])
        self.assertTrue(plan["continue_available"])

    def test_continue_option_needs_a_round_cursor(self):
        """一次跑完的讨论没有轮次可放宽，摆这个按钮等于摆一个死按钮。"""
        _, report = self._open_ledger()
        plan = discussion.escalation(report, rounds_used=2, allow_continue=False)
        self.assertNotIn("continue_debate", [item["key"] for item in plan["options"]])
        self.assertTrue(plan["needed"], "去掉一个选项不等于不需要人工介入")

    def test_continue_rejected_at_cap_even_when_asked_directly(self):
        """界面不渲染按钮不算修好——直接调接口一样能进来。"""
        ledger, _ = self._open_ledger()
        result = discussion.apply_escalation(
            "continue_debate", ledger, max_rounds=discussion.MAX_DEBATE_ROUNDS_CAP)
        self.assertFalse(result["ok"])
        self.assertIn("上限", result["error"])
        self.assertEqual(ledger[0]["status"], "open", "被拒绝时不能动状态")

    def test_markdown_lists_only_available_options(self):
        """导出的文档说有三种选法、界面上只给两个，是最伤信任的那种不一致。"""
        _, report = self._open_ledger()
        plan = discussion.escalation(
            report, rounds_used=4, max_rounds=discussion.MAX_DEBATE_ROUNDS_CAP)
        text = discussion.render_markdown(report, "校园二手", options=plan["options"])
        self.assertNotIn("continue_debate", text)
        self.assertIn("facilitator_rules", text)

    def test_merge_without_dissent_note_is_rejected(self):
        """空着提交等于假装一致，这是整条流程唯一不能松的校验。"""
        ledger, _ = self._open_ledger()
        result = discussion.apply_escalation("merge_with_dissent", ledger, note="")
        self.assertFalse(result["ok"])
        self.assertIn("分歧记录", result["error"])
        self.assertEqual(ledger[0]["status"], "open", "被拒绝时不能动状态")

    def test_facilitator_ruling_also_requires_reason(self):
        ledger, _ = self._open_ledger()
        result = discussion.apply_escalation("facilitator_rules", ledger, note="   ")
        self.assertFalse(result["ok"])

    def test_merge_marks_dissent_not_agreed(self):
        ledger, _ = self._open_ledger()
        result = discussion.apply_escalation(
            "merge_with_dissent", ledger, note="资质问题留给线下确认", decider="范云娜")
        self.assertTrue(result["ok"])
        self.assertEqual(result["resolved"], ["D1"])
        self.assertEqual(ledger[0]["status"], discussion.STATUS_DISSENT)
        report = discussion.build_ledger(ledger, voters=VOTERS)
        self.assertEqual(report["stats"]["dissent"], 1)
        self.assertEqual(report["stats"]["agreed"], 0, "带分歧不算已了结")
        self.assertFalse(report["converged"], "带分歧整合不能被读成收敛")
        self.assertFalse(report["clean"])

    def test_ruled_is_separate_status(self):
        ledger, _ = self._open_ledger()
        discussion.apply_escalation("facilitator_rules", ledger, note="按合规要求走线下结算")
        self.assertEqual(ledger[0]["status"], discussion.STATUS_RULED)
        report = discussion.build_ledger(ledger, voters=VOTERS)
        self.assertEqual(report["stats"]["ruled"], 1)
        self.assertEqual(report["stats"]["dissent"], 0)

    def test_continue_debate_does_not_touch_status(self):
        ledger, _ = self._open_ledger()
        result = discussion.apply_escalation("continue_debate", ledger)
        self.assertTrue(result["ok"])
        self.assertTrue(result["continue"])
        self.assertEqual(result["resolved"], [])
        self.assertEqual(ledger[0]["status"], "open", "追加一轮不代表任何点已了结")

    def test_unknown_choice_rejected(self):
        ledger, _ = self._open_ledger()
        self.assertFalse(discussion.apply_escalation("auto_merge", ledger, note="x")["ok"])
        self.assertFalse(discussion.apply_escalation("", ledger)["ok"])

    def test_no_open_point_means_nothing_to_apply(self):
        ledger = [_point("支付方式", _all(1), "D1")]
        discussion.settle(ledger, voters=VOTERS)
        self.assertFalse(discussion.apply_escalation("merge_with_dissent", ledger, note="x")["ok"])

    def test_markdown_keeps_dissent_section(self):
        ledger, _ = self._open_ledger()
        discussion.apply_escalation("merge_with_dissent", ledger, note="资质问题留给线下确认")
        text = discussion.render_markdown(discussion.build_ledger(ledger, voters=VOTERS), "校园二手")
        self.assertIn("## 分歧记录", text)
        self.assertIn("资质问题留给线下确认", text)
        self.assertIn("已了结（带分歧）", text)
        self.assertNotIn("## 待人工决定", text)

    def test_markdown_lists_pending_choice(self):
        _, report = self._open_ledger()
        text = discussion.render_markdown(report, "校园二手")
        self.assertIn("## 待人工决定", text)
        for key in ("merge_with_dissent", "continue_debate", "facilitator_rules"):
            self.assertIn(key, text)

    def test_refresh_recomputes_stats_after_choice(self):
        """人工改完状态必须重算汇总，否则表格说已了结、标题还说未收敛。"""
        ledger, report = self._open_ledger()
        discussion.apply_escalation("merge_with_dissent", ledger, note="留异议")
        report["points"][0]["status"] = discussion.STATUS_DISSENT
        refreshed = discussion.refresh(report)
        self.assertEqual(refreshed["stats"]["open"], 0)
        self.assertEqual(refreshed["stats"]["dissent"], 1)
        self.assertFalse(refreshed["converged"])

    def test_refresh_updates_status_label(self):
        """只改状态不改文案，表格会写"未了结"而标题说"已处理"。"""
        _, report = self._open_ledger()
        report["points"][0]["status"] = discussion.STATUS_DISSENT
        refreshed = discussion.refresh(report)
        self.assertEqual(refreshed["points"][0]["status_label"], "已了结（带分歧）")
        self.assertNotIn("未了结", refreshed["points"][0]["status_label"])


if __name__ == "__main__":
    unittest.main()
