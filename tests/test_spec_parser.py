"""规格解析鲁棒性测试。

`parse_spec` 只做抽取、不做猜测，所以它对"别人怎么写文档"极其敏感：
一份用表格写的 PRD、一份用「一、二、」分章的中文文档，和模板格式
在解析器眼里是完全不同的东西。这里把每种真实写法都钉成用例，
避免以后调整关键词或分支时悄悄把某类文档解析成空壳。
"""
from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from spec_parser import parse_spec, verify_roundtrip  # noqa: E402
from idea_to_spec import _to_markdown  # noqa: E402

TEMPLATE_SPEC = """# 产品：校园二手教材流转

## 项目目标
解决学期初买书贵、学期末书卖不掉的问题。

## 功能模块

### 教材发布
- [P0] 卖家可拍照上传教材封面并填写书名、价格
- [P1] 卖家可设置交易校区与联系方式

## 非功能要求
- 单次列表加载不超过 2 秒

## 约束
- 仅支持微信小程序端

## 验收条件
- 能发布一条带图的教材信息并在列表中检索到
"""

TABLE_SPEC = """# 产品：校园二手教材流转

## 功能模块

### 教材发布
| 编号 | 需求描述 | 优先级 |
|---|---|---|
| 1 | 卖家可拍照上传教材封面 | P0 |
| 2 | 卖家可填写书名与价格 | P2 |
"""

CN_HEADING_SPEC = """# 校园二手教材流转 需求文档

一、项目目标
解决教材流转效率低的问题。

二、功能模块
1. 卖家可拍照上传教材封面
2. 买家可按课程筛选教材
"""

CHANGELOG_SPEC = """# 产品：校园二手教材流转

## 功能模块

### 教材发布
- [P0] 卖家可拍照上传教材封面

## 需求变更记录
- 2026-11-20 新增「按课程筛选」
- 2026-11-25 移除「站内支付」
"""


class TemplateSpecTest(unittest.TestCase):
    """模板格式是基准，任何改动都不能让它退化。"""

    def test_reads_product_goal_and_sections(self):
        spec = parse_spec(TEMPLATE_SPEC)
        self.assertEqual(spec.product, "校园二手教材流转")
        self.assertIn("买书贵", spec.goal)
        self.assertEqual([m.name for m in spec.modules], ["教材发布"])
        self.assertEqual(spec.constraints, ["仅支持微信小程序端"])
        self.assertEqual(len(spec.acceptance), 1)

    def test_requirements_keep_priority_and_source(self):
        spec = parse_spec(TEMPLATE_SPEC)
        functional = [r for r in spec.requirements if r.kind == "functional"]
        self.assertEqual([r.priority for r in functional], ["P0", "P1"])
        self.assertEqual(functional[0].section, "功能模块/教材发布")
        # 出处必须能回到具体行号，否则任务侧无法追溯
        self.assertGreater(functional[0].line, 0)

    def test_non_functional_is_kept_as_separate_kind(self):
        spec = parse_spec(TEMPLATE_SPEC)
        kinds = {r.text: r.kind for r in spec.requirements}
        self.assertEqual(kinds["单次列表加载不超过 2 秒"], "non_functional")

    def test_clean_spec_raises_no_blocking_question(self):
        spec = parse_spec(TEMPLATE_SPEC)
        blocking = [q for q in spec.questions if q.severity == "blocking"]
        self.assertEqual(blocking, [])


class TableSpecTest(unittest.TestCase):
    """PRD 常用表格描述需求；表头不是需求，优先级列必须真的被读走。"""

    def setUp(self):
        self.spec = parse_spec(TABLE_SPEC)
        self.texts = [r.text for r in self.spec.requirements]

    def test_header_row_is_not_a_requirement(self):
        joined = " ".join(self.texts)
        self.assertNotIn("需求描述", joined)
        self.assertNotIn("编号", joined)

    def test_separator_row_is_skipped(self):
        self.assertFalse(any(set(t) <= set("-:| ") for t in self.texts))

    def test_priority_column_is_read(self):
        by_text = {r.text: r.priority for r in self.spec.requirements}
        self.assertEqual(by_text["卖家可拍照上传教材封面"], "P0")
        self.assertEqual(by_text["卖家可填写书名与价格"], "P2")

    def test_row_count_matches_table_body(self):
        functional = [r for r in self.spec.requirements if r.kind == "functional"]
        self.assertEqual(len(functional), 2)

    def test_table_without_named_text_column_falls_back_to_longest_cell(self):
        spec = parse_spec(
            "# 产品：示例\n\n## 功能模块\n\n### 登录\n| 序号 | 说明文字 |\n|---|---|\n| 1 | 手机号加验证码登录 |\n"
        )
        self.assertEqual([r.text for r in spec.requirements], ["手机号加验证码登录"])


class ChineseHeadingTest(unittest.TestCase):
    """不用 # 的中文文档：章节标题是结构，不是需求。"""

    def setUp(self):
        self.spec = parse_spec(CN_HEADING_SPEC)
        self.texts = [r.text for r in self.spec.requirements]

    def test_chapter_titles_are_not_requirements(self):
        self.assertNotIn("一、项目目标", self.texts)
        self.assertNotIn("二、功能模块", self.texts)

    def test_goal_chapter_is_recognised(self):
        self.assertIn("教材流转效率低", self.spec.goal)
        blocking = [q for q in self.spec.questions if q.severity == "blocking"]
        self.assertFalse(any(q.target == "项目目标" for q in blocking))

    def test_numbered_items_become_requirements(self):
        self.assertEqual(self.texts, ["卖家可拍照上传教材封面", "买家可按课程筛选教材"])

    def test_prose_starting_with_chinese_numeral_stays_prose(self):
        # 「一、」开头的正文段落里若含标点，就不该被当成章节标题
        spec = parse_spec(
            "# 产品：示例\n\n## 功能模块\n\n### 说明\n一、这里是一整句正文，含逗号，不是章节标题。\n"
        )
        joined = " ".join(r.text for r in spec.requirements)
        self.assertIn("不是章节标题", joined)


class ExcludedSectionTest(unittest.TestCase):
    """「需求变更记录」含「需求」二字，但它是日志，不是需求。"""

    def test_changelog_entries_are_not_requirements(self):
        spec = parse_spec(CHANGELOG_SPEC)
        joined = " ".join(r.text for r in spec.requirements)
        self.assertNotIn("新增「按课程筛选」", joined)
        self.assertNotIn("移除「站内支付」", joined)

    def test_changelog_is_reported_as_unknown_section(self):
        spec = parse_spec(CHANGELOG_SPEC)
        hit = [q for q in spec.questions if q.target == "章节结构"]
        self.assertTrue(hit, "应提示有章节未纳入解析")
        self.assertIn("需求变更记录", hit[0].question)


class QuestionRulesTest(unittest.TestCase):
    """待确认问题是算出来的，触发条件要稳定。"""

    def test_missing_goal_is_blocking(self):
        spec = parse_spec("# 产品：示例\n\n## 功能模块\n\n### A\n- 做一件事\n")
        targets = [q.target for q in spec.questions if q.severity == "blocking"]
        self.assertIn("任务目标", targets)

    def test_goal_section_accepts_both_titles(self):
        # 术语从「项目目标」改成「任务目标」，历史规格里的旧标题必须继续认——
        # 只认新名字，老存档的目标章节会整块读不出来（目标缺失 → 优先级没有依据）。
        for title in ("任务目标", "项目目标"):
            spec = parse_spec(f"# 产品：示例\n\n## {title}\n能预约\n\n## 功能模块\n\n### A\n- 做一件事\n")
            self.assertEqual(spec.goal, "能预约", title)

    def test_vague_wording_is_flagged(self):
        spec = parse_spec("# 产品：示例\n\n## 项目目标\n做个东西。\n\n## 功能模块\n\n### A\n- 支持导出等\n")
        self.assertTrue(any("需求表述" in q.target or "待定" in q.question for q in spec.questions))

    def test_empty_input_does_not_crash(self):
        spec = parse_spec("")
        self.assertEqual(spec.requirements, [])
        self.assertTrue(spec.questions)


class SpecIdTest(unittest.TestCase):
    def test_same_text_gives_same_id(self):
        self.assertEqual(parse_spec(TEMPLATE_SPEC).spec_id, parse_spec(TEMPLATE_SPEC).spec_id)

    def test_change_beyond_first_400_chars_changes_the_id(self):
        # 只取前 400 字会漏判：在末尾追加一个模块，spec_id 必须跟着变
        base = TEMPLATE_SPEC
        extended = base + "\n## 功能模块\n\n### 新增模块\n- [P0] 卖家可导出成交记录\n"
        self.assertNotEqual(parse_spec(base).spec_id, parse_spec(extended).spec_id)

    def test_requirement_ids_are_sequential(self):
        spec = parse_spec(TEMPLATE_SPEC)
        self.assertEqual(
            [r.req_id for r in spec.requirements],
            [f"R-{i:03d}" for i in range(1, len(spec.requirements) + 1)],
        )


class JsonSpecTest(unittest.TestCase):
    def test_json_input_shares_the_same_shape(self):
        spec = parse_spec(
            '{"product": "示例", "goal": "目标", "modules": [{"name": "A", "requirements": ["做一件事"]}]}'
        )
        self.assertEqual(spec.product, "示例")
        self.assertEqual([m.name for m in spec.modules], ["A"])
        self.assertEqual([r.text for r in spec.requirements], ["做一件事"])

    def test_json_constraints_acceptance_stay_out_of_requirements(self):
        # 与 Markdown 路径对齐：约束/验收只进各自列表，绝不混进 requirements，
        # 否则 check_coverage 会把「只用小程序」「能搜到」当成待覆盖需求，
        # 报出等价的 Markdown 输入根本不会有的假缺口。
        spec = parse_spec(
            '{"product": "示例", "goal": "目标", '
            '"modules": [{"name": "A", "requirements": ["做一件事"]}], '
            '"non_functional": ["加载<2秒"], "constraints": ["只用小程序"], "acceptance": ["能搜到"]}'
        )
        kinds = {r.text: r.kind for r in spec.requirements}
        self.assertEqual(kinds, {"做一件事": "functional", "加载<2秒": "non_functional"})
        self.assertEqual(spec.constraints, ["只用小程序"])
        self.assertEqual(spec.acceptance, ["能搜到"])


class RoundtripTest(unittest.TestCase):
    """生成端 → markdown → 解析端必须对得上。

    这条链路上两个模块各自都正常，但中间的序列化长期没人校验：
    模型返回的需求文本里一个换行，就会被解析成两条需求，且第二条丢掉
    `[P0]` 前缀被降级成 P1——优先级静默变化比丢条更危险。
    """

    def build(self, modules):
        return _to_markdown("示例", "目标", modules, ["加载<2s"], ["小程序"], ["能搜到"])

    def test_newline_in_requirement_does_not_split_the_row(self):
        md = self.build([{"name": "教材发布", "requirements": [{"text": "卖家可拍照上传封面\n并填写书名与价格", "priority": "P0"}]},
                         {"name": "浏览", "requirements": [{"text": "买家可筛选", "priority": "P1"}]},
                         {"name": "心愿单", "requirements": [{"text": "买家可收藏", "priority": "P2"}]}])
        spec = parse_spec(md)
        functional = [r for r in spec.requirements if r.kind == "functional"]
        self.assertEqual(len(functional), 3, "一条含换行的需求不该变成两条")
        self.assertTrue(any("并填写书名与价格" in r.text for r in functional))

    def test_priority_survives_multiline_text(self):
        md = self.build([{"name": "A", "requirements": [{"text": "第一行\n第二行\n第三行", "priority": "P0"}]},
                         {"name": "B", "requirements": [{"text": "做另一件事", "priority": "P1"}]},
                         {"name": "C", "requirements": [{"text": "再做一件事", "priority": "P2"}]}])
        priorities = [r.priority for r in parse_spec(md).requirements if r.kind == "functional"]
        self.assertEqual(priorities, ["P0", "P1", "P2"])

    def test_newline_in_module_name_does_not_create_phantom_module(self):
        md = self.build([{"name": "浏览\n检索", "requirements": [{"text": "买家可筛选", "priority": "P0"}]},
                         {"name": "B", "requirements": [{"text": "做另一件事", "priority": "P1"}]},
                         {"name": "C", "requirements": [{"text": "再做一件事", "priority": "P2"}]}])
        names = [m.name for m in parse_spec(md).modules]
        self.assertEqual(len(names), 3)
        self.assertIn("浏览 检索", names)

    def test_audit_passes_on_well_formed_draft(self):
        md = self.build([{"name": "A", "requirements": [{"text": "一件事", "priority": "P0"}]},
                         {"name": "B", "requirements": [{"text": "二件事", "priority": "P1"}]},
                         {"name": "C", "requirements": [{"text": "三件事", "priority": "P2"}]}])
        audit = verify_roundtrip(md, 3, 3)
        self.assertTrue(audit["ok"])
        self.assertEqual(audit["gaps"], [])

    def test_audit_reports_lost_requirements(self):
        # 手写一份结构坏掉的 markdown：需求挂在模块外，解析器读不到
        broken = "# 产品：示例\n\n## 项目目标\n目标\n\n## 功能模块\n\n### A\n- 只有一个\n"
        audit = verify_roundtrip(broken, 3, 5)
        self.assertFalse(audit["ok"])
        self.assertTrue(any("需求少了" in g for g in audit["gaps"]))

    def test_bullet_with_semicolon_stays_one_requirement(self):
        # `-` 就是边界：列表项内部的分号不该再拆，否则一条需求会变成两条
        md = self.build([{"name": "A", "requirements": [{"text": "做甲；再做乙", "priority": "P0"}]},
                         {"name": "B", "requirements": [{"text": "二件事", "priority": "P1"}]},
                         {"name": "C", "requirements": [{"text": "三件事", "priority": "P2"}]}])
        functional = [r for r in parse_spec(md).requirements if r.kind == "functional"]
        self.assertEqual(len(functional), 3)
        self.assertEqual(functional[0].text, "做甲；再做乙")

    def test_audit_reports_extra_when_prose_is_split_into_more_rows(self):
        # 段落式写法才会按分号切：一条原文变成三条需求，属于"多了"
        prose = "# 产品：示例\n\n## 项目目标\n目标\n\n## 功能模块\n\n### A\n做甲；再做乙；做丙\n"
        audit = verify_roundtrip(prose, 1, 1)
        self.assertFalse(audit["ok"])
        self.assertTrue(any("多了" in g for g in audit["gaps"]))


class QuoteAnnotationTest(unittest.TestCase):
    """需求行尾的「｜原话：…」是给追溯门禁核对的凭据，不是给人看的装饰。

    它必须能被解析成独立字段：一旦混进需求正文，正文和原话就永远「看起来一样」，
    门禁永远通过——那正是这套东西要防的事。
    """

    def test_quote_suffix_is_split_off(self):
        md = "# 产品：点餐\n\n## 功能模块\n\n### 登录\n- [P0] 手机号登录｜原话：能用手机号登录就行\n"
        spec = parse_spec(md)
        self.assertEqual(spec.requirements[0].text, "手机号登录")
        self.assertEqual(spec.requirements[0].quote, "能用手机号登录就行")

    def test_roundtrip_keeps_quote(self):
        md = _to_markdown(
            "点餐", "目标",
            [{"name": "登录", "requirements": [{"text": "手机号登录", "priority": "P0", "quote": "能用手机号登录"}]}],
            [], [], [],
        )
        spec = parse_spec(md)
        self.assertEqual(spec.requirements[0].text, "手机号登录")
        self.assertEqual(spec.requirements[0].quote, "能用手机号登录")

    def test_json_spec_accepts_quote_field(self):
        spec = parse_spec(
            '{"product": "示例", "modules": [{"name": "A", "requirements": '
            '[{"text": "做一件事", "priority": "P0", "quote": "帮我做一件事"}]}]}'
        )
        self.assertEqual(spec.requirements[0].quote, "帮我做一件事")

    def test_requirement_without_quote_stays_empty(self):
        """没写原话就是没有出处，解析器不许自己补。"""
        spec = parse_spec("# 产品：点餐\n\n## 功能模块\n\n### 登录\n- [P0] 手机号登录\n")
        self.assertEqual(spec.requirements[0].quote, "")


if __name__ == "__main__":
    unittest.main()
