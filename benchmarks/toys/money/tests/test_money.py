"""money 的外部卷子：判的是舍入规则，不是"能算出来"。"""
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "money.py"


def run(*args):
    proc = subprocess.run([sys.executable, str(SCRIPT), *args], cwd=ROOT,
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    return proc.returncode, (proc.stdout or "").strip()


class MoneyAcceptanceTest(unittest.TestCase):
    def test_half_up_at_float_trap(self):
        self.assertEqual(run("2.675", "2"), (0, "2.68"))

    def test_half_up_at_one_point_oh_five(self):
        self.assertEqual(run("1.005", "2"), (0, "1.01"))

    def test_half_up_at_eighth(self):
        self.assertEqual(run("0.125", "2"), (0, "0.13"))

    def test_keeps_trailing_zeros(self):
        self.assertEqual(run("100", "2"), (0, "100.00"))

    def test_negative_digits_exit_two(self):
        self.assertEqual(run("1", "-1")[0], 2)


if __name__ == "__main__":
    unittest.main()
