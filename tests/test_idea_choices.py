"""想法细化：一句话 → 勾选项 → 澄清问题真的变少。

这一层的风险不是"接口通不通"，而是**勾了等于没勾**：
前端按 users / features / platform / scope 这四个 key 拼文本，后端一旦改了 key 名，
勾选会被静默丢掉——界面照样显示"已勾 4 项"，需求里却一个字都没多。
所以断言分两类：key 契约（前端拼得出来）、效果（澄清真的少问了）。
"""

import unittest

import idea_to_spec
import requirements_workflow

# 前端 ideaChoiceDetails() 依赖的键。改这里就是改前后端契约。
PICKED_KEYS = {"users", "features", "platform", "scope"}


class ChoiceContractTest(unittest.TestCase):
    def test_keys_cover_what_frontend_composes(self):
        keys = {q["key"] for q in idea_to_spec.choice_questions("我想做一个食堂点餐小程序")}
        self.assertTrue(PICKED_KEYS <= keys, f"后端少了前端要拼的键：{PICKED_KEYS - keys}")

    def test_every_question_is_answerable(self):
        for q in idea_to_spec.choice_questions("我想做一个食堂点餐小程序"):
            self.assertIn(q["type"], ("single", "multiple"), q)
            self.assertTrue(q["options"], q)
            self.assertTrue(all(isinstance(o, str) and o.strip() for o in q["options"]), q)

    def test_short_idea_still_gets_choices(self):
        # 想法越短越需要选项。这里刻意不设"想法够长就不给"的门槛：
        # 判断"够不够详细"本身就是在猜，猜错就直接少问了用户一个该问的问题。
        for idea in ("记账", "我想做个小工具"):
            self.assertTrue(idea_to_spec.choice_questions(idea), idea)


class ClarifyEffectTest(unittest.TestCase):
    def _first_question(self, idea):
        state = requirements_workflow.start(idea, 2)
        requirements_workflow.advance(state, None, "")
        return state["phase"], (state.get("question") or "")

    def test_bare_idea_asks_for_goal(self):
        phase, question = self._first_question("我想做一个食堂点餐小程序")
        self.assertEqual(phase, "clarification")
        self.assertIn("「目标", question)

    def test_picked_details_retire_the_questions_they_answer(self):
        idea = (
            "我想做一个食堂点餐小程序\n"
            "目标：主要给 顾客 使用\n"
            "功能：浏览菜单和菜品；加入购物车并提交订单\n"
            "约束：首期平台 微信小程序；范围 先完成从选菜到下单的流程"
        )
        phase, question = self._first_question(idea)
        self.assertEqual(phase, "clarification")
        # 目标和功能已经答过，再问一遍就是让用户重复劳动
        self.assertNotIn("「目标", question)
        self.assertNotIn("「功能", question)
        self.assertIn("「验收", question)


class SelectionMergeTest(unittest.TestCase):
    def test_uncertain_never_becomes_a_requirement(self):
        md = idea_to_spec.apply_choice_selections(
            "我想做一个食堂点餐小程序", "",
            {"scope": ["暂不确定"], "platform": "暂不确定"},
        )
        self.assertNotIn("暂不确定", md)

    def test_picked_feature_keeps_the_users_own_words(self):
        md = idea_to_spec.apply_choice_selections(
            "我想做一个食堂点餐小程序", "",
            {"features": ["浏览菜单和菜品"]},
        )
        self.assertIn("浏览菜单和菜品", md)
        self.assertIn("原话", md)


if __name__ == "__main__":
    unittest.main()
