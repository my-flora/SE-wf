"""工作区换绑。

绑错目录（选到杂项目录、目录太大、换机器路径不存在）是真实会发生的，
所以「已绑定」不能等于「焊死」。换绑时要**把本任务的产物一起搬走**——
否则交付物留在旧目录，新工作区看着是空的；但只搬登记过的那些（baseline + 规格落盘），
平台自己的存档不往用户目录里塞，目标已有同名文件也不覆盖。
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import app  # noqa: E402


class WorkspaceRebindTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self._patcher = patch.object(app, "PROJECTS", str(self.base / "registry"))
        self._patcher.start()
        self.pid = "b" * 32
        self.old = self.base / "old"
        self.new = self.base / "new"
        self.old.mkdir()
        self.new.mkdir()
        (Path(app.PROJECTS) / self.pid / "files").mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        self._patcher.stop()
        self._tmp.cleanup()

    def _post(self, payload):
        request = Mock(path="/api/project/workspace")
        request._read_json.return_value = payload
        request._local_request.return_value = True
        app.Handler.do_POST(request)
        return request

    @staticmethod
    def _status(request):
        args = request._json.call_args.args
        return args[1] if len(args) > 1 else 200

    def test_first_bind_keeps_working(self):
        app._save_project({"id": self.pid, "name": "点餐", "files": []})
        request = self._post({"project_id": self.pid, "workspace_path": str(self.old)})
        self.assertEqual(self._status(request), 200)
        self.assertEqual(app._read_project(self.pid)["workspace_path"], str(self.old))

    def test_rebind_moves_pointer_and_clears_baseline(self):
        app._save_project({"id": self.pid, "name": "点餐", "files": [],
                           "workspace_path": str(self.old),
                           "baseline": {"docs/design-spec.md": "deadbeef"}})
        request = self._post({"project_id": self.pid, "workspace_path": str(self.new)})
        payload = request._json.call_args.args[0]
        self.assertEqual(self._status(request), 200)
        self.assertTrue(payload.get("rebound"))
        self.assertEqual(payload.get("previous"), str(self.old))
        project = app._read_project(self.pid)
        self.assertEqual(project["workspace_path"], str(self.new))
        self.assertEqual(project["baseline"], {})
        self.assertEqual(project["workspace_previous"], str(self.old))

    def test_rebind_carries_delivered_artifacts(self):
        """旧工作区里属于本任务的产物要跟着走，否则换绑等于把交付物留在原地。"""
        rel = app.local_workspace.SPEC_PATH
        source = self.old / rel
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("# 需求规格\n点餐程序", encoding="utf-8")
        app._save_project({"id": self.pid, "name": "点餐", "files": [],
                           "workspace_path": str(self.old),
                           "baseline": {rel: "stale-hash"}})
        request = self._post({"project_id": self.pid, "workspace_path": str(self.new)})
        payload = request._json.call_args.args[0]
        self.assertEqual(self._status(request), 200)
        self.assertIn(rel, payload.get("moved") or [])
        target = self.new / rel
        self.assertTrue(target.is_file())
        self.assertEqual(target.read_text(encoding="utf-8"), "# 需求规格\n点餐程序")
        self.assertFalse(source.exists())
        project = app._read_project(self.pid)
        self.assertIn(rel, project["baseline"])
        self.assertNotEqual(project["baseline"][rel], "stale-hash")

    def test_rebind_does_not_overwrite_conflicting_target(self):
        """新目录里已有同名文件且内容不同——不覆盖，报冲突让人自己看。"""
        rel = "docs/design-spec.md"
        (self.old / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.old / rel).write_text("旧版本", encoding="utf-8")
        (self.new / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.new / rel).write_text("用户自己的新版本", encoding="utf-8")
        app._save_project({"id": self.pid, "name": "点餐", "files": [],
                           "workspace_path": str(self.old), "baseline": {rel: "x"}})
        request = self._post({"project_id": self.pid, "workspace_path": str(self.new)})
        payload = request._json.call_args.args[0]
        self.assertIn(rel, payload.get("conflicts") or [])
        self.assertEqual((self.new / rel).read_text(encoding="utf-8"), "用户自己的新版本")
        self.assertTrue((self.old / rel).is_file())

    def test_rebind_to_same_path_is_noop(self):
        app._save_project({"id": self.pid, "name": "点餐", "files": [],
                           "workspace_path": str(self.old), "baseline": {"a.txt": "x"}})
        request = self._post({"project_id": self.pid, "workspace_path": str(self.old)})
        payload = request._json.call_args.args[0]
        self.assertTrue(payload.get("unchanged"))
        self.assertEqual(app._read_project(self.pid)["baseline"], {"a.txt": "x"})

    def test_rebind_does_not_copy_platform_archive(self):
        """平台自己的存档（projects/<id>/files）不算工作区产物，不该被塞进用户目录。"""
        (Path(app.PROJECTS) / self.pid / "files" / "design-spec.md").write_text("旧产物", encoding="utf-8")
        app._save_project({"id": self.pid, "name": "点餐", "files": [],
                           "workspace_path": str(self.old)})
        self._post({"project_id": self.pid, "workspace_path": str(self.new)})
        self.assertFalse((self.new / "design-spec.md").exists())
        self.assertEqual(list(self.new.iterdir()), [])
        # 旧产物仍留在项目自己的 files 目录里，不因为换绑丢掉
        self.assertTrue((Path(app.PROJECTS) / self.pid / "files" / "design-spec.md").is_file())

    def test_rebind_rejects_overlap_with_other_project(self):
        other = "c" * 32
        app._save_project({"id": other, "name": "别的任务", "workspace_path": str(self.new)})
        app._save_project({"id": self.pid, "name": "点餐", "files": [],
                           "workspace_path": str(self.old)})
        request = self._post({"project_id": self.pid, "workspace_path": str(self.new / "sub")})
        self.assertEqual(self._status(request), 400)
        self.assertEqual(app._read_project(self.pid)["workspace_path"], str(self.old))


if __name__ == "__main__":
    unittest.main()
