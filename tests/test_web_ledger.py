"""前端台账表的静态契约：删了或接错位置要红。

前端没有组件测试框架，这里只钉住"这个文件必须有的几件事"，不测渲染结果。
渲染的真实验证靠 CDP 注入（见 CHANGELOG 的验收记录：2 张卡 / 7 行 / 无横向溢出 /
弱结案 1 处 / 未关 2 处），这里防的是"改别的地方顺手把表删了"。
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HTML = (ROOT / "web" / "index.html").read_text(encoding="utf-8")


class LedgerMarkupContractTest(unittest.TestCase):
    def test_helper_exists(self):
        self.assertIn("function defectLedgerMarkup(ledger)", HTML)

    def test_called_with_ledger_from_session_state(self):
        # 必须是 `s.defect_ledger`：台账在 state 里，不在 session 顶层。
        self.assertIn("defectLedgerMarkup(s.defect_ledger)", HTML)

    def test_rendered_inside_delivery_card(self):
        # 交付卡片里在「当前问题列表」之前出现，它才是总表。
        at = HTML.index("defectLedgerMarkup(s.defect_ledger)")
        issues = HTML.index("(s.issues.length ? '<ul>'", at - 4000)
        self.assertLess(at, issues)

    def test_empty_ledger_renders_nothing(self):
        # 老会话没有这个键，不能因此冒出一个空表框。
        self.assertRegex(HTML, r"if \(!items\.length\) return \"\";")

    def test_weak_closure_is_named_not_hidden(self):
        # 「仅未再报出」必须自成一档，不能并进"已关"里糊过去。
        self.assertIn("仅未再报出", HTML)
        self.assertIn("unverified_closed", HTML)
        self.assertIn("不等于修好", HTML)

    def test_churn_gets_its_own_hint(self):
        self.assertIn("同文件一关一开", HTML)

    def test_styles_present(self):
        for cls in (".dl-card", ".dl-table", ".dl-sev.bad", ".dl-weak", ".dl-note"):
            self.assertIn(cls, HTML, cls)

    def test_table_columns_are_the_contract(self):
        # 列变了等于口径变了：轮次列要能看出哪轮开、哪轮关。
        header = re.search(r"<thead><tr><th>#</th>.*?</tr>", HTML, re.S)
        self.assertIsNotNone(header)
        for col in ("状态", "严重度", "位置", "问题", "轮次", "结案依据"):
            self.assertIn(col, header.group(0))


if __name__ == "__main__":
    unittest.main()
