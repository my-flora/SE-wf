"""todo 的外部卷子：每条用例都是"新进程"，专门测 R5 的持久化。"""
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "todo.py"
STORE = ROOT / "todo.json"


def run(*args):
    proc = subprocess.run([sys.executable, str(SCRIPT), *args], cwd=ROOT,
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    return proc.returncode, (proc.stdout or "").strip()


class TodoAcceptanceTest(unittest.TestCase):
    def setUp(self):
        if STORE.exists():
            STORE.unlink()

    def test_add_then_list(self):
        self.assertEqual(run("add", "买牛奶")[0], 0)
        code, out = run("list")
        self.assertEqual(code, 0)
        self.assertIn("1. 买牛奶", out)

    def test_done_marks_item(self):
        run("add", "写作业")
        run("done", "1")
        self.assertIn("[done]", run("list")[1])

    def test_remove_renumbers(self):
        run("add", "甲")
        run("add", "乙")
        run("remove", "1")
        self.assertEqual(run("list")[1], "1. 乙")

    def test_empty_list_is_silent(self):
        code, out = run("list")
        self.assertEqual((code, out), (0, ""))

    def test_out_of_range_exits_two(self):
        self.assertEqual(run("done", "99")[0], 2)

    def test_store_is_json_file(self):
        run("add", "持久化")
        self.assertTrue(STORE.is_file())
        self.assertEqual(len(json.loads(STORE.read_text(encoding="utf-8"))), 1)


if __name__ == "__main__":
    unittest.main()
