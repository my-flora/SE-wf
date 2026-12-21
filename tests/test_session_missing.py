"""会话打不开时的报错必须说清成因：项目被删，还是会话记录本身丢了。

以前两种成因都回一句「工作流会话不存在」，前端只能把这句话原样挂在页面上，
用户看到的就是"点了继续什么都没发生"，还会反复点同一面墙。
"""
import json
import tempfile
import unittest
from pathlib import Path

import app


class SessionMissingPayloadTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.original_projects = app.PROJECTS
        app.PROJECTS = str(self.root)
        self.sid = "a" * 32
        self.pid = "b" * 32

    def tearDown(self):
        app.PROJECTS = self.original_projects
        self.tmp.cleanup()

    def _write_session(self):
        folder = self.root / "_workflow" / self.sid
        folder.mkdir(parents=True)
        (folder / "state.json").write_text(json.dumps({"project_id": self.pid}), encoding="utf-8")

    def test_deleted_project_is_named(self):
        self._write_session()
        (self.root / "_deleted" / self.pid).mkdir(parents=True)
        payload = app._session_missing_payload(self.sid)
        self.assertEqual(payload["reason"], "project_deleted")
        self.assertTrue(payload["recoverable"])
        self.assertIn("项目已被删除", payload["error"])

    def test_missing_record_says_record_is_gone(self):
        payload = app._session_missing_payload(self.sid)
        self.assertEqual(payload["reason"], "session_missing")
        self.assertTrue(payload["recoverable"])
        self.assertIn("对话记录已经不在了", payload["error"])

    def test_project_lookup_failure_is_not_reported_as_lost_record(self):
        # `_workflow_session` 新建路径里 `_read_project` 抛的就是这句
        payload = app._session_missing_payload("任务不存在", requested=None)
        self.assertEqual(payload["reason"], "project_missing")
        self.assertIn("项目已经找不到了", payload["error"])

    def test_unreadable_record_is_reported_as_busy_not_lost(self):
        self._write_session()
        target = self.root / "_workflow" / self.sid / "state.json"
        target.write_text("{ this is not json", encoding="utf-8")
        payload = app._session_missing_payload(self.sid)
        self.assertEqual(payload["reason"], "session_busy")
        self.assertIn("进度没有丢", payload["error"])

    def test_malformed_id_does_not_raise(self):
        payload = app._session_missing_payload("not-a-hex-id")
        self.assertEqual(payload["reason"], "invalid_id")
        self.assertTrue(payload["ok"] is False)

    def test_internal_message_is_never_treated_as_session_id(self):
        # 现场踩过：同一个合法会话号，先按「任务已删除」抛异常，就被报成「编号无效」。
        # 判定必须看请求带的编号，异常消息只能作为解释；记录还读得到时更不能说成"记录不在了"。
        self._write_session()
        payload = app._session_missing_payload(self.sid, self.sid, "任务已删除")
        self.assertEqual(payload["reason"], "internal_error")
        self.assertNotIn("已经不在了", payload["error"])
        self.assertIn("进度没有丢", payload["error"])
        self.assertIn("任务已删除", payload["error"])

    def test_valid_id_that_cannot_be_read_is_never_called_invalid_id(self):
        payload = app._session_missing_payload("c" * 32, "c" * 32, "还没有生成设计规格")
        self.assertNotEqual(payload["reason"], "invalid_id")
        self.assertEqual(payload["reason"], "session_missing")


class SessionListTest(unittest.TestCase):
    """列表接口：本地会话号丢了以后，靠它把会话找回来。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.original_projects = app.PROJECTS
        app.PROJECTS = str(self.root)
        self.pid = "b" * 32

    def tearDown(self):
        app.PROJECTS = self.original_projects
        self.tmp.cleanup()

    def _put(self, sid, pid, kind="delivery", status="waiting", updated="2026-12-20T10:00:00+08:00"):
        folder = self.root / "_workflow" / sid
        folder.mkdir(parents=True)
        payload = {
            "project_id": pid, "kind": kind, "updated_at": updated, "revision": 3,
            "state": {"status": status, "cycle": 2},
        }
        (folder / "state.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    def test_filters_by_project_and_kind(self):
        keep = "c" * 32
        self._put(keep, self.pid, "delivery")
        self._put("d" * 32, "e" * 32, "delivery")
        self._put("f" * 32, self.pid, "requirements")
        rows = app._list_workflow_sessions(self.pid, "delivery")
        self.assertEqual([row["id"] for row in rows], [keep])
        self.assertEqual(rows[0]["cycle"], 2)
        self.assertEqual(rows[0]["status"], "waiting")

    def test_deleted_project_sessions_are_hidden(self):
        live_pid = "1" * 32
        dead_pid = "2" * 32
        self._put("3" * 32, live_pid)
        self._put("4" * 32, dead_pid)
        (self.root / "_deleted" / dead_pid).mkdir(parents=True)
        rows = app._list_workflow_sessions(None, "delivery")
        self.assertEqual([row["id"] for row in rows], ["3" * 32])

    def test_newest_first(self):
        older, newer = "5" * 32, "6" * 32
        self._put(older, self.pid, updated="2026-12-20T10:00:00+08:00")
        self._put(newer, self.pid, updated="2026-12-20T12:00:00+08:00")
        rows = app._list_workflow_sessions(self.pid, "delivery")
        self.assertEqual([row["id"] for row in rows], [newer, older])

    def test_broken_record_is_skipped_not_fatal(self):
        self._put("7" * 32, self.pid)
        broken = self.root / "_workflow" / ("8" * 32)
        broken.mkdir(parents=True)
        (broken / "state.json").write_text("{ broken", encoding="utf-8")
        rows = app._list_workflow_sessions(self.pid, "delivery")
        self.assertEqual([row["id"] for row in rows], ["7" * 32])


class InternalMissingFileTest(unittest.TestCase):
    """会话还在、只是某个产物没读到时，不能把人挡在门外。

    现场踩过三次：执行/审查阶段读一个还没写出来的文件抛 `FileNotFoundError`，
    冒泡到路由层被当成"会话记录丢了"，界面挂红字"对话记录已经不在了"，
    点继续、刷新、重试都在同一面墙上，而会话本身完好。
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.original_projects = app.PROJECTS
        self.original_impl = app._workflow_session_impl
        app.PROJECTS = str(self.root)
        self.sid = "9" * 32
        self.pid = "b" * 32
        folder = self.root / "_workflow" / self.sid
        folder.mkdir(parents=True)
        (folder / "state.json").write_text(json.dumps({
            "project_id": self.pid, "kind": "delivery", "revision": 7,
            "state": {"status": "waiting", "cycle": 3, "allow_tests": False, "issues": []},
        }, ensure_ascii=False), encoding="utf-8")

    def tearDown(self):
        app.PROJECTS = self.original_projects
        app._workflow_session_impl = self.original_impl
        self.tmp.cleanup()

    def test_missing_product_keeps_session_reachable(self):
        def boom(body):
            raise FileNotFoundError(2, "No such file or directory",
                                   str(self.root / "_workflow" / self.sid / "workspace" / "server" / "merchant"))
        app._workflow_session_impl = boom
        view = app._workflow_session({"id": self.sid, "revision": 7, "answer": "继续"})
        self.assertIn("这一轮没跑完", view["warning"])
        self.assertIn("server", view["warning"])
        self.assertEqual(view["state"]["status"], "waiting")
        # 说明落进会话级提示（不进任务问题列表），刷新后仍在，不会一刷新就消失
        saved = json.loads((self.root / "_workflow" / self.sid / "state.json").read_text(encoding="utf-8"))
        self.assertTrue(any("这一轮没跑完" in row for row in saved["state"]["notices"]))
        # 任务问题列表不能混进不带 task_ids 的条目：执行线程按任务过滤问题，混进去就 KeyError
        self.assertFalse(any("这一轮没跑完" in str(row.get("message", "")) for row in saved["state"]["issues"]))

    def test_missing_session_still_raises_for_404(self):
        app._workflow_session_impl = lambda body: (_ for _ in ()).throw(FileNotFoundError("x"))
        with self.assertRaises(FileNotFoundError):
            app._workflow_session({"id": "0" * 32, "revision": 1})


if __name__ == "__main__":
    unittest.main()
