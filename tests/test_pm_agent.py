"""PM Agent 规则分解测试。

`pm_agent.py` 是「需求 → 任务」这一步的唯一实现（542 行），此前零覆盖：
它产出的任务一旦丢了 `source_refs`，需求覆盖率就会失真，而界面上
看到的仍然是"100% 覆盖"。这里只钉纯函数与规则路径（不调模型），
成本低、失败即说明映射契约被破坏。
"""
from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

os.environ["SE_WORKFLOW_OFFLINE"] = "1"

from config import DecomposeConfig  # noqa: E402
from contracts import DesignSpec, Module, Requirement, Task  # noqa: E402
from pm_agent import PMAgent, _apply_role_pool, _assign_ids, _drop_unknown_deps, _layers_of, _ref, _short  # noqa: E402
from spec_parser import parse_spec  # noqa: E402

SPEC_MD = """# 产品：校园二手教材流转

## 项目目标
解决教材买卖效率低。

## 功能模块

### 教材发布
- [P0] 卖家可拍照上传教材封面
- [P0] 卖家可填写书名与价格

### 浏览检索
- [P1] 买家可按学校与课程筛选教材
- [P2] 买家可收藏教材到心愿单

## 非功能要求
- 单次列表加载不超过 2 秒
"""


def make_task(tid: str, deps=None, role: str = "backend") -> Task:
    return Task(
        task_id=tid,
        title=f"任务{tid}",
        description="",
        module="A",
        kind="backend",
        deliverable="",
        acceptance_criteria=[],
        depends_on=list(deps or []),
        suggested_role=role,
        estimate_days=1.0,
        priority="P1",
        source_refs=[],
    )


class LayerRuleTest(unittest.TestCase):
    def test_login_hits_backend_then_frontend(self):
        self.assertEqual(_layers_of("用户可用手机号验证码登录"), ["backend", "frontend"])

    def test_observability_only_produces_ops(self):
        self.assertEqual(_layers_of("记录埋点并配置告警"), ["ops"])

    def test_unknown_wording_defaults_to_backend(self):
        self.assertEqual(_layers_of("随便写点什么"), ["backend"])

    def test_rule_order_is_deterministic(self):
        # 同一句话多次调用必须得到同一结果，否则任务 id 会漂移
        text = "买家可按课程筛选并收藏"
        self.assertEqual(_layers_of(text), _layers_of(text))


class ShortTextTest(unittest.TestCase):
    def test_whitespace_is_removed(self):
        self.assertEqual(_short("卖家 可 上传", 20), "卖家可上传")

    def test_overflow_ends_with_ellipsis(self):
        out = _short("一二三四五六七八九十", 5)
        self.assertEqual(len(out), 5)
        self.assertTrue(out.endswith("…"))

    def test_short_text_is_untouched(self):
        self.assertEqual(_short("上传封面", 20), "上传封面")


class SourceRefTest(unittest.TestCase):
    def test_ref_carries_section_and_line(self):
        req = Requirement(req_id="R-001", text="卖家可拍照上传教材封面", module="教材发布",
                          kind="functional", priority="P0", section="功能模块/教材发布", line=9)
        ref = _ref(req)
        self.assertEqual(ref.req_id, "R-001")
        self.assertEqual(ref.section, "功能模块/教材发布")
        self.assertEqual(ref.line, 9)
        self.assertIn("拍照上传", ref.quote)

    def test_quote_is_capped(self):
        req = Requirement(req_id="R-001", text="很" * 80, module="A", kind="functional",
                          priority="P1", section="A", line=1)
        self.assertLessEqual(len(_ref(req).quote), 40)


class AssignIdTest(unittest.TestCase):
    def test_ids_are_renumbered_from_one(self):
        tasks = _assign_ids([make_task("T-99"), make_task("T-100")])
        self.assertEqual([t.task_id for t in tasks], ["T-01", "T-02"])

    def test_dependencies_follow_the_rename(self):
        a, b = make_task("T-99"), make_task("T-100", deps=["T-99"])
        tasks = _assign_ids([a, b])
        self.assertEqual(tasks[1].depends_on, ["T-01"])

    def test_duplicate_ids_do_not_collapse_into_one(self):
        # LLM 返回重复 id 时，两个任务必须各自拿到唯一编号，不能被压成同一个
        a, b = make_task("T-01"), make_task("T-01")
        tasks = _assign_ids([a, b])
        self.assertEqual(len({t.task_id for t in tasks}), 2)


class DropUnknownDepsTest(unittest.TestCase):
    def test_unknown_dependency_is_removed(self):
        t = make_task("T-01", deps=["T-99"])
        _drop_unknown_deps([t])
        self.assertEqual(t.depends_on, [])

    def test_self_dependency_is_removed(self):
        t = make_task("T-01", deps=["T-01"])
        _drop_unknown_deps([t])
        self.assertEqual(t.depends_on, [])

    def test_valid_dependency_is_kept(self):
        a, b = make_task("T-01"), make_task("T-02", deps=["T-01"])
        _drop_unknown_deps([a, b])
        self.assertEqual(b.depends_on, ["T-01"])


class RolePoolTest(unittest.TestCase):
    def test_role_outside_pool_falls_back(self):
        t = make_task("T-01", role="design")
        _apply_role_pool([t], DecomposeConfig(role_pool=["pm", "backend", "qa"]))
        self.assertEqual(t.suggested_role, "backend")

    def test_role_inside_pool_is_kept(self):
        t = make_task("T-01", role="qa")
        _apply_role_pool([t], DecomposeConfig(role_pool=["pm", "backend", "qa"]))
        self.assertEqual(t.suggested_role, "qa")

    def test_empty_pool_does_not_restrict(self):
        t = make_task("T-01", role="design")
        _apply_role_pool([t], DecomposeConfig(role_pool=[]))
        self.assertEqual(t.suggested_role, "design")


class RuleDecomposeTest(unittest.TestCase):
    """规则路径的硬约束：每条任务都能回到一条真实需求。"""

    def setUp(self):
        self.spec = parse_spec(SPEC_MD)
        self.agent = PMAgent(None, DecomposeConfig())
        self.tasks = self.agent._rule_tasks(self.spec)

    def test_produces_tasks(self):
        self.assertGreaterEqual(len(self.tasks), 4)

    def test_every_task_has_source_refs(self):
        for t in self.tasks:
            self.assertTrue(t.source_refs, f"{t.task_id} 没有出处，覆盖率会失真")

    def test_source_refs_point_to_real_requirements(self):
        known = {r.req_id for r in self.spec.requirements}
        for t in self.tasks:
            for ref in t.source_refs:
                self.assertIn(ref.req_id, known)

    def test_every_functional_requirement_is_mapped(self):
        mapped = {ref.req_id for t in self.tasks for ref in t.source_refs}
        functional = {r.req_id for r in self.spec.requirements if r.kind == "functional"}
        self.assertEqual(functional - mapped, set(), "有功能需求没有被任何任务引用")

    def test_module_contract_task_is_created(self):
        kinds = [t.kind for t in self.tasks]
        self.assertIn("contract", kinds)

    def test_task_ids_are_unique_and_contiguous(self):
        ids = [t.task_id for t in self.tasks]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(ids, [f"T-{i:02d}" for i in range(1, len(ids) + 1)])

    def test_dependencies_only_point_to_existing_tasks(self):
        ids = {t.task_id for t in self.tasks}
        for t in self.tasks:
            for dep in t.depends_on:
                self.assertIn(dep, ids)

    def test_estimates_are_clamped(self):
        cfg = DecomposeConfig()
        for t in self.tasks:
            self.assertGreaterEqual(t.estimate_days, cfg.min_estimate_days)
            self.assertLessEqual(t.estimate_days, cfg.max_estimate_days)

    def test_non_functional_requirement_is_not_treated_as_feature(self):
        # 非功能需求单独出任务，不应该混进功能模块的契约任务
        contract_modules = {t.module for t in self.tasks if t.kind == "contract"}
        self.assertNotIn("非功能", contract_modules)


if __name__ == "__main__":
    unittest.main()
