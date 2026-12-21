import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import app
import workflow_revision


BEFORE = """# 产品：校园猫助

## 任务目标
帮助学生提交救助上报。

## 功能模块
### 救助任务
- 登录用户可以认领待处理任务。
- 学生可以提交救助上报。

## 非功能要求
- 页面能在移动端使用。

## 约束
- 用户需要登录。

## 验收条件
- 登录用户认领后，任务变为处理中。
"""
AFTER = BEFORE.replace("登录用户可以认领", "只有审核通过的救助者才可以认领").replace(
    "登录用户认领后，任务变为处理中。", "审核通过的救助者认领后，任务变为处理中；未通过审核的用户认领时，系统拒绝且任务仍为待处理。")


class ConversationRevisionTest(unittest.TestCase):
    def test_declarative_document_scope_request(self):
        self.assertTrue(workflow_revision.is_document_scope_change("第一版支持 Word、PPT 和 PDF"))
        self.assertFalse(workflow_revision.is_document_scope_change("第一版是否支持 Word、PPT 和 PDF？"))

    def test_compact_first_release_format_request_adds_word(self):
        before = "- 第一版仅支持文本型PDF/PPT，不做OCR与扫描件解析。"
        after = workflow_revision.document_format_edit(before, "第一版本可以支持wordpptpdf等")
        self.assertEqual(after, "- 第一版仅支持文本型PDF/PPT/Word，不做OCR与扫描件解析。")
        self.assertIsNone(workflow_revision.document_format_edit(before, "第一版只支持 Word"))

    def test_campus_claim_preview_then_confirm(self):
        session = {"kind": "requirements", "revision": 1, "run_id": "", "project_id": "cat",
                   "state": {"draft": BEFORE, "phase": "approved"}}
        tasks = [{"task_id": "T-07", "title": "救助任务认领接口"}, {"task_id": "T-14", "title": "猫咪档案展示"}]
        project = {"workflow": {"result": {"tasks": tasks}}}
        request = {"id": "a" * 32, "revision": 1}
        with tempfile.TemporaryDirectory() as root, patch.object(app, "_session_path", return_value=Path(root)), \
             patch.object(app, "_project_deleted", return_value=False), patch.object(app, "_read_project", return_value=project), \
             patch.object(app, "_read_design", return_value=None), patch.object(app, "_LLM_CFG", SimpleNamespace(available=True)), \
             patch.object(app, "DeepSeekClient") as client:
            client.return_value.chat_json.return_value = {
                "target": "requirements", "locations": ["功能模块 · 收紧认领权限", "验收条件 · 验证无权认领"],
                "task_ids": ["T-07", "T-INVENTED"],
            }
            client.return_value.chat.side_effect = [BEFORE, AFTER]
            filename = str(Path(root) / "state.json")
            app._write_json(filename, session)
            preview = app._workflow_session({**request, "action": "draft-spec-edit", "page": "quality",
                "answer": "只有审核通过的救助者才能认领"})
            self.assertEqual(preview["target"], "requirements")
            self.assertEqual(len(preview["locations"]), 2)
            self.assertEqual(client.return_value.chat.call_count, 2)
            self.assertIn("-- 登录用户可以认领", preview["diff"])
            self.assertIn("+- 只有审核通过的救助者", preview["diff"])
            self.assertEqual(app._read_json_file(filename)["state"]["draft"], BEFORE)
            self.assertEqual([t["id"] for t in preview["impact"]["tasks"]], ["T-07"])
            self.assertEqual([t["id"] for t in preview["impact"]["tests"]], ["claim-approved", "claim-unapproved"])
            client.return_value.chat_json.return_value = {"action": "reply", "reply": "影响认领接口和两条测试。"}
            reply = app._workflow_session({**request, "action": "draft-spec-edit", "page": "spec",
                "answer": "会影响什么？", "previous_token": preview["token"],
                "history": [{"role": "user", "content": "只有审核通过的救助者才能认领"}]})
            self.assertEqual(reply["action"], "reply")
            self.assertEqual(app._read_json_file(filename)["conversation_draft"]["token"], preview["token"])
            self.assertEqual(client.return_value.chat.call_count, 2)
            result = app._workflow_session({**request, "action": "confirm-conversation-edit", "token": preview["token"]})
            self.assertEqual(result["state"]["draft"], AFTER.strip())
            self.assertEqual(result["state"]["conversation_impact"], preview["impact"])
            self.assertTrue(app._workflow_session({**request, "action": "confirm-conversation-edit", "token": preview["token"]})["stale"])

    def test_stage_uses_explicit_language_and_page_context(self):
        self.assertEqual(workflow_revision.target_for("修改设计规格", "tasks"), "design")
        self.assertEqual(workflow_revision.target_for("修改 T-07 的说明", "spec"), "tasks")
        self.assertEqual(workflow_revision.target_for("补测试用例", "spec"), "tests")
        self.assertEqual(workflow_revision.target_for("再明确一点", "quality"), "tests")
