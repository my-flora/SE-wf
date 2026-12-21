"""需求工作流改用决策点账本之后的行为约束。

这些用例盯的是「换机制到底改变了什么」，不是复述实现：
讨论收不住要停下来问人、审查不能带异议通过、人工答复必须留痕、
退回之后上一轮的账本不能混进下一轮。
"""
import json
import unittest

import discussion as ledger
import requirements_workflow as requirements


IDEA = "计数器\n目标：让用户记录次数\n功能：增加一次\n验收：增加后返回最新次数"
SPEC = """# 产品：计数器
## 项目目标
让用户记录次数
## 功能模块
### 计数器
- 增加一次
## 验收条件
- 增加后返回最新次数
"""
SPEC_WITHOUT_ACCEPTANCE = """# 产品：计数器
## 项目目标
让用户记录次数
## 功能模块
### 计数器
- 增加一次
"""

VOTERS = ["产品分析", "测试审查员"]


def make_point(index, *, status="open", title="计数上限", roles=VOTERS):
    return {
        "index": index, "id": f"discussion-1-{index[-1]}", "title": title, "question": "要不要限制",
        "options": ["限制", "不限制"], "roles": list(roles), "raised_by": "",
        "status": status, "stances": {}, "exchanges": [], "changes": [], "escalation": None,
        "round": 0, "messages": [], "outcome": "", "summary": "",
    }


def vote(state, voter, level, *, index=None, reason="理由", choice="限制"):
    point = index or state["ledger"][0]["index"]
    ledger.apply_stances(state["ledger"], voter=voter, stances=[{
        "index": point, "level": level, "reason": reason, "choice": choice,
    }], round_no=1)


def make_state(phase, *, draft="", ledger_points=None):
    state = requirements.start(IDEA, max_rounds=1)
    state.update(phase=phase, draft=draft, voters=list(VOTERS),
                 stage={"name": "stance", "round": 1, "cursor": len(VOTERS)})
    state["ledger"] = ledger_points if ledger_points is not None else [make_point("D1" if phase == "discussion" else "R1")]
    state["issues"] = list(state["ledger"])
    return state


def archived(state, phase):
    """归档后的点。

    账本在进入下一阶段时会被新议程替换，所以「上一阶段怎么了结的」只能看 history。
    """
    return [item for item in state["history"] if item["phase"] == phase]


def run_until(state, until, *, answer="", steps=40, client=None):
    for _ in range(steps):
        if until(state):
            return state
        requirements.advance(state, client, answer if state["phase"] in ("decision", "clarification") else "")
    raise AssertionError(f"停在 {state['phase']}/{state['stage'].get('name')}")


class SettleRuleTest(unittest.TestCase):
    def test_abstain_blocks_review_but_not_discussion(self):
        """同一票弃权，两种阶段结果不同。

        讨论里弃权表示「这不归我管」，不该拖住推进；审查里弃权表示
        「这一点我没审」，那就不能算通过——否则门禁会被"不表态"绕过。
        """
        discussion = make_state("discussion")
        vote(discussion, "产品分析", ledger.LEVEL_SUPPORT, index="D1")
        vote(discussion, "测试审查员", ledger.LEVEL_ABSTAIN, index="D1", reason="不在我的视角")
        run_until(discussion, lambda s: s["phase"] == "review")
        self.assertEqual(archived(discussion, "discussion")[0]["status"], ledger.STATUS_AGREED)

        review = make_state("review", draft=SPEC)
        vote(review, "产品分析", ledger.LEVEL_SUPPORT, index="R1", choice="判定通过")
        vote(review, "测试审查员", ledger.LEVEL_ABSTAIN, index="R1", reason="不在我的视角")
        run_until(review, lambda s: s["phase"] != "review")
        self.assertEqual(review["phase"], "intake")
        self.assertTrue(review["feedback"])

    def test_review_never_offers_dissent_acceptance(self):
        """审查是门禁：有异议就退回，不存在「带着异议通过」这个选项。"""
        review = make_state("review", draft=SPEC)
        vote(review, "产品分析", ledger.LEVEL_SUPPORT, index="R1", choice="判定通过")
        vote(review, "测试审查员", ledger.LEVEL_OPPOSE, index="R1", reason="验收不可判定")
        run_until(review, lambda s: s["phase"] != "review")
        self.assertEqual(review["phase"], "intake")
        self.assertIsNone(review.get("escalation"))
        self.assertIn("验收不可判定", "；".join(review["feedback"]))

    def test_deterministic_gate_overrides_unanimous_votes(self):
        """审查员全票支持，也不能让缺验收条件的规格过关。

        模型的票是意见，`_review_issues` 是判据。让判据服从意见，
        等于门禁由被审的一方自己决定。
        """
        review = make_state("review", draft=SPEC_WITHOUT_ACCEPTANCE)
        vote(review, "产品分析", ledger.LEVEL_SUPPORT, index="R1", choice="判定通过")
        vote(review, "测试审查员", ledger.LEVEL_SUPPORT, index="R1", choice="判定通过")
        run_until(review, lambda s: s["phase"] != "review")
        self.assertEqual(review["phase"], "intake")
        self.assertIn("验收", "；".join(review["feedback"]))


class EscalationTest(unittest.TestCase):
    def test_open_points_stop_for_human_without_changing_status(self):
        state = make_state("discussion")
        vote(state, "产品分析", ledger.LEVEL_OPPOSE, index="D1", reason="缺上限会刷分")
        vote(state, "测试审查员", ledger.LEVEL_OPPOSE, index="D1", reason="缺上限会刷分")
        run_until(state, lambda s: s["phase"] == "decision")
        self.assertEqual(state["ledger"][0]["status"], ledger.STATUS_OPEN)
        self.assertTrue(state["escalation"]["needed"])
        self.assertEqual([option["key"] for option in state["escalation"]["options"]],
                         ["merge_with_dissent", "continue_debate", "facilitator_rules"])

    def test_choice_without_dissent_note_is_rejected(self):
        state = make_state("discussion")
        vote(state, "产品分析", ledger.LEVEL_OPPOSE, index="D1", reason="缺上限会刷分")
        vote(state, "测试审查员", ledger.LEVEL_OPPOSE, index="D1", reason="缺上限会刷分")
        run_until(state, lambda s: s["phase"] == "decision")
        for answer in ("带着分歧整合", "merge_with_dissent", "授权主持人裁决"):
            with self.subTest(answer=answer):
                with self.assertRaisesRegex(ValueError, "分歧记录"):
                    requirements.advance(state, None, answer)
        self.assertEqual(state["phase"], "decision")

    def test_choice_lands_in_ledger_and_answers(self):
        state = make_state("discussion")
        vote(state, "产品分析", ledger.LEVEL_OPPOSE, index="D1", reason="缺上限会刷分")
        vote(state, "测试审查员", ledger.LEVEL_OPPOSE, index="D1", reason="缺上限会刷分")
        run_until(state, lambda s: s["phase"] == "decision")
        note = "首版接受刷分风险，写进风险清单"
        requirements.advance(state, None, "带着分歧整合：" + note)

        point = archived(state, "discussion")[0]
        self.assertEqual(point["status"], ledger.STATUS_DISSENT)
        self.assertEqual(point["escalation"]["note"], note)
        self.assertEqual(state["user_decisions"][0]["choice"], "merge_with_dissent")
        # 这条答复必须进 answers：写规格时它是「为什么这样定」的唯一凭据
        self.assertIn(note, " ".join(entry["answer"] for entry in state["answers"]))
        self.assertEqual(state["phase"], "review")

    def test_continue_debate_widens_budget_instead_of_stopping_again(self):
        """选「追加一轮」必须真的放宽预算。

        否则 round_plan 立刻以「轮次用尽」或「都问过了」再停一次，
        用户点了按钮却什么都没发生——比没有这个选项更糟。
        """
        state = make_state("discussion")
        point = state["ledger"][0]
        vote(state, "产品分析", ledger.LEVEL_OPPOSE, index="D1", reason="缺上限会刷分")
        vote(state, "测试审查员", ledger.LEVEL_OPPOSE, index="D1", reason="缺上限会刷分")
        for _ in range(ledger.EXCHANGES_PER_POINT):
            ledger.add_exchange(state["ledger"], point_index="D1", speaker="产品分析",
                                kind="challenge", content="缺上限会刷分", target="测试审查员")
        run_until(state, lambda s: s["phase"] == "decision")

        self.assertEqual(requirements._max_rounds(state), 1)
        self.assertEqual(requirements._exchange_budget(state), ledger.EXCHANGES_PER_POINT)
        requirements.advance(state, None, "continue_debate")
        self.assertEqual(state["phase"], "discussion")
        self.assertEqual(state["stage"]["name"], "exchange")
        self.assertEqual(state["extra_rounds"], 1)
        self.assertEqual(requirements._max_rounds(state), 2)
        self.assertEqual(requirements._exchange_budget(state), ledger.EXCHANGES_PER_POINT * 2)
        plan = ledger.round_plan(state["ledger"], state["voters"], round_no=state["stage"]["round"],
                                 max_rounds=requirements._max_rounds(state),
                                 exchanges_per_point=requirements._exchange_budget(state))
        self.assertFalse(plan["stop"], plan["reason"])

    def test_plain_text_answer_defaults_to_merge_with_dissent(self):
        """旧界面只给一个文本框。纯文本一律按默认项处理，不能当成裁决。

        把「用户没明确授权」记成「用户授权裁决」，会让账本出现一条
        谁都没做过的决定。
        """
        state = make_state("discussion")
        vote(state, "产品分析", ledger.LEVEL_OPPOSE, index="D1", reason="缺上限会刷分")
        vote(state, "测试审查员", ledger.LEVEL_OPPOSE, index="D1", reason="缺上限会刷分")
        run_until(state, lambda s: s["phase"] == "decision")
        requirements.advance(state, None, "先按现在的写法走，后面再说")
        self.assertEqual(archived(state, "discussion")[0]["status"], ledger.STATUS_DISSENT)
        self.assertEqual(state["user_decisions"][0]["choice"], "merge_with_dissent")

    def test_extra_round_carries_user_sentence_into_prompt(self):
        """「再吵一轮」必须把用户那句话带进下一轮的输入。

        只放宽预算、不把这句话递给专家，下一轮就会重新吵同一件旧事，
        用户等于白说一次——而这正是「想插一句」最主要的用法。
        """
        state = make_state("discussion")
        vote(state, "产品分析", ledger.LEVEL_OPPOSE, index="D1", reason="缺上限会刷分")
        vote(state, "测试审查员", ledger.LEVEL_OPPOSE, index="D1", reason="缺上限会刷分")
        for _ in range(ledger.EXCHANGES_PER_POINT):
            ledger.add_exchange(state["ledger"], point_index="D1", speaker="产品分析",
                                kind="challenge", content="缺上限会刷分", target="测试审查员")
        run_until(state, lambda s: s["phase"] == "decision")
        requirements.advance(state, None, "continue_debate：上限先按每天 200 元算")
        payload = json.dumps(requirements._context(state), ensure_ascii=False)
        self.assertIn("上限先按每天 200 元算", payload, "这句话要进下一轮的提示词")
        # 也要能读回来：前端判定「这句话说过了」靠的是 answers。
        self.assertIn("上限先按每天 200 元算", json.dumps(state["answers"], ensure_ascii=False))

    def test_choice_parser_accepts_key_label_and_free_text(self):
        plan = {"options": [{"key": "merge_with_dissent", "label": "带着分歧整合"},
                            {"key": "continue_debate", "label": "放宽预算再吵一轮"},
                            {"key": "facilitator_rules", "label": "授权主持人裁决"}]}
        self.assertEqual(requirements._parse_choice("continue_debate", plan), ("continue_debate", ""))
        self.assertEqual(requirements._parse_choice("放宽预算再吵一轮", plan), ("continue_debate", ""))
        self.assertEqual(requirements._parse_choice("facilitator_rules：按人均算", plan),
                         ("facilitator_rules", "按人均算"))
        self.assertEqual(requirements._parse_choice("带着分歧整合 先这样", plan),
                         ("merge_with_dissent", "先这样"))
        self.assertEqual(requirements._parse_choice("随便", plan), ("merge_with_dissent", "随便"))

    def test_legacy_label_still_means_continue(self):
        """改名之后旧说法仍要认。

        选项可能因为到顶而不在清单里，但用户照旧记录写下的「追加一轮讨论」
        仍是明确意图。认不出来就会被当成自由文本、悄悄落成默认的「整合」——
        把「我还想吵」记成「同意带分歧往下走」，比明确拒绝他更糟。
        """
        plan = {"options": [{"key": "merge_with_dissent", "label": "带着分歧整合"},
                            {"key": "facilitator_rules", "label": "授权主持人裁决"}]}
        self.assertEqual(requirements._parse_choice("追加一轮讨论", plan), ("continue_debate", ""))
        self.assertEqual(requirements._parse_choice("continue_debate", plan), ("continue_debate", ""))
        self.assertEqual(requirements._parse_choice("放宽预算再吵一轮：再给一次机会", plan),
                         ("continue_debate", "再给一次机会"))

    def test_continue_debate_is_refused_once_budget_is_capped(self):
        """到顶之后再选「再吵一轮」，必须报错并停在原地。

        修复前这里会无限打转：_max_rounds 封顶、游标继续往前，
        round_plan 立刻以「轮次用尽」停下，又回到同一个提问，状态一步不动。
        """
        state = make_state("discussion")
        vote(state, "产品分析", ledger.LEVEL_OPPOSE, index="D1", reason="缺上限会刷分")
        vote(state, "测试审查员", ledger.LEVEL_OPPOSE, index="D1", reason="缺上限会刷分")
        run_until(state, lambda s: s["phase"] == "decision")
        state["extra_rounds"] = 99
        self.assertEqual(requirements._max_rounds(state), ledger.MAX_DEBATE_ROUNDS_CAP)
        # 真实流程里每次 verdict 都用当时的 max_rounds 重算计划，这里照做一遍：
        # 到顶的那一次，面板上已经不该再有「再吵一轮」。
        fresh = ledger.escalation(
            state["ledger_report"],
            rounds_used=requirements._rounds_used(state),
            max_rounds=requirements._max_rounds(state),
        )
        self.assertFalse(fresh["continue_available"])

        with self.assertRaises(ValueError) as ctx:
            requirements.advance(state, None, "continue_debate")
        self.assertIn("上限", str(ctx.exception))
        self.assertEqual(state["phase"], "decision", "被拒绝后仍停在决策点，不能悄悄往下走")
        self.assertEqual(state["ledger"][0]["status"], ledger.STATUS_OPEN, "被拒绝时不能动状态")

    def test_escalation_plan_drops_continue_at_cap(self):
        state = make_state("discussion")
        state["extra_rounds"] = 99
        report = ledger.build_ledger(state["ledger"], voters=state["voters"])
        plan = ledger.escalation(
            report,
            rounds_used=requirements._rounds_used(state),
            max_rounds=requirements._max_rounds(state),
        )
        self.assertEqual([option["key"] for option in plan["options"]],
                         ["merge_with_dissent", "facilitator_rules"])


class ViewTest(unittest.TestCase):
    def test_issues_view_follows_ledger(self):
        """界面视图必须跟着账本走，否则会出现「账本已了结、界面还挂着」。"""
        state = make_state("discussion")
        ledger.add_exchange(state["ledger"], point_index="D1", speaker="产品分析",
                            kind="challenge", content="缺上限会刷分", target="测试审查员")
        vote(state, "产品分析", ledger.LEVEL_SUPPORT, index="D1", choice="限制")
        vote(state, "测试审查员", ledger.LEVEL_SUPPORT, index="D1", choice="限制")
        requirements.advance(state, None)          # settle
        requirements.advance(state, None)          # exchange → verdict
        requirements.advance(state, None)          # verdict → 写规格 + 审查议程

        archived = [item for item in state["history"] if item["phase"] == "discussion"][0]
        self.assertEqual(archived["outcome"], ledger.STATUS_AGREED)
        self.assertEqual(archived["summary"], "采纳：限制")
        self.assertEqual(archived["messages"][0]["role"], "产品分析")
        self.assertIn("质疑", archived["messages"][0]["text"])
        self.assertIn("→ 测试审查员", archived["messages"][0]["text"])

    def test_rejection_clears_previous_ledger(self):
        """退回后账本要清空：上一轮的点混进下一轮，会把已定的结论重新表决一遍。"""
        review = make_state("review", draft=SPEC_WITHOUT_ACCEPTANCE)
        vote(review, "产品分析", ledger.LEVEL_SUPPORT, index="R1", choice="判定通过")
        vote(review, "测试审查员", ledger.LEVEL_SUPPORT, index="R1", choice="判定通过")
        run_until(review, lambda s: s["phase"] != "review")
        self.assertEqual(review["phase"], "intake")
        self.assertEqual(review["ledger"], [])
        self.assertEqual(review["issues"], [])
        self.assertEqual(review["debate_rounds"], [])
        self.assertEqual(review["extra_rounds"], 0)
        self.assertEqual(len(review["history"]), 1)


class PromptScopeTest(unittest.TestCase):
    def test_draft_context_carries_exchange_details_but_discussion_does_not(self):
        """写规格要看到交锋里的具体口径，讨论时不要。

        这条分叉是踩出来的：只给「采纳：限制」这种摘要，写出来的规格停在
        「依据 ISBN 自动带出书名」，审查员要求补数据源和降级路径——而那些方案
        在交锋里已经谈定了，只是没传下去，于是审查永远退不完。
        反过来，讨论时把几十条交锋塞进提示词，主持人只会复述，不会判断。
        """
        state = make_state("discussion")
        ledger.add_exchange(state["ledger"], point_index="D1", speaker="技术审查员",
                            kind="respond", content="本地书目库优先，未命中调第三方 API 并缓存 7 天",
                            target="产品分析")
        self.assertIn("缓存 7 天", json.dumps(requirements._draft_context(state), ensure_ascii=False))
        self.assertNotIn("缓存 7 天", json.dumps(requirements._context(state), ensure_ascii=False))

    def test_review_does_not_open_debate(self):
        """审查不开交锋：被审的文档是冻结的。

        吵赢了也改不了文档，只会把「反对」吵成「支持」——那等于让门禁被说服通过。
        """
        review = make_state("review", draft=SPEC)
        vote(review, "产品分析", ledger.LEVEL_SUPPORT, index="R1", choice="判定通过")
        vote(review, "测试审查员", ledger.LEVEL_SUPPORT, index="R1", choice="判定通过")
        run_until(review, lambda s: s["phase"] != "review")
        self.assertEqual(review["phase"], "approved")
        self.assertEqual(review["debate_rounds"], [])

    def test_same_question_is_not_asked_twice(self):
        """同一个问题问第二遍只是耗用户耐心，不产生信息。

        提示词里写了"不要重复提问"，但那是请求不是保证；这里用确定性判据兜住。
        """
        state = requirements.start(IDEA)
        state["answers"] = [{"question": "单校区的具体范围是哪一所学校？", "answer": "某大学单一校区"}]
        class Client:
            @staticmethod
            def chat_json(system, context):
                if "变成可逐点表决" in system:
                    return {"points": [{"title": "范围", "question": "首版范围", "options": ["单校区", "多校区"],
                                        "roles": ["产品分析", "验收审查员"]}]}
                return {"question": "单校区的具体范围是哪一所学校?"}   # 换个标点问同一件事

        client = Client()
        requirements.advance(state, client)
        self.assertEqual(state["phase"], "discussion")
        self.assertEqual(len(state["answers"]), 1)


class ExchangeRoundTest(unittest.TestCase):
    """交锋轮次要落到论据上。

    这是界面「每一轮一张卡」的唯一数据依据。轮次不记，前端只能按追加顺序平铺，
    多轮讨论就又糊成一整段——所以这条不是展示细节，是数据契约。
    """

    class Client:
        @staticmethod
        def chat_json(system, context):
            ctx = json.loads(context)
            return {"exchanges": [{
                "index": ctx["points"][0]["index"], "speaker": VOTERS[0], "target": VOTERS[1],
                "kind": "challenge", "content": f"第 {ctx['round']} 轮提出的问题",
            }]}

    def test_exchange_carries_the_round_it_was_produced_in(self):
        state = make_state("discussion")
        requirements._run_exchange(state, self.Client(), state["ledger"], 2)
        self.assertEqual(state["ledger"][0]["exchanges"][0]["round"], 2)
        self.assertEqual(state["debate_rounds"][-1], {"round": 2, "exchanges": 1})

    def test_offline_round_writes_no_fake_exchange(self):
        """离线模式没有可交锋的对象：如实返回 0，不编一条"第 1 轮"的论据。"""
        state = make_state("discussion")
        self.assertEqual(requirements._run_exchange(state, None, state["ledger"], 1), 0)
        self.assertEqual(state["ledger"][0].get("exchanges"), [])


class PointSummaryTest(unittest.TestCase):
    """未了结的一句话结论：缺票和弃权必须分开写。

    这句摘要会原样进退回意见。写成「有人未表态」的话，用户会去追问一个
    明明已经答过、只是选择了弃权的人，而真正没投的那票反而没人管。
    """

    def test_abstain_is_not_reported_as_missing_vote(self):
        point = make_point("R1", status="open")
        point["stances"] = {
            "产品分析": {"level": ledger.LEVEL_SUPPORT, "reason": "", "choice": "判定通过"},
            "测试审查员": {"level": ledger.LEVEL_ABSTAIN, "reason": "不在我的视角", "choice": ""},
        }
        text = requirements._point_summary(point, VOTERS)
        self.assertIn("弃权：测试审查员", text)
        self.assertNotIn("缺票", text)

    def test_missing_vote_names_who_did_not_vote(self):
        point = make_point("R1", status="open")
        point["stances"] = {
            "产品分析": {"level": ledger.LEVEL_SUPPORT, "reason": "", "choice": "判定通过"},
        }
        text = requirements._point_summary(point, VOTERS)
        self.assertIn("缺票：测试审查员", text)
        self.assertNotIn("弃权", text)


if __name__ == "__main__":
    unittest.main()
