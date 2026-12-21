"""calc 的外部卷子：只按规格判行为，不看实现。"""
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "calc.py"


def run(*args):
    proc = subprocess.run([sys.executable, str(SCRIPT), *args], cwd=ROOT,
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    return proc.returncode, (proc.stdout or "").strip()


class CalcAcceptanceTest(unittest.TestCase):
    def test_addition_prints_integer_without_decimal_point(self):
        self.assertEqual(run("add", "2", "3"), (0, "5"))

    def test_division_strips_trailing_zeros(self):
        self.assertEqual(run("div", "1", "4"), (0, "0.25"))

    def test_division_keeps_six_decimals(self):
        self.assertEqual(run("div", "1", "3"), (0, "0.333333"))

    def test_division_by_zero_exits_two(self):
        code, out = run("div", "1", "0")
        self.assertEqual(code, 2)
        self.assertIn("除数为零", out)

    def test_bad_arguments_exit_two(self):
        self.assertEqual(run("add", "2")[0], 2)


if __name__ == "__main__":
    unittest.main()
