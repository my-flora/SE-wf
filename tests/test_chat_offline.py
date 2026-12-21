"""右侧流程助手的离线契约：能问答、按编号/章节定位、改后能被规格门禁接受。"""
import re
import unittest
from pathlib import Path

import chat_offline
import spec_edit

ROOT = Path(__file__).resolve().parent.parent
HTML = (ROOT / "web" / "index.html").read_text(encoding="utf-8")

SPEC = {
    "product": "点餐小程序",
    "goal": "让上班族 3 分钟点完餐",
    "requirements": [
        {"req_id": "R-001", "text": "浏览菜单和菜品", "module": "点餐", "kind": "functional",
         "priority": "P0", "quote": "快速点餐"},
        {"req_id": "R-002", "text": "提交订单并用微信支付", "module": "点餐", "kind": "functional",
         "priority": "P1", "quote": ""},
        {"req_id": "R-003", "text": "支持订单超时自动取消", "module": "订单", "kind": "functional",
         "priority": "P1", "quote": ""},
    ],
    "constraints": ["仅微信端"],
    "acceptance": ["下单后 5 分钟内出餐"],
}


def markdown():
    return spec_edit.render_markdown(SPEC)


class LocateTest(unittest.TestCase):
    def test_find_requirement_keeps_quote_and_priority(self):
        found = chat_offline.find_requirement(markdown(), "r-001")
        self.assertIsNotNone(found)
        self.assertEqual(found["rid"], "R-001")
        self.assertEqual(found["text"], "浏览菜单和菜品")
        self.assertEqual(found["priority"], "P0")
        self.assertIn("快速点餐", found["quote"])

    def test_missing_requirement_returns_none(self):
        self.assertIsNone(chat_offline.find_requirement(markdown(), "R-999"))


class EditPlanTest(unittest.TestCase):
    def test_change_text_keeps_id_priority_and_quote(self):
        plan = chat_offline.plan_edit("把 R-001 改成浏览菜单和菜品详情", markdown())
        self.assertEqual(plan["target"], "requirements")
        self.assertIn("R-001", "\n".join(plan["locations"]))
        self.assertIn("浏览菜单和菜品详情", plan["draft"])
        self.assertIn("- [P0] R-001 浏览菜单和菜品详情｜原话：快速点餐", plan["draft"])
        # 门禁复核通过：解析回来仍是 3 条需求。
        self.assertEqual(len(spec_edit_requirements(plan["draft"])), 3)

    def test_priority_change(self):
        plan = chat_offline.plan_edit("把 R-003 优先级设为 P0", markdown())
        self.assertIn("- [P0] R-003 支持订单超时自动取消", plan["draft"])

    def test_delete_removes_requirement_and_appendix_row(self):
        plan = chat_offline.plan_edit("删除 R-002", markdown())
        self.assertNotIn("R-002 提交订单", plan["draft"])
        self.assertNotIn("- R-002：", plan["draft"])
        self.assertIn("追溯门禁", plan["reply"])
        self.assertEqual(len(spec_edit_requirements(plan["draft"])), 2)

    def test_add_requirement_gets_next_id_and_right_section(self):
        plan = chat_offline.plan_edit("新增需求：导出订单小票", markdown())
        self.assertIn("新增一条 P1 需求", plan["reply"])
        self.assertIn("R-004 导出订单小票", plan["draft"])
        self.assertEqual(len(spec_edit_requirements(plan["draft"])), 4)

    def test_add_interface_requirement_goes_to_section_5(self):
        plan = chat_offline.plan_edit("新增接口需求：对接微信支付回调", markdown())
        md = plan["draft"]
        self.assertLess(md.index("## 5 接口需求"), md.index("R-004 对接微信支付回调"))
        self.assertLess(md.index("R-004 对接微信支付回调"), md.index("## 6 数据需求"))

    def test_section_rewrite(self):
        plan = chat_offline.plan_edit("把 2.2 目标用户与场景 改成 上班族；留学生", markdown())
        md = plan["draft"]
        self.assertIn("- 上班族", md)
        self.assertIn("- 留学生", md)
        self.assertLess(md.index("### 2.2 目标用户与场景"), md.index("- 上班族"))

    def test_missing_id_returns_actionable_reply(self):
        plan = chat_offline.plan_edit("把 R-999 改成别的", markdown())
        self.assertEqual(plan["action"], "reply")
        self.assertIn("R-999", plan["reply"])

    def test_unrecognized_stays_silent(self):
        self.assertIsNone(chat_offline.plan_edit("随便改改吧", markdown()))

    def test_invalid_edit_is_rejected_by_gate(self):
        plan = chat_offline.plan_edit("把 R-001 改成  ｜原话：伪造", markdown())
        self.assertEqual(plan["action"], "reply")
        self.assertIn("出处标注语法", plan["reply"])


class AnswerTest(unittest.TestCase):
    def test_count_and_lookup(self):
        self.assertIn("3 条需求", chat_offline.answer("现在有多少条需求", markdown()))
        self.assertIn("浏览菜单和菜品", chat_offline.answer("R-001 是什么", markdown()))
        self.assertIn("仅微信端", chat_offline.answer("有哪些约束", markdown()))

    def test_tasks_and_trace(self):
        tasks = [{"task_id": "T-01", "title": "做点餐", "source_refs": [{"req_id": "R-001"}]}]
        self.assertIn("T-01", chat_offline.answer("有哪些任务", markdown(), tasks))
        self.assertIn("R-002", chat_offline.answer("哪些需求漏了任务", markdown(), tasks))

    def test_pending_and_design(self):
        pending = [{"type_label": "待回答", "title": "选一个方案"}]
        self.assertIn("选一个方案", chat_offline.answer("现在有什么等你处理", markdown(), [], pending))
        self.assertIn("还没有施工图", chat_offline.answer("施工图状态", markdown()))
        self.assertIn("已作废", chat_offline.answer("施工图状态", markdown(), [], [],
                                                   {"phase": "stale", "stale": True}))

    def test_unknown_question_gives_examples(self):
        answer = chat_offline.answer("你觉得怎么样", markdown())
        self.assertIn("把 R-003 改成", answer)


class FrontendContractTest(unittest.TestCase):
    def test_right_rail_is_flow_assistant(self):
        self.assertIn('id="catRevisionPanel"', HTML)
        self.assertIn('流程助手', HTML)
        self.assertIn('id="catRevisionAuto"', HTML)
        self.assertIn("确认后自动重排任务、刷新待办", HTML)
        self.assertIn("把 R-003 改成只支持微信支付", HTML)

    def test_confirm_triggers_downstream(self):
        start = HTML.index('$("#catRevisionConfirm").onclick')
        end = HTML.index("function showConversationTestCases", start)
        block = HTML[start:end]
        for needle in ('/api/spec/parse', "state.spec = parsed.spec", "await rePlan()",
                       "loadAttention()", "已自动重排任务并刷新待办"):
            self.assertIn(needle, block, needle)

    def test_draft_is_marked_pending_and_left_views_refresh_after_confirm(self):
        self.assertIn("草案 · 尚未生效", HTML)
        self.assertIn("左侧规格还没有变化", HTML)
        start = HTML.index('$("#catRevisionConfirm").onclick')
        end = HTML.index("function showConversationTestCases", start)
        block = HTML[start:end]
        self.assertIn("refreshRequirementSessionViews(updated)", block)
        self.assertIn("已把修改写入需求规格", block)
        self.assertIn('detail.dataset.sessionId = selected', HTML)

    def test_parse_endpoint_is_registered(self):
        source = (ROOT / "app.py").read_text(encoding="utf-8")
        self.assertIn('path == "/api/spec/parse"', source)
        self.assertIn("parsed.to_dict()", source)


def spec_edit_requirements(text):
    from spec_parser import parse_spec
    return parse_spec(text).requirements


if __name__ == "__main__":
    unittest.main()
