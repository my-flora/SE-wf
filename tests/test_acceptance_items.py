# -*- coding: utf-8 -*-
"""第 8 章「结构化验收」的解析、门禁与向下兼容。

背景：验收标准原来是自然语言列表，人到命题那一步只能靠猜；改成表格后，
必须保证三件事——表格能读成条目、写不全能被拦住、老存档不会被新规则判死。
"""
import unittest

import acceptance_items
import doc_templates
import requirements_workflow
from spec_parser import parse_spec

TABLE = """# 需求规格说明书：点餐

## 8 验收标准

| 编号 | 前置条件 | 动作 | 期望结果 | 验证方式 | 优先级 |
| --- | --- | --- | --- | --- | --- |
| AC-1 | 已登录 | 顾客下单并支付 32 元（满 30 减 5，打包费 2） | total_amount=29.0，discount_amount=5.0 | 接口 | P0 |
| AC-2 | 订单已支付 | 店家接单后完成 | 返回取餐号，顾客收到短信 | 接口 | P1 |
"""

HEADER_ONLY = TABLE.split("| AC-1 |")[0]

PLACEHOLDER = TABLE.replace(
    "| AC-1 | 已登录 | 顾客下单并支付 32 元（满 30 减 5，打包费 2） | total_amount=29.0，discount_amount=5.0 | 接口 | P0 |",
    "| AC-1 | （待填写）起点状态，可空 | （待填写）谁做了什么 | （待填写）外部可观察的结果 | 接口 | P0 |")

DUPLICATE = TABLE.replace("| AC-2 |", "| AC-1 |")

LEGACY = """# 产品设计规格书：点餐

## 任务目标
做个点餐小程序。

## 验收条件
- [P1] 顾客能下单并支付
- [P1] 店家能接单
- [P1] 满减先减、打包费后加
"""


class AcceptanceTableTest(unittest.TestCase):
    def test_table_becomes_items(self):
        result = acceptance_items.parse(TABLE)
        self.assertEqual(result["mode"], "table")
        self.assertEqual(len(result["items"]), 2)
        first = result["items"][0]
        self.assertEqual(first["id"], "AC-1")
        self.assertEqual(first["action"], "顾客下单并支付 32 元（满 30 减 5，打包费 2）")
        self.assertIn("total_amount=29.0", first["expected"])
        self.assertEqual(result["problems"], [])

    def test_header_only_is_not_written(self):
        self.assertEqual(acceptance_items.parse(HEADER_ONLY)["items"], [])
        # 光有表头不能算写了验收，否则「覆盖 0 条」也能过结构检查。
        self.assertIn("验收标准", doc_templates.requirements_structure(HEADER_ONLY)["empty"])

    def test_placeholder_row_is_reported(self):
        problems = acceptance_items.parse(PLACEHOLDER)["problems"]
        self.assertTrue(any("动作" in item for item in problems), problems)
        self.assertTrue(any("期望结果" in item for item in problems), problems)

    def test_duplicate_id_is_reported(self):
        problems = acceptance_items.parse(DUPLICATE)["problems"]
        self.assertTrue(any("重复" in item for item in problems), problems)

    def test_item_renders_back_to_one_line(self):
        item = acceptance_items.parse(TABLE)["items"][0]
        line = acceptance_items.render_line(item)
        self.assertIn("AC-1", line)
        self.assertIn("期望：", line)
        self.assertNotIn("\n", line)


class SpecParserAcceptanceTest(unittest.TestCase):
    def test_table_overrides_streamed_fragments(self):
        spec = parse_spec(TABLE)
        # 流式解析会把表格行按竖线切碎；结构化结果必须覆盖成 2 条整句。
        self.assertEqual(len(spec.acceptance), 2)
        self.assertEqual([item["id"] for item in spec.acceptance_items], ["AC-1", "AC-2"])
        self.assertIn("acceptance_items", spec.to_dict())

    def test_legacy_bullets_still_readable(self):
        spec = parse_spec(LEGACY)
        self.assertEqual(len(spec.acceptance), 3)
        self.assertEqual(spec.acceptance_items, [])


class ReviewGateTest(unittest.TestCase):
    def test_legacy_spec_not_blocked(self):
        problems = requirements_workflow._review_issues(LEGACY)
        self.assertFalse(any("「动作」" in p or "「期望结果」" in p for p in problems), problems)

    def test_placeholder_spec_blocked(self):
        problems = requirements_workflow._review_issues(PLACEHOLDER)
        self.assertTrue(any("「动作」" in p for p in problems), problems)


class BlankTemplateTest(unittest.TestCase):
    def test_blank_chapter8_is_a_table(self):
        blank = doc_templates.requirements_blank()
        self.assertEqual(acceptance_items.parse(blank)["mode"], "table")
        # 骨架行是占位语：填之前必须被判成「没写」，不能当完成。
        self.assertTrue(acceptance_items.parse(blank)["problems"])


if __name__ == "__main__":
    unittest.main()
