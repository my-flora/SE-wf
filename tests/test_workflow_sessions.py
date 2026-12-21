import io
import json
import os
import tempfile
import unittest
import zipfile
import shutil
import urllib.error
from pathlib import Path
from unittest.mock import Mock, patch

import app
import delivery_workflow as delivery
import local_workspace
import product_checks
import requirements_workflow as requirements
from config import LLMConfig, OrchestrateConfig
from llm import DeepSeekClient, IncompleteModelOutput, LLMPaymentRequired, LLMTimeout
from pipeline import Pipeline
from spec_parser import parse_spec


IDEA = "计数器\n目标：让用户记录次数\n功能：增加一次\n验收：增加后返回最新次数"
SPEC = """# 需求规格说明书 · 计数器
## 1 引言
### 1.1 目的
定义计数器首版的功能与验收边界，供研发与测试对照。
### 1.2 范围
本期只做单用户手动计数与次数展示，不做多设备同步。
### 1.3 术语与缩写
计数器：记录累加次数的单页工具。
## 2 总体描述
### 2.1 产品目标
让用户记录次数
### 2.2 目标用户与场景
目标用户：需要随手计数的个人用户。
典型场景：每次完成后点一次增加并看到最新次数。
### 2.3 假设与依赖
假设：单用户本机使用；依赖：浏览器本地存储（待确认）。
## 3 功能需求
### 3.1 计数器
- 增加一次
## 4 非功能需求
本期不涉及额外非功能指标：按验收标准核对（待确认）。
## 5 接口需求
本期不涉及外部接口需求：全部功能本地完成（待确认）。
## 6 数据需求
本期不涉及额外数据需求：计数值本地保存（待确认）。
## 7 其他需求
### 7.1 约束
本期不涉及额外约束：仅浏览器端运行（待确认）。
### 7.2 其他
本期不涉及其他需求（待确认）。
## 8 验收标准
- 增加后返回最新次数
## 9 附录
### 9.1 待确认问题
- 是否需要重置计数功能？
### 9.2 需求来源与原话
- R-001：增加一次
"""

# 故意缺「验收条件」：审查阶段的确定性判据必须拦住它，哪怕审查员全票支持。
SPEC_WITHOUT_ACCEPTANCE = """# 需求规格说明书 · 计数器
## 1 引言
### 1.1 目的
（待补充）
### 1.2 范围
（待补充）
### 1.3 术语与缩写
（待补充）
## 2 总体描述
### 2.1 产品目标
让用户记录次数
### 2.2 目标用户与场景
（待补充）
### 2.3 假设与依赖
（待补充）
## 3 功能需求
### 3.1 计数器
- 增加一次
## 4 非功能需求
（待补充）
## 5 接口需求
（待补充）
## 6 数据需求
（待补充）
## 7 其他需求
### 7.1 约束
（待补充）
### 7.2 其他
（待补充）
## 8 验收标准
## 9 附录
### 9.1 待确认问题
（待补充）
### 9.2 需求来源与原话
"""


class Client:
    def __init__(self, respond):
        self.respond = respond

    def chat_json(self, system, context):
        return self.respond(system, json.loads(context))


class LedgerClient:
    """按决策点账本协议应答的假模型：议程 → 表态 → 交锋 → 写规格。

    讨论里「是否反对」按 cycle 与 phase 决定，这样同一份客户端能跑完
    「第一轮吵不出结果 → 人工选带分歧整合 → 审查退回 → 第二轮通过」整条路径。
    """

    def __init__(self, *, oppose_discussion_cycle=(), draft_by_cycle=None, clarify=""):
        self.oppose_discussion_cycle = set(oppose_discussion_cycle)
        self.draft_by_cycle = draft_by_cycle or {}
        self.clarify = clarify
        self.prompts = []

    def chat_json(self, system, context):
        return self._respond(system, json.loads(context))

    def _respond(self, system, context):
        self.prompts.append(system)
        if "判断是否具备" in system:
            asked = any(a["question"] == self.clarify for a in context["answers"]) if self.clarify else True
            return {"question": "" if asked else self.clarify}
        # 按「变成可逐点表决的…」区分议程：光靠「决策点清单」会撞车——
        # 表态提示词里也写着"完整的决策点清单"。
        if "变成可逐点表决" in system:
            review = "审查点清单" in system
            return {"points": [
                {"title": "覆盖范围与一致性" if review else "计数上限",
                 "question": "要不要限制次数", "options": ["限制", "不限制"],
                 "roles": ["产品分析", "测试审查员"]},
                {"title": "验收条件" if review else "验收口径",
                 "question": "怎样算完成", "options": ["可判定", "不可判定"],
                 "roles": ["产品分析", "测试审查员"]},
            ]}
        if "重新表态" in system:
            return {"stances": [self._stance(p, context) for p in context["points"]]}
        if "独立表态" in system:
            return {"stances": [self._stance(p, context) for p in context["points"]]}
        # 用「负责组织一轮」而不是「交锋」：写规格的提示词里也会提到交锋，
        # 按词命中会把写规格的调用分派成交锋。
        if "负责组织一轮" in system:
            return {"exchanges": [{
                "index": context["points"][0]["index"], "speaker": "产品分析", "target": "测试审查员",
                "kind": "challenge", "content": "缺上限会导致刷分，验收也无法判定",
            }]}
        if "写规格" in system:
            return {"markdown": self.draft_by_cycle.get(context["cycle"], SPEC)}
        raise AssertionError(system)

    def _stance(self, point, context):
        oppose = context["cycle"] in self.oppose_discussion_cycle and context["phase"] == "discussion"
        return {
            "index": point["index"],
            "level": 5 if oppose else 1,
            "reason": "缺上限会刷分" if oppose else "按已提供内容可推进",
            "choice": "不限制" if oppose else "限制",
            "because": "",
        }


def drive(state, client, until, *, steps=80, clarification="计数上限为 50",
          decision="带着分歧整合：首版接受刷分风险，写进风险清单"):
    """推进到 until 成立为止。

    不写死步数：一步 = 一个角色表态 / 一轮交锋 / 一次收尾，属于实现细节。
    把它写成常量，每次调整讨论粒度都要连带改一堆数字，而这些数字不表达任何意图。
    """
    for _ in range(steps):
        if until(state):
            return state
        phase = state["phase"]
        if phase == "clarification":
            requirements.advance(state, client, clarification)
        elif phase == "decision":
            requirements.advance(state, client, decision)
        else:
            requirements.advance(state, client)
    raise AssertionError(f"没推进到终态，停在 {state['phase']}/{state['stage'].get('name')}")


class RequirementsTest(unittest.TestCase):
    def test_unrecognized_stance_counts_as_missing_vote(self):
        """认不出的表态不能算赞成票。

        改造前的等价风险是「主持人点名失败」；现在没有点名，风险变成
        「模型给了个读不懂的 level」。两种都必须落到同一件事上：
        缺票 → 点不了结 → 交人工，而不是被当成默认同意。
        """
        state = requirements.start(IDEA, max_rounds=1)
        state.update(phase="discussion", voters=["产品分析", "测试审查员"], stage={"name": "stance", "round": 1, "cursor": 0})
        state["ledger"] = [{
            "index": "D1", "id": "discussion-1-1", "title": "计数上限", "question": "要不要限制",
            "options": ["限制", "不限制"], "roles": ["产品分析", "测试审查员"], "status": "open",
            "stances": {}, "exchanges": [], "changes": [], "round": 0, "messages": [], "outcome": "",
        }]
        state["issues"] = list(state["ledger"])
        client = Client(lambda system, context: {"stances": [{"index": "D1", "level": "嗯，还行吧"}]})
        drive(state, client, lambda s: s["phase"] == "decision")
        self.assertEqual(state["ledger"][0]["status"], "open")
        self.assertEqual(state["ledger"][0]["stances"], {})
        self.assertTrue(state["escalation"]["needed"])
        self.assertIn("D1", [item["index"] for item in state["escalation"]["points"]])

    def test_offline_questions_before_discussion(self):
        state = requirements.start("我想做计数器")
        requirements.advance(state)
        self.assertEqual(state["phase"], "clarification")
        self.assertFalse(state["ledger"])
        requirements.advance(state, answer=IDEA)
        drive(state, None, lambda s: s["phase"] == "approved")
        self.assertEqual(len(state["spec_version"]), 64)
        # 离线也要走完账本：讨论 2 点 + 审查 2 点都留在历史里，且全部了结
        self.assertEqual([(h["index"], h["phase"], h["outcome"]) for h in state["history"]],
                         [("D1", "discussion", "agreed"), ("D2", "discussion", "agreed"),
                          ("R1", "review", "agreed"), ("R2", "review", "agreed")])

    def test_user_decision_resume_spec_rejection_and_second_review(self):
        """吵不出结果 → 人工三选一 → 审查退回 → 补需求 → 第二轮通过。

        这条路径里有两处是这次改造的重点，都必须留下痕迹：
        1) 讨论收不住时不能静默通过，必须停在 decision 等人工选；
        2) 审查员全票支持也不能让缺验收条件的规格过关（确定性判据独立生效）。
        """
        client = LedgerClient(
            oppose_discussion_cycle=(1,),
            draft_by_cycle={1: SPEC_WITHOUT_ACCEPTANCE, 2: SPEC},
            clarify="请明确计数上限",
        )
        state = requirements.start(IDEA, max_rounds=1)
        drive(state, client, lambda s: s["phase"] == "decision")
        self.assertEqual(state["escalation"]["needed"], True)
        self.assertEqual(state["escalation"]["default"], "merge_with_dissent")
        self.assertEqual(len(state["escalation"]["options"]), 3)

        drive(state, client, lambda s: s["phase"] in ("intake", "clarification"))
        self.assertEqual(state["cycle"], 2)
        self.assertIn("验收", "；".join(state["feedback"]))
        # 分歧记录必须原样留在历史里：这是「带着分歧整合」唯一的凭据
        dissent = [h for h in state["history"] if h.get("status") == "dissent"]
        self.assertEqual(len(dissent), 2)
        self.assertIn("刷分风险", dissent[0]["escalation"]["note"])

        drive(state, client, lambda s: s["phase"] == "approved")
        self.assertEqual(len(state["spec_version"]), 64)
        self.assertEqual(state["user_decisions"][0]["choice"], "merge_with_dissent")
        phases = [h["phase"] for h in state["history"]]
        self.assertEqual(phases.count("discussion"), 4)
        self.assertEqual(phases.count("review"), 4)


def drive_session(session, steps=60):
    """把会话推进到终态（approved / 有 publication / 需要用户答复）。

    步数不写死：一个角色表态也是一步，写死之后每次调整讨论粒度都要改数字。
    """
    for _ in range(steps):
        phase = session["state"].get("phase")
        if session.get("publication") or phase in ("approved", "clarification", "decision"):
            return session
        payload = {"id": session["id"], "revision": session["revision"]}
        if phase == "proposal_pick":
            # 方案必须有人选：空答复会被拒，所以这里显式挑第一个。
            props = (session["state"].get("debate") or {}).get("proposals") or []
            if not props:
                return session
            payload["answer"] = props[0].get("name") or ""
        session = app._workflow_session(payload)
    raise AssertionError(f"会话没推进到终态，停在 {session['state'].get('phase')}")


def delivery_result():
    spec = parse_spec(SPEC).to_dict()
    first = spec["requirements"][0]
    task = {"task_id": "T-01", "title": "计数", "description": "累计次数", "module": "计数器", "kind": "backend",
            "suggested_role": "backend", "deliverable": "Python 模块和测试", "estimate_days": 1, "status": "ready",
            "acceptance_criteria": ["增加一次"], "depends_on": [],
            "source_refs": [{"req_id": first["req_id"], "section": "", "line": 0, "quote": first["text"]}]}
    return {"spec": spec, "tasks": [task],
            "plan": {"plan_id": "P1", "version": 1, "batches": [{"batch_index": 1, "task_ids": ["T-01"]}], "blocked": []}}


class DeliveryTest(unittest.TestCase):
    def test_unit_test_evidence_inherits_browser_channel_and_executable_path(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"WORKFLOW_BROWSER_CHANNEL": "msedge"}):
            root = Path(tmp)
            tests = root / "tests"
            tests.mkdir()
            (tests / "test_environment.py").write_text(
                "import os\nfrom pathlib import Path\nimport unittest\n"
                "class EnvironmentTest(unittest.TestCase):\n"
                "    def test_environment(self):\n"
                "        self.assertTrue(os.environ['PATH'])\n"
                "        self.assertEqual(os.environ['WORKFLOW_BROWSER_CHANNEL'], 'msedge')\n"
                "        self.assertEqual(os.environ['TEMP'], os.environ['TMPDIR'])\n"
                "        Path(os.environ['TEMP'], 'probe').touch()\n",
                encoding="utf-8",
            )
            result = delivery._run_unit_tests(root, {"tests/test_environment.py": []})
        self.assertTrue(result["ok"], result["detail"])
        self.assertEqual(result["passed"], ["test_environment.EnvironmentTest.test_environment"])

    def test_syntax_check_reads_utf8_without_executing_python(self):
        valid = '名称 = "你好 🚀"\nraise RuntimeError("不应执行")\n'
        self.assertTrue(delivery._shell("syntax", valid, ".py")["ok"])
        invalid = delivery._shell("syntax", '名称 = "你好 🚀"\nreturn 1\n', ".py")
        self.assertFalse(invalid["ok"])
        self.assertIn("SyntaxError", invalid["detail"])
        self.assertTrue(delivery._shell("syntax", '{"名称": "你好 🚀"}', ".json")["ok"])
        self.assertFalse(delivery._shell("syntax", '{"名称": }', ".json")["ok"])

    def test_encoding_failure_can_repeat_review_without_executing_tasks(self):
        state = delivery.start(SPEC, delivery_result(), allow_tests=True)
        state.update(status="waiting", cycle=15, batch=1, done=["T-01"], question="请补充处理意见",
                     files={"counter.py": ["T-01"]})
        state["plan"]["version"] = 17
        encoder_error = ('File "Lib/ast.py", line 52, in parse\n'
                         "UnicodeEncodeError: 'utf-8' codec can't encode character: surrogates not allowed")
        old_review = {"cycle": 15, "issues": [delivery._issue(encoder_error, ["T-01"], "counter.py")],
                      "evidence": [{"path": "counter.py", "kind": "syntax", "ok": False, "detail": encoder_error}]}
        state["history"].append(old_review)
        state["issues"] = old_review["issues"]
        view = app._session_view({"kind": "delivery", "state": state})["state"]
        self.assertTrue(view["can_retry_review"])
        self.assertIn("编码错误", view["question"])

        with tempfile.TemporaryDirectory() as tmp, patch.object(delivery, "_worker") as worker:
            root = Path(tmp)
            (root / "counter.py").write_text('名称 = "你好 🚀"\n', encoding="utf-8")
            delivery.advance(state, root, Pipeline(), OrchestrateConfig())
            self.assertEqual(state["status"], "review")
            self.assertEqual(state["issues"], [])
            self.assertEqual((state["cycle"], state["plan"]["version"], state["done"]), (15, 17, ["T-01"]))
            self.assertTrue(old_review["superseded"])

            client = Client(lambda *_: {"issues": [], "approved": True})
            delivery.advance(state, root, Pipeline(), OrchestrateConfig(), client)
            worker.assert_not_called()
        syntax = next(e for e in state["history"][-1]["evidence"] if e["kind"] == "syntax")
        self.assertTrue(syntax["ok"])
        self.assertFalse(delivery.review_retry_reason(state))

    def test_playwright_temp_permission_failure_can_repeat_review(self):
        state = delivery.start(SPEC, delivery_result(), allow_tests=True)
        state.update(status="waiting", batch=1, done=["T-01"])
        evidence = product_checks.evidence("browser", "browser", False,
                                           "BrowserType.launch: EPERM: mkdtemp 'playwright-artifacts-XXXXXX'")
        state["history"].append({"cycle": 1, "issues": [], "evidence": [evidence]})
        self.assertTrue(app._session_view({"kind": "delivery", "state": state})["state"]["can_retry_review"])
        delivery.advance(state, Path("."), Pipeline(), OrchestrateConfig())
        self.assertEqual(state["status"], "review")
        self.assertEqual(state["done"], ["T-01"])
        self.assertEqual(state["history"][-1]["superseded_reason"], "浏览器临时目录权限错误")

    def test_legacy_test_reference_retries_review_and_requires_same_file_and_unique_method(self):
        state = delivery.start(SPEC, delivery_result(), allow_tests=True)
        state.update(status="waiting", cycle=15, done=["T-01"])
        path = "tests/test_counter.py"
        full_id = "test_counter.CounterTest.test_increment"
        check = {"method": "unit_test", "path": path, "expected": "test_increment", "task_id": "T-01"}
        state["checks"]["T-01-AC1"] = [check]
        units = {"kind": "unit_tests", "ok": True, "passed": [full_id, "test_other.Test.test_increment"]}
        state["history"].append({"cycle": 15, "issues": [],
                                 "evidence": [units, {"kind": "acceptance", "criterion": "T-01-AC1",
                                                      "path": path, "ok": False}]})
        root = Path(".")
        self.assertTrue(app._session_view({"kind": "delivery", "state": state})["state"]["can_retry_review"])
        delivery.advance(state, root, Pipeline(), OrchestrateConfig())
        self.assertEqual((state["status"], state["cycle"], state["done"]), ("review", 15, ["T-01"]))
        self.assertEqual(delivery._verify_check(root, check, units), full_id)
        for invalid in ({**check, "expected": "test_counter"},
                        {**check, "expected": "test_other.Test.test_increment"}):
            with self.assertRaises(AssertionError):
                delivery._verify_check(root, invalid, units)
        ambiguous = {**units, "collected": [*units["passed"], "test_counter.OtherTest.test_increment"]}
        with self.assertRaises(AssertionError):
            delivery._verify_check(root, check, ambiguous)

    def test_new_acceptance_registration_rejects_wrong_test_and_command_references(self):
        state = delivery.start(SPEC, delivery_result())
        task = state["tasks"][0]
        check = {"id": "T-01-AC1", "path": "tests/test_counter.py"}
        for fields in (
            {"check": "unit_test", "expected": "test_increment"},
            {"check": "unit_test", "expected": "test_other.OtherTest.test_increment"},
            {"check": "project_command", "expected": "smoke"},
            {"check": "project_command", "expected": "python smoke.py", "path": "workflow-checks.json"},
        ):
            with self.subTest(fields=fields), self.assertRaises(delivery.InvalidAcceptanceCheck):
                delivery._worker_checks(state, task, Path("."), [{**check, **fields}])

    def test_product_worker_must_register_existing_test_for_own_criterion(self):
        state = delivery.start(SPEC, delivery_result(), require_product_checks=True)
        path = "tests/test_counter.py"
        source = "import unittest\nclass CounterTest(unittest.TestCase):\n    def test_increment(self):\n        pass\n"
        check = {"id": "T-01-AC1", "path": path, "check": "unit_test",
                 "expected": "test_counter.CounterTest.test_increment"}

        def response(_, context):
            step = context["actions_used"]
            if step == 0:
                return {"action": "write", "path": path, "content": source}
            if step == 1:
                return {"action": "finish"}
            if step == 2:
                self.assertIn("补齐本任务的验收登记", context["previous_check_error"])
                return {"action": "finish", "checks": [{**check, "expected": "test_counter.CounterTest.test_missing"}]}
            self.assertIn("test_counter.CounterTest.test_increment", context["previous_check_error"])
            return {"action": "finish", "checks": [check]}

        with tempfile.TemporaryDirectory() as tmp:
            delivery.advance(state, Path(tmp), Pipeline(), OrchestrateConfig(), Client(response))
        self.assertEqual(state["done"], ["T-01"])
        self.assertEqual(state["checks"]["T-01-AC1"][0]["expected"], check["expected"])

    def test_existing_product_resumes_evidence_repair_before_independent_review(self):
        state = delivery.start(SPEC, delivery_result(), allow_tests=True, require_product_checks=True)
        state.update(status="waiting", done=["T-01"], files={"tests/test_counter.py": ["T-01"]})
        issue = delivery._issue("缺少可运行的逐项验收证据", ["T-01"], criterion="T-01-AC1")
        evidence = [{"kind": "unit_tests", "ok": True, "passed": ["test_counter.CounterTest.test_increment"]}]
        state["history"].append({"cycle": 1, "issues": [issue], "evidence": evidence})
        self.assertTrue(app._session_view({"kind": "delivery", "state": state})["state"]["can_resume_acceptance_review"])

        def response(prompt, context):
            self.assertIn("验收证据登记 Agent", prompt)
            self.assertEqual(context["candidates"][0]["expected"], evidence[0]["passed"][0])
            return {"mappings": {"T-01-AC1": [1]}}

        checkpoint = {"cycle": 1, "plan_version": 1, "issues": [{**issue, "reason": "acceptance_registration"}],
                      "evidence": evidence, "pending": [], "completed": 0}
        with patch.object(delivery, "_review_checkpoint", return_value=checkpoint), patch.object(delivery, "_worker") as worker:
            for expected in ("acceptance", "review", "repair"):
                delivery.advance(state, Path("."), Pipeline(), OrchestrateConfig(), Client(response))
                self.assertEqual(state["status"], expected)
            worker.assert_not_called()
        self.assertEqual(state["done"], ["T-01"])
        self.assertEqual(state["checks"]["T-01-AC1"][0]["expected"], evidence[0]["passed"][0])
        self.assertTrue(state["history"][0]["superseded"])

    def test_unmatched_acceptance_evidence_pauses_for_user_instead_of_looping_to_repair(self):
        state = delivery.start(SPEC, delivery_result(), allow_tests=True, require_product_checks=True)
        state.update(status="acceptance", done=["T-01"], files={"counter.py": ["T-01"]},
                     acceptance_repair={"pending": ["T-01-AC1"], "evidence": []})

        with patch.object(delivery, "_ask_with_timeout_retry", return_value={"mappings": {}}):
            delivery._repair_acceptance(state, Client(lambda *_: {}), Path("."))
        self.assertEqual(state["status"], "waiting")
        self.assertIn("没有可直接匹配的证据", state["question"])
        self.assertEqual(state["acceptance_repair"]["pending"], ["T-01-AC1"])
        self.assertEqual(state["issues"][0]["criterion"], "T-01-AC1")
        self.assertFalse(delivery.can_resume_acceptance_review(state))

        delivery.advance(state, Path("."), Pipeline(), OrchestrateConfig(), Client(lambda *_: {}),
                         answer="请为该条件补充验证")
        self.assertEqual(state["status"], "repair")
        self.assertNotIn("acceptance_repair", state)

    def test_finished_acceptance_pass_can_be_retried_from_existing_waiting_session(self):
        state = delivery.start(SPEC, delivery_result(), allow_tests=True, require_product_checks=True)
        state.update(status="waiting", done=["T-01"], acceptance_repaired_cycle=1)
        issue = delivery._issue("缺少可运行的逐项验收证据", ["T-01"], criterion="T-01-AC1")
        state["history"].append({"cycle": 1, "issues": [issue], "evidence": []})
        self.assertTrue(delivery.can_resume_acceptance_review(state))
        delivery.advance(state, Path("."), Pipeline(), OrchestrateConfig())
        self.assertEqual(state["status"], "acceptance")
        self.assertEqual(state["acceptance_repair"]["pending"], ["T-01-AC1"])
        self.assertNotIn("acceptance_repaired_cycle", state)

    def test_ui_keeps_resume_action_when_saved_acceptance_evidence_is_private(self):
        state = delivery.start(SPEC, delivery_result(), allow_tests=True, require_product_checks=True)
        state.update(status="waiting", done=["T-01"], acceptance_repair={
            "pending": ["T-01-AC1"], "evidence": [],
        })
        state["history"].append({"cycle": 1, "issues": [], "evidence": [], "superseded": True})
        view = app._session_view({"kind": "delivery", "state": state})["state"]
        self.assertTrue(view["can_resume_acceptance_review"])
        self.assertEqual(view["acceptance_remaining"], 1)
        self.assertNotIn("acceptance_repair", view)

    def test_acceptance_repair_registers_a_file_check_only_when_it_matches_source(self):
        state = delivery.start(SPEC, delivery_result(), allow_tests=True, require_product_checks=True)
        state.update(status="acceptance", done=["T-01"], files={"docs/api-contract.md": ["T-01"]},
                     acceptance_repair={"pending": ["T-01-AC1"], "evidence": []})
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docs").mkdir()
            (root / "docs/api-contract.md").write_text("# API\nGET /api/todos\n", encoding="utf-8")

            def response(_, role, prompt, context):
                self.assertEqual(context["file_sources"][0]["path"], "docs/api-contract.md")
                return {"mappings": {"T-01-AC1": [
                    {"method": "contains", "path": "docs/api-contract.md", "expected": "GET /api/todos"}
                ]}}

            with patch.object(delivery, "_ask_with_timeout_retry", side_effect=response):
                delivery._repair_acceptance(state, Client(lambda *_: {}), root)
        self.assertEqual(state["status"], "review")
        self.assertEqual(state["checks"]["T-01-AC1"][0]["method"], "contains")

    def test_acceptance_repair_reuses_passed_product_commands_for_command_criteria(self):
        state = delivery.start(SPEC, delivery_result(), allow_tests=True, require_product_checks=True)
        state.update(
            status="acceptance",
            done=["T-01"],
            criteria=[
                {"id": "T-01-AC1", "task_id": "T-01",
                 "text": "python -m unittest tests.test_db_init 全部通过", "source_refs": []},
                {"id": "T-01-AC2", "task_id": "T-01",
                 "text": "server.py 通过 py_compile 语法检查", "source_refs": []},
            ],
            files={"workflow-checks.json": ["T-16"], "server.py": ["T-04"]},
            checks={
                "T-01-AC1": [{"method": "project_command", "path": "tests/test_db_init.py",
                              "expected": "unit", "task_id": "T-01"}],
                "T-01-AC2": [{"method": "project_command", "path": "server.py",
                              "expected": "syntax", "task_id": "T-01"}],
            },
            acceptance_repair={"pending": ["T-01-AC1", "T-01-AC2"], "evidence": [
                {"kind": "unit_tests", "ok": True, "passed": []},
                {"kind": "project_command", "command_id": "unit", "command_kind": "unit", "ok": True},
                {"kind": "syntax", "path": "server.py", "ok": True},
                {"kind": "acceptance", "criterion": "T-01-AC1", "path": "tests/test_db_init.py",
                 "method": "project_command", "expected": "unit", "ok": False},
                {"kind": "acceptance", "criterion": "T-01-AC2", "path": "server.py",
                 "method": "project_command", "expected": "syntax", "ok": False},
            ]},
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "workflow-checks.json").write_text('{"commands": []}', encoding="utf-8")
            (root / "server.py").write_text("print('valid')\n", encoding="utf-8")

            with patch.object(delivery, "_ask_with_timeout_retry",
                              side_effect=AssertionError("明确的命令和语法证据应由平台直接登记")) as repair_agent:
                delivery._repair_acceptance(state, Client(lambda *_: {}), root)

        repair_agent.assert_not_called()
        self.assertEqual(state["status"], "review", state.get("issues"))
        self.assertEqual(state["checks"]["T-01-AC1"][0]["path"], "workflow-checks.json")
        self.assertEqual(state["checks"]["T-01-AC2"][0]["method"], "syntax")

    def test_product_command_candidate_does_not_replace_behavioral_acceptance(self):
        command = {"method": "project_command", "path": "workflow-checks.json",
                   "expected": "unit", "command_kind": "unit"}
        behavioral = {"id": "T-01-AC1", "task_id": "T-01", "text": "POST /api/todos returns 201"}
        self.assertFalse(delivery._acceptance_candidate_matches_criterion(command, behavioral))

    def test_acceptance_repair_resolves_all_deterministic_evidence_without_model_batches(self):
        state = delivery.start(SPEC, delivery_result(), allow_tests=True, require_product_checks=True)
        criteria = [
            {"id": f"T-01-AC{index}", "task_id": "T-01",
             "text": "python -m unittest tests.test_db_init 全部通过", "source_refs": []}
            for index in range(1, delivery.ACCEPTANCE_REPAIR_BATCH + 3)
        ]
        pending = [item["id"] for item in criteria]
        state.update(
            status="acceptance",
            done=["T-01"],
            criteria=criteria,
            files={"workflow-checks.json": ["T-16"]},
            checks={},
            acceptance_repair={"pending": pending, "evidence": [
                {"kind": "unit_tests", "ok": True, "passed": []},
                {"kind": "project_command", "command_id": "unit", "command_kind": "unit", "ok": True},
            ]},
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "workflow-checks.json").write_text('{"commands": []}', encoding="utf-8")
            with patch.object(delivery, "_ask_with_timeout_retry",
                              side_effect=AssertionError("已通过的命令证据不应分批交给模型登记")) as repair_agent:
                delivery._repair_acceptance(state, Client(lambda *_: {}), root)

        repair_agent.assert_not_called()
        self.assertEqual(state["status"], "review")
        self.assertNotIn("acceptance_repair", state)
        self.assertEqual(len(state["checks"]), len(pending))

    def test_acceptance_repair_rejects_file_fragments_that_are_not_present(self):
        state = delivery.start(SPEC, delivery_result(), allow_tests=True, require_product_checks=True)
        state.update(status="acceptance", done=["T-01"], files={"docs/api-contract.md": ["T-01"]},
                     acceptance_repair={"pending": ["T-01-AC1"], "evidence": []})
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docs").mkdir()
            (root / "docs/api-contract.md").write_text("# API\n", encoding="utf-8")

            def response(*_):
                return {"mappings": {"T-01-AC1": [
                    {"method": "contains", "path": "docs/api-contract.md", "expected": "GET /api/todos"}
                ]}}

            with patch.object(delivery, "_ask_with_timeout_retry", side_effect=response):
                delivery._repair_acceptance(state, Client(lambda *_: {}), root)
        self.assertEqual(state["status"], "waiting")
        self.assertNotIn("T-01-AC1", state["checks"])
        self.assertTrue(state["acceptance_retry_blocked"])

    def test_syntax_acceptance_references_require_a_successful_syntax_record(self):
        check = {"method": "syntax", "path": "server.py", "expected": "syntax"}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "server.py").write_text("print('ok')\n", encoding="utf-8")
            with self.assertRaises(AssertionError):
                delivery._verify_check(root, check, {"syntax": []})
            self.assertIsNone(delivery._verify_check(
                root, check, {"syntax": [{"path": "server.py", "ok": True}]}
            ))

    def test_bulk_finish_registers_more_than_24_checks(self):
        state = delivery.start(SPEC, delivery_result())
        checks = [{"path": "counter.py", "check": "contains", "expected": f"check_{i}", "text": f"检查第 {i} 项"}
                  for i in range(1, 40)]
        content = "# counter\n" + "\n".join(f"check_{i} = {i}" for i in range(1, 40)) + "\n"
        actions = iter([{"action": "write", "path": "counter.py", "content": content},
                        {"action": "finish", "checks": checks}])
        with tempfile.TemporaryDirectory() as tmp:
            delivery.advance(state, Path(tmp), Pipeline(), OrchestrateConfig(), Client(lambda *_: next(actions)))
        self.assertEqual(state["done"], ["T-01"])
        self.assertEqual(len(state["checks"]), len(checks))

    def test_empty_finish_feedback_allows_worker_to_write_and_submit(self):
        state = delivery.start(SPEC, delivery_result())

        def response(prompt, context):
            step = context["actions_used"]
            if step == 1:
                self.assertIn("没有暂存文件", context["tool_history"][-1]["result"])
                return {"action": "write", "path": "counter.py", "content": "count = 1\n"}
            return {"action": "finish"}

        with tempfile.TemporaryDirectory() as tmp:
            delivery.advance(state, Path(tmp), Pipeline(), OrchestrateConfig(), Client(response))
        self.assertEqual(state["done"], ["T-01"])

    def test_truncated_worker_output_auto_continues_with_small_write_hint(self):
        # 输出被长度上限截断是"写得太长"，Worker 应自动带着提示续跑一次，不该把任务直接判失败。
        state = delivery.start(SPEC, delivery_result())
        prompts = []

        def response(prompt, context):
            if "执行 Agent" in prompt:
                prompts.append(prompt)
                if len(prompts) == 1:
                    raise IncompleteModelOutput("模型输出达到长度上限，内容被截断")
                if context["actions_used"] == 0:
                    return {"action": "write", "path": "counter.py", "content": "count = 1\n"}
                return {"action": "finish"}
            raise AssertionError(prompt)

        with tempfile.TemporaryDirectory() as tmp:
            delivery.advance(state, Path(tmp), Pipeline(), OrchestrateConfig(), Client(response))
        self.assertEqual(state["done"], ["T-01"])
        self.assertIn("小步写入", prompts[1])
        self.assertEqual(state["issues"], [])

    def test_truncation_at_repair_limit_auto_continues_instead_of_waiting(self):
        # 默认返工轮次用完后，截断类失败继续自动返工，不弹出"请补充处理意见"。
        state = delivery.start(SPEC, delivery_result())
        state.update(status="execute", cycle=3, batch=0)

        def response(prompt, context):
            raise IncompleteModelOutput("模型输出达到长度上限，内容被截断")

        with tempfile.TemporaryDirectory() as tmp:
            delivery.advance(state, Path(tmp), Pipeline(), OrchestrateConfig(), Client(response))
        self.assertEqual(state["status"], "repair")
        self.assertEqual(state.get("question") or "", "")
        self.assertEqual(state["repair_until"], 5)
        self.assertEqual(state["issues"][0]["reason"], "output_truncated")

    def test_non_self_healing_failure_still_asks_user_at_repair_limit(self):
        state = delivery.start(SPEC, delivery_result())
        state.update(status="execute", cycle=3, batch=0)

        def response(prompt, context):
            raise ValueError("普通执行错误")

        with tempfile.TemporaryDirectory() as tmp:
            delivery.advance(state, Path(tmp), Pipeline(), OrchestrateConfig(), Client(response))
        self.assertEqual(state["status"], "waiting")
        self.assertIn("请补充处理意见", state["question"])

    def test_truncated_task_is_auto_split_when_repair_planner_asks_question(self):
        # 编排器只反问不给拆分时，被截断的任务走确定性兜底拆分（拆成骨架 + 收尾两步）。
        state = delivery.start(SPEC, delivery_result())
        state.update(status="repair", cycle=1,
                     issues=[{**delivery._issue("模型输出达到长度上限，内容被截断", ["T-01"]),
                              "reason": "output_truncated"}])
        seen = {}

        def response(prompt, context):
            if "编排器 Agent" in prompt:
                seen["required"] = context.get("required_split_task_ids")
                return {"question": "不知道该怎么拆"}
            raise AssertionError(prompt)

        with tempfile.TemporaryDirectory() as tmp:
            delivery.advance(state, Path(tmp), Pipeline(), OrchestrateConfig(), Client(response))
        self.assertEqual(seen["required"], ["T-01"])
        self.assertEqual(state["status"], "execute")
        self.assertEqual(state["task_splits"][0]["tasks"]["T-01"], ["T-01-S1", "T-01"])

    def test_empty_answer_auto_resumes_self_healing_waiting_session(self):
        state = delivery.start(SPEC, delivery_result())
        state.update(status="waiting", cycle=3, repair_until=3,
                     question="当前修复未通过。请补充处理意见以继续。",
                     issues=[{**delivery._issue("模型输出达到长度上限，内容被截断", ["T-01"]),
                              "reason": "output_truncated"}])

        def response(prompt, context):
            raise AssertionError("waiting 恢复不应调用模型")

        with tempfile.TemporaryDirectory() as tmp:
            delivery.advance(state, Path(tmp), Pipeline(), OrchestrateConfig(), Client(response), answer="")
        self.assertEqual(state["status"], "repair")
        self.assertEqual(state["user_decisions"][-1]["answer"], "自动继续处理：拆小任务并小步写入")
        self.assertEqual(state["repair_until"], 5)

    def test_model_transport_timeout_is_typed(self):
        client = DeepSeekClient(LLMConfig(api_key="test-key"))
        for error in (TimeoutError("read timed out"), urllib.error.URLError(TimeoutError("connect timed out"))):
            with self.subTest(error=error), patch("llm.urllib.request.urlopen", side_effect=error):
                with self.assertRaises(LLMTimeout):
                    client.chat([{"role": "user", "content": "test"}])

    def test_partial_timeout_does_not_block_sibling_success(self):
        result = delivery_result()
        result["tasks"].append({**result["tasks"][0], "task_id": "T-02"})
        result["plan"]["batches"][0]["task_ids"].append("T-02")
        state = delivery.start(SPEC, result)
        calls = []

        def response(prompt, context):
            tid, step = context["task"]["task_id"], context["actions_used"]
            calls.append((tid, step))
            if step == 0:
                return {"action": "write", "path": f"{tid}.py", "content": "count = 1\n"}
            if tid == "T-01":
                raise LLMTimeout("模型请求超时")
            return {"action": "finish"}

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            delivery.advance(state, root, Pipeline(), OrchestrateConfig(), Client(response))
            # 部分超时：同批成功的 T-02 照常落地，超时的 T-01 进入返工，不再整批暂停。
            self.assertEqual(state["status"], "repair")
            self.assertIn("T-02", state["done"])
            self.assertNotIn("T-01", state["done"])
            self.assertTrue((root / "T-02.py").exists())
            self.assertFalse((root / "T-01.py").exists())
            view = app._session_view({"kind": "delivery", "state": state})["state"]
            self.assertFalse(view.get("can_retry_model", False))
            self.assertNotIn("worker_drafts", view)

    def test_all_timeout_pauses_stage_and_keeps_drafts(self):
        result = delivery_result()
        result["tasks"].append({**result["tasks"][0], "task_id": "T-02"})
        result["plan"]["batches"][0]["task_ids"].append("T-02")
        state = delivery.start(SPEC, result)

        def response(prompt, context):
            if context["actions_used"] == 0:
                return {"action": "write", "path": f"{context['task']['task_id']}.py", "content": "count = 1\n"}
            raise LLMTimeout("模型请求超时")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            delivery.advance(state, root, Pipeline(), OrchestrateConfig(), Client(response))
            # 整批全部超时才整体暂停模型阶段，保留草稿等待重试。
            self.assertEqual((state["status"], state["batch"], state["cycle"]), ("waiting", 0, 1))
            self.assertFalse((root / "T-01.py").exists())
            self.assertFalse((root / "T-02.py").exists())
            view = app._session_view({"kind": "delivery", "state": state})["state"]
            self.assertTrue(view["can_retry_model"])
            self.assertNotIn("worker_drafts", view)

    def test_old_review_session_resumes_after_split_and_persistent_truncation(self):
        state = delivery.start(SPEC, delivery_result(), allow_tests=True)
        state.update(status="review", done=["T-01"], cycle=15,
                     files={"first.py": ["T-01"], "second.py": ["T-01"]})
        state["plan"]["version"] = 17
        reviewed = []
        interrupted = True

        def response(prompt, context):
            name, size = context["path"], len(context["source"])
            reviewed.append((name, size))
            if name == "second.py" and (size == 800 or interrupted):
                raise IncompleteModelOutput("模型输出达到长度上限，内容被截断")
            return {"issues": [], "approved": True}

        with tempfile.TemporaryDirectory() as tmp, patch.object(delivery, "_local_review", return_value=([], [])) as local:
            root = Path(tmp)
            (root / "first.py").write_text("count = 0", encoding="utf-8")
            (root / "second.py").write_text("#" * 800, encoding="utf-8")
            client = Client(response)
            cfg = OrchestrateConfig()
            for _ in range(3):
                delivery.advance(state, root, Pipeline(), cfg, client)
                state = json.loads(json.dumps(state))
            self.assertEqual(state["status"], "waiting")
            self.assertEqual(state["done"], ["T-01"])
            self.assertEqual(state["history"], [])
            view = app._session_view({"kind": "delivery", "state": state})["state"]
            self.assertTrue(view["can_retry_model"])
            self.assertEqual(view["review_progress"], {"completed": 1, "remaining": 2})
            interrupted = False
            for _ in range(2):
                delivery.advance(state, root, Pipeline(), cfg, client)
            local.assert_called_once()
        self.assertEqual(reviewed, [("first.py", 9), ("second.py", 800), ("second.py", 400),
                                    ("second.py", 400), ("second.py", 400)])
        self.assertEqual(state["status"], "delivered")
        self.assertEqual(state["history"][0]["cycle"], 15)
        self.assertNotIn("review_checkpoint", state)

    def test_truncated_product_review_splits_evidence_without_rerunning_checks(self):
        state = delivery.start(SPEC, delivery_result(), allow_tests=True, require_product_checks=True)
        state.update(status="review", done=["T-01"])
        evidence = [product_checks.evidence(name, name, True, "通过") for name in ("unit", "smoke")]
        reviewed = []

        def response(prompt, context):
            checks = [check["command_id"] for check in context["checks"]]
            reviewed.append(checks)
            self.assertEqual([check["command_id"] for check in context["product_commands"]], ["unit", "smoke"])
            if len(checks) > 1:
                raise IncompleteModelOutput("模型输出被截断")
            if checks == ["smoke"]:
                return {"issues": ["启动测试缺少关键操作"], "approved": False}
            return {"issues": [], "approved": True}

        with tempfile.TemporaryDirectory() as tmp, patch.object(delivery, "_local_review", return_value=([], evidence)) as local:
            for _ in range(3):
                delivery.advance(state, Path(tmp), Pipeline(), OrchestrateConfig(), Client(response))
            local.assert_called_once()
        self.assertEqual(reviewed, [["unit", "smoke"], ["unit"], ["smoke"]])
        self.assertEqual(state["status"], "repair")
        self.assertIn("启动测试缺少关键操作", state["issues"][0]["message"])
        self.assertEqual(state["history"][0]["evidence"], evidence)

    def test_invalid_acceptance_is_corrected_with_draft_and_prior_checks_intact(self):
        state = delivery.start(SPEC, delivery_result())
        base = {"check": "python_symbol", "path": "counter.py", "expected": "increment"}
        task_check = {**base, "id": "T-01-AC1"}
        spec_check = {**base, "id": "SPEC-AC1"}

        def response(prompt, context):
            step = context["actions_used"]
            if step == 0:
                return {"action": "write", "path": "counter.py", "content": "def increment():\n    return 1\n"}
            if step == 1:
                return {"action": "criterion", **task_check}
            if step == 2:
                return {"action": "finish", "checks": [spec_check, {**spec_check, "expected": False}]}
            self.assertTrue(context["continuing_draft"])
            self.assertEqual(context["draft_files"], ["counter.py"])
            self.assertEqual(context["registered_criteria"], ["T-01-AC1"])
            self.assertIn("checks[1].expected", context["previous_check_error"])
            if step == 3:
                return {"action": "finish"}
            return {"action": "finish", "checks": [spec_check]}

        with (tempfile.TemporaryDirectory() as tmp,
              patch.object(delivery, "TOOL_CALL_LIMIT", 3),
              patch.object(delivery, "TOOL_CONTINUATION_LIMIT", 2)):
            root = Path(tmp)
            delivery.advance(state, root, Pipeline(), OrchestrateConfig(), Client(response))
            self.assertIn("def increment()", (root / "counter.py").read_text(encoding="utf-8"))
        self.assertEqual(state["done"], ["T-01"])
        self.assertEqual(set(state["checks"]), {"T-01-AC1", "SPEC-AC1"})

    def test_acceptance_errors_auto_repair_while_legacy_session_retries_same_batch(self):
        # 新会话：验收参数填错是模型自己能纠正的格式问题，自动进入返工重新提交，不再停下来问用户。
        with tempfile.TemporaryDirectory() as tmp:
            state = delivery.start(SPEC, delivery_result())
            root = Path(tmp)
            invalid = Client(lambda *_: {"action": "criterion", "check": "unknown"})
            with patch.object(delivery, "TOOL_CALL_LIMIT", 2):
                delivery.advance(state, root, Pipeline(), OrchestrateConfig(), invalid)
            self.assertEqual(state["issues"][0]["reason"], "invalid_acceptance_check")
            self.assertIn("checks[0].check", state["issues"][0]["message"])
            self.assertEqual(state["status"], "repair")
            self.assertFalse(app._session_view({"kind": "delivery", "state": state})["state"].get("can_retry_acceptance"))
            self.assertFalse((root / "counter.py").exists())
        # 旧会话：仍停在等待态时，重试入口保持可用。
        with tempfile.TemporaryDirectory() as tmp:
            state = delivery.start(SPEC, delivery_result())
            root = Path(tmp)
            pipeline = Pipeline()
            cfg = OrchestrateConfig()
            issues = [{**delivery._issue(message, ["T-01"]), "reason": "execution_error"}
                      for message in ("验收检查无效", "引用未知的验收条件或缺少新增条件说明")]
            state.update(status="waiting", cycle=9, issues=issues)
            self.assertEqual(state["status"], "waiting")
            self.assertTrue(app._session_view({"kind": "delivery", "state": state})["state"]["can_retry_acceptance"])
            previous = (state["cycle"], state["batch"], state["plan"]["version"])
            delivery.advance(state, root, pipeline, cfg, Client(lambda *_: self.fail("retry should only resume the batch")))
            self.assertEqual(state["status"], "execute")
            self.assertEqual((state["cycle"], state["batch"], state["plan"]["version"]), previous)

    def test_retry_acceptance_keeps_user_guidance_and_granted_paths(self):
        """「重试当前批次」不能把用户写的说明丢掉，否则界面给不给输入框都等于卡死。"""
        state = delivery.start(SPEC, delivery_result())
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state.update(
                status="waiting", cycle=2,
                issues=[{**delivery._issue("checks[0].expected 须填写完整 unittest ID", ["T-01"]),
                         "reason": "invalid_acceptance_check"}],
                question="验收参数在调用额度内未能纠正。可以重试当前批次。",
            )
            self.assertTrue(delivery.can_retry_acceptance(state))
            delivery.advance(
                state, root, Pipeline(), OrchestrateConfig(),
                Client(lambda *_: self.fail("retry should only resume the batch")),
                answer="expected 要写成 test_counter.CounterTest.test_increment",
                grants=["tests/test_counter.py"],
            )
        self.assertEqual(state["status"], "execute")
        self.assertEqual(state["question"], "")
        self.assertEqual(state["answer"], "expected 要写成 test_counter.CounterTest.test_increment")
        self.assertEqual(state["user_decisions"][-1]["answer"],
                         "expected 要写成 test_counter.CounterTest.test_increment")
        self.assertIn("tests/test_counter.py", state["contract_grants"]["T-01"])

    def test_retry_acceptance_without_answer_keeps_previous_behavior(self):
        state = delivery.start(SPEC, delivery_result())
        with tempfile.TemporaryDirectory() as tmp:
            state.update(
                status="waiting", cycle=2,
                issues=[{**delivery._issue("checks[0].expected 须填写完整 unittest ID", ["T-01"]),
                         "reason": "invalid_acceptance_check"}],
                question="验收参数在调用额度内未能纠正。可以重试当前批次。",
            )
            delivery.advance(state, Path(tmp), Pipeline(), OrchestrateConfig(),
                             Client(lambda *_: self.fail("retry should only resume the batch")))
        self.assertEqual(state["status"], "execute")
        self.assertEqual(state.get("user_decisions") or [], [])

    def test_worker_compacts_model_context_and_keeps_full_spec_and_file_reads_available(self):
        result = delivery_result()
        requirement = result["spec"]["requirements"][0]
        state = delivery.start(SPEC, result)
        state["files"] = {"counter.py": [], "notes.md": []}
        batch = {"action": "read_many", "paths": ["counter.py", "notes.md", "missing.py"]}

        def response(prompt, context):
            step = context["actions_used"]
            self.assertEqual("specification" in context, step == 0)
            self.assertEqual(context["requirements"], [requirement])
            if step < 2:
                return batch
            if step == 2:
                history = context["tool_history"]
                self.assertIsInstance(history[0]["result"], str)
                self.assertEqual(history[1]["result"], {
                    "counter.py": "count = 0", "notes.md": "说明", "missing.py": "文件不存在",
                })
                return {"action": "read_spec", "offset": 0}
            if step == 3:
                self.assertEqual(context["tool_history"][-1]["result"], SPEC)
                return {"action": "write", "path": "counter.py", "content": "count = 1"}
            return {"action": "finish"}

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "counter.py").write_text("count = 0", encoding="utf-8")
            (root / "notes.md").write_text("说明", encoding="utf-8")
            delivery.advance(state, root, Pipeline(), OrchestrateConfig(), Client(response))
            self.assertEqual((root / "counter.py").read_text(encoding="utf-8"), "count = 1")
        self.assertEqual(state["done"], ["T-01"])

    def test_worker_resumes_staged_file_and_submits_bulk_checks_on_reserved_turn(self):
        state = delivery.start(SPEC, delivery_result())
        requests = []
        checks = [{"id": identifier, "check": "python_symbol", "path": "counter.py", "expected": "increment"}
                  for identifier in ("T-01-AC1", "SPEC-AC1")]

        def response(prompt, context):
            requests.append(context)
            step = context["actions_used"]
            if step == 0:
                return {"action": "write", "path": "counter.py", "content": "def increment():\n    return 1\n"}
            if step == 1:
                return {"action": "criteria", "checks": checks[:1]}
            if step == 2:
                self.assertTrue(context["submission_only"])
                return {"action": "write", "path": "counter.py", "content": "discard this write"}
            self.assertTrue(context["continuing_draft"])
            self.assertEqual(context["draft_files"], ["counter.py"])
            self.assertEqual(context["registered_criteria"], ["T-01-AC1"])
            self.assertTrue(context["submission_only"])
            return {"action": "finish", "checks": checks}

        with (tempfile.TemporaryDirectory() as tmp,
              patch.object(delivery, "TOOL_CALL_LIMIT", 3),
              patch.object(delivery, "TOOL_CONTINUATION_LIMIT", 1)):
            root = Path(tmp)
            delivery.advance(state, root, Pipeline(), OrchestrateConfig(), Client(response))
            self.assertIn("def increment()", (root / "counter.py").read_text(encoding="utf-8"))
        self.assertEqual(len(requests), 4)
        self.assertEqual(state["done"], ["T-01"])
        self.assertEqual({key: len(items) for key, items in state["checks"].items()}, {"T-01-AC1": 1, "SPEC-AC1": 1})

    def test_repair_corrects_wrong_target_and_dependency_cycle_before_applying(self):
        result = delivery_result()
        result["tasks"][0]["depends_on"] = ["T-00"]
        result["tasks"].append({**result["tasks"][0], "task_id": "T-00", "depends_on": []})
        result["tasks"].append({**result["tasks"][0], "task_id": "T-02", "depends_on": ["T-01"]})
        state = delivery.start(SPEC, result)
        state.update(status="repair", done=["T-00"],
                     issues=[{**delivery._issue("执行 Agent 达到工具调用上限", ["T-01"]), "reason": "tool_limit"}])
        errors = []
        parts = [{"title": label, "description": label, "deliverable": label + ".py",
                  "acceptance_criteria": [label]} for label in ("implementation", "tests")]

        def response(prompt, context):
            self.assertEqual(context["required_split_task_ids"], ["T-01"])
            errors.append(context["previous_plan_error"])
            if len(errors) == 1:
                return {"task_ids": ["T-00", "T-01"]}
            if len(errors) == 2:
                return {"task_ids": ["T-01"], "updates": [{"task_id": "T-01", "depends_on": ["T-02"]}],
                        "splits": [{"task_id": "T-01", "parts": parts}]}
            return {"task_ids": ["T-01"], "splits": [{"task_id": "T-01", "parts": parts}]}

        with tempfile.TemporaryDirectory() as tmp:
            delivery.advance(state, Path(tmp), Pipeline(), OrchestrateConfig(), Client(response))
        self.assertEqual(errors[0], "")
        self.assertIn("T-00", errors[1])
        self.assertIn("循环依赖", errors[2])
        self.assertEqual(state["done"], ["T-00"])
        self.assertEqual(state["status"], "execute")
        self.assertEqual(state["task_splits"][0]["tasks"], {"T-01": ["T-01-S1", "T-01"]})

    def test_repair_resets_only_tasks_named_by_evidence(self):
        # S5 money 第 2 次真跑取证：返工时 done 从 9 掉到 3。原因是编排器只凭印象
        # 把 task_ids 列得很宽，一次返工把已完成任务全部清空。口径：只清"证据指着"
        # 和"真被改写"的任务，其余已完成任务保留。
        result = delivery_result()
        result["tasks"].append({**result["tasks"][0], "task_id": "T-00", "depends_on": []})
        result["tasks"].append({**result["tasks"][0], "task_id": "T-02", "depends_on": ["T-01"]})
        state = delivery.start(SPEC, result)
        state.update(status="repair", done=["T-00", "T-02"],
                     issues=[{**delivery._issue("计数器断言不符", ["T-01"]), "reason": "review"}])
        parts = [{"title": label, "description": label, "deliverable": label + ".py",
                  "acceptance_criteria": [label]} for label in ("implementation", "tests")]

        def response(prompt, context):
            # 编排器顺手指派了已完成的前置和下游，都不该纳入重跑
            return {"task_ids": ["T-00", "T-02"], "splits": [{"task_id": "T-01", "parts": parts}]}

        with tempfile.TemporaryDirectory() as tmp:
            delivery.advance(state, Path(tmp), Pipeline(), OrchestrateConfig(), Client(response))
        self.assertEqual(state["done"], ["T-00", "T-02"])
        self.assertEqual(state["status"], "execute")

    def test_legacy_payment_waiting_retries_original_batch_without_answer(self):
        state = delivery.start(SPEC, delivery_result())
        state.update(status="waiting", question="修复计划无法应用", cycle=2,
                     issues=[{**delivery._issue("HTTP 402: Insufficient Balance", ["T-01"]),
                              "reason": "execution_error"}])
        session = app._session_view({"kind": "delivery", "state": state})
        self.assertTrue(session["state"]["can_retry_payment"])
        self.assertEqual(session["state"]["question"], delivery.PAYMENT_QUESTION)

        def response(prompt, context):
            self.assertIn("执行 Agent", prompt)
            self.assertEqual(context["issues"], [])
            if not context["tool_history"]:
                return {"action": "write", "path": "counter.py", "content": "count = 0\n"}
            return {"action": "finish"}

        with tempfile.TemporaryDirectory() as tmp:
            delivery.advance(state, Path(tmp), Pipeline(), OrchestrateConfig(), Client(response))
        self.assertEqual((state["status"], state["cycle"], state["batch"], state["plan"]["version"]),
                         ("execute", 2, 1, 1))
        self.assertEqual(state["done"], ["T-01"])
        self.assertNotIn("user_decisions", state)

    def test_payment_pause_retains_completed_parallel_tasks(self):
        result = delivery_result()
        result["tasks"].append({**result["tasks"][0], "task_id": "T-02"})
        result["plan"]["batches"][0]["task_ids"].append("T-02")
        state = delivery.start(SPEC, result)
        calls = []
        charged = False

        def response(prompt, context):
            self.assertIn("执行 Agent", prompt)
            tid = context["task"]["task_id"]
            if not context["tool_history"]:
                calls.append(tid)
            if tid == "T-02" and not charged:
                raise LLMPaymentRequired("HTTP 402: Insufficient Balance")
            if not context["tool_history"]:
                return {"action": "write", "path": f"{tid}.py", "content": "count = 0\n"}
            return {"action": "finish"}

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            client = Client(response)
            cfg = OrchestrateConfig()
            delivery.advance(state, root, Pipeline(), cfg, client)
            self.assertEqual((state["status"], state["batch"], state["done"]), ("waiting", 0, ["T-01"]))
            self.assertEqual(state["execution_failures"][0]["reason"], "payment_required")
            delivery.advance(state, root, Pipeline(), cfg, client)
            self.assertEqual(state["status"], "waiting")
            charged = True
            delivery.advance(state, root, Pipeline(), cfg, client)
        self.assertEqual(calls.count("T-01"), 1)
        self.assertEqual(calls.count("T-02"), 3)
        self.assertEqual((state["status"], state["batch"], state["done"]), ("execute", 1, ["T-01", "T-02"]))
        self.assertFalse(state["issues"])

    def test_tool_limit_records_attempt_and_schedules_independent_subtasks(self):
        result = delivery_result()
        parent = result["tasks"][0]
        result["tasks"].append({**parent, "task_id": "T-02", "title": "调用计数器", "depends_on": ["T-01"]})
        state = delivery.start(SPEC, result, allow_tests=True)

        def response(prompt, context):
            if "执行 Agent" in prompt:
                self.assertEqual(context["actions_remaining"], delivery.TOOL_CALL_LIMIT - context["actions_used"])
                if state["cycle"] == 1:
                    return {"action": "read", "path": "counter.py"}
                step = context["actions_used"]
                if context["task"]["task_id"] == "T-01-S1":
                    return [{"action": "write", "path": "counter.py", "content": "count = 0\n"},
                            {"action": "finish"}][step]
                if step == 0:
                    return {"action": "read", "path": "counter.py"}
                self.assertEqual(context["tool_history"][0]["result"], "count = 0\n")
                return [{"action": "write", "path": "counter.py", "content": "count = 0\ncount += 1\n"},
                        {"action": "finish"}][step - 1]
            if "编排器 Agent" in prompt:
                self.assertNotIn("curl", context["allowed_project_commands"])
                self.assertIn("python", context["allowed_project_commands"])
                return {"task_ids": ["T-01"], "splits": [{"task_id": "T-01", "parts": [
                    {"title": "存储初始化", "description": "实现初始化函数", "deliverable": "counter.py",
                     "acceptance_criteria": ["初始化可调用"]},
                    {"title": "实现增加", "description": "读取初始化代码再实现增加", "deliverable": "counter.py",
                     "acceptance_criteria": ["增加一次"]},
                ]}]}
            raise AssertionError(prompt)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            client = Client(response)
            cfg = OrchestrateConfig()
            delivery.advance(state, root, Pipeline(), cfg, client)
            self.assertEqual(state["status"], "repair")
            # 第一次撞上重复读只跳过、不判死（把「再读也没新东西」直接回给模型），
            # 纠正过一轮还这样才终止：所以总次数是两轮阈值再多 2 次。
            self.assertEqual(state["execution_failures"][0]["actions"],
                             ["read"] * (delivery.MAX_REPEATED_READS * 2 + 2))
            self.assertIn("重复读取", state["execution_failures"][0]["message"])
            delivery.advance(state, root, Pipeline(), cfg, client)
            self.assertEqual(state["status"], "execute")
            self.assertEqual(state["task_splits"][0]["tasks"]["T-01"], ["T-01-S1", "T-01"])
            batches = state["plan"]["batches"]
            self.assertEqual([batch["task_ids"] for batch in batches], [["T-01-S1"], ["T-01"], ["T-02"]])
            self.assertIn("T-01-S1-AC1", {c["id"] for c in state["criteria"]})
            self.assertIn("T-01-AC1", {c["id"] for c in state["criteria"]})

            delivery.advance(state, root, Pipeline(), cfg, client)
            self.assertEqual(state["done"], ["T-01-S1"])
            delivery.advance(state, root, Pipeline(), cfg, client)
            self.assertEqual(state["done"], ["T-01-S1", "T-01"])
            self.assertEqual((root / "counter.py").read_text(encoding="utf-8"), "count = 0\ncount += 1\n")

    def test_legacy_limit_error_does_not_retry_without_split(self):
        state = delivery.start(SPEC, delivery_result())
        state.update(status="repair", issues=[delivery._issue("执行 Agent 达到工具调用上限", ["T-01"])])
        with tempfile.TemporaryDirectory() as tmp:
            delivery.advance(state, Path(tmp), Pipeline(), OrchestrateConfig(),
                             Client(lambda *_: {"task_ids": ["T-01"]}))
        self.assertEqual(state["status"], "waiting")
        self.assertIn("T-01", state["question"])
        self.assertEqual(state["cycle"], 1)

    def test_failed_unit_test_triggers_repair_then_verified_delivery(self):
        seen = {}

        def response(prompt, context):
            if "执行 Agent" in prompt:
                step = len(context["tool_history"])
                count = 2 if not context["issues"] else 1
                check = {"action": "criterion", "path": "tests/test_counter.py", "check": "unit_test",
                         "expected": "test_counter.CounterTest.test_increment"}
                actions = [
                    {"action": "read_spec", "offset": 0},
                    {"action": "write", "path": "counter.py", "content": f"def increment():\n    return {count}\n"},
                    {"action": "shell", "command": "syntax", "path": "counter.py"},
                    {"action": "write", "path": "tests/test_counter.py", "content": "import unittest\nfrom counter import increment\n"
                     "class CounterTest(unittest.TestCase):\n    def test_increment(self):\n        self.assertEqual(increment(), 1)\n"},
                    {**check, "id": "T-01-AC1"},
                    {**check, "id": "SPEC-AC1"},
                    {**check, "text": "记录返回值的回归测试"},
                    {"action": "finish"},
                ]
                return actions[step]
            if "编排器 Agent" in prompt:
                seen["repair"] = context["issues"]
                return {"task_ids": ["T-01"]}
            if "独立代码审查" in prompt:
                return {"issues": [], "approved": True}
            raise AssertionError(prompt)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "workspace"
            root.mkdir()
            state = delivery.start(SPEC, delivery_result(), allow_tests=True)
            for _ in range(12):
                delivery.advance(state, root, Pipeline(), OrchestrateConfig(), Client(response))
                if state["status"] == "delivered":
                    break
            self.assertEqual(state["status"], "delivered")
            self.assertEqual(state["plan"]["version"], 2)
            self.assertTrue(seen["repair"])
            self.assertTrue(all(c["verified"] for c in state["criteria"]))
            self.assertFalse(next(e for e in state["history"][0]["evidence"] if e["kind"] == "unit_tests")["ok"])
            with zipfile.ZipFile(io.BytesIO(app._delivery_zip(Path(tmp), state))) as zipped:
                self.assertIn("return 1", zipped.read("counter.py").decode())
                self.assertIn(".se-workflow/verification.json", zipped.namelist())

    def test_waits_before_running_workspace_code(self):
        state = delivery.start(SPEC, delivery_result())
        state["status"] = "review"
        with patch.object(delivery, "_run_unit_tests", side_effect=AssertionError):
            delivery.advance(state, Path("."), Pipeline(), OrchestrateConfig())
        self.assertEqual(state["status"], "waiting")
        delivery.advance(state, Path("."), Pipeline(), OrchestrateConfig(), answer="同意", allow_tests=True)
        self.assertEqual(state["status"], "review")


class SessionTest(unittest.TestCase):
    def test_delete_project_archives_platform_data_and_preserves_workspace(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(app, "PROJECTS", str(Path(tmp) / "registry")), patch.object(
                app, "_start_run", return_value=None), patch.object(app, "_LLM_CFG", LLMConfig(enabled=False)):
            pid, other = "a" * 32, "b" * 32
            root = Path(tmp) / "workspace"
            root.mkdir()
            source = root / "keep.txt"
            source.write_text("本地文件", encoding="utf-8")
            app._save_project({"id": pid, "name": "旧项目", "workspace_path": str(root)})
            app._save_project({"id": other, "name": "其他项目"})
            session = app._workflow_session({"kind": "requirements", "project_id": pid, "idea": IDEA})

            request = Mock(path="/api/project/delete")
            request._read_json.return_value = {"project_id": pid}
            request._local_request.return_value = False
            app.Handler.do_POST(request)
            self.assertEqual(request._json.call_args.args[-1], 403)
            self.assertEqual(app._read_project(pid)["name"], "旧项目")

            request._local_request.return_value = True
            for _ in range(2):
                app.Handler.do_POST(request)
                request._json.assert_called_with({"ok": True})
            self.assertEqual([item["id"] for item in app._list_projects()], [other])
            self.assertTrue((Path(app.PROJECTS) / "_deleted" / pid / "project.json").is_file())
            self.assertEqual(source.read_text(encoding="utf-8"), "本地文件")
            self.assertEqual(app._register_workspace({"workspace_path": str(root)}, "c" * 32), root)
            with self.assertRaises(FileNotFoundError):
                app._workflow_session({"id": session["id"], "revision": session["revision"]})

    def test_bound_project_publishes_approved_spec_and_verified_code(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(app, "PROJECTS", str(Path(tmp) / "registry")), patch.object(
                app, "_start_run", return_value=None), patch.object(app, "_LLM_CFG", LLMConfig(enabled=False)):
            pid = "a" * 32
            root = app._register_workspace({"workspace_path": str(Path(tmp) / "repo"), "create_workspace": True}, pid)
            app._save_project({"id": pid, "name": "计数器", "files": []})
            project = app._read_project(pid)
            project["workspace_path"] = str(root)
            app._save_project(project)
            (root / ".env").write_text("secret", encoding="utf-8")
            (root / "keep.txt").write_text("existing file", encoding="utf-8")
            requirements_session = app._workflow_session({"kind": "requirements", "idea": IDEA, "project_id": pid})
            requirements_session = drive_session(requirements_session)
            spec_path = root / local_workspace.SPEC_PATH
            self.assertEqual(spec_path.read_text(encoding="utf-8").strip(), requirements_session["state"]["draft"].strip())

            # 第二道门：需求规格（效果图）通过后，还要有一份通过可施工性评审的施工图。
            # 这条用例原先直接跳到 delivery，等于把「效果图当施工图用」当成正常路径。
            generated = app._design_generate({"requirements_id": requirements_session["id"], "mode": "template"})
            self.assertTrue(generated["audit"]["ok"], generated["audit"]["blocking"])
            app._design_approve({"requirements_id": requirements_session["id"], "note": "骨架评审通过"})

            data = {"kind": "delivery", "project_id": pid, "requirements_id": requirements_session["id"],
                    "spec_text": spec_path.read_text(encoding="utf-8"), "template": "data-service"}
            session = app._workflow_session(data)
            staged = app._session_path(session["id"]) / "workspace"
            self.assertFalse((staged / ".env").exists())
            self.assertEqual((staged / "keep.txt").read_text(encoding="utf-8"), "existing file")

            def approve(state, root, *args, **kwargs):
                (root / "app.py").write_text("print('verified')\n", encoding="utf-8")
                state["files"]["app.py"] = ["T-01"]
                state["status"] = "delivered"
                # 签收门（ADR-007 S5）：course 档 delivered 之后要有人签收才允许写回
                delivery.signoff(state, operator="测试签收")

            with patch.object(delivery, "advance", side_effect=approve):
                (root / "app.py").write_text("manual edit", encoding="utf-8")
                session = app._workflow_session({"id": session["id"], "revision": session["revision"]})
                self.assertIn("app.py", session["publish_error"])
                self.assertEqual((root / "app.py").read_text(encoding="utf-8"), "manual edit")
            (root / "app.py").unlink()
            session = app._workflow_session({"id": session["id"], "revision": session["revision"]})
            self.assertNotIn("publish_error", session)
            self.assertIn("app.py", session["publication"]["files"])
            self.assertEqual((root / "app.py").read_text(encoding="utf-8"), "print('verified')\n")
            recorded = {entry["id"]: entry for entry in app._workflow_history(pid)}
            self.assertEqual(recorded[session["id"]]["requirements_id"], requirements_session["id"])
            self.assertEqual(recorded[session["id"]]["spec_version"], requirements_session["state"]["spec_version"])

    def test_stale_requests_do_not_advance_and_changed_specs_cannot_handoff(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(app, "PROJECTS", tmp), patch.object(
                app, "_start_run", return_value=None), patch.object(app, "_LLM_CFG", LLMConfig(enabled=False)):
            session = app._workflow_session({"kind": "requirements", "idea": IDEA})
            sid = session["id"]
            with self.assertRaisesRegex(ValueError, "尚未审查"):
                app._approved_spec(sid, SPEC.strip(), "")
            old = app._workflow_session({"id": sid, "revision": -1})
            self.assertEqual(old["revision"], session["revision"])
            session = drive_session(session)
            draft = session["state"]["draft"]
            self.assertEqual(app._approved_spec(sid, draft.strip(), ""), draft)
            with self.assertRaisesRegex(ValueError, "内容已修改"):
                app._approved_spec(sid, draft.strip() + " 修改", "")


class ProductChecksTest(unittest.TestCase):
    def test_browser_command_fails_if_unittest_skips_or_runs_no_tests(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / product_checks.MANIFEST).write_text(json.dumps({"commands": [
                {"id": "unit", "kind": "unit", "argv": ["python", "-m", "unittest", "test_browser.Unit"]},
                {"id": "smoke", "kind": "smoke", "argv": ["python", "-m", "unittest", "test_browser.Unit"]},
                {"id": "browser", "kind": "browser", "argv": ["python", "-m", "unittest", "test_browser.Browser"]},
            ]}), encoding="utf-8")
            source = root / "test_browser.py"
            base = ("import unittest\nclass Unit(unittest.TestCase):\n"
                    "    def test_pass(self): self.assertEqual(1, 1)\nclass Browser(unittest.TestCase):\n")
            for body, expected in [
                ("    def test_open(self): self.skipTest('Playwright unavailable')\n", False),
                ("    pass\n", False),
                ("    def test_open(self): print('optional step skipped'); self.assertTrue(True)\n", True),
            ]:
                with self.subTest(body=body):
                    source.write_text(base + body, encoding="utf-8")
                    unit, smoke, browser = product_checks.run(root, web_product=True)
                    self.assertTrue(unit["ok"])
                    self.assertTrue(smoke["ok"])
                    self.assertEqual(browser["ok"], expected, browser["detail"])

    @unittest.skipUnless(shutil.which("node"), "Node.js unavailable")
    def test_non_python_product_runs_unit_and_startup_checks_in_clean_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = {"commands": [
                {"id": "unit", "kind": "unit", "argv": ["node", "unit.js"]},
                {"id": "startup", "kind": "smoke", "argv": ["node", "smoke.js"]},
            ]}
            (root / product_checks.MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
            (root / "unit.js").write_text("require('assert').strictEqual(1 + 1, 2);", encoding="utf-8")
            (root / "smoke.js").write_text("""
const fs = require("fs");
const http = require("http");
const assert = require("assert");
fs.writeFileSync("runtime.txt", "from clean copy");
const server = http.createServer((req, res) => res.end(fs.readFileSync("runtime.txt")));
server.listen(0, "127.0.0.1", () => {
  http.get({host: "127.0.0.1", port: server.address().port}, response => {
    response.on("data", chunk => assert.strictEqual(chunk.toString(), "from clean copy"));
    response.on("end", () => server.close());
  });
});
""", encoding="utf-8")
            evidence = product_checks.run(root, web_product=False)
            self.assertEqual([(e["command_id"], e["ok"]) for e in evidence], [("unit", True), ("startup", True)])
            self.assertFalse((root / "runtime.txt").exists())
            self.assertIn("browser", product_checks.run(root, web_product=True)[0]["detail"])


class ReviewStabilityTest(unittest.TestCase):
    def test_fingerprint_normalizes_case_and_spacing(self):
        a = delivery._issue("  Counter  does  not  increment ", ["T-01"], "counter.py")
        b = delivery._issue("counter does not increment", ["T-01"], "counter.py")
        self.assertEqual(delivery._issue_fingerprint(a), delivery._issue_fingerprint(b))

    def test_hard_objective_issue_short_circuits_before_model(self):
        state = delivery.start(SPEC, delivery_result(), allow_tests=True)
        state.update(status="review", done=["T-01"], files={"counter.py": ["T-01"]})
        hard = delivery._issue("语法检查失败：不可识别的字符", ["T-01"], "counter.py")
        called = []

        class Spy(Client):
            def chat_json(self, system, context):
                called.append(context)
                return {"issues": [], "approved": True}

        with tempfile.TemporaryDirectory() as tmp, patch.object(delivery, "_local_review", return_value=([hard], [])):
            root = Path(tmp)
            (root / "counter.py").write_text("def increment():", encoding="utf-8")
            delivery.advance(state, root, Pipeline(), OrchestrateConfig(), Spy(lambda *_: {}))
        self.assertEqual(state["status"], "repair")
        self.assertEqual(called, [])
        self.assertEqual(state["issues"][0]["message"], hard["message"])

    def test_stall_breaker_pauses_when_review_repeats_without_change(self):
        state = delivery.start(SPEC, delivery_result(), allow_tests=True)
        state.update(status="review", done=["T-01"], files={"counter.py": ["T-01"]})
        hard = delivery._issue("语法检查失败：不可识别的字符", ["T-01"], "counter.py")
        with tempfile.TemporaryDirectory() as tmp, patch.object(delivery, "_local_review", return_value=([hard], [])):
            root = Path(tmp)
            (root / "counter.py").write_text("def increment():", encoding="utf-8")
            # 第一轮：记录基线摘要与问题指纹，进入返工，连续无进展计数清零
            delivery.advance(state, root, Pipeline(), OrchestrateConfig(), Client(lambda *_: {}))
            self.assertEqual(state["status"], "repair")
            self.assertEqual(state["stall_rounds"], 0)
            # 第二轮：工作区与问题都没变，累计一轮无进展，仍进入返工
            state.update(status="review")
            delivery.advance(state, root, Pipeline(), OrchestrateConfig(), Client(lambda *_: {}))
            self.assertEqual(state["status"], "repair")
            self.assertEqual(state["stall_rounds"], 1)
            # 第三轮：再次无实质改动，触发空转熔断转 waiting
            state.update(status="review")
            delivery.advance(state, root, Pipeline(), OrchestrateConfig(), Client(lambda *_: {}))
        self.assertEqual(state["status"], "waiting")
        self.assertEqual(state["stall_rounds"], delivery.REVIEW_STALL_LIMIT)
        self.assertTrue(state["question"])


class SoftDeliveryViewTest(unittest.TestCase):
    """带提示交付要在界面上说得出来（S5e）：降级不能是"看不见的放过"。"""

    def test_view_exposes_soft_issues_and_suite_coverage(self):
        state = delivery.start(SPEC, delivery_result(), allow_tests=True)
        state.update(status="delivered")
        state["soft_issues"] = [{"message": "第 104 行写法有问题", "tasks": ["T-01"],
                                 "reason": "review_opinion", "path": "counter.py"}]
        state["history"] = [{"cycle": 1, "issues": [], "evidence": [
            {"kind": "external", "ok": True},
            {"kind": "external_coverage", "ok": True, "collected": 6, "criteria": 4,
             "ratio": 1.5, "min_ratio": 0.6}]}]
        view = app._session_view({"kind": "delivery", "state": state})["state"]
        self.assertEqual(view["soft_issue_count"], 1)
        self.assertEqual(view["soft_issues"][0]["reason"], "review_opinion")
        self.assertEqual(view["external_coverage"]["collected"], 6)
        self.assertEqual(view["external_coverage"]["criteria"], 4)
        self.assertTrue(view["external_coverage"]["ok"])

    def test_view_flags_short_coverage(self):
        state = delivery.start(SPEC, delivery_result(), allow_tests=True)
        state["history"] = [{"cycle": 1, "issues": [], "evidence": [
            {"kind": "external", "ok": True},
            {"kind": "external_coverage", "ok": False, "collected": 1, "criteria": 6,
             "ratio": 0.17, "min_ratio": 0.6}]}]
        view = app._session_view({"kind": "delivery", "state": state})["state"]
        self.assertFalse(view["external_coverage"]["ok"])
        self.assertNotIn("soft_issue_count", view)


class WaitingInputHtmlTest(unittest.TestCase):
    """前端契约：等待态输入区是独立的 .wf-ask 面板；系统能自愈的只给说明+按钮。"""

    HTML = (Path(__file__).resolve().parent.parent / "web" / "index.html").read_text(encoding="utf-8")

    def test_waiting_panel_is_dedicated_styled_block(self):
        self.assertIn('class="wf-ask"', self.HTML)
        self.assertIn(".wf-ask textarea{", self.HTML)
        self.assertIn("data-workflow-answer rows=\"3\"", self.HTML)
        self.assertIn("data-contract-grant", self.HTML)
        self.assertIn("高级选项：只授权写入指定路径", self.HTML)

    def test_auto_healing_states_hide_mandatory_textarea(self):
        self.assertIn("const needsAnswer = waiting && !retryStage", self.HTML)
        self.assertIn("补充说明（可选，不填也能继续）", self.HTML)

    def test_retry_button_label_stays_for_acceptance_stage(self):
        self.assertIn('s.can_retry_acceptance ? "重试当前批次"', self.HTML)

    def test_self_healing_stage_offers_auto_continue(self):
        self.assertIn("s.can_resume_acceptance_review || s.can_auto_continue", self.HTML)
        self.assertIn('s.can_auto_continue ? "自动继续处理"', self.HTML)

    def test_waiting_panel_renders_guidance_and_clickable_reply_drafts(self):
        # 等待态不能只丢一句系统口吻的问题：要显示"卡在哪 / 你需要做什么 / 可直接点的回复草稿"。
        self.assertIn("const guide = s.guidance && typeof s.guidance === \"object\" ? s.guidance : null;", self.HTML)
        self.assertIn("wf-guide-detail", self.HTML)
        self.assertIn("wf-guide-needs", self.HTML)
        self.assertIn("data-wf-suggestion", self.HTML)
        self.assertIn("wf-sugg-list", self.HTML)
        self.assertIn("可以直接点一句填入输入框", self.HTML)
        self.assertIn("box.value = suggestion.dataset.wfSuggestion", self.HTML)


if __name__ == "__main__":
    unittest.main()
