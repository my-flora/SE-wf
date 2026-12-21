"""专家库：全局名单、模型配置，以及「配的模型真的进了调用」这件事。

这一层的核心风险是**配置看着生效、实际没生效**：界面上写了 deepseek-reasoner，
调用却仍走默认模型——账单和输出都对不上，而页面上没有任何异常。所以断言分三类：
库存读写（脏数据挡不挡得住）、规格透传（model 有没有跟着专家走）、
客户端选择（配了的是不是真换了一个 client）。
"""

import json
import os
import tempfile
import unittest

import app
import config
import experts
import idea_to_spec
import roles


def _cfg(model="deepseek-chat"):
    return config.LLMConfig(api_key="test-key", base_url="http://127.0.0.1:1", model=model)


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_missing_file_is_empty_library(self):
        lib = experts.load(self.root)
        self.assertEqual(lib["custom"], [])
        self.assertEqual(lib["models"], {})

    def test_roundtrip_keeps_custom_and_models(self):
        saved = experts.save(self.root, {
            "models": {"critic": "deepseek-reasoner"},
            "custom": [{"key": "x1a2b3c", "name": "食堂档口阿姨", "duty": "盯排队与补菜",
                        "model": "deepseek-chat"}],
        })
        self.assertEqual(saved["models"], {"critic": "deepseek-reasoner"})
        again = experts.load(self.root)
        self.assertEqual(again["custom"][0]["name"], "食堂档口阿姨")
        self.assertEqual(again["custom"][0]["model"], "deepseek-chat")

    def test_unknown_model_is_dropped_not_kept(self):
        """模型名拼错必须落到「跟随默认」，不能原样存——原样存会在调用时报 400，
        整场讨论降级成模板，而用户只动了一个下拉。"""
        saved = experts.save(self.root, {
            "models": {"critic": "deepseek-resoner"},     # 拼错
            "custom": [{"key": "x1a2b3c", "name": "店长", "duty": "盯排队", "model": "gpt-4"}],
        })
        self.assertEqual(saved["models"], {})
        self.assertEqual(saved["custom"][0]["model"], "")

    def test_models_only_for_builtin_keys(self):
        saved = experts.save(self.root, {"models": {"x1a2b3c": "deepseek-chat", "qa": "deepseek-chat"}})
        self.assertEqual(saved["models"], {"qa": "deepseek-chat"})

    def test_corrupt_file_falls_back_to_empty(self):
        os.makedirs(os.path.join(self.root, "data"), exist_ok=True)
        with open(experts.store_path(self.root), "w", encoding="utf-8") as f:
            f.write("{不是 JSON")
        self.assertEqual(experts.load(self.root)["custom"], [])

    def test_catalog_marks_custom_and_carries_model(self):
        experts.save(self.root, {
            "models": {"qa": "deepseek-reasoner"},
            "custom": [{"key": "x1a2b3c", "name": "食堂档口阿姨", "duty": "盯排队",
                        "model": "deepseek-chat"}],
        })
        items = experts.catalog(self.root)
        by_name = {i["name"]: i for i in items}
        self.assertEqual(by_name["测试工程师"]["model"], "deepseek-reasoner")
        self.assertFalse(by_name["测试工程师"]["custom"])
        self.assertEqual(by_name["食堂档口阿姨"]["model"], "deepseek-chat")
        self.assertTrue(by_name["食堂档口阿姨"]["custom"])

    def test_specs_carry_model_per_expert(self):
        experts.save(self.root, {
            "models": {"qa": "deepseek-reasoner"},
            "custom": [{"key": "x1a2b3c", "name": "食堂档口阿姨", "duty": "盯排队",
                        "model": "deepseek-chat"}],
        })
        specs = experts.specs(["qa", "x1a2b3c"], self.root)
        by_name = {s["name"]: s for s in specs}
        self.assertEqual(by_name["测试工程师"]["model"], "deepseek-reasoner")
        self.assertEqual(by_name["食堂档口阿姨"]["model"], "deepseek-chat")
        # 没配模型的内置专家必须是空串（＝跟随全局默认），不能塞一个猜的值
        specs2 = experts.specs(["analyst"], self.root)
        self.assertEqual(specs2[0]["model"], "")

    def test_legacy_custom_roles_are_used_as_fallback(self):
        """老存档的 entry.custom_roles 不迁移写盘，但必须还能开会。"""
        legacy = [{"key": "x9f9f9f", "name": "实验室管理员", "duty": "盯设备占用与安全"}]
        specs = experts.specs(["x9f9f9f"], self.root, legacy)
        self.assertEqual([s["name"] for s in specs], ["实验室管理员"])

    def test_library_wins_over_legacy_definition(self):
        experts.save(self.root, {"custom": [{"key": "x9f9f9f", "name": "实验室管理员",
                                             "duty": "新职责：盯预约冲突"}]})
        legacy = [{"key": "x9f9f9f", "name": "实验室管理员", "duty": "旧职责"}]
        specs = experts.specs(["x9f9f9f"], self.root, legacy)
        self.assertIn("预约冲突", specs[0]["duty"])


class ModelRoutingTest(unittest.TestCase):
    """配了模型的专家必须真的换一个 client，否则配置只是装饰。"""

    def test_model_map_collects_only_configured(self):
        specs = [{"name": "测试工程师", "model": "deepseek-reasoner"},
                 {"name": "需求分析师", "model": ""}]
        self.assertEqual(idea_to_spec._model_map(specs), {"测试工程师": "deepseek-reasoner"})

    def test_factory_switches_model_for_configured_role(self):
        factory = idea_to_spec._client_factory(_cfg(), {"测试工程师": "deepseek-reasoner"})
        self.assertEqual(factory("测试工程师").cfg.model, "deepseek-reasoner")
        self.assertEqual(factory("需求分析师").cfg.model, "deepseek-chat")

    def test_factory_reuses_default_client(self):
        factory = idea_to_spec._client_factory(_cfg(), {})
        self.assertIs(factory("测试工程师"), factory("需求分析师"))

    def test_same_model_as_default_reuses_client(self):
        factory = idea_to_spec._client_factory(_cfg("deepseek-chat"), {"测试工程师": "deepseek-chat"})
        self.assertIs(factory("测试工程师"), factory("需求分析师"))


class RosterTest(unittest.TestCase):
    def test_clean_roster_drops_unknown_key(self):
        with tempfile.TemporaryDirectory() as root:
            experts.save(root, {"custom": [{"key": "x1a2b3c", "name": "店长", "duty": "盯排队"}]})
            original = app.ROOT
            app.ROOT = root
            try:
                picked = app._clean_roster(["qa", "x1a2b3c", "xdead00", "qa", 123])
            finally:
                app.ROOT = original
        self.assertEqual(picked, ["qa", "x1a2b3c"])

    def test_clean_roster_is_bounded(self):
        with tempfile.TemporaryDirectory() as root:
            original = app.ROOT
            app.ROOT = root
            try:
                picked = app._clean_roster([r["key"] for r in roles.ROLE_CATALOG])
            finally:
                app.ROOT = original
        self.assertLessEqual(len(picked), roles.MAX_ROLES)


class ModelChoicesTest(unittest.TestCase):
    def test_choices_include_global_default(self):
        keys = [m["key"] for m in roles.model_choices("deepseek-chat")]
        self.assertEqual(keys, ["deepseek-chat", "deepseek-reasoner"])

    def test_custom_default_model_is_listed(self):
        keys = [m["key"] for m in roles.model_choices("qwen-max")]
        self.assertIn("qwen-max", keys)

    def test_clean_model_rejects_typos(self):
        self.assertEqual(roles.clean_model("deepseek-chat"), "deepseek-chat")
        self.assertEqual(roles.clean_model("  "), "")
        self.assertEqual(roles.clean_model("deepseek-reasoning"), "")


if __name__ == "__main__":
    unittest.main()
