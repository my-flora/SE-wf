"""项目级「等你处理」清单的契约测试。

attention.pending 是只读汇总：这里只造最小 state.json，确认每类卡住状态都能被翻译成
一条清单项，已批准/已签收的会话不再出现，排序稳定。前端只钉住入口与文案。
"""
import json
import tempfile
import unittest
from pathlib import Path

import attention

ROOT = Path(__file__).resolve().parent.parent
HTML = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
PID = "p-attention"


def _session(sid, state, kind="requirements", project_id=PID, updated="2026-12-17T00:00:00", **extra):
    return {"id": sid, "project_id": project_id, "kind": kind,
            "updated_at": updated, "state": state, **extra}


def _write(root, sid, state, kind="requirements", project_id=PID,
           updated="2026-12-17T00:00:00", design=None, **extra):
    folder = root / sid
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "state.json").write_text(
        json.dumps(_session(sid, state, kind, project_id, updated, **extra), ensure_ascii=False),
        encoding="utf-8")
    if design is not None:
        (folder / "design.json").write_text(json.dumps(design, ensure_ascii=False), encoding="utf-8")
    return folder


class AttentionPendingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _types(self):
        return [item["type"] for item in attention.pending(PID, self.root)]

    def test_clarification_question(self):
        _write(self.root, "s1", {"phase": "clarification", "question": "目标用户是谁？"})
        items = attention.pending(PID, self.root)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["type"], "clarify")
        self.assertEqual(items[0]["group"], "blocking")
        self.assertIn("目标用户是谁", items[0]["detail"])
        self.assertEqual(items[0]["session_id"], "s1")
        self.assertEqual(items[0]["session_kind"], "requirements")

    def test_proposal_pick_lists_names(self):
        _write(self.root, "s2", {"phase": "proposal_pick", "debate": {
            "proposals": [{"name": "轻量版"}, {"name": "完整版"}]}})
        items = attention.pending(PID, self.root)
        self.assertEqual([i["type"] for i in items], ["pick"])
        self.assertIn("轻量版 / 完整版", items[0]["detail"])

    def test_decision_escalation(self):
        _write(self.root, "s3", {"phase": "decision", "question": "两种切分方案选哪个？"})
        items = attention.pending(PID, self.root)
        self.assertEqual([i["type"] for i in items], ["decision"])
        self.assertEqual(items[0]["group"], "blocking")

    def test_review_feedback(self):
        _write(self.root, "s4", {"phase": "review", "feedback": ["验收标准不可判定"]})
        items = attention.pending(PID, self.root)
        self.assertEqual([i["type"] for i in items], ["review"])
        self.assertIn("验收标准不可判定", items[0]["detail"])

    def test_approved_session_is_quiet(self):
        _write(self.root, "s5", {"phase": "approved", "question": "", "feedback": []},
               design={"phase": "approved", "markdown": "# 设计规格"})
        self.assertEqual(attention.pending(PID, self.root), [])

    def test_publish_error_blocks(self):
        _write(self.root, "s6", {"phase": "approved"}, publish_error="写回工作区失败：文件被占用")
        items = attention.pending(PID, self.root)
        self.assertEqual([i["type"] for i in items], ["waiting"])
        self.assertIn("写回工作区失败", items[0]["detail"])

    def test_delivery_waiting(self):
        _write(self.root, "d1", {"status": "waiting", "question": "请确认是否允许运行测试"},
               kind="delivery")
        items = attention.pending(PID, self.root)
        self.assertEqual([i["type"] for i in items], ["waiting"])
        self.assertIn("允许运行测试", items[0]["detail"])
        self.assertEqual(items[0]["session_kind"], "delivery")

    def test_signoff_and_paused_and_pending_tasks(self):
        _write(self.root, "d2", {"status": "delivered", "gate_profile": "course",
                                 "signoff": None, "tasks": []}, kind="delivery")
        _write(self.root, "d3", {"status": "execute", "paused": True, "pause_reason": "缺少模型 Key",
                                 "tasks": [{"status": "pending", "pending_reason": "需求 R-004 无出处"},
                                           {"status": "pending", "pending_reason": "需求 R-004 无出处"}]},
               kind="delivery", updated="2026-12-17T01:00:00")
        types = self._types()
        self.assertIn("signoff", types)
        self.assertIn("paused", types)
        self.assertIn("pending_task", types)
        task = next(i for i in attention.pending(PID, self.root) if i["type"] == "pending_task")
        self.assertIn("2 个任务", task["title"])
        self.assertIn("R-004", task["detail"])

    def test_signed_off_delivery_is_quiet(self):
        _write(self.root, "d4", {"status": "delivered", "gate_profile": "course",
                                 "signoff": {"by": "human"}, "tasks": []}, kind="delivery")
        self.assertEqual(attention.pending(PID, self.root), [])

    def test_design_phases(self):
        cases = [
            ({"phase": "stale", "stale_reason": "规格改了"}, "design_stale", "重新生成"),
            ({"phase": "review", "audit": {"ok": True}}, "design_review", "等你批准"),
            ({"phase": "draft", "audit": {"blocking": [{"detail": "缺接口章节"}]}},
             "design_fix", "缺接口章节"),
        ]
        for design, expected, keyword in cases:
            with self.subTest(expected=expected):
                folder = self.root / ("design-" + expected)
                folder.mkdir(parents=True, exist_ok=True)
                sid = folder.name
                (folder / "state.json").write_text(
                    json.dumps(_session(sid, {"phase": "approved"}), ensure_ascii=False), encoding="utf-8")
                (folder / "design.json").write_text(json.dumps(design, ensure_ascii=False), encoding="utf-8")
                items = attention.pending(PID, self.root)
                found = [i for i in items if i["type"] == expected]
                self.assertEqual(len(found), 1)
                self.assertIn(keyword, found[0]["detail"] + found[0]["title"])

    def test_other_project_and_missing_root(self):
        _write(self.root, "other", {"phase": "clarification", "question": "别人的问题"},
               project_id="p-other")
        self.assertEqual(attention.pending(PID, self.root), [])
        self.assertEqual(attention.pending("p-other", self.root)[0]["type"], "clarify")
        self.assertEqual(attention.pending(PID, self.root / "不存在"), [])

    def test_grouping_and_recency(self):
        _write(self.root, "late", {"status": "execute", "paused": True}, kind="delivery",
               updated="2026-12-17T09:00:00")
        _write(self.root, "confirm", {"phase": "review", "feedback": ["再看看"]},
               updated="2026-12-17T08:00:00")
        _write(self.root, "block", {"phase": "clarification", "question": "先答这个"},
               updated="2026-12-17T07:00:00")
        # 同档按更新时间倒序：审查退回（08:00）比澄清问题（07:00）晚，排前面。
        self.assertEqual(self._types(), ["review", "clarify", "paused"])


class AttentionFrontendContractTest(unittest.TestCase):
    def test_panel_and_endpoint(self):
        self.assertIn('id="attentionPanel"', HTML)
        self.assertIn('id="nAttention"', HTML)
        self.assertIn("async function loadAttention", HTML)
        self.assertIn('"/api/attention?id="', HTML)
        self.assertIn("都处理完了", HTML)
        self.assertIn("data-attention-index", HTML)

    def test_approved_rules_are_shown(self):
        self.assertIn("function approvedRulesMarkup", HTML)
        self.assertIn("批准依据", HTML)
        self.assertIn("approvedRulesMarkup(s.approved_rules)", HTML)
        self.assertIn("approvedRulesMarkup(design.approved_rules)", HTML)
        self.assertIn("approved_rules: result.approved_rules", HTML)


if __name__ == "__main__":
    unittest.main()
