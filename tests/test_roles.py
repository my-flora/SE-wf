"""参会角色：目录、归一、默认口径，以及「角色真的进了讨论」这件事本身。

这一层最容易出的错不是算错，而是**接错**：界面上选了 6 个人，后端仍然按 4 个
默认角色开会——数据全绿，只有讨论记录里少了两个人。所以断言分两类：
一类验归一（key/中文名/乱序/未知项），一类验角色是否真的流进了讨论产物。
"""

import unittest

import app
import idea_to_spec
import roles


class CatalogTest(unittest.TestCase):
    def test_keys_and_names_are_unique(self):
        keys = [r["key"] for r in roles.ROLE_CATALOG]
        names = [r["name"] for r in roles.ROLE_CATALOG]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(len(names), len(set(names)))
        for entry in roles.ROLE_CATALOG:
            self.assertTrue(entry["stance"].strip(), entry["key"])
            self.assertTrue(entry["desc"].strip(), entry["key"])

    def test_every_default_key_exists(self):
        for key in roles.DEFAULT_ROLE_KEYS:
            self.assertIn(key, {r["key"] for r in roles.ROLE_CATALOG})

    def test_defaults_keep_the_coursework_four(self):
        """默认口径不许变：作业一写的是四个固定角色，老存档全按这份名单解读。"""
        self.assertEqual(roles.resolve(None), list(idea_to_spec.DISCUSSION_ROLES))
        self.assertEqual(roles.resolve(None), ["商业分析", "用户体验", "技术挑刺", "架构与方案"])

    def test_catalog_payload_hides_prompts(self):
        for item in roles.catalog():
            self.assertNotIn("stance", item)
            self.assertIn("default", item)


class NormalizeTest(unittest.TestCase):
    def test_accepts_keys_and_chinese_names(self):
        self.assertEqual(roles.normalize(["biz", "测试工程师"]), ["biz", "qa"])

    def test_dedupes_and_orders_by_catalog(self):
        # 顺序按目录排，不按输入排：同一份数据两次渲染，区块顺序不该变
        self.assertEqual(roles.normalize(["qa", "analyst", "qa"]), ["analyst", "qa"])

    def test_unknown_entries_are_dropped(self):
        self.assertEqual(roles.normalize(["analyst", "不存在", "", None]), ["analyst"])

    def test_is_known_accepts_both_forms(self):
        self.assertTrue(roles.is_known("analyst"))
        self.assertTrue(roles.is_known("需求分析师"))
        self.assertFalse(roles.is_known("产品经理"))


class ResolveTest(unittest.TestCase):
    def test_empty_falls_back_to_defaults(self):
        self.assertEqual(roles.resolve([]), roles.resolve(None))

    def test_custom_roles_resolve_to_names_in_catalog_order(self):
        self.assertEqual(roles.resolve(["qa", "analyst"]), ["需求分析师", "测试工程师"])

    def test_caps_at_max_and_says_what_was_dropped(self):
        picked = ["analyst", "ux", "biz", "critic", "arch", "qa", "sec"]
        self.assertEqual(len(roles.resolve(picked)), roles.MAX_ROLES)
        warning = roles.clamp_warning(picked)
        self.assertIn("安全与合规", warning)
        self.assertEqual(roles.clamp_warning(picked[: roles.MAX_ROLES]), "")


class TemplateFollowsRolesTest(unittest.TestCase):
    """离线模板也必须按项目角色开会，否则选了新角色的项目一离线就是空会场。"""

    def test_custom_roles_produce_their_own_blocks(self):
        draft = idea_to_spec.discussion_template("我想做一个点餐小程序，扫码点餐、在线支付",
                                                roles=["analyst", "qa"])
        self.assertEqual([d["role"] for d in draft["discussion"]], ["需求分析师", "测试工程师"])
        for block in draft["discussion"]:
            self.assertTrue(block["points"], block["role"])
            for point in block["points"]:
                self.assertTrue(point["basis"], "每条观点都要写明依据")

    def test_voters_and_evaluations_follow_the_same_roster(self):
        draft = idea_to_spec.discussion_template("我想做一个点餐小程序", roles=["analyst", "qa"])
        roster = ["需求分析师", "测试工程师"]
        self.assertEqual(draft["decision_points"]["voters"], roster)
        self.assertEqual([ev["role"] for ev in draft["evaluations"]], roster)
        self.assertEqual({c["role"] for c in draft["critiques"]}, set(roster))

    def test_mixed_roster_keeps_builtin_blocks(self):
        draft = idea_to_spec.discussion_template("我想做一个点餐小程序", roles=["biz", "qa"])
        self.assertEqual([d["role"] for d in draft["discussion"]], ["商业分析", "测试工程师"])
        # 商业分析走的是原模板内容（提到原文），测试工程师走的是目录兜底
        self.assertIn("想法面向", draft["discussion"][0]["points"][0]["content"])

    def test_never_all_support(self):
        """全票支持等于没有讨论：收敛环节会输出「一致认为」，属于假共识。"""
        draft = idea_to_spec.discussion_template("我想做一个点餐小程序", roles=["analyst", "qa"])
        verdicts = {ev["verdict"] for ev in draft["evaluations"]}
        self.assertIn("质疑", verdicts)

    def test_default_roster_is_unchanged(self):
        draft = idea_to_spec.discussion_template("我想做一个点餐小程序")
        self.assertEqual([d["role"] for d in draft["discussion"]], list(idea_to_spec.DISCUSSION_ROLES))


class ProjectRolesTest(unittest.TestCase):
    """三种存档状态必须区分：老存档 / 新建未选 / 已选。"""

    def test_missing_field_means_legacy_defaults(self):
        specs, unset = app._project_roles({"entry": {"idea_text": "做个小程序"}})
        self.assertEqual([s["name"] for s in specs], roles.resolve(None))
        self.assertFalse(unset)

    def test_empty_list_means_not_chosen(self):
        specs, unset = app._project_roles({"entry": {"roles": []}})
        self.assertEqual(specs, [])
        self.assertTrue(unset)

    def test_no_entry_at_all_is_legacy(self):
        specs, unset = app._project_roles({})
        self.assertEqual([s["name"] for s in specs], roles.resolve(None))
        self.assertFalse(unset)

    def test_selected_keys_resolve_to_names(self):
        specs, unset = app._project_roles({"entry": {"roles": ["qa", "analyst"]}})
        self.assertEqual([s["name"] for s in specs], ["需求分析师", "测试工程师"])
        self.assertFalse(unset)


CANTEEN_ROLE = {"key": "x1a2b3c", "name": "食堂档口阿姨", "duty": "只关心学生几点下课、出餐排队多久、菜不够时怎么补"}


class CustomRoleTest(unittest.TestCase):
    """自定义角色：名字 + 职责。职责不是备注，它就是这位角色的发言立场。"""

    def test_clean_keeps_valid_entry(self):
        cleaned = roles.clean_custom([CANTEEN_ROLE])
        self.assertEqual(len(cleaned), 1)
        self.assertEqual(cleaned[0]["name"], "食堂档口阿姨")
        self.assertEqual(cleaned[0]["duty"], CANTEEN_ROLE["duty"])

    def test_clean_drops_blank_name(self):
        self.assertEqual(roles.clean_custom([{"key": "x1a2b3c", "name": "  ", "duty": "随便"}]), [])

    def test_clean_drops_builtin_name_clash(self):
        # 与内置重名必须丢弃：账本按名字认投票人，两个「测试工程师」会把票算错。
        self.assertEqual(roles.clean_custom([{"key": "x1a2b3c", "name": "测试工程师", "duty": "只测边界"}]), [])

    def test_clean_drops_duplicate_names(self):
        raw = [CANTEEN_ROLE, {"key": "x9f9f9f", "name": "食堂档口阿姨", "duty": "另一个人"}]
        self.assertEqual(len(roles.clean_custom(raw)), 1)

    def test_clean_drops_illegal_key(self):
        # key 不合法就丢，不现场补：补出来的 key 每次读都不同，roles 里那个永远对不上。
        self.assertEqual(roles.clean_custom([{"key": "", "name": "店长", "duty": "盯排队"}]), [])

    def test_resolve_mixes_builtin_and_custom(self):
        names = roles.resolve(["x1a2b3c", "qa"], [CANTEEN_ROLE])
        self.assertEqual(names, ["测试工程师", "食堂档口阿姨"])

    def test_specs_carry_duty(self):
        specs = roles.specs(["qa", "x1a2b3c"], [CANTEEN_ROLE])
        by_name = {s["name"]: s for s in specs}
        self.assertIn(CANTEEN_ROLE["duty"], by_name["食堂档口阿姨"]["duty"])
        self.assertTrue(by_name["食堂档口阿姨"]["custom"])
        self.assertFalse(by_name["测试工程师"]["custom"])

    def test_stance_uses_duty_verbatim(self):
        stance = roles.stance_for("食堂档口阿姨", CANTEEN_ROLE["duty"])
        self.assertIn("食堂档口阿姨", stance)
        self.assertIn("出餐排队多久", stance)

    def test_stance_without_duty_does_not_invent(self):
        # 职责空着时不许编造关注点，只能按角色名兜底。
        stance = roles.stance_for("店长", "")
        self.assertIn("店长", stance)
        self.assertNotIn("，", stance.split("：")[-1])

    def test_catalog_appends_custom_with_flag(self):
        items = roles.catalog([CANTEEN_ROLE])
        self.assertEqual(len(items), len(roles.ROLE_CATALOG) + 1)
        self.assertTrue(items[-1]["custom"])
        self.assertEqual(items[-1]["key"], "x1a2b3c")

    def test_project_roles_reads_custom_definition(self):
        project = {"entry": {"roles": ["x1a2b3c", "qa"], "custom_roles": [CANTEEN_ROLE]}}
        specs, unset = app._project_roles(project)
        self.assertFalse(unset)
        self.assertEqual([s["name"] for s in specs], ["测试工程师", "食堂档口阿姨"])
        self.assertEqual(specs[1]["duty"], CANTEEN_ROLE["duty"])

    def test_project_roles_drops_orphan_custom_key(self):
        # roles 引用了没定义的 key（定义被删了）：那位不能凭空出现，也不许报错。
        project = {"entry": {"roles": ["xdead00", "qa"], "custom_roles": []}}
        specs, _ = app._project_roles(project)
        self.assertEqual([s["name"] for s in specs], ["测试工程师"])

    def test_stance_map_reaches_prompt(self):
        specs = roles.specs(["x1a2b3c"], [CANTEEN_ROLE])
        mapping = idea_to_spec._stance_map(specs)
        self.assertIn("出餐排队多久", mapping["食堂档口阿姨"])

    def test_offline_template_uses_custom_role(self):
        specs = roles.specs(["x1a2b3c", "qa"], [CANTEEN_ROLE])
        draft = idea_to_spec.discussion_template("我想做一个食堂点餐小程序", specs)
        self.assertEqual([d["role"] for d in draft["discussion"]], ["测试工程师", "食堂档口阿姨"])


if __name__ == "__main__":
    unittest.main()
