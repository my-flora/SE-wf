"""两份交付文档的统一模板测试。

钉住的事：
- 需求规格说明书（9 章）与产品设计规格书（10 章）的目录就是用户给定的那两套；
- 空白模板、生成/兜底、Markdown 渲染、评审门禁、界面下载同源（doc_templates）；
- 新模板里的接口需求 / 数据需求 / 其他需求能落进正确的解析类型，模块标题去编号，
  占位语不变成假需求，附录里的「需求」子标题不被改判成功能模块；
- 离线工作流草稿、人工编辑渲染、设计规格十节与头部 meta 回读都按模板来；
- 老会话没有 template_required 标记时照旧放行，不被「缺 引言」卡死。
"""
from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

os.environ["SE_WORKFLOW_OFFLINE"] = "1"

import design_spec  # noqa: E402
import doc_templates  # noqa: E402
import idea_to_spec  # noqa: E402
import requirements_workflow as rw  # noqa: E402
import spec_edit  # noqa: E402
from config import DecomposeConfig  # noqa: E402
from pm_agent import PMAgent  # noqa: E402
from spec_parser import parse_spec  # noqa: E402

REQ_TEMPLATE = """# 需求规格说明书 · 食堂点餐

## 1 引言

### 1.1 目的
给研发与测试一份可验收的需求基线。

### 1.2 范围
本期只做小程序端点餐，不含配送。

### 1.3 术语与缩写
SKU：菜品规格。

## 2 总体描述

### 2.1 产品目标
上班族 3 分钟内完成点餐。

### 2.2 目标用户与场景
写字楼里的上班族，午休前手机下单。

### 2.3 假设与依赖
依赖食堂现有菜单数据。

## 3 功能需求

### 3.1 点餐
- [P0] R-001 用户可浏览当日菜单并加入购物车｜原话：快速点餐
- [P1] R-002 用户可备注少辣不要香菜｜原话：能备注口味

### 3.2 支付
- [P0] R-003 支持微信支付并自动开具电子发票｜原话：要能开发票

## 4 非功能需求
- [P1] R-004 高峰时段下单响应小于 2 秒

## 5 接口需求
- [P1] R-005 对接微信支付统一下单接口

## 6 数据需求
- [P1] R-006 订单数据保存三年且可追溯

## 7 其他需求

### 7.1 约束
- 仅微信端

### 7.2 其他
- [P2] R-007 支持导出月度对账单

## 8 验收标准
- 下单后 5 分钟内出餐

## 9 附录

### 9.1 待确认问题
没有待确认项。

### 9.2 需求来源与原话
- R-001：快速点餐

### 9.3 需求编号说明
编号按 R-001 起顺序分配，删除后不回收。
### 3.9 这不是功能模块
附录里的三级标题不应被改判成功能模块。
"""

OLD_FORMAT = """# 产品：计数器
## 项目目标
让用户记录次数
## 功能模块
### 计数器
- 增加一次
## 验收条件
- 增加后返回最新次数
"""


class TemplateDefinitionTest(unittest.TestCase):
    def test_chapter_lists_match_agreed_outline(self):
        self.assertEqual(doc_templates.REQ_CHAPTERS, (
            "引言", "总体描述", "功能需求", "非功能需求", "接口需求", "数据需求", "其他需求", "验收标准", "附录"))
        self.assertEqual(doc_templates.DESIGN_CHAPTERS, (
            "产品概述", "需求背景", "功能规格", "非功能需求", "界面原型与交互说明",
            "技术实现方案", "验收标准", "数据模型（可选）", "版本历史", "附录"))
        self.assertNotIn("数据模型（可选）", doc_templates.DESIGN_REQUIRED)
        self.assertEqual(len(doc_templates.DESIGN_REQUIRED), 9)

    def test_blank_templates_carry_every_chapter(self):
        req = doc_templates.blank_template("requirements")
        self.assertEqual(req["kind"], "requirements")
        self.assertEqual(req["filename"], "需求规格说明书模板.md")
        self.assertTrue(req["markdown"].startswith("# 需求规格说明书 ·"))
        structure = doc_templates.requirements_structure(req["markdown"])
        self.assertTrue(structure["uses_template"])
        self.assertEqual(structure["missing"], [])
        self.assertEqual(structure["chapters"], list(doc_templates.REQ_CHAPTERS))

        design = doc_templates.blank_template("design", product="点餐", owner="范云娜", date="2026-12-15")
        self.assertEqual(design["kind"], "design")
        self.assertEqual(design["filename"], "产品设计规格书模板.md")
        self.assertIn("# 产品设计规格书 · 点餐", design["markdown"])
        self.assertIn("版本号：V1.0.0", design["markdown"])
        self.assertIn("负责人：范云娜", design["markdown"])
        self.assertIn("日期：2026-12-15", design["markdown"])
        dstructure = doc_templates.design_structure(design["markdown"])
        self.assertTrue(dstructure["uses_template"])
        self.assertEqual(dstructure["missing"], [])
        for name in doc_templates.DESIGN_CHAPTERS:
            self.assertIn(name, design["markdown"], name)
        with self.assertRaises(ValueError):
            doc_templates.blank_template("unknown")

    def test_structure_reports_missing_and_old_format(self):
        old = doc_templates.requirements_structure(OLD_FORMAT)
        self.assertFalse(old["uses_template"])
        self.assertEqual(len(old["missing"]), 9)
        cut = REQ_TEMPLATE.replace("## 5 接口需求", "## 接口")
        structure = doc_templates.requirements_structure(cut)
        self.assertEqual(structure["missing"], ["接口需求"])

    def test_design_structure_ignores_optional_data_model(self):
        markdown = doc_templates.design_blank("点餐").replace(
            "## 8. 数据模型（可选）\n### 实体名\n- 字段：id、name\n", "")
        structure = doc_templates.design_structure(markdown)
        self.assertEqual(structure["missing"], [])


class RequirementsTemplateParsingTest(unittest.TestCase):
    def setUp(self):
        self.spec = parse_spec(REQ_TEMPLATE)

    def test_new_chapter_kinds_and_modules(self):
        by_id = {r.req_id: r for r in self.spec.requirements}
        self.assertEqual(by_id["R-001"].kind, "functional")
        self.assertEqual(by_id["R-001"].module, "点餐")  # 「3.1」编号不进入模块名
        self.assertEqual(by_id["R-004"].kind, "non_functional")
        self.assertEqual(by_id["R-005"].kind, "interface")
        self.assertEqual(by_id["R-005"].section, "接口需求")
        self.assertEqual(by_id["R-006"].kind, "data")
        self.assertEqual(by_id["R-006"].section, "数据需求")
        self.assertEqual(by_id["R-007"].kind, "other")
        self.assertEqual(by_id["R-007"].section, "其他需求")
        self.assertEqual([m.name for m in self.spec.modules], ["点餐", "支付"])

    def test_prose_chapters_kept_without_becoming_requirements(self):
        doc = self.spec.doc_sections
        self.assertIn("给研发与测试", doc.get("purpose", ""))
        self.assertIn("只做小程序端点餐", doc.get("scope", ""))
        self.assertIn("写字楼里的上班族", doc.get("users", ""))
        texts = " ".join(r.text for r in self.spec.requirements)
        self.assertNotIn("这不是功能模块", texts)
        self.assertNotIn("这不是功能模块", [m.name for m in self.spec.modules])

    def test_placeholder_lines_are_not_fake_requirements(self):
        blank = parse_spec(doc_templates.requirements_blank("点餐"))
        # 空白模板里的「（待补充）」不产生需求；示例行除外，但绝不能把「待补充」当正文。
        self.assertFalse(any("待补充" in r.text for r in blank.requirements))
        minimal = "# 需求规格说明书 · x\n## 3 功能需求\n### 3.1 待补充功能\n- （待补充）\n## 8 验收标准\n- （待补充）\n"
        parsed = parse_spec(minimal)
        self.assertEqual(parsed.requirements, [])
        self.assertEqual(parsed.acceptance, [])
        self.assertEqual([m.name for m in parsed.modules], ["待补充功能"])

    def test_exported_markdown_roundtrips_all_kinds(self):
        spec = {
            "product": "点餐小程序",
            "goal": "上班族 3 分钟点完餐",
            "modules": [{"name": "点餐"}, {"name": "支付"}],
            "requirements": [
                {"req_id": "R-001", "text": "用户可以查看菜单", "module": "点餐", "kind": "functional", "priority": "P0", "quote": "快速点餐"},
                {"req_id": "R-002", "text": "支持微信支付", "module": "支付", "kind": "functional", "priority": "P1", "quote": ""},
                {"req_id": "R-003", "text": "响应时间小于 2 秒", "module": "非功能", "kind": "non_functional", "priority": "P1"},
                {"req_id": "R-004", "text": "对接支付网关", "module": "接口", "kind": "interface", "priority": "P1"},
                {"req_id": "R-005", "text": "订单保存三年", "module": "数据", "kind": "data", "priority": "P1"},
                {"req_id": "R-006", "text": "支持导出对账单", "module": "其他", "kind": "other", "priority": "P2"},
            ],
            "constraints": ["仅微信端"],
            "acceptance": ["下单后 5 分钟内出餐"],
            "doc_sections": {"purpose": "给研发看", "users": "上班族"},
            "questions": [],
        }
        md = spec_edit.render_markdown(spec)
        self.assertTrue(md.startswith("# 需求规格说明书 · 点餐小程序"))
        structure = doc_templates.requirements_structure(md)
        self.assertEqual(structure["missing"], [])
        self.assertEqual(structure["empty"], [])
        parsed = parse_spec(md)
        self.assertEqual({r.req_id: r.kind for r in parsed.requirements}, {
            "R-001": "functional", "R-002": "functional", "R-003": "non_functional",
            "R-004": "interface", "R-005": "data", "R-006": "other"})
        self.assertIn("仅微信端", parsed.constraints)
        self.assertIn("下单后 5 分钟内出餐", parsed.acceptance)
        self.assertEqual(parsed.doc_sections.get("purpose"), "给研发看")
        self.assertEqual(parsed.doc_sections.get("users"), "上班族")


class RequirementsWorkflowTemplateTest(unittest.TestCase):
    def test_review_gate_requires_template_only_when_asked(self):
        old_issues = rw._review_issues(OLD_FORMAT)
        self.assertFalse(any("模板" in item for item in old_issues))
        new_issues = rw._review_issues(OLD_FORMAT, require_template=True)
        self.assertTrue(any("缺少章节" in item and "引言" in item for item in new_issues))
        self.assertEqual(rw._review_issues(REQ_TEMPLATE, require_template=True), [])

    def test_offline_draft_uses_template_and_passes_gate(self):
        state = {"idea": "食堂点餐\n目标：上班族 3 分钟点完餐\n功能：浏览菜单；微信支付\n验收：下单后 5 分钟内出餐", "answers": []}
        rw._draft(state, None)
        draft = state["draft"]
        self.assertTrue(draft.startswith("# 需求规格说明书 ·"))
        self.assertTrue(state.get("template_required"))
        structure = doc_templates.requirements_structure(draft)
        self.assertEqual(structure["missing"], [])
        parsed = parse_spec(draft)
        self.assertEqual([r.req_id for r in parsed.requirements if r.kind == "functional"], ["R-001", "R-002"])
        self.assertEqual([r.text for r in parsed.requirements if r.kind == "functional"], ["浏览菜单", "微信支付"])
        self.assertEqual(parsed.acceptance, ["下单后 5 分钟内出餐"])
        self.assertEqual(rw._review_issues(draft, require_template=True), [])

    def test_old_format_debate_draft_is_blocked_when_template_required(self):
        state = rw.start("计数器\n目标：让用户记录次数")
        rw.attach_debate(state, {"draft_markdown": OLD_FORMAT, "proposals": []})
        self.assertTrue(state.get("template_required"))
        rw.choose_proposal(state, "")
        self.assertEqual(state["phase"], "intake")
        self.assertTrue(any("缺少章节" in item for item in state["feedback"]))

    def test_ensure_acceptance_finds_numbered_chapter(self):
        draft = "# 需求规格说明书 · 计数器\n## 8 验收标准\n\n## 9 附录\n"
        state = {"idea": "计数器\n验收：增加后返回最新次数", "answers": [], "draft": draft}
        rw._ensure_acceptance(state)
        self.assertIn("- 增加后返回最新次数", state["draft"])
        self.assertNotIn("## 验收条件", state["draft"])
        self.assertEqual(parse_spec(state["draft"]).acceptance, ["增加后返回最新次数"])


class IdeaToSpecTemplateTest(unittest.TestCase):
    def test_fallback_extracts_user_fields_into_template(self):
        draft = idea_to_spec.draft_from_idea(
            "食堂点餐\n目标：上班族 3 分钟点完餐\n功能：浏览菜单；微信支付\n验收：下单后 5 分钟内出餐")
        self.assertTrue(draft["has_requirements"])
        parsed = parse_spec(draft["draft_markdown"])
        self.assertEqual(parsed.product, "食堂点餐")
        self.assertEqual(parsed.goal, "上班族 3 分钟点完餐")
        self.assertEqual([r.text for r in parsed.requirements if r.kind == "functional"], ["浏览菜单", "微信支付"])
        self.assertEqual(parsed.acceptance, ["下单后 5 分钟内出餐"])
        self.assertEqual(doc_templates.requirements_structure(draft["draft_markdown"])["missing"], [])

    def test_choices_and_answers_land_in_other_requirements_chapter(self):
        base = idea_to_spec._to_markdown("点餐", "快速点餐", [{"name": "点餐", "requirements": [
            {"text": "浏览菜单", "priority": "P0", "quote": "快速点餐"}]}], [], [], ["5 分钟出餐"])
        merged = idea_to_spec.apply_choice_selections("点餐", base, {"platform": "微信小程序"}, [
            {"key": "platform", "title": "平台", "type": "single", "options": ["微信小程序"]}])
        self.assertIn("首期平台：微信小程序", merged)
        self.assertLess(merged.index("首期平台"), merged.index("## 8 验收标准"))
        answered = idea_to_spec.append_user_answer(base, "D1", "支付方式", "只接微信支付")
        self.assertLess(answered.index("只接微信支付"), answered.index("## 8 验收标准"))
        self.assertTrue(any("只接微信支付" in c for c in parse_spec(answered).constraints))


class DesignTemplateTest(unittest.TestCase):
    def _design(self):
        return {
            "product": "食堂点餐",
            "overview": "面向写字楼上班族的点餐小程序。",
            "background": "午休排队太久，需要提前下单。",
            "runtime": {"form": "单体 Web 服务", "stack": "Python 3 + 标准库", "deploy": "本地", "arch": "路由层-服务层-存储层"},
            "modules": [{
                "id": "M1", "name": "点餐", "serves": ["点餐"],
                "duty": "菜单浏览与购物车", "deps": [],
                "features": ["浏览当日菜单", "加入购物车"],
                "interfaces": ["`GET /api/menu` 入参：日期 出参：菜品列表"],
                "data": ["菜品", "购物车"],
            }],
            "nfr": ["响应时间小于 2 秒"],
            "ui": "首页展示当日菜单，底部购物车条。",
            "models": [{"name": "订单", "fields": ["id", "菜品", "金额"]}],
            "acceptance_map": [{"requirement": "点餐", "criteria": "下单后 5 分钟内出餐", "deliverable": "点餐页面与接口"}],
            "appendix": "术语表：SKU 指菜品规格。",
        }

    def test_render_parse_roundtrip_with_meta_and_new_sections(self):
        meta = {"version": "V2.1.0", "owner": "范云娜", "date": "2026-12-15"}
        history = [{"version": "V2.1.0", "date": "2026-12-15", "owner": "范云娜", "note": "按新模板重排"}]
        md = design_spec.render(self._design(), product="食堂点餐", source="需求规格 abcd1234",
                                meta=meta, history=history)
        self.assertIn("# 产品设计规格书 · 食堂点餐", md)
        self.assertIn("版本号：V2.1.0", md)
        self.assertIn("负责人：范云娜", md)
        self.assertIn("日期：2026-12-15", md)
        structure = doc_templates.design_structure(md)
        self.assertEqual(structure["missing"], [])
        self.assertEqual(structure["empty"], [])
        self.assertEqual(structure["chapters"], [
            "产品概述", "需求背景", "功能规格", "非功能需求", "界面原型与交互说明",
            "技术实现方案", "验收标准", "数据模型（可选）", "版本历史", "附录"])
        parsed = design_spec.parse(md)
        self.assertEqual(parsed["product"], "食堂点餐")
        self.assertEqual(parsed["meta"], meta)
        self.assertIn("写字楼上班族", parsed["overview"])
        self.assertIn("午休排队", parsed["background"])
        self.assertIn("首页展示当日菜单", parsed["ui"])
        self.assertEqual(parsed["runtime"]["arch"], "路由层-服务层-存储层")
        self.assertEqual(parsed["modules"][0]["features"], ["浏览当日菜单", "加入购物车"])
        self.assertEqual(parsed["history"][0]["version"], "V2.1.0")
        self.assertIn("SKU", parsed["appendix"])
        self.assertIn("按新模板重排", md)

    def test_review_warns_when_template_chapters_missing(self):
        old_design = "# 施工图 · 计数器\n## 1. 模块划分\n### 计数器\n- 职责：计数\n"
        report = design_spec.review(REQ_TEMPLATE, old_design)
        self.assertIn("template", report)
        self.assertIn("产品概述", report["template"]["missing"])
        self.assertTrue(any(w["code"] == "template_missing" for w in report["warnings"]))
        ok_design = design_spec.render(self._design(), product="食堂点餐")
        good = design_spec.review(REQ_TEMPLATE, ok_design)
        self.assertFalse(any(w["code"] == "template_missing" for w in good["warnings"]))
        self.assertTrue(good["template"]["uses_template"])

    def test_offline_skeleton_follows_template_and_header(self):
        md = design_spec.template(REQ_TEMPLATE, product="食堂点餐",
                                  meta={"version": "V1.0.0", "owner": "范云娜", "date": "2026-12-15"})
        self.assertTrue(md.startswith("# 产品设计规格书 · 食堂点餐"))
        self.assertIn("版本号：V1.0.0", md)
        self.assertIn("负责人：范云娜", md)
        self.assertIn("日期：2026-12-15", md)
        structure = doc_templates.design_structure(md)
        self.assertEqual(structure["missing"], [])
        self.assertEqual(structure["chapters"], [doc_templates.strip_numbering(t) for t in structure["chapters"]])
        parsed = design_spec.parse(md)
        self.assertEqual(parsed["meta"], {"version": "V1.0.0", "owner": "范云娜", "date": "2026-12-15"})
        self.assertEqual([m["name"] for m in parsed["modules"]], ["点餐", "支付"])

    def test_generate_without_model_reports_unavailable(self):
        result = design_spec.generate(None, REQ_TEMPLATE, meta={"owner": "范云娜"})
        self.assertFalse(result["ok"])
        self.assertEqual(result["markdown"], "")


class ExtraRequirementKindsTaskTest(unittest.TestCase):
    def test_interface_data_other_requirements_get_tasks(self):
        spec = parse_spec(REQ_TEMPLATE)
        extra = [r for r in spec.requirements if r.kind in ("interface", "data", "other")]
        self.assertEqual([r.req_id for r in extra], ["R-005", "R-006", "R-007"])
        agent = PMAgent(None, DecomposeConfig())
        tasks, _meta = agent.decompose(spec)
        covered = {ref.req_id for task in tasks for ref in task.source_refs}
        for r in spec.requirements:
            self.assertIn(r.req_id, covered, f"{r.req_id}（{r.kind}）没有任何任务承接")
        by_ref = {ref.req_id: task for task in tasks for ref in task.source_refs}
        self.assertEqual(by_ref["R-005"].kind, "backend")
        self.assertEqual(by_ref["R-006"].kind, "data")
        self.assertEqual(by_ref["R-007"].kind, "doc")


class DiscussionSpecCompletenessTest(unittest.TestCase):
    """讨论产出的需求规格必须逐章有实质内容，不能带着（待补充）过关。"""

    def test_full_fields_render_every_chapter(self):
        md = idea_to_spec._to_markdown(
            "AI学伴", "留学生上传英文课件后按章节提问并回溯出处",
            [{"name": "PDF资料上传", "requirements": [
                {"text": "留学生上传 PDF 后返回可直接解析或需 OCR 的分流结果", "priority": "P0", "quote": "含扫描件需 OCR"}]},
             {"name": "章节答疑", "requirements": [
                 {"text": "留学生在章节内提问并得到带页码的答案", "priority": "P0", "quote": "按章节提问并给出出处"}]},
             {"name": "出处回溯", "requirements": [
                 {"text": "点击出处跳转原页并高亮片段", "priority": "P0", "quote": "给出出处"}]}],
            ["章节答疑首字返回 ≤5 秒"], ["第一版仅本人可见"], ["上传原生 PDF 后可提问并回溯出处"],
            purpose="明确 AI 学伴首版的需求与验收边界。",
            scope="本期只做 PDF 上传、章节答疑与出处回溯，不做多人共享。",
            terms=["OCR：光学字符识别，用于扫描件取文。"],
            users=["留学生", "授课教师"],
            scenarios=["上传英文课件后用中文提问并查看英文原文出处。"],
            assumptions=["假设课件可合法上传；依赖：大模型 API（默认约定，待确认）。"],
            interface=["调用大模型 API 生成答案，返回文本与引用片段。"],
            data=["PDF 原文、OCR 文本块与物理页序号映射保存至用户删除资料。"],
            other=["支持导出月度使用统计（待确认）。"],
            questions=["是否需要离线导出？"],
        )
        structure = doc_templates.requirements_structure(md)
        self.assertEqual(structure["missing"], [])
        self.assertEqual(structure["empty"], [])
        self.assertNotIn("（待补充）", md)
        parsed = parse_spec(md)
        kinds = {r.req_id: r.kind for r in parsed.requirements}
        self.assertEqual([kinds[k] for k in sorted(kinds)], 
                         ["functional", "functional", "functional", "non_functional",
                          "interface", "data", "other"])
        self.assertEqual(parsed.doc_sections.get("purpose"), "明确 AI 学伴首版的需求与验收边界。")
        self.assertIn("留学生、授课教师", parsed.doc_sections.get("users", ""))
        self.assertIn("大模型 API", parsed.doc_sections.get("assumptions", ""))
        self.assertIn("R-001：含扫描件需 OCR", md)
        self.assertIn("是否需要离线导出", md)
        self.assertEqual(rw._review_issues(md, require_template=True), [])

    def test_scope_note_counts_as_content_but_not_requirement(self):
        md = """# 需求规格说明书 · 计数器
## 5 接口需求
本期不涉及外部接口需求：全部功能本地完成（待确认）。
"""
        self.assertEqual(parse_spec(md).requirements, [])
        self.assertIn("接口需求", [t for t, _ in doc_templates.heading_chapters(md, 2)])
        self.assertEqual(doc_templates.requirements_structure(md)["empty"], [])

    def test_review_gate_rejects_empty_chapters(self):
        empty_terms = REQ_TEMPLATE.replace("SKU：菜品规格。", "（待补充）")
        issues = rw._review_issues(empty_terms, require_template=True)
        self.assertTrue(any("还是空的" in item and "术语" in item for item in issues))
        # 老会话没有 template_required 标记：不带空章门禁，照旧放行
        self.assertEqual(rw._review_issues(empty_terms), [])

    def test_prompts_forbid_placeholders(self):
        self.assertIn("禁止", doc_templates.REQUIREMENTS_PROMPT)
        self.assertIn("（待补充）", doc_templates.REQUIREMENTS_PROMPT)
        self.assertIn("必须有实质内容", doc_templates.REQUIREMENTS_PROMPT)
        for field in ("purpose", "scope", "terms", "scenarios", "assumptions",
                      "non_functional", "interface", "data", "other"):
            self.assertIn(field + "：", idea_to_spec.DRAFT_SYSTEM, field)
        self.assertIn("（待补充）", idea_to_spec.DRAFT_SYSTEM)

    def test_offline_draft_is_complete_and_passes_gate(self):
        draft = idea_to_spec.draft_from_idea(
            "食堂点餐\n目标：上班族 3 分钟点完餐\n功能：浏览菜单；微信支付\n验收：下单后 5 分钟内出餐")
        md = draft["draft_markdown"]
        structure = doc_templates.requirements_structure(md)
        self.assertEqual(structure["missing"], [])
        self.assertEqual(structure["empty"], [])
        self.assertEqual(rw._review_issues(md, require_template=True), [])
        parsed = parse_spec(md)
        self.assertEqual([r.text for r in parsed.requirements if r.kind == "functional"], ["浏览菜单", "微信支付"])
        self.assertIn("本期不涉及", md)

    def test_render_markdown_notes_fill_empty_kind_chapters(self):
        spec = {
            "product": "计数器", "goal": "记录次数", "modules": [{"name": "计数器"}],
            "requirements": [{"req_id": "R-001", "text": "增加一次", "module": "计数器",
                              "kind": "functional", "priority": "P1"}],
            "constraints": ["仅浏览器端"], "acceptance": ["增加后返回最新次数"],
            "doc_sections": doc_templates.offline_doc_sections("计数器", "记录次数", ["增加一次"], ["仅浏览器端"]),
            "section_notes": dict(doc_templates.KIND_NOTE_TEXTS),
        }
        md = spec_edit.render_markdown(spec)
        self.assertEqual(doc_templates.requirements_structure(md)["empty"], [])
        self.assertEqual(rw._review_issues(md, require_template=True), [])
        without_notes = dict(spec)
        without_notes.pop("section_notes")
        md2 = spec_edit.render_markdown(without_notes)
        self.assertIn("接口需求", " ".join(rw._review_issues(md2, require_template=True)))


if __name__ == "__main__":
    unittest.main()
