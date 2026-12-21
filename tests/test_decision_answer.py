"""待定决策点：用户补一句就闭合，而且必须进规格。

两个风险：①答复只留在讨论记录里——界面上看不出发生过什么，规格也没收到，
用户等于白答一次；②把"已回答"当成"专家同意"，于是"待定 0 个"被读成"全都通过了"。
"""

import unittest

import app


DRAFT = (
    "# 产品：点餐小程序\n\n"
    "## 任务目标\n给单店顾客扫码点餐\n\n"
    "## 功能模块\n### 菜单浏览\n- [P0] 顾客扫码后看到当日菜单和价格\n\n"
    "## 约束\n- 首版只做单店\n"
)


def _entry(status="deferred", draft=DRAFT):
    block = {
        "rule": "majority",
        "voters": ["商业分析", "用户体验"],
        "changes": [],
        "points": [{
            "index": "D2", "title": "付费方与收费模式", "question": "谁付费、怎么收",
            "options": [], "raised_by": "", "status": status,
            "roles": ["商业分析", "用户体验"], "stance_rows": [], "exchanges": [],
        }],
    }
    return {"discussion": {"decision_points": block}, "draft_current": draft}


class AnswerTest(unittest.TestCase):
    def test_deferred_point_closes_and_keeps_the_words(self):
        entry = _entry()
        error, info = app.apply_decision_answer(entry, "D2", "首期只面向单店，按门店月费订阅")
        self.assertIsNone(error)
        point = info["decision_points"]["points"][0]
        self.assertEqual(point["status"], "answered")
        self.assertEqual(point["user_answer"], "首期只面向单店，按门店月费订阅")

    def test_stats_follow_the_status(self):
        # 改了状态却不重算，界面会写「待定 1 个」而卡片写着「缺口已补」，自相矛盾。
        entry = _entry()
        _, info = app.apply_decision_answer(entry, "D2", "月费订阅")
        stats = info["decision_points"]["stats"]
        self.assertEqual(stats["deferred"], 0)
        self.assertEqual(stats["answered"], 1)

    def test_answer_reaches_the_spec_as_a_constraint(self):
        # 这条是重点：答案停在讨论记录里，任务分解时照样没人知道。
        entry = _entry()
        app.apply_decision_answer(entry, "D2", "按门店月费订阅")
        parsed = app.parse_spec(entry["draft_current"]).to_dict()
        self.assertTrue(any("按门店月费订阅" in c for c in parsed.get("constraints") or []),
                        parsed.get("constraints"))

    def test_answered_is_not_agreed(self):
        # 用户补了信息，不等于专家改了观点。并进 agreed 会让"全部了结"变成一句谎话。
        entry = _entry()
        _, info = app.apply_decision_answer(entry, "D2", "月费订阅")
        self.assertEqual(info["decision_points"]["stats"]["agreed"], 0)
        self.assertFalse(info["decision_points"]["clean"])

    def test_settled_point_cannot_be_answered(self):
        # 已了结的点再补一句，会让人以为结论被改过。
        entry = _entry(status="agreed")
        error, _ = app.apply_decision_answer(entry, "D2", "改一下结论")
        self.assertIn("不在待定状态", error)

    def test_empty_answer_rejected(self):
        entry = _entry()
        error, _ = app.apply_decision_answer(entry, "D2", "   ")
        self.assertIn("请写下", error)

    def test_unknown_point_rejected(self):
        entry = _entry()
        error, _ = app.apply_decision_answer(entry, "D9", "随便")
        self.assertIn("没有找到", error)


if __name__ == "__main__":
    unittest.main()
