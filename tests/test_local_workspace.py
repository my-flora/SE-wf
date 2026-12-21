r"""跨解释器的工作区归属判断。

背景：服务是用本机 `Python38\python.exe` 启动的，而 `Path.is_relative_to`
是 3.9 才加的方法——建任务时一填工作区路径就弹
"'WindowsPath' object has no attribute 'is_relative_to'"。
`local_workspace.within` 用 3.6 就有的 `relative_to` 表达同一语义，
这里把边界情况钉住，免得改回去或者被 startswith 式的近似替换掉。
"""
import os
import unittest
from pathlib import Path

import local_workspace


class WithinTest(unittest.TestCase):
    def test_same_directory_is_within(self):
        self.assertTrue(local_workspace.within("/a/b", "/a/b"))

    def test_child_is_within(self):
        self.assertTrue(local_workspace.within("/a/b/c", "/a/b"))

    def test_parent_is_not_within_child(self):
        self.assertFalse(local_workspace.within("/a", "/a/b"))

    def test_sibling_sharing_prefix_is_not_within(self):
        # startswith("/a/b") 会把 /a/bc 判成子目录，这是最容易写错的一处：
        # 结果是把两个互不相关的任务判成「工作区重叠」，用户被挡在自己选的目录外。
        self.assertFalse(local_workspace.within("/a/bc", "/a/b"))
        self.assertFalse(local_workspace.within("C:/work/repo2", "C:/work/repo"))

    def test_outside_root_is_not_within(self):
        self.assertFalse(local_workspace.within("/other/x", "/a/b"))

    def test_case_insensitive_on_windows_drive(self):
        # Windows 上盘符大小写不该影响判断，`relative_to` 本来就按大小写不敏感比较。
        if os.name != "nt":
            self.skipTest("大小写不敏感只对 Windows 路径有意义")
        self.assertTrue(local_workspace.within("C:/Work/Repo", "c:/work"))

    def test_file_path_rejects_traversal(self):
        # 同一套判断也守着文件路径：挡住 `../` 跳出工作区。
        with self.assertRaises(ValueError):
            local_workspace.file_path(Path("/a/b"), "x/../../etc/passwd")

    def test_file_path_allows_public_dotfiles(self):
        root = Path("/a/b")
        self.assertEqual(local_workspace.file_path(root, ".env.example"), root / ".env.example")
        self.assertEqual(local_workspace.file_path(root, "deploy/.gitignore"), root / "deploy" / ".gitignore")

    def test_file_path_still_rejects_private_or_hidden_paths(self):
        root = Path("/a/b")
        for name in (".env", ".git/config", ".ssh/id_rsa", "deploy/.env.local", "x/.hidden/y.txt"):
            with self.assertRaises(ValueError, msg=name):
                local_workspace.file_path(root, name)

    def test_publishable_dotfiles_are_allowed(self):
        # 本地成品脚手架自带 .gitignore，写回时不能把它当非法隐藏文件挡掉。
        self.assertEqual(
            local_workspace.file_path(Path("/a/b"), ".gitignore"),
            Path("/a/b/.gitignore"),
        )
        self.assertEqual(
            local_workspace.file_path(Path("/a/b"), ".env.example"),
            Path("/a/b/.env.example"),
        )

    def test_other_dotfiles_are_still_rejected(self):
        for name in (".env", ".git/config", ".github/.env", ".ssh/id_rsa"):
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    local_workspace.file_path(Path("/a/b"), name)

    def test_github_workflow_path_is_allowed(self):
        # T-17 的 deliverable 就写着 .github/workflows/ci.yml。原先把「点开头」
        # 一律当隐藏路径拒掉，CI 配置根本写不进去，任务连挂 3 轮只回一句
        # 「工作区文件路径无效」。这里钉住：只放行目录段 .github，点文件仍走白名单。
        root = Path("/a/b")
        self.assertEqual(
            local_workspace.file_path(root, ".github/workflows/ci.yml"),
            root / ".github" / "workflows" / "ci.yml",
        )
        self.assertEqual(
            local_workspace.file_path(root, ".github/workflows/deploy.yaml"),
            root / ".github" / "workflows" / "deploy.yaml",
        )

    def test_github_dir_is_scanned_by_tracked_files(self):
        # 只放行写入还不够：snapshot / publish 走 tracked_files，扫不到就等于
        # 写了一个平台看不见的文件，发布和验收都缺它。
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".github" / "workflows").mkdir(parents=True)
            (root / ".github" / "workflows" / "ci.yml").write_text("on: push\n", encoding="utf-8")
            (root / ".git").mkdir()
            (root / ".git" / "config").write_text("x", encoding="utf-8")
            names = [name for name, _ in local_workspace.tracked_files(root)]
        self.assertIn(".github/workflows/ci.yml", names)
        self.assertFalse([n for n in names if n.startswith(".git/")])

class LongPathTest(unittest.TestCase):
    """超过 Windows 260 字符的产物路径必须能列、能读写、能替换。

    现场踩过：Maven 包路径叠上会话工作区前缀到了 261 字符，扫描能看到、普通 copyfile
    却报"系统找不到指定的文件"，一路冒到接口层被说成"会话记录丢了"，刷新重试都撞同一面墙。
    """

    def test_long_file_round_trip_and_listing(self):
        import shutil
        import tempfile
        # TemporaryDirectory 的自动清理自己也会撞 260 字符（实测 WinError 145），
        # 所以这里手动建、用长路径删。
        root = Path(tempfile.mkdtemp())
        try:
            # 本机 TMP 可能短到 D:\Temp，段数得按实际长度累加，不能写死。
            deep = root
            while len(str(deep)) + 1 + len("MerchantMenuController.java") < 262:
                deep = deep / ("d" * 24)
            target = deep / "MerchantMenuController.java"
            self.assertGreaterEqual(len(str(target)), 260)
            os.makedirs(local_workspace.io_path(target.parent), exist_ok=True)
            local_workspace.write_text(target, "class A {}\n")
            self.assertTrue(local_workspace.is_file(target))
            self.assertEqual(local_workspace.read_text(target), "class A {}\n")
            self.assertIsNotNone(local_workspace.digest(target))
            holder = target.parent / ".wfc-text.tmp"
            local_workspace.write_text(holder, "class B {}\n")
            local_workspace.replace(holder, target)
            self.assertEqual(local_workspace.read_text(target), "class B {}\n")
            names = [name for name, _ in local_workspace.tracked_files(root)]
            self.assertIn(target.relative_to(root).as_posix(), names)
        finally:
            shutil.rmtree(local_workspace.io_path(root), ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
