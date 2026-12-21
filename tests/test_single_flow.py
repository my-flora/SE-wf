"""单条主流程：想法 → 澄清 → 讨论/方案/评价 → 选方案 → 需求规格。

这一组盯的是「两条入口合成一条」之后的阶段契约，不是模型质量：
1. 信息够了就进 proposals，不再开逐议题表决；
2. 辩论产物挂上会话后停在 proposal_pick，不会自己往下走；
3. 空答复必须被拒——空白点一下就把方案定了，是最贵的一种默认值；
4. 选了不存在的方案要报错，而不是悄悄退回第一个；
5. 缺验收条件的规格过不了，退回补充后重新跑辩论。
"""
from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

os.environ["SE_WORKFLOW_OFFLINE"] = "1"

import requirements_workflow as workflow  # noqa: E402

IDEA = "我想做一个食堂点餐小程序"


GOOD_SPEC = """# 需求规格说明书 · 食堂点餐小程序

## 1 引言
### 1.1 目的
明确食堂点餐小程序首版的功能与验收边界，供研发与验收对照。
### 1.2 范围
本期只做手机端点餐与取餐号，不做配送与在线支付。
### 1.3 术语与缩写
取餐号：下单后生成的排队编号。

## 2 总体描述
### 2.1 产品目标
给食堂顾客用，减少排队
### 2.2 目标用户与场景
目标用户：食堂顾客。
典型场景：午休前用手机浏览菜单并提交订单。
### 2.3 假设与依赖
假设：食堂当日菜单已录入；依赖：食堂现有菜单数据（待确认）。

## 3 功能需求
### 3.1 点餐
- R-001 浏览菜单和菜品
- R-002 加入购物车并提交订单

## 4 非功能需求
本期不涉及额外非功能指标：按验收标准核对（待确认）。

## 5 接口需求
本期不涉及外部接口需求：首版不接外部系统（待确认）。

## 6 数据需求
本期不涉及额外数据需求：数据范围以第 3 章为准（待确认）。

## 7 其他需求
### 7.1 约束
本期不涉及额外约束：以功能需求列表为范围边界（待确认）。
### 7.2 其他
本期不涉及其他需求（待确认）。

## 8 验收标准
- 能下单并拿到取餐号

## 9 附录
### 9.1 待确认问题
- 是否需要在线支付？
### 9.2 需求来源与原话
- R-001：浏览菜单和菜品
- R-002：加入购物车并提交订单
"""


def debate(proposals=("方案 A", "方案 B"), draft=None):
    draft = GOOD_SPEC if draft is None else draft
    return {
        "proposals": [{"name": name, "goal": name + " 的目标", "capabilities": ["下单"]} for name in proposals],
        "evaluations": [{"role": "商业分析", "proposal": proposals[0], "verdict": "支持", "comment": "先验证"}],
        "discussion": [{"role": "产品分析", "content": "先说主流程"}],
        "draft_markdown": draft,
    }


def ready_state(idea=IDEA):
    """把澄清答完，停在 proposals。"""
    state = workflow.start(idea, 2, proposals=True)
    workflow.advance(state)
    while state["phase"] == "clarification":
        workflow.advance(state, None, "验收：能下单并拿到取餐号")
        workflow.advance(state)
    return state


def prose_state(idea=IDEA, text="先按最简单的做"):
    """一路用散文作答（不带「目标：」这类前缀），把三个缺口逐个问完。"""
    state = workflow.start(idea, 2, proposals=True)
    workflow.advance(state)
    while state["phase"] == "clarification":
        workflow.advance(state, None, text)
        workflow.advance(state)
    return state


class SingleFlowTest(unittest.TestCase):
    def test_ready_idea_goes_to_proposals_not_ledger(self):
        state = ready_state()
        self.assertEqual(state["phase"], "proposals")
        self.assertEqual(state["ledger"], [], "单流程不该再开逐议题表决")

    def test_attach_debate_waits_for_pick(self):
        state = ready_state()
        workflow.attach_debate(state, debate())
        self.assertEqual(state["phase"], "proposal_pick")
        self.assertEqual(len(state["debate"]["proposals"]), 2)
        self.assertTrue(state["debate"]["evaluations"])

    def test_empty_answer_is_rejected(self):
        state = ready_state()
        workflow.attach_debate(state, debate())
        with self.assertRaises(ValueError):
            workflow.advance(state, None, "   ")
        self.assertEqual(state["phase"], "proposal_pick", "拒了之后还得停在原地")

    def test_unknown_proposal_is_rejected(self):
        state = ready_state()
        workflow.attach_debate(state, debate())
        with self.assertRaises(ValueError):
            workflow.advance(state, None, "方案 Z")
        self.assertEqual(state["phase"], "proposal_pick")

    def test_pick_finishes_spec(self):
        state = ready_state()
        workflow.attach_debate(state, debate())
        workflow.advance(state, None, "方案 B")
        self.assertEqual(state["phase"], "approved")
        self.assertEqual(state["selected_proposal"], "方案 B")
        self.assertEqual(len(state["spec_version"]), 64)

    def test_missing_acceptance_sends_back(self):
        # 用户没答验收（答复里没有「验收：」前缀），草稿也没有验收章节：
        # 这种规格不能过，得退回补充。
        state = prose_state("我想做一个点餐小程序")
        self.assertEqual(state["phase"], "proposals")
        workflow.attach_debate(state, debate(draft="# 产品：点餐\n\n## 任务目标\n排队太久\n"))
        workflow.advance(state, None, "方案 A")
        self.assertEqual(state["phase"], "intake")
        self.assertTrue(any("验收" in item for item in state["feedback"]))

    def test_acceptance_from_idea_lands_in_spec(self):
        # 离线模板只抄用户原话，不会自己写验收章节；用户答过的那句必须搬进去，
        # 否则审查会拿同一件事再问一遍。
        state = ready_state("我想做一个点餐小程序\n验收：能下单并拿到取餐号")
        workflow.attach_debate(state, debate(draft="# 产品：点餐\n\n## 任务目标\n排队太久\n"))
        self.assertIn("能下单并拿到取餐号", state["draft"])

    def test_prose_answer_moves_to_next_gap(self):
        # 用户用散文答了「目标」，答复里没有「目标：」前缀，_fields 仍判它缺失。
        # 只取第一个缺口时，去重判据会把问题清空、直接跳进方案，
        # 后面的「功能」「验收」就再也没人问——问过的那条要跳过，不是整体放弃。
        state = workflow.start("我想做一个点餐小程序", 2, proposals=True)
        workflow.advance(state)
        self.assertIn("目标", state["question"])
        workflow.advance(state, None, "给食堂顾客用，减少排队时间")
        workflow.advance(state)
        self.assertEqual(state["phase"], "clarification", "还有缺口就不能往下走")
        self.assertIn("功能", state["question"], "下一个该问功能，不是把整组缺口丢掉")

    def test_guess_product_keeps_single_ge(self):
        # 口语「做个…」比「做一个…」更常见；量词漏了单字「个」，
        # 产品名会被截成「个记账小工具」，后面所有模块名都跟着错。
        from idea_to_spec import _guess_product
        self.assertEqual(_guess_product("我想做个给小区邻居换东西的小工具"), "给小区邻居换东西的小工具")
        self.assertEqual(_guess_product("我想做一个食堂点餐小程序"), "食堂点餐小程序")


if __name__ == "__main__":
    unittest.main()
