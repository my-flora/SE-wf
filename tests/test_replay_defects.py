"""离线回放器的自检：场景与台账代码必须始终对得上。

`scripts/replay_defects.py` 是给人看的演示，但它同时是"台账在真实流程里确实这样表现"的
可执行证据。演示脚本最容易悄悄腐化——改了台账口径、改了返工额度、改了振荡判据，而脚本
照样打印一堆好看的输出。这里把两个场景的结论钉住：跑不出预期就红。
"""
import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load():
    spec = importlib.util.spec_from_file_location(
        "replay_defects", ROOT / "scripts" / "replay_defects.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


replay = _load()


class ConvergeSceneTest(unittest.TestCase):
    """逐条收敛：全部关闭，其中恰好一条是"仅本轮未再报出"的弱结案。"""

    @classmethod
    def setUpClass(cls):
        cls.result = replay.run("converge")

    def test_selfcheck_passes(self):
        bad, got = replay.verify("converge", self.result)
        self.assertEqual(bad, [], got)

    def test_delivers_only_after_ledger_is_empty(self):
        self.assertEqual(self.result["status"], "delivered")
        last = self.result["rounds"][-1]
        self.assertEqual(last["summary"]["open"], 0)

    def test_mixed_defects_closed_one_at_a_time(self):
        # 每轮关掉的条数应逐轮减少，而不是一次性清零——这正是"逐条"与"整包"的区别。
        closed_per_round = [r["summary"]["closed"] for r in self.result["rounds"]]
        self.assertEqual(closed_per_round, sorted(closed_per_round))
        self.assertGreater(len(set(closed_per_round)), 2)

    def test_weak_closure_is_labelled(self):
        items = self.result["ledger"]["items"]
        weak = [i for i in items if (i.get("closure") or {}).get("strength") == "unverified"]
        self.assertEqual(len(weak), 1)
        self.assertEqual(weak[0]["path"], ".se/acceptance.json")

    def test_verified_closures_point_at_real_evidence(self):
        for item in self.result["ledger"]["items"]:
            closure = item.get("closure") or {}
            if closure.get("strength") != "verified":
                continue
            self.assertIn(closure.get("matched_by"), ("criterion", "path"))
            self.assertTrue(closure.get("check", {}).get("ok") is True)

    def test_no_oscillation_on_a_converging_run(self):
        self.assertFalse(replay.ledger.oscillation(self.result["ledger"])["is_oscillating"])


class OscillateSceneTest(unittest.TestCase):
    """原地来回：同一文件一轮里一关一开，必须停下交人而不是继续返工。"""

    @classmethod
    def setUpClass(cls):
        cls.result = replay.run("oscillate")

    def test_selfcheck_passes(self):
        bad, got = replay.verify("oscillate", self.result)
        self.assertEqual(bad, [], got)

    def test_stops_and_asks_a_human(self):
        self.assertEqual(self.result["status"], "waiting")
        self.assertIn("原地来回", self.result["question"])

    def test_churn_is_recorded_with_the_path(self):
        data = self.result["ledger"]
        self.assertEqual(len(data["churn"]), 1)
        self.assertEqual(data["churn"][0]["path"], "app/order.py")


class SceneRegistryTest(unittest.TestCase):
    """场景表本身的口径：每个场景都得说清期望，否则自检等于没检。"""

    def test_every_scene_declares_expectations(self):
        for name, scene in replay.SCENES.items():
            self.assertIn("expect", scene, name)
            self.assertIn("status", scene["expect"], name)
            self.assertTrue(scene["steps"], name)

    def test_md_render_mentions_every_open_item(self):
        result = replay.run("oscillate")
        text = replay.ledger.render_markdown(result["ledger"])
        for item in result["ledger"]["items"]:
            if item["status"] == replay.ledger.STATUS_OPEN:
                self.assertIn(item["path"], text)


if __name__ == "__main__":
    unittest.main()
