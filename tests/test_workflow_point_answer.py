"""工作流页的待定点也能补一句。

同一个「待定（信息缺口）」的点，在两处页面各看到一份：规格页读项目 entry 里的账本，
工作流页读会话 state 里的账本。两个入口只接一条，用户就会遇到"这个页面能补、
那个页面只能看着"的怪事——而两边的状态字面上完全一样。

这一组盯的是会话侧那条路：
1. 只有待定的点能补，已了结的补了就等于改了结论；
2. 答复必须进规格的「约束」，否则任务分解时照样没人知道；
3. 补完视图跟着变（状态 answered、不再是未了结），不然界面会自相矛盾。
"""
from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

os.environ["SE_WORKFLOW_OFFLINE"] = "1"

import discussion as ledger  # noqa: E402
import requirements_workflow as workflow  # noqa: E402

SPEC = """# 产品：食堂点餐小程序

## 任务目标
给食堂顾客用，减少排队

## 功能模块

### 点餐
- R1 浏览菜单和菜品

## 约束
- 只做堂食

## 验收条件
- 能下单并拿到取餐号
"""


def state_with(status, draft=SPEC, answer=None):
    point = {"index": "D1", "title": "营业时间", "question": "营业到几点", "status": status,
             "stances": {"产品分析": {"level": ledger.LEVEL_NEED_INFO, "reason": "不知道营业时段"}},
             "summary": "缺信息：产品分析：不知道营业时段"}
    if answer:
        point["user_answer"] = answer
    return {"ledger": [point], "issues": [], "voters": ["产品分析"], "draft": draft,
            "answers": [], "feedback": [], "cycle": 1}


class WorkflowPointAnswerTest(unittest.TestCase):
    def test_deferred_point_gets_answered(self):
        state = state_with(ledger.STATUS_DEFERRED)
        point = workflow.answer_deferred_point(state, "D1", "早上六点到晚上八点")
        self.assertEqual(point["status"], ledger.STATUS_ANSWERED)
        self.assertEqual(point["user_answer"], "早上六点到晚上八点")

    def test_answer_lands_in_spec_constraints(self):
        state = state_with(ledger.STATUS_DEFERRED)
        workflow.answer_deferred_point(state, "D1", "早上六点到晚上八点")
        self.assertIn("用户答复（D1 营业时间）：早上六点到晚上八点", state["draft"])
        # 落在既有「约束」章节里：新开一个「用户补充说明」等于写进没人读的附录。
        section = state["draft"].split("## 约束")[1].split("##")[0]
        self.assertIn("早上六点到晚上八点", section)

    def test_settled_point_is_rejected(self):
        # 已了结的点再补一句，会让人以为结论被改过。
        state = state_with(ledger.STATUS_AGREED)
        with self.assertRaises(ValueError):
            workflow.answer_deferred_point(state, "D1", "早上六点到晚上八点")

    def test_unknown_point_is_rejected(self):
        state = state_with(ledger.STATUS_DEFERRED)
        with self.assertRaises(ValueError):
            workflow.answer_deferred_point(state, "D9", "早上六点到晚上八点")

    def test_empty_answer_is_rejected(self):
        state = state_with(ledger.STATUS_DEFERRED)
        with self.assertRaises(ValueError):
            workflow.answer_deferred_point(state, "D1", "   ")

    def test_view_follows_ledger(self):
        # 账本改了而视图没改，卡片上就还是「待定」，用户会再答一遍。
        state = state_with(ledger.STATUS_DEFERRED)
        workflow.answer_deferred_point(state, "D1", "早上六点到晚上八点")
        self.assertEqual(state["issues"][0]["status"], ledger.STATUS_ANSWERED)
        self.assertEqual(state["issues"][0]["outcome"], ledger.STATUS_ANSWERED)
        self.assertEqual(state["issues"][0]["user_answer"], "早上六点到晚上八点")

    def test_second_answer_is_rejected(self):
        # 第一次补完就转 answered，第二次必须拒——否则答复可以被悄悄改掉。
        state = state_with(ledger.STATUS_DEFERRED)
        workflow.answer_deferred_point(state, "D1", "早上六点到晚上八点")
        with self.assertRaises(ValueError):
            workflow.answer_deferred_point(state, "D1", "改成全天")

    def test_session_view_exposes_the_answer(self):
        # 前端只认 s.issues[i].user_answer 和 status：视图不带上这两样，
        # 补完回到页面还是一片「待定」，用户会以为自己没提交成功。
        import app
        state = state_with(ledger.STATUS_DEFERRED)
        workflow.answer_deferred_point(state, "D1", "早上六点到晚上八点")
        session = {"id": "s1", "project_id": "p1", "kind": "requirements", "revision": 1, "state": state}
        view = app._session_view(session)
        point = view["state"]["issues"][0]
        self.assertEqual(point["status"], ledger.STATUS_ANSWERED)
        self.assertEqual(point["user_answer"], "早上六点到晚上八点")


if __name__ == "__main__":
    unittest.main()
