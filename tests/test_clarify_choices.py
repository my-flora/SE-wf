"""澄清提问做成选择题：候选摆在桌上，用户勾了才算数。

三条底线：
1. 候选只是建议，不勾就等于没说过——不能因为"列出来了"就当成已确认；
2. 一定要有"自己写"的出口，候选再全也有不合适的时候；
3. 勾中的选项必须带上「目标：」这类前缀，否则离线路径的 `_fields` 认不出，
   这句答复就只是"说过"，进不了规格任何一节。
"""
import unittest

import requirements_workflow as workflow

IDEA = "我想做一个食堂点餐小程序"


class FakeClient:
    def __init__(self, reply):
        self.reply = reply

    def chat_json(self, system, user):
        return self.reply


def started(idea=IDEA):
    """推进到第一次提问。"""
    state = workflow.start(idea, 2, proposals=True)
    workflow.advance(state)
    return state


class OfflineChoicesTest(unittest.TestCase):
    def test_first_question_offers_topic_options(self):
        state = started()
        self.assertEqual(state["phase"], "clarification")
        self.assertEqual(state["question_field"], "目标")
        self.assertIn("顾客", state["question_options"])
        self.assertFalse(state["question_multi"])

    def test_options_follow_the_idea_not_a_generic_list(self):
        # 点餐小程序给的是"顾客 / 商家"，不是通用的"直接使用产品的人"。
        state = started()
        self.assertNotIn("直接使用产品的人", state["question_options"])

    def test_feature_question_is_multi_select(self):
        # 第一版功能是复数：一条条勾出来的才是他真想要的。
        state = started()
        workflow.advance(state, None, "顾客")
        workflow.advance(state)
        self.assertEqual(state["question_field"], "功能")
        self.assertTrue(state["question_multi"])
        self.assertGreaterEqual(len(state["question_options"]), 3)

    def test_choice_answer_keeps_raw_wording_and_field(self):
        # 记录里存原话，拼给下游的文本才加前缀：前缀是为了让规格认得出，
        # 不是为了改写用户说过的话。
        state = started()
        workflow.advance(state, None, "顾客")
        entry = state["answers"][0]
        self.assertEqual(entry["answer"], "顾客")
        self.assertEqual(entry["field"], "目标")
        self.assertIn("目标：顾客", workflow._input(state))

    def test_choice_answer_actually_closes_the_gap(self):
        # 不加前缀时这条答复认不出来，缺口仍在，而"问过的不要再问"会把它跳过——
        # 于是这个缺口永远填不上。答完必须换下一问。
        state = started()
        workflow.advance(state, None, "顾客")
        workflow.advance(state)
        self.assertEqual(state["question_field"], "功能")

    def test_options_are_cleared_after_answering(self):
        # 不清就会带到下一问：用户点的其实是上一题的候选，答完还"通过"了。
        state = started()
        workflow.advance(state, None, "顾客")
        self.assertEqual(state["question_options"], [])
        self.assertEqual(state["question_field"], "")

    def test_empty_answer_is_still_rejected(self):
        # 选择题下面那个"自己写"也走同一条路：空着点提交必须拒。
        state = started()
        with self.assertRaises(ValueError):
            workflow.advance(state, None, "   ")

    def test_all_gaps_answered_by_choices_reaches_proposals(self):
        state = started()
        workflow.advance(state, None, "顾客")
        workflow.advance(state)
        workflow.advance(state, None, "浏览菜单和菜品；加入购物车并提交订单")
        workflow.advance(state)
        workflow.advance(state, None, "能完整走通一次核心使用流程")
        workflow.advance(state)
        self.assertEqual(len(state["answers"]), 3)
        self.assertEqual(state["phase"], "proposals")

    def test_handwritten_answer_is_not_filed_under_a_section(self):
        # 手写的一句不能归到「目标」名下：在"目标用户是谁"下面写"排队太久了"，
        # 归成目标就等于替他编了一条需求。宁可留空，交给审查去问。
        state = started()
        workflow.advance(state, None, "排队太久了，想少等一会儿")
        self.assertNotIn("field", state["answers"][0])
        self.assertNotIn("目标：", workflow._input(state))

    def test_acceptance_choice_reaches_the_spec(self):
        # 勾一条验收条件 = 答了验收；不搬进规格，审查就会换个问法再问一遍。
        state = started()
        state["answers"].append({"question": "请补充「验收：…」",
                                 "answer": "能完整走通一次核心使用流程", "field": "验收"})
        state["draft"] = "# 产品：点餐\n\n## 验收条件\n"
        workflow._ensure_acceptance(state)
        self.assertIn("能完整走通一次核心使用流程", state["draft"])


class ModelChoicesTest(unittest.TestCase):
    def test_model_options_are_sanitized(self):
        # 只要字符串、去空去重、丢掉"自己填/暂不确定"这类出口项，
        # 因为前端本来就补了一个自己写的入口，两个出口会让人不知道该点哪个。
        raw = ["顾客", " 顾客 ", "", None, 3, "其他（请说明）", "暂不确定", "x" * 60, "商家"]
        self.assertEqual(workflow._clean_options(raw), ["顾客", "商家"])

    def test_model_options_are_capped(self):
        self.assertEqual(len(workflow._clean_options([f"选项{i}" for i in range(9)])), 5)

    def test_model_question_maps_to_a_spec_section(self):
        # 模型问的是自然语言，但大多还是那三个缺口。认出来才带得上「目标：」前缀。
        self.assertEqual(workflow._field_of("这个APP的目标用户是谁？"), "目标")
        self.assertEqual(workflow._field_of("怎样算这一版做完了？"), "验收")
        self.assertEqual(workflow._field_of("第一版要做哪些功能？"), "功能")
        self.assertEqual(workflow._field_of("你希望叫什么名字？"), "")
        # 真实的模型提问（截图那一条）："主要服务哪类用户、解决什么核心问题"
        self.assertEqual(workflow._field_of("这个小程序主要服务哪类用户、解决什么核心问题？"), "目标")
        # 带了"用户"二字但不是问目标用户：不能归到「目标」名下。
        self.assertEqual(workflow._field_of("用户下单后要不要支持退款？"), "")

    def test_model_question_carries_options_into_session(self):
        client = FakeClient({"question": "这个APP的目标用户是谁？",
                             "options": ["年轻女性生活方式分享者", "特定兴趣社群", "内容创作者"],
                             "multi": False})
        state = workflow.start("我想做一个内容社区", 2, proposals=True)
        workflow.advance(state, client)
        self.assertEqual(state["phase"], "clarification")
        self.assertEqual(len(state["question_options"]), 3)
        self.assertEqual(state["question_field"], "目标")

    def test_model_without_options_falls_back_to_textbox(self):
        # 没有候选项时前端退回文本框：硬凑四个都不对的选项，比不给更糟。
        client = FakeClient({"question": "你希望这个产品叫什么名字？"})
        state = workflow.start("我想做一个内容社区", 2, proposals=True)
        workflow.advance(state, client)
        self.assertEqual(state["phase"], "clarification")
        self.assertEqual(state["question_options"], [])

    def test_multi_flag_needs_more_than_one_option(self):
        # 只有一个候选却标成多选，等于告诉用户可以选好几项，实际只能选一个。
        client = FakeClient({"question": "第一版要做哪些功能？", "options": ["发帖"], "multi": True})
        state = workflow.start("我想做一个内容社区", 2, proposals=True)
        workflow.advance(state, client)
        self.assertFalse(state["question_multi"])


class LegacySessionTest(unittest.TestCase):
    """选择题上线前建的会话：停在澄清但没有候选。"""

    def legacy(self):
        state = workflow.start("我想做一个食堂点餐小程序", 2, proposals=True)
        # 模拟老存档：只有问题，没有候选字段
        state.update(phase="clarification", question="这个小程序主要服务哪类用户？")
        state.pop("question_options", None)
        return state

    def test_load_fills_options_for_old_session(self):
        state = self.legacy()
        self.assertTrue(workflow.fill_question_options(state))
        self.assertEqual(state["question_field"], "目标")
        self.assertIn("顾客", state["question_options"])

    def test_fill_is_idempotent(self):
        state = self.legacy()
        workflow.fill_question_options(state)
        self.assertFalse(workflow.fill_question_options(state))

    def test_fill_skips_questions_it_cannot_place(self):
        # 认不出是哪一节的自由问题就不补：补了候选项也没法归类，
        # 用户勾了照样进不了规格，等于给了一个假的"已答"。
        state = self.legacy()
        state["question"] = "你希望这个产品叫什么名字？"
        self.assertFalse(workflow.fill_question_options(state))
        self.assertFalse(state.get("question_options"))


if __name__ == "__main__":
    unittest.main()
