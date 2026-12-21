"""Tool-based implementation, independent verification, and bounded repair."""
from __future__ import annotations

import ast
import copy
import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from executor import MAX_FILE_BYTES, _safe_relpath, _template_content, _design_block, detect_project_kind, plan_task_file
from llm import IncompleteModelOutput, LLMError, LLMPaymentRequired, LLMTimeout
from local_workspace import file_path
from local_workspace import io_path, read_text as workspace_read, replace as workspace_replace, write_text as workspace_write
from pipeline import _emit
from contracts import augment_task_scope
import acceptance_items
import discussion_obs
import defect_ledger
import metrics
import product_checks
from requirements_workflow import ask
from config import SYNTAX_CHECK_TIMEOUT

TOOL_CALL_LIMIT = 18
TOOL_CONTINUATION_LIMIT = 6
REPAIR_PLAN_ATTEMPTS = 3
MAX_WORKER_CHECKS = 256
MAX_REPEATED_READS = 3
REVIEW_SOURCE_CHARS = 12_000
REVIEW_EVIDENCE_BATCH = 24
ACCEPTANCE_REPAIR_BATCH = 8
# 连续 N 轮审查：工作区摘要未变且问题指纹集合相同，即判定返工无实质进展，转 waiting 交人裁决。
REVIEW_STALL_LIMIT = 2
# 振荡转人工：停滞检测只认"两轮完全一样"，而"这轮关掉一条、下轮新开另一条"永远不一样，
# 于是永远不触发，代价是一直烧额度却谁也不知道在来回改同一处。
# 判据放在 defect_ledger.oscillation 里（同一条关了又在窗口内重开 / 同一文件一轮里一关一开）。
OSCILLATION_TO_HUMAN = True
# 契约拒写熔断（F-1）：同一任务在单次调用内连续被契约拒绝 N 次，说明"任务目标"与"允许文件"互斥，
# 继续重试只会把工具预算烧在同一个拒绝上，因此直接终断本轮，交给返工编排重排或交人裁定。
SCOPE_BLOCK_LIMIT = 2
# 未授权跑命令的熔断（F-3）：没勾"允许运行项目命令和测试"时，Worker 会反复试 command，
# 表现和越界写入一样是空转。连续 N 次就直接转成"请求授权"，而不是耗光预算。
AUTHORIZATION_BLOCK_LIMIT = 2
# 返工总轮次上限（F-4）：人工答复会把 repair_until 重置为 cycle+2，等于允许无限续期。
# 这里给一个与"人类回答次数"无关的硬上限，避免 10 轮 8 轮地空转。
MAX_REPAIR_CYCLE = 6
# 普通答复不解除硬上限；只有明确改写任务契约（授权新路径）才能申请有限的人工追加轮次。
# 2026-12-16：真实项目连续遇到 T-03/T-04/T-09 的契约边界、且 T-14 收尾时出现读循环后，
# 把人工上限从 2 提到 3、再提到 4，保留已完成任务继续推进；自动返工的 6 轮硬上限不变。
MAX_HUMAN_REPAIR_EXTENSIONS = 4


def repair_cycle_limit(state):
    """Automatic repair budget plus explicitly human-authorized extensions."""
    used = max(0, min(MAX_HUMAN_REPAIR_EXTENSIONS, int((state or {}).get("human_repair_extensions") or 0)))
    return MAX_REPAIR_CYCLE + used


# 阻断级问题（F-5）：这些必须修完才能交付；提示级问题才允许"带已知问题交付"由人放行。
# 判定口径放在 metrics 里与复盘/证据包共用，这里只做别名，避免两份清单各自漂移。
BLOCKING_REASONS = metrics.BLOCKING_REASONS
# 人工接管任务时登记的证据方法：文件必须真实存在，语义由接管人负责，复盘可区分人与模型。
HUMAN_CHECK_METHOD = "human_confirmed"
# 字面匹配类检查（要求源码里原样出现某段写法/某个键名）只证明"写法一致"，不证明行为。
# S5 真跑取证：模型写了带 docstring 的等价实现（如 round_money()),字面 contains 判负,
# 结果外部卷子 5/5 全过却永远交不出去。口径：外部卷子真跑通过时,这类检查降为提示,
# 只留痕不阻断;卷子没过时保持原样,判据不被架空。
LITERAL_CHECK_METHODS = {"contains", "python_symbol", "json_key"}
# 平台自己记录、不单独构成返工理由的 issue 原因。_review 的客观硬筛要放过它们,
# 否则"提示"会在硬筛那一关又被当成阻断。
# self_test_conflict：模型自写单测红、外部卷子绿——自写测试是"自己给自己出题",
# 写错题不该推翻别人的卷子（ADR-008 原则 1）。
SOFT_ISSUE_REASONS = {"acceptance_registration", "acceptance_literal_mismatch", "self_test_conflict"}
# 提示级里仍不能"带着交付"的两类：它们不是"意见对不上"，而是"证据链本身没闭合"。
# acceptance_registration＝验收矩阵没登记全，review_required＝这轮根本没做独立审查。
# 前两层降级的目的只是"不让提示驱动返工"，不等于"可以不算数就交出去"。
_UNDELIVERABLE_REASONS = {"acceptance_registration", "review_required"}
# 卷子覆盖兜底（ADR-008 原则 1 的代价控制）：卷子通过才给"否决无据意见"的权力，
# 但卷子本身可能只测了 5–6 条。这里用最粗也算得出来的口径——收集到的用例数 / 验收条件数，
# 低于这个比例时**降级不生效**，意见退回旧行为（算硬，该返工返工、该问人问人）。
# 目的不是把题判死，而是拦住"拿两条断言去放过十条验收条件"。
EXTERNAL_COVERAGE_MIN_RATIO = 0.6
# 交付档位（ADR-007 S5）：demo=跑通即可、跳过签收；course=必须人工签收才写回与允许打包。
# 不再设 serious：它此前与 course 行为完全相同，只是标签不同，留着会让"更严格"变成假承诺。
GATE_PROFILES = ("demo", "course")
# 课程档默认强制检查类型（范围取宽）：unit 证明"函数级行为对"，smoke 证明"起来不崩"，
# browser 证明"界面真能点"——三条覆盖交付里最容易被模型用文字糊弄的三类。
# 之所以显式声明而不是只靠 product_checks 的隐含默认：空列表曾经让"课程档到底强制什么"
# 变成一句只能看代码才知道的答案，答辩/交接时说不清。prototype 项目没有 setup/build，
# 所以这两个不列为强制（local-web 档由 profile 的 required_checks 自己声明）。
DEFAULT_COURSE_CHECKS = ("unit", "smoke", "browser")
MAX_TAKEOVER_FILES = 200
PAUSE_REASON_DEFAULT = "用户暂停"
# 单任务产出预算（ADR-007 D3）：把"AI 能写多大"变成可判定的上限，而不是提示词里的请求。
MAX_TASK_FILES = 12
MAX_TASK_LOC = 800
# 测试基线（ADR-007 D5）：首次审查时冻结 tests/ 的内容，之后只允许新增，不允许修改或删除。
TESTS_PREFIX = "tests/"
# 外部卷子（ADR-008）：题库自带、由外部提供的测试目录，置于工作区内、只读。
# 与 TESTS_PREFIX 的差别在这里：tests/ 只比对"基线里已有的文件"，执行期新增一张更松的测试
# 不算篡改；外部卷子是判分的唯一锚，连新增一起算动卷，否则答题人随时能补一张松卷进来。
EXTERNAL_SUITE_ENV = "SE_WORKFLOW_EXTERNAL_SUITE"
# 跑卷子时不该被算进"卷子内容"的目录：执行器自己会往里写缓存（pyc、pytest 缓存），
# 不排除的话，跑一次卷子就把自己判成"动了卷子"（external_tampered）。
EXTERNAL_IGNORE = ("__pycache__", ".pytest_cache", ".behave", ".git", ".mypy_cache")
# 卷子目录不能叫 tests：那是「测试不可变」基线管的目录，两层写保护叠在一起，
# 模型连自己的测试都写不进去，直接变成 F-1 那种"契约拒写无收敛路径"的死锁。
EXTERNAL_RESERVED = ("tests",)
# 上下文预算（ADR-007 S2）：单次注入字符上限，超限按层级丢弃。
MAX_CONTEXT_CHARS = 24000
# 首轮注入的规格节选上限；全文仍可用 read_spec 分页读取。
MAX_SPEC_INJECT = 12000
# 写入范围强制开关：默认开启；置 0 可在排障时退回到"只警告不拒绝"。
STRICT_SCOPE = (os.environ.get("SE_WORKFLOW_STRICT_SCOPE") or "1").strip().lower() not in ("0", "false", "no")
TOOL_ACTIONS = {"list", "read", "read_many", "read_spec", "write", "shell", "command", "criterion", "criteria", "finish", "blocked"}
READ_ACTIONS = ("list", "read", "read_many", "read_spec")
# 与 _shell("syntax", ...) 的三种分支严格对齐：只给这三种文件登记语法检查才可能有结果。
SYNTAX_SUFFIXES = {".py", ".js", ".json"}

# 模型单次输出超过长度上限（finish_reason=length）：属于"写得太长"，不是"任务做不出来"。
# 系统自带两条自愈路径，不需要停下来问用户：
# 1) Worker 自动带着已暂存文件继续一次，并要求小步写入（每次 write 只写一小节/拆多个小文件）；
# 2) 返工时把被截断的任务拆小，并在达到默认返工轮次后继续自动返工（直到 MAX_REPAIR_CYCLE 硬上限）。
OUTPUT_TRUNCATED_HINT = (
    "上次回复达到模型输出长度上限被截断。请改为小步写入：每次 write 只写一个文件的一小节"
    "（正文约 80 行以内），长文档按章节拆成多个文件（例如 docs/contracts/01-xxx.md、02-xxx.md）"
    "逐个写入，不要一次输出整份长文档；已暂存的文件继续沿用。"
)
INVALID_JSON_HINT = "上次回复不完整或不是合法 JSON。请只返回一个精简的合法 JSON action，不要输出长文本或代码块。"


def _is_truncated_output(text: Any) -> bool:
    value = str(text or "")
    return "长度上限" in value or "内容被截断" in value or "输出被截断" in value


def _self_healing_issue(issue: Dict[str, Any]) -> bool:
    """这类失败靠拆小任务/小步写入/自动续跑/自动重试能恢复，不该停下来等用户给处理意见。"""
    reason = str(issue.get("reason") or "")
    message = str(issue.get("message") or "")
    if reason in {"tool_limit", "output_truncated", "invalid_acceptance_check"}:
        return True
    return message.startswith("执行 Agent 达到工具调用上限") or _is_truncated_output(message)


def _truncated_task_ids(state: Dict[str, Any]) -> set:
    return {tid for issue in state.get("issues") or []
            if _is_truncated_output(issue.get("message"))
            for tid in issue.get("task_ids") or []}


class ToolCallLimit(ValueError):
    pass


class InvalidAcceptanceCheck(ValueError):
    pass


class ScopeDeadEnd(ToolCallLimit):
    """契约与任务目标互斥（F-1）：连续被拒写后终断，不再续跑第二次。

    继承 ToolCallLimit 是为了复用"失败即进返工"的既有链路，但调用方必须区别对待：
    续跑只会重复同一批拒绝，等于继续烧预算。
    """


class AuthorizationDeadEnd(ToolCallLimit):
    """未授权跑命令导致的空转（F-3）：连续被拒后终断，转成"请求授权"。

    和 ScopeDeadEnd 一样不能续跑：没授权的情况下续跑只是再被拒一次。
    """


class WorkerFailure(ValueError):
    def __init__(self, error, transcript):
        super().__init__(str(error))
        self.reason = "tool_limit" if isinstance(error, ToolCallLimit) else "execution_error"
        if isinstance(error, ScopeDeadEnd):
            self.reason = "scope_dead_end"
        elif isinstance(error, AuthorizationDeadEnd):
            self.reason = "authorization_dead_end"
        if isinstance(error, LLMPaymentRequired):
            self.reason = "payment_required"
        elif isinstance(error, LLMTimeout):
            self.reason = "model_timeout"
        elif isinstance(error, InvalidAcceptanceCheck):
            self.reason = "invalid_acceptance_check"
        elif isinstance(error, IncompleteModelOutput) and _is_truncated_output(error):
            self.reason = "output_truncated"
        self.actions = [item["action"]["action"] if isinstance(item["action"]["action"], str)
                        and item["action"]["action"] in TOOL_ACTIONS else "unknown" for item in transcript]
        self.transcript = transcript


def _tools_context(state):
    return {"tool_call_limit": TOOL_CALL_LIMIT, "syntax_command": "syntax",
            "commands_authorized": state["allow_tests"],
            "allowed_project_commands": product_checks.available_executables() if state["allow_tests"] else []}


def add_product_verification(result, pipeline, cfg, web_product, profile=None):
    tasks = result["tasks"]
    used_ids = {task["task_id"] for task in tasks}
    index = len(tasks) + 1
    while f"T-{index:02}" in used_ids:
        index += 1
    local = isinstance(profile, dict) and profile.get("key") == "local-web"
    final_task = {
        "task_id": f"T-{index:02}", "title": "完整产品验收", "module": "交付", "kind": "test",
        "suggested_role": "qa", "estimate_days": 1, "priority": "P0", "status": "ready",
        "description": ("汇总项目测试，验证从干净副本启动和真实业务行为，维护项目检查清单和启动说明。"
                        + ("使用真实浏览器完成页面、接口与数据联调。" if web_product else "")
                        + ("这是本地成品：必须使用固定 FastAPI/Jinja/HTMX/SQLite 脚手架，"
                           "保留平台托管的启动器、启动脚本和依赖清单，并保证所有检查可复现。" if local else "")),
        "deliverable": ("workflow-checks.json、项目验收脚本、README.md 和发布验收材料"
                        if local else "workflow-checks.json、项目验收脚本和 README.md"),
        "acceptance_criteria": ["按启动说明准备并启动应用，关键业务操作通过"]
                              + (["本地发布包可解压、创建环境、初始化数据库并启动",
                                  "五类必需检查全部通过，浏览器验收不请求外部网络"] if local else []),
        "depends_on": [task["task_id"] for task in tasks],
        "source_refs": [{"req_id": req["req_id"], "section": req.get("section", ""),
                         "line": req.get("line", 0), "quote": req["text"]} for req in result["spec"]["requirements"]],
        "origin": "rule",
        "product_verification": True,
    }
    planned = pipeline.reorchestrate({**result, "tasks": [*tasks, final_task]}, cfg)
    if planned.get("ok"):
        planned["product_verification_id"] = final_task["task_id"]
    return planned


def _check_external_suite(suite, release_key):
    """外部卷子的入口校验：不管从参数、环境变量还是 project 配置进来，都必须过这一道。

    这两条都是"跑起来才发现"的死局，所以放在 start() 里，而不是只放在 stage_external_suite：
      ① 卷子落在 tests/：那是「测试不可变」基线管的目录，_in_external_suite 的拒写又不适用授权放开，
         模型连自己的测试都写不进去，直接变成 F-1 那种"契约拒写无收敛路径"。
      ② 本地成品 + 外部卷子同开：脚手架的 app/templates/index.html 是 Jinja 模板（{% extends %}），
         E2EDev 卷子用 file:// 断言静态结构必然 0/6；本地成品的 unit 检查是 `python -m pytest -q`
         在工作区根跑，会把卷子的 test_*.py 一起收集，题没做出来时 unit 永远红。
         两套判定口径混在一个分数里没有意义，所以宁可在这里就拒。
    """
    if not suite:
        return
    # Windows 上 tests\ 和 tests/ 是同一个目录、Tests 和 tests 也是同一个目录，
    # 比较前统一分隔符并转小写，否则改个斜杠或大小写就绕过去了。
    head = suite.replace("\\", "/").strip("/").split("/")[0].lower()
    if head in EXTERNAL_RESERVED:
        raise ValueError("外部卷子不能放在 %s/：那是「测试不可变」基线的地盘，两层写保护叠起来"
                         "模型会一条测试都写不了。换个名字（exam/、features/）" % head)
    if release_key == "local-web":
        raise ValueError("本地成品模式不能同时挂外部卷子：脚手架 index.html 是 Jinja 模板，"
                         "file:// 断言必然假失败；本地成品的 unit 检查还会把卷子 test_*.py 一起收集。"
                         "跑分用原型模式，验收用本地成品，二选一")


def validate_external_suite(suite, release_key="prototype"):
    """对外入口：挂卷按钮走的不是 start()，但必须过同一条校验。

    否则「卷子不能放 tests/」「本地成品不能挂卷子」这两道只在开始执行时生效，
    走按钮挂上去的配置要等审查阶段才炸——那时人已经以为挂好了。
    """
    _check_external_suite(suite, release_key)


def start(spec_text, result, allow_tests=False, require_product_checks=False, web_product=False, gate_profile=None,
          external_suite=None, release_profile=None, required_check_kinds=None, design=None):
    spec = result["spec"]
    tasks = copy.deepcopy(result["tasks"])
    for task in tasks:
        augment_task_scope(task)
    criteria = []
    for task in tasks:
        tid = task["task_id"]
        criteria.extend(_criterion(f"{tid}-AC{i}", tid, text, "plan", task.get("source_refs", []))
                        for i, text in enumerate(task["acceptance_criteria"], 1))
    # 规格级验收：优先用第 8 章的结构化条目（编号/前置/动作/期望/验证方式/优先级）。
    # 以前这里只读 spec["acceptance"]——那是把表格拍平成一行后的文本，验证方式和优先级
    # 两列在进入执行链路的一刻就丢了，于是"怎么验"只能靠模型自己猜。
    # id 仍按序号生成 SPEC-AC{n}（不再带条目编号里的连字符），保证老会话的 checks 键可对齐；
    # 第 8 章自己的编号另存 spec_item_id，供追溯矩阵与证据引用。
    structured = [item for item in (spec.get("acceptance_items") or []) if isinstance(item, dict)]
    if structured:
        for i, item in enumerate(structured, 1):
            criterion = _criterion(f"SPEC-AC{i}", "", acceptance_items.render_line(item), "spec", [])
            criterion["method"] = str(item.get("verify") or "").strip() or "审查证据"
            criterion["priority"] = str(item.get("priority") or "").strip()
            criterion["spec_item_id"] = str(item.get("id") or "").strip()
            criterion["precondition"] = str(item.get("precondition") or "").strip()
            criterion["expected"] = str(item.get("expected") or criterion["text"]).strip()
            criteria.append(criterion)
    else:
        criteria.extend(_criterion(f"SPEC-AC{i}", "", text, "spec", [])
                        for i, text in enumerate(spec["acceptance"], 1))
    # 施工图验收映射是「验证标准单一来源」：有施工图时，把每条映射派生为可引用的验收条件，
    # Worker 只能引用这些条件登记检查，不能自己另造"算对"的标准。
    if isinstance(design, dict) and design:
        for i, row in enumerate(design.get("acceptance_map") or [], 1):
            if not isinstance(row, dict):
                continue
            req = str(row.get("requirement") or "").strip()
            crit = str(row.get("criteria") or "").strip()
            if not req and not crit:
                continue
            text = f"{req} → {crit}" if req and crit else (req or crit)
            # 映射到具体模块时绑定到该模块的任务，便于按任务筛选；映射不到就作为全局条件。
            bound = ""
            for task in tasks:
                if req and req in str(task.get("title") or "") + str(task.get("module") or ""):
                    bound = task["task_id"]
                    break
            criteria.append(_criterion(f"DESIGN-AC{i}", bound, text, "design", []))
    # 冻结清单与流程一共用同一口径（discussion_obs.freeze_manifest）：strip 后哈希 + 字数 + 依赖引用，
    # 这样流程一产出的清单能被流程二直接复核，不会出现"两边各算一套哈希、互判漂移"（P0）。
    freeze = discussion_obs.freeze_manifest(spec_text, source="workflow-start")
    release = release_profile if isinstance(release_profile, dict) else {"key": "prototype"}
    suite = str(external_suite or os.environ.get(EXTERNAL_SUITE_ENV) or "").replace("\\", "/").strip().strip("/")
    _check_external_suite(suite, release.get("key"))
    profile = gate_profile if gate_profile in GATE_PROFILES else "course"
    # 课程档没显式声明强制检查类型时，落到宽口径默认（unit + smoke + browser）。
    # demo 档保持空：演示只求跑通，不该因为缺一场浏览器验收就判失败。
    kinds = list(required_check_kinds or [])
    if not kinds and profile == "course":
        kinds = list(DEFAULT_COURSE_CHECKS)
    return {"status": "execute", "spec_text": spec_text, "spec_version": freeze["sha256"],
            "spec_freeze": freeze,
            "spec": spec, "tasks": tasks, "plan": result["plan"], "criteria": criteria, "checks": {},
            # 已批准施工图的结构化结论：随交付会话传下去，执行 Agent 写代码时按同一套约束落地。
            # 只接受非空 dict；不传或旧会话没有该字段时行为与原来完全一致。
            "design": design if isinstance(design, dict) and design else None,
            "cycle": 1, "batch": 0, "done": [], "issues": [], "history": [], "files": {}, "changes": {},
            "question": "", "answer": "", "allow_tests": allow_tests,
            "require_product_checks": require_product_checks, "web_product": web_product,
            "product_verification_id": result.get("product_verification_id"),
            "review_digest": "", "review_keys": [], "stall_rounds": 0,
            "paused": False, "pause_reason": "", "paused_at": "", "paused_batch": None,
            # 档位（ADR-007 S5）：demo 不要求签收，course 必须人工签收才放行写回与打包
            "gate_profile": profile,
            "release_profile": release,
            "required_check_kinds": kinds,
            "signoff": None, "impact_scope": [],
            # 外部卷子（ADR-008）：路径相对工作区根；baseline 首次审查时冻结，blocks 记被拒写入。
            "external_suite": suite,
            "external_baseline": None, "external_blocks": [],
            "takeovers": {}, "interactions": []}


def _criterion(identifier, tid, text, source, refs):
    return {"id": identifier, "task_id": tid, "text": text, "origin": source, "source_refs": refs,
            "method": "审查证据", "expected": text}


def _context(state, task=None):
    """按层级组织注入上下文（ADR-007 S2）：产品层 → 需求层 → 任务层 → 证据层。

    不再注入整份 `specification`（最大字符来源）；规格原文走 read_spec 分页按需读取，
    首轮另由 _run_worker 注入不超过 MAX_SPEC_INJECT 的节选。
    """
    spec = state["spec"]
    result = {"spec_version": state["spec_version"], "product": spec["product"], "goal": spec["goal"],
              "constraints": spec["constraints"], "acceptance": (spec.get("acceptance") or [])[:20],
              "issues": (state.get("issues") or [])[:10],
              "user_answer": state["answer"], "workspace_files": sorted(state["files"])[:200]}
    if isinstance(state.get("release_profile"), dict) and state["release_profile"].get("key") == "local-web":
        result["release_profile"] = {
            "key": state["release_profile"].get("key"),
            "stack": state["release_profile"].get("stack") or {},
            "constraints": state["release_profile"].get("constraints") or [],
        }
    if task:
        refs = {ref["req_id"] for ref in task.get("source_refs", [])}
        result.update(task=task, requirements=[r for r in spec["requirements"] if r["req_id"] in refs],
                      criteria=[c for c in state["criteria"] if not c["task_id"] or c["task_id"] == task["task_id"]],
                      # 不是每条 issue 都指向具体任务（会话级提示就没有 task_ids），
                      # 以前这里硬取 issue["task_ids"]，一条这样的提示进来整个执行线程就 KeyError。
                      issues=[issue for issue in state["issues"] if issue.get("reason") != "model_timeout"
                              and (not (issue.get("task_ids") or []) or task["task_id"] in (issue.get("task_ids") or []))])
        if isinstance(state.get("design"), dict) and state["design"]:
            # 与 execute() 共用同一个约束块生成器，保证两条写码链路的施工图口径一致。
            result["design_constraints"] = _design_block(state["design"], task)[:6000]
    else:
        result.update(requirements=spec["requirements"], criteria=state["criteria"])
    return result


def _context_chars(context):
    return len(json.dumps(context, ensure_ascii=False))


def _fit_context(state, context):
    """上下文预算（ADR-007 S2）：超过 MAX_CONTEXT_CHARS 就按层级丢弃，并留痕。

    丢弃顺序固定为 工作区文件清单 → 问题明细 → 需求正文截断，
    保证"产品/目标/约束/版本"这类判定依据永远最后被牺牲。
    统计写进 state["context_stats"]，由批次结束时统一发 context.budget 事件。
    """
    before = _context_chars(context)
    steps = []
    if before > MAX_CONTEXT_CHARS and context.get("workspace_files"):
        context["workspace_files"] = context["workspace_files"][:50]
        steps.append("workspace_files:50")
    if _context_chars(context) > MAX_CONTEXT_CHARS and context.get("workspace_files"):
        context["workspace_files"] = []
        steps.append("workspace_files:0")
    if _context_chars(context) > MAX_CONTEXT_CHARS and context.get("issues"):
        context["issues"] = [{key: value for key, value in issue.items() if key != "actions"}
                             for issue in context["issues"][-5:]]
        steps.append("issues:5")
    if _context_chars(context) > MAX_CONTEXT_CHARS and context.get("requirements"):
        context["requirements"] = [{**req, "text": str(req.get("text") or "")[:200]}
                                   for req in context["requirements"]]
        steps.append("requirements:200")
    for keep in (60, 20):
        if _context_chars(context) > MAX_CONTEXT_CHARS and isinstance(context.get("requirements"), list) \
                and len(context["requirements"]) > keep:
            context["requirements"] = context["requirements"][:keep]
            steps.append(f"requirements:{keep}")
    after = _context_chars(context)
    stats = state.setdefault("context_stats", {"calls": 0, "max_before": 0, "max_after": 0, "truncated": 0,
                                               "steps": [], "budget": MAX_CONTEXT_CHARS})
    stats["calls"] += 1
    stats["max_before"] = max(stats["max_before"], before)
    stats["max_after"] = max(stats["max_after"], after)
    if steps:
        stats["truncated"] += 1
        for step in steps:
            if step not in stats["steps"]:
                stats["steps"].append(step)
    return context


def _direct_downstream(tids, tasks):
    """只取一层下游：直接依赖这些任务的任务（ADR-007 S4 的影响域算法）。"""
    wanted = set(tids)
    return {task["task_id"] for task in tasks if wanted.intersection(task.get("depends_on") or [])}


def diff_view(state, limit=12, warnings=None):
    """L2 汇总层（ADR-007 S3）：只把需要人决策/异常的行捞出来，其余折叠。

    解决的问题是"报告洪水"——状态里几百条证据不适合直接铺给用户看。
    返回 total（全部异常条数）/ rows（前 limit 条）/ hidden（被折叠的条数）。
    warnings：外部算出的质量告警（如"可执行验收占比过低"），排在最前面。
    """
    rows = [{"kind": "warning", "task": "", "text": str(text)[:120]} for text in (warnings or [])]
    # 只有真正停下来等用户时才把问题/提问列成"待处理"；执行/返工/审查途中系统正在自己处理，
    # 此时把中间态问题糊到用户面前只会造成"为什么又要我处理"的错觉。
    waiting = state.get("status") == "waiting"
    if waiting and (question := str(state.get("question") or "").strip()):
        rows.append({"kind": "decision", "task": "", "text": question[:120]})
    if waiting and not state.get("waiting_for_tests"):
        for issue in state.get("issues") or []:
            owners = issue.get("task_ids") or []
            rows.append({"kind": "issue", "task": owners[0] if owners else "",
                         "text": str(issue.get("message") or "")[:120]})
    for criterion in state.get("criteria") or []:
        # "还没验"不等于"没通过"：只有真正进入过审查/验收（有 history 快照，
        # 或正停在 review / acceptance）才把未验证算异常。执行失败后停在 waiting、
        # 一条审查都没跑过时若把所有条件都列成"未验证"，就会把"需要你决策 121 条"
        # 这种噪音糊到人眼前——实际只有 1 条问题 + 1 条待答复。
        if state.get("history") or state.get("status") in {"review", "acceptance"}:
            if not criterion.get("verified"):
                rows.append({"kind": "unverified", "task": criterion.get("task_id") or "",
                             "text": str(criterion.get("text") or "")[:120]})
    deduped, seen = [], set()
    for row in rows:
        key = (row["kind"], row["task"], row["text"])
        if key in seen:
            continue
        seen.add(key)
        deduped.append(row)
    return {"total": len(deduped), "rows": deduped[:limit], "hidden": max(0, len(deduped) - limit)}


def _path(root, value):
    # 两条错误都要带上具体路径：执行失败记录里只有一句「路径无效」时，
    # 人和模型都只能反复重试同一件事（T-17 就这么连挂 3 轮）。
    rel = _safe_relpath(value)
    if not rel:
        raise ValueError(f"无效的工作区路径：{value}")
    return rel, file_path(root, rel)


def _shell(check, source, suffix):
    """Run a fixed validation command without invoking content as a shell script."""
    if check != "syntax":
        raise ValueError('shell 仅支持 command="syntax" 语法检查；运行测试或项目命令请改用 command，argv 例如 ["python","-m","unittest","discover","-s","tests"]')
    # Isolated Python ignores PYTHONIOENCODING. Decode piped source explicitly.
    if suffix == ".py":
        args = [sys.executable, "-I", "-S", "-c",
                "import sys; compile(sys.stdin.buffer.read().decode('utf-8'), '<artifact>', 'exec')"]
    elif suffix == ".js":
        node = shutil.which("node")
        if not node:
            return {"ok": False, "detail": "Node.js 不可用，无法检查 JavaScript"}
        # 不再用 `node --check -`：stdin 没有扩展名，Node 一律按 CommonJS 解析，
        # 带 import/export 的前端模块会被判 `Unexpected token 'export'`，
        # 再附一条 `Failed to load the ES module` 警告 —— 每个 .js 都白记一条假语法错误，
        # 全堆进「未验证/警告」（dc 的点餐链里 65 条 syntax 就混着这种）。
        # 改成落临时文件、按 .mjs 与 .cjs 各检一次，任一种能过就算语法没错。
        with tempfile.TemporaryDirectory() as probe_dir:
            last = ""
            for ext in (".mjs", ".cjs"):
                probe = Path(probe_dir) / ("probe" + ext)
                probe.write_text(source, encoding="utf-8", newline="")
                proc = subprocess.run([node, "--check", str(probe)], capture_output=True,
                                      timeout=SYNTAX_CHECK_TIMEOUT)
                if proc.returncode == 0:
                    return {"ok": True, "detail": "语法检查通过"}
                last = (proc.stderr or proc.stdout).decode("utf-8", errors="replace")
            lines = [line for line in last.splitlines()
                     if "Failed to load the ES module" not in line and "trace-warnings" not in line]
            return {"ok": False, "detail": ("\n".join(lines) or last)[-1500:]}
    elif suffix == ".json":
        args = [sys.executable, "-I", "-S", "-c", "import json,sys; json.loads(sys.stdin.buffer.read().decode('utf-8'))"]
    else:
        return {"ok": False, "detail": "该文件类型没有语法命令"}
    env = {key: os.environ[key] for key in ("SystemRoot", "WINDIR") if key in os.environ}
    with tempfile.TemporaryDirectory() as cwd:
        proc = subprocess.run(args, input=source.encode("utf-8"), capture_output=True, timeout=SYNTAX_CHECK_TIMEOUT, cwd=cwd, env=env)
    detail = (proc.stderr or proc.stdout).decode("utf-8", errors="replace")
    return {"ok": proc.returncode == 0, "detail": detail[-1500:] or "语法检查通过"}


def _worker(state, task, root, client, number):
    draft = state.get("worker_drafts", {}).get(task["task_id"], {})
    files, checks, transcript = copy.deepcopy((draft.get("files", {}), draft.get("checks", []), draft.get("transcript", [])))
    try:
        try:
            return _run_worker(state, task, root, client, number, transcript, files, checks, TOOL_CALL_LIMIT)
        except (ScopeDeadEnd, AuthorizationDeadEnd):
            # 契约死局 / 未授权跑命令都不续跑：续跑只会把剩下的次数继续撞在同一批拒绝上（F-1、F-3）。
            raise
        except ToolCallLimit:
            if not files:
                raise
            return _run_worker(state, task, root, client, number, transcript, files, checks, TOOL_CONTINUATION_LIMIT)
        except IncompleteModelOutput as error:
            # 模型单次输出过大被截断 / JSON 不完整：不是任务做不出来。自动带着已暂存
            # 文件续跑一次，并明确要求小步写入或输出精简 JSON，不把用户拉进来。
            note = OUTPUT_TRUNCATED_HINT if _is_truncated_output(error) else INVALID_JSON_HINT
            return _run_worker(state, task, root, client, number, transcript, files, checks,
                               TOOL_CONTINUATION_LIMIT, opening_note=note)
    except (ValueError, LLMError, OSError, subprocess.TimeoutExpired) as error:
        failure = WorkerFailure(error, transcript)
        if isinstance(error, (LLMTimeout, InvalidAcceptanceCheck, IncompleteModelOutput)):
            failure.draft = {"files": files, "checks": checks, "transcript": transcript}
        raise failure from error


def _normalize_criterion_id(value):
    """把 T-11-AC1 / t11ac1 / AC-1 / T11_AC1 归成同一个形状，用于容错比对。"""
    return re.sub(r"[^0-9A-Za-z]", "", str(value or "")).upper()


def _resolve_criterion_id(raw, candidates):
    """模型写的验收条件编号常是变体（AC1、T-11-AC1、T11AC1），唯一能对上就认。

    对不上时返回 None，交给调用方决定是报错还是留空；这里绝不猜多解的情况。
    """
    if not candidates:
        return None
    target = _normalize_criterion_id(raw)
    if not target:
        # 没写编号就不替它补：验收条件必须由模型明确指认，否则可能把检查挂到不相干的
        # 已批准条件上，等于偷换验收标准（契约要求见 _design_bound_worker 的告警）。
        return None
    for candidate in candidates:
        if _normalize_criterion_id(candidate.get("id")) == target:
            return candidate
    suffix_hits = [c for c in candidates
                   if _normalize_criterion_id(c.get("id")).endswith(target)
                   or target.endswith(_normalize_criterion_id(c.get("id")))]
    if len(suffix_hits) == 1:
        return suffix_hits[0]
    return None


def _worker_checks(state, task, root, actions, files=None, known_checks=None, skipped=None):
    """把模型提交的验收检查变成可执行的登记项。

    `skipped` 传入一个 list 时，遇到"这个文件类型根本没有语法命令"这类**永远不可能
    成立**的检查就不整批打回，而是收进 skipped 继续处理——否则模型每轮都会再写一条
    一模一样的东西，把工具预算耗在一个执行不了的检查上（T-03 就这样连续撞了好几轮）。
    """
    if not isinstance(actions, list) or len(actions) > MAX_WORKER_CHECKS:
        raise InvalidAcceptanceCheck(f"checks 必须是数组，每个任务最多登记 {MAX_WORKER_CHECKS} 项不同检查")
    checks = []
    tid = task["task_id"]
    known_by_id = {criterion["id"]: criterion for criterion in (state.get("criteria") or [])
                   if isinstance(criterion, dict) and criterion.get("id")}
    # 已绑定施工图时，验收标准来自设计阶段的验收映射，Worker 不得自己定义"算对"。
    design_bound = bool(state.get("design")) and any(
        str(c.get("id") or "").startswith("DESIGN-AC") for c in state.get("criteria") or [])
    # 同一 worker 前几轮新登记的条件还没有落进 state["criteria"]，但已经在其草稿 checks 里。
    # 后续轮次引用这些自建条件时必须可见，否则会误判成"引用了不存在的条件"。
    for item in known_checks or []:
        if not isinstance(item, dict):
            continue
        criterion = item.get("criterion")
        if (isinstance(criterion, dict) and criterion.get("id")
                and criterion.get("task_id") in (tid, "")):
            known_by_id.setdefault(criterion["id"], criterion)
    local_product = (isinstance(state.get("release_profile"), dict)
                     and state["release_profile"].get("key") == "local-web")
    local_hint = (
        "；本地成品脚手架的测试是 pytest 顶层函数，行为验收请改用 project_command，"
        "path 填 workflow-checks.json、expected 填 unit（或相应命令 ID），"
        "不要把 pytest 函数登记成 unit_test"
    ) if local_product else ""
    methods = ("contains", "python_symbol", "json_key", "unit_test", "project_command", "syntax")
    for index, action in enumerate(actions):
        field = f"checks[{index}]"
        if not isinstance(action, dict):
            raise InvalidAcceptanceCheck(f"{field} 必须是对象")
        check, expected, criterion_id = (action.get(key) for key in ("check", "expected", "id"))
        if check not in methods:
            raise InvalidAcceptanceCheck(f"{field}.check 必须是 {'、'.join(methods)} 之一")
        if not isinstance(expected, str) or not expected.strip():
            raise InvalidAcceptanceCheck(f"{field}.expected 必须是非空字符串，unit_test 使用完整测试方法 ID")
        try:
            rel, _ = _path(root, action.get("path"))
        except ValueError as exc:
            raise InvalidAcceptanceCheck(f"{field}.path 无效，须提供工作区内的相对文件路径") from exc
        if check in ("unit_test", "project_command"):
            expected = expected.strip()
        if check == "unit_test":
            module = _test_module(rel)
            if not module:
                # 业务目录里的同置测试（test_*.py）现在也认；连 test_*.py 都不是的文件不能登记 unit_test。
                raise InvalidAcceptanceCheck(
                    f"{field}.path 须是 tests/ 下的 .py 测试文件，或业务目录内的 test_*.py 测试文件"
                    "（例如 tests/test_home.py、backend/materials/test_upload_api.py）"
                )
            if files is None:
                # 没有暂存源码可查时保持旧口径：只能按 path 对应的模块手写完整 ID。
                parts = expected.split(".")
                if (len(parts) < 3 or not all(part.isidentifier() for part in parts)
                        or ".".join(parts[:-2]) != module):
                    raise InvalidAcceptanceCheck(
                        f"{field}.expected 须填写与 path 对应的完整 unittest ID，例如 test_home.HomeTest.test_status"
                        + local_hint
                    )
        if check == "project_command":
            if rel != product_checks.MANIFEST:
                raise InvalidAcceptanceCheck(f"{field}.path 须填写 {product_checks.MANIFEST}")
            if files is None and not re.fullmatch(r"[a-zA-Z0-9_-]{1,40}", expected):
                raise InvalidAcceptanceCheck(f"{field}.expected 须填写清单中的命令 ID，例如 smoke")
        if check == "syntax":
            syntax_suffix = Path(rel).suffix.lower()
            if syntax_suffix not in SYNTAX_SUFFIXES:
                message = (f"{field}（{rel}）：{syntax_suffix or '无扩展名'} 文件没有语法检查命令，"
                           "语法检查只支持 " + "、".join(sorted(SYNTAX_SUFFIXES))
                           + "；要证据请改用 contains（片段）、unit_test 或 project_command")
                if skipped is not None:
                    skipped.append(message)
                    continue
                raise InvalidAcceptanceCheck(message)
            # 写成 python / node / js 意思都一样，归一即可，不必为一个词把整批打回
            expected = "syntax"
        if files is not None:
            try:
                _, _, source = _worker_file(state, root, files, rel)
                if source is None:
                    raise ValueError("文件尚不存在，须先写入或选择已有文件")
                if check == "unit_test":
                    ids = _unit_test_ids(rel, source)
                    if expected not in ids:
                        # 确定性纠正：模型常把 tests/ 目录前缀也写进模块名（tests.e2e.test_x...）
                        # 或只写类.方法；只要去掉常见多余前缀/后缀后唯一命中就自动补全，不整批打回。
                        trimmed = expected[6:] if expected.startswith("tests.") else expected
                        if trimmed in ids:
                            expected = trimmed
                        else:
                            suffix = sorted(test_id for test_id in ids if test_id.endswith("." + trimmed))
                            if len(suffix) == 1:
                                expected = suffix[0]
                            else:
                                leaf = expected.rsplit(".", 1)[-1]
                                leaf_hits = sorted(test_id for test_id in ids
                                                   if test_id.rsplit(".", 1)[-1] == leaf)
                                if len(leaf_hits) == 1:
                                    expected = leaf_hits[0]
                                else:
                                    raise ValueError(
                                        "expected 须填完整测试 ID，请从可选 ID 中选："
                                        + ("、".join(sorted(ids)[:30]) if ids else "（该文件没有 test 开头的测试方法）")
                                    )
                elif check == "project_command":
                    ids = _command_ids(source)
                    if expected not in ids:
                        raise ValueError(
                            "清单未声明该验收命令，可选 ID：" + ("、".join(sorted(ids)) or "（清单中没有命令）")
                        )
                elif check == "python_symbol":
                    if expected not in _python_symbols(source):
                        raise ValueError("该文件未声明此符号，可选符号：" +
                                         "、".join(sorted(_python_symbols(source))[:30]))
                elif check == "contains":
                    if expected not in source:
                        raise ValueError("该文件不包含期望片段")
                elif check == "json_key":
                    data = json.loads(source)
                    if not isinstance(data, dict) or expected not in data:
                        raise ValueError("该 JSON 不包含期望的顶层键")
            except (OSError, ValueError, SyntaxError) as exc:
                hint = local_hint if check == "unit_test" else ""
                raise InvalidAcceptanceCheck(f"{field} {rel}：{exc}{hint}") from exc
        known = known_by_id.get(criterion_id) if criterion_id not in (None, "") else None
        if known is not None and known.get("task_id") not in (tid, ""):
            known = None
        if design_bound and known is None:
            # 施工图已绑定验收映射，Worker 必须引用其中一条（或 plan/spec 派生条件），
            # 不允许自建 T*-EXEC-* 条件来给自己发"通过"。
            allowed_criteria = [c for c in known_by_id.values()
                                if str(c.get("origin")) in {"design", "plan", "spec"}
                                and c.get("task_id") in (tid, "")]
            # 编号写法不同（AC1 / T-11-AC1 / 干脆不写）不该让整批被打回：
            # 唯一能对上就认，对不上才问。先只看本任务专属的条件，
            # 否则 AC1 会同时命中 DESIGN-AC1 和 T-03-AC1，白白判成歧义。
            resolved = (_resolve_criterion_id(
                            criterion_id, [c for c in allowed_criteria if c.get("task_id") == tid])
                        or _resolve_criterion_id(criterion_id, allowed_criteria))
            if resolved is None:
                allowed = [cid for cid, c in known_by_id.items()
                           if str(c.get("origin")) in {"design", "plan", "spec"}
                           and c.get("task_id") in (tid, "")]
                if not _normalize_criterion_id(criterion_id):
                    # 一个字都没写编号：必须让它明确指认，不能替它挑（挑错就等于偷换验收标准）。
                    raise InvalidAcceptanceCheck(
                        f"{field}.id 必须引用已批准的验收条件，不能自定义标准。"
                        + ("可选：" + "、".join(allowed[:20]) if allowed else "当前任务没有可引用的验收条件")
                    )
                # 写了编号但对不上：多半是写法问题。只为这一条把整批退回，模型下一轮
                # 往往原样再交，白烧一轮；收进 skipped 让任务继续跑其余检查。
                if skipped is not None:
                    skipped.append(f"{field}.id「{criterion_id}」对不上本任务的已批准条件"
                                   "（可选：" + "、".join(allowed[:10]) + "），已忽略该条")
                    continue
                raise InvalidAcceptanceCheck(
                    f"{field}.id 必须引用已批准的验收条件，不能自定义标准。"
                    + ("可选：" + "、".join(allowed[:20]) if allowed else "当前任务没有可引用的验收条件")
                )
            known = resolved
        label = action.get("text")
        if known is None:
            # 能自己纠正的不要卡住问用户：引用不存在的条件 ID 或没给 text 时，
            # 只要检查本身（check/path/expected）合法，就自动登记为新增验收条件并补可读说明。
            if not isinstance(label, str) or not label.strip():
                label = f"{check} 检查 {rel}：{expected}"
        key = known["id"] if known else f"{tid}-EXEC-{hashlib.sha256(label.strip().encode()).hexdigest()[:10]}"
        criterion = known or _criterion(key, tid, label.strip(), "executor", task.get("source_refs", []))
        known_by_id.setdefault(key, criterion)
        checks.append({"criterion": criterion,
                       "task_id": tid, "path": rel, "method": check, "expected": expected})
    return checks


def _command_ids(source):
    data = json.loads(source)
    entries = data.get("commands") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise ValueError("命令清单需要 commands 数组")
    return {entry["id"] for entry in entries if isinstance(entry, dict) and isinstance(entry.get("id"), str)
            and entry.get("kind") in {"unit", "smoke", "browser"}}


def _worker_history(transcript):
    """Keep the latest copy of each identical read result in the model context."""
    history = []
    seen = set()
    for entry in reversed(transcript[-14:]):
        action = entry["action"]
        if action["action"] in READ_ACTIONS:
            key = json.dumps(entry, ensure_ascii=False, sort_keys=True)
            if key in seen:
                entry = {**entry, "result": "同一读取结果见后面的记录"}
            else:
                seen.add(key)
        history.append(entry)
    return list(reversed(history))


def _worker_file(state, root, files, value):
    rel, path = _path(root, value)
    content = files.get(rel)
    if content is None and rel in state["files"] and os.path.isfile(io_path(path)):
        content = workspace_read(path)
    return rel, path, content


def _ask_with_timeout_retry(client, role, instruction, context):
    try:
        return ask(client, role, instruction, context)
    except LLMTimeout:
        return ask(client, role, instruction, context)


def _write_streak(transcript):
    """统计最近一次 write 的路径被覆盖写入的次数（≥2 表示在反复重写同一文件）。"""
    writes = {}
    for entry in transcript:
        action = entry["action"]
        if action["action"] == "write":
            path = action.get("path")
            writes[path] = writes.get(path, 0) + 1
    last = transcript[-1]["action"].get("path") if transcript else None
    return writes.get(last, 0)


def _read_streak(transcript):
    reads, repeats = {}, 0
    for entry in transcript:
        if entry["action"]["action"] not in READ_ACTIONS:
            reads.clear()
            repeats = 0
            continue
        action = entry["action"]
        if action["action"] == "read_many":
            results = entry.get("result")
            if not isinstance(results, dict):
                continue
        elif action["action"] == "read":
            results = {action.get("path"): entry.get("result")}
        else:
            results = {json.dumps(action, ensure_ascii=False, sort_keys=True): entry.get("result")}
        if any(key not in reads or reads[key] != result for key, result in results.items()):
            repeats = 0
            reads.update(results)
        else:
            repeats += 1
    return repeats


def _run_worker(state, task, root, client, number, transcript, files, added, budget, opening_note=""):
    tid = task["task_id"]
    kind = detect_project_kind(state["spec_text"])
    main = plan_task_file(task, number, kind)
    local_product = (isinstance(state.get("release_profile"), dict)
                     and state["release_profile"].get("key") == "local-web")
    allowed_scope, forbidden_scope = _task_scope(task, state)
    test_probe = "tests/test_probe.py"
    tests_allowed = (not allowed_scope or any(
        pattern.startswith("tests/") or fnmatch.fnmatchcase(test_probe, pattern)
        for pattern in allowed_scope
    ))
    if any(fnmatch.fnmatchcase(test_probe, pattern) for pattern in forbidden_scope):
        tests_allowed = False
    if tests_allowed:
        scope_rule = "只能写本任务允许范围内的文件；范围外的写入会被拒绝。"
    else:
        scope_rule = (
            "只能写本任务允许范围内的文件；测试文件由测试任务负责，本任务不要新建或修改 "
            "tests/ 下的文件；行为验证使用允许范围内的检查或已有项目命令。"
        )
    design_rule = (
        " 用户上下文里的 design_constraints 来自已批准施工图，是硬约束：接口、数据模型、验收映射必须落实，"
        "草案/待定标记不得原样写进代码。"
        if isinstance(state.get("design"), dict) and state["design"] else ""
    )
    if not client:
        return {main: _template_content(task, main, kind)}, [], []
    if state.get("require_product_checks"):
        verification = (
            '完整产品验收任务维护 workflow-checks.json，格式为 '
            '{"commands":[{"id":"unit","kind":"unit","argv":["python","-m","unittest","discover","-s","tests"]}]}。'
            '可按顺序加入 setup、build，必须有 unit 和 smoke。smoke 要在干净副本启动真实应用并检查关键行为，'
            '随后关闭进程。网页应用还必须有 browser 命令，使用真实浏览器从页面验证公开的关键流程及规格要求的持久化。'
            '命令 ID 保持 unit、smoke、browser，便于其他任务引用。README.md 包含依赖、数据初始化、启动和测试步骤。'
            '用 project_command 验收时，path 填 workflow-checks.json，expected 填命令 ID。'
        )
        if local_product:
            verification = (
                "本地成品模式：只允许使用脚手架和固定的 Python/FastAPI/Jinja2/HTMX/SQLite 技术栈，"
                "不要引入 React、Node 构建、其他框架、云数据库或外部服务。项目已提供 start.bat、"
                "launcher.py、requirements.lock、requirements-dev.lock、workflow-checks.json；"
                "不要改写启动器和依赖清单。保留 workflow-checks.json 中原始六条命令的 id/kind/argv，"
                "只能追加新检查，不能删除或降级 setup/build/unit/smoke/browser；业务验收通过扩展 "
                "scripts/smoke.py 和 scripts/browser_check.py 完成。检查命令必须使用 project_python 运行"
                "项目虚拟环境，setup 先创建 .venv 再安装依赖。所有命令从干净副本可复现；"
                "smoke 必须覆盖主业务路径并含反向用例，browser 必须使用真实浏览器并拦截外部网络请求。"
                "README.md 必须包含依赖、数据目录、启动和测试说明。"
            )
        if tid != state["product_verification_id"]:
            verification += "本任务实现和测试分配给你的功能。引用项目命令前，清单必须已有该命令。"
        else:
            # 验证质量要求（ADR-007 S5）：冒烟必须打主路径，不能只测"能启动"
            verification += (
                "本任务的 smoke 命令必须覆盖主业务路径（例如 录入 → 查询 → 汇总），"
                "至少断言两处真实数据变化或接口返回，不得只做“能启动/页面能打开”的浅检查；"
                "再补一条反向用例（非法输入或越权操作必须被拒绝）。"
            )
            verification += (
                "这是完整产品验收任务，脚手架和前置业务任务已完成：不要重新读取整个项目来重新实现或复验全部源码。"
                "优先只核对 workflow-checks.json、README.md、scripts/smoke.py、scripts/browser_check.py；"
                "已有五类命令满足要求时直接登记 project_command 验收并提交。若无需改代码，至少更新 README.md "
                "的验收记录后 finish，不要反复 read_many。"
            )
    else:
        verification = '测试任务提交 tests/test_*.py 标准库 unittest 用例。行为验收用 unit_test，expected 为完整测试 ID。'
    tools = _tools_context(state)
    continued = bool(transcript)
    check_error = next((entry["check_error"] for entry in reversed(transcript) if "check_error" in entry), "")
    rejected = next((entry.get("rejected_checks") for entry in reversed(transcript)
                     if entry.get("rejected_checks") is not None), None)
    context = _context(state, task)
    first_turn_spec = state["spec_text"][:MAX_SPEC_INJECT]
    scope_blocks = 0
    command_blocks = 0
    read_rescued = False
    # 只允许写文档的任务：事实来源是设计规格，没有源码可读。反复读通常就是模型在找不存在的实现。
    doc_only = bool(allowed_scope) and all(
        pattern.startswith("docs/") or pattern.endswith(".md") for pattern in allowed_scope)

    def _gate_command():
        """未授权跑命令的闸门（F-3）：连续被拒即熔断，避免把预算耗在同一个"未授权"上。"""
        nonlocal command_blocks
        if state["allow_tests"]:
            return None
        command_blocks += 1
        if command_blocks >= AUTHORIZATION_BLOCK_LIMIT:
            raise AuthorizationDeadEnd(
                f"{tid} 连续 {command_blocks} 次要求运行项目命令，但本会话没有勾选"
                "“允许运行项目命令和测试”。请授权后继续，或把该任务改成只写代码与自检。")
        return {"ok": False, "detail": "用户尚未授权运行项目命令"}

    for index in range(budget):
        final_turn = index == budget - 1
        repeated_reads = _read_streak(transcript)
        guidance = (" " + opening_note) if opening_note else ""
        if repeated_reads:
            guidance += (" 已多次读到完全相同的内容：下一次相同的读取会被直接跳过，"
                         "请改用 write 写出实现，或 finish 提交。")
        if doc_only and (repeated_reads or not files):
            guidance += (" 本任务只产出文档，事实都在设计规格里，源码此时可能尚未实现："
                         "不要再读源码目录或重复读同一段规格，直接按已读到的规格 write 文档。")
        if _write_streak(transcript) >= 2:
            guidance += " 同一文件已被多次覆盖写入，请勿反复重写该路径；内容已完整就直接 finish 提交，需要其他产物再 write 新路径。"
        if final_turn:
            guidance += " 这是提交专用调用，只允许返回 finish 或 blocked。剩余验收检查可放进 finish.checks。"
        elif not files:
            guidance += " 尚无暂存文件，请尽快 write，finish 需要至少一个文件。"
        if local_product:
            behavior_rule = (
                "本地成品脚手架使用 pytest 顶层函数。行为验收请用 project_command，path 填 "
                "workflow-checks.json、expected 填清单命令 ID（单测用 unit）；不要用 unit_test "
                "登记 pytest 函数。只有把测试写成 unittest.TestCase 类时才用 unit_test，expected "
                "填 test_file.Class.method。"
            )
        else:
            behavior_rule = (
                "行为测试用 unit_test：测试文件优先写 tests/test_*.py（ID 前缀为去掉 tests/ 的模块名，"
                "如 tests/test_home.py → test_home.HomeTest.test_status）；任务契约限定业务目录时写同目录 test_*.py"
                "（ID 前缀为全路径点分名，如 backend/materials/test_upload_api.py → "
                "backend.materials.test_upload_api.UploadApiTest.test_x）。"
            )
        action = _ask_with_timeout_retry(client, f"执行 Agent {tid}",
                     '用工具完成任务。每次只返回一个 action。不要使用 <tool_call>、<function> 等工具标签或 Markdown 代码块，直接输出 JSON 对象。list；read(path)；'
                     'read_many(paths=[最多 4 个相关文件的路径])；read_spec(requirement_id，'
                     '省略则读取原始设计规格的一段，可用 offset 翻页)；write(path,content)；'
                     'shell(path,command="syntax") 只做语法检查，不要在 shell 里跑测试；运行测试或项目命令用 command(argv 参数数组，如 ["python","-m","unittest","discover","-s","tests"])；'
                     'criterion(id="可选的已有条件ID",text="新增条件时必填",path,'
                     'check="contains|python_symbol|json_key|unit_test|project_command|syntax",expected)；'
                     'criteria(checks=[多个 criterion 参数对象])；finish(可带 checks 数组一起提交)；blocked(question)。'
                     'write 添加或覆盖一个文本文件，先读取相关文件。只添加实际可验证的检查，优先批量登记。'
                     '不能复用任务写入的文字充当行为证据。至少写入一个文件，项目入口采用规格适用的技术栈。'
                     'command 只使用 allowed_project_commands 中的程序。HTTP 检查可使用 Python urllib.request。'
                     '首轮提供设计规格节选（超长部分用 read_spec 分页读取），后续保留本任务的要求，其他规格条目可随时用 read_spec 查询。'
                     '已知需要多个文件时使用 read_many。workspace_files 已列出工作区文件；除非缺少所需路径，否则跳过 list。'
                     '写入工具已确认暂存，无需重读确认。'
                     '若 previous_check_error 非空，暂存文件和已登记检查仍有效，请纠正并重新提交整组被拒绝的检查；'
                     'previous_rejected_checks 是上轮被拒的原始提交（反例），'
                     'valid_check_targets 列出了暂存文件里真实存在的测试 ID 与清单命令 ID，请直接从中选。'
                     '必须覆盖你负责的计划验收条件，并为实际支持的规格验收条件注册检查。'
                     + scope_rule + behavior_rule + verification + design_rule + guidance,
                     {**_fit_context(state, {**context, **({"specification": first_turn_spec} if not transcript else {})}),
                      "suggested_path": main, "tool_history": _worker_history(transcript),
                      "actions_used": len(transcript), "actions_remaining": budget - index,
                      "continuing_draft": continued, "submission_only": final_turn,
                      "previous_check_error": check_error,
                      **({"previous_rejected_checks": rejected} if rejected is not None else {}),
                      **({"valid_check_targets": _available_check_targets(state, files)} if check_error else {}),
                      "draft_files": sorted(files), "registered_criteria": sorted({check["criterion"]["id"] for check in added}),
                      **tools})
        name = action.get("action")
        if (name == "finish" and files) or (name in ("criterion", "criteria") and not final_turn):
            submitted = [action] if name == "criterion" else action.get("checks", [] if name == "finish" else None)
            skipped_checks = []
            try:
                checks = _worker_checks(state, task, root, submitted, files, added, skipped_checks)
                if check_error and not checks:
                    raise InvalidAcceptanceCheck(check_error)
                if skipped_checks and not checks and not added:
                    # 一条都没登记成功时不能当成"任务已完成"，否则这个任务等于没有任何验收。
                    raise InvalidAcceptanceCheck(
                        "本轮提交的验收检查全部无法登记：" + "；".join(skipped_checks[:3])
                        + "。请按上面的提示改写，或改用 contains / unit_test / project_command"
                    )
                new_checks = []
                for check in checks:
                    if check not in added and check not in new_checks:
                        new_checks.append(check)
                if len(added) + len(new_checks) > MAX_WORKER_CHECKS:
                    raise InvalidAcceptanceCheck(f"本任务最多登记 {MAX_WORKER_CHECKS} 项不同检查")
                if name == "finish" and state.get("require_product_checks"):
                    registered = {check["criterion"]["id"] for check in (*added, *new_checks)}
                    missing = [c["id"] for c in context["criteria"] if c["task_id"] == tid and c["id"] not in registered]
                    if missing:
                        # Keep the valid checks from this submission while the worker fills the gaps.
                        added.extend(new_checks)
                        raise InvalidAcceptanceCheck("提交前须补齐本任务的验收登记：" + "、".join(missing))
            except InvalidAcceptanceCheck as exc:
                check_error = str(exc)
                rejected = _clip_checks(submitted)
                transcript.append({"action": {"action": name}, "rejected_checks": rejected,
                                   "result": {"error": check_error}, "check_error": check_error})
                continue
            added.extend(new_checks)
            check_error = ""
            if name == "finish":
                return files, added, transcript
            keys = [check["criterion"]["id"] for check in checks]
            payload = keys[0] if name == "criterion" else keys
            if skipped_checks:
                # 必须让模型看见「这条我没收」：否则它以为登记成功，下一轮继续原样提交。
                payload = {"registered": payload, "ignored": skipped_checks,
                           "hint": "被忽略的检查不会被执行，不要重复提交同一条；需要证据请换 contains / unit_test / project_command"}
            transcript.append({"action": {"action": name}, "result": payload,
                               "check_error": ""})
            continue
        entry = {"action": {k: v for k, v in action.items() if k != "content"}}
        entry["action"]["action"] = name
        transcript.append(entry)
        if name == "blocked":
            raise ValueError(str(action.get("question") or "执行 Agent 请求用户决策"))
        if name == "finish":
            answer = "无法提交：没有暂存文件。请使用 write 保存实现后再提交。"
            if final_turn or sum(item["action"]["action"] == "finish" for item in transcript) > 1:
                entry["result"] = answer
                raise ToolCallLimit(answer)
        elif final_turn:
            answer = "提交专用调用，未执行该操作"
        elif name == "list":
            answer = sorted(set(state["files"]) | set(files))[:500]
        elif name == "read_many":
            paths = action.get("paths")
            if not isinstance(paths, list) or not 1 <= len(paths) <= 4:
                raise ValueError("批量读取须提供 1–4 个文件路径")
            answer = {}
            for value in paths:
                rel, _, content = _worker_file(state, root, files, value)
                answer[rel] = content if content is not None else "文件不存在"
        elif name == "command":
            denied = _gate_command()
            answer = denied if denied else product_checks.run_worker_command(root, files, action.get("argv"))
        elif name == "read_spec":
            req_id = action.get("requirement_id")
            offset = action.get("offset", 0)
            if type(offset) is not int or offset < 0:
                raise ValueError("规格读取位置无效")
            answer = ([r for r in state["spec"]["requirements"] if r["req_id"] == req_id]
                      if req_id else state["spec_text"][offset:offset + 12_000])
        elif name in ("write", "read", "shell"):
            rel, path, content = _worker_file(state, root, files, action.get("path"))
            if name == "read":
                answer = content if content is not None else "文件不存在"
            elif name == "write":
                if rel == state.get("spec_relative"):
                    raise ValueError("本次交付使用的设计规格由工作流保存")
                value = action.get("content")
                if not isinstance(value, str) or len(value.encode()) > MAX_FILE_BYTES:
                    raise ValueError("文件内容无效")
                allowed, forbidden = _task_scope(task, state)
                budget_error = _write_budget_error(files, rel, value)
                if _in_external_suite(state, rel):
                    # 判分依据不能被答题人改（ADR-008）：这里不适用"授权即可放开"，
                    # 因为放开外部卷子等于让被考的人改考卷，门就白设了。
                    blocks = state.setdefault("external_blocks", [])
                    blocks.append({"task_id": tid, "path": rel, "cycle": state.get("cycle", 1)})
                    del blocks[:-20]
                    answer = (f"拒绝写入 {rel}：该路径属于外部卷子目录 {state['external_suite']}，"
                              "由工作流保护。请改被测代码，不要改判分依据。")
                elif STRICT_SCOPE and not _in_scope(rel, allowed, forbidden):
                    # 越界写入不是"提示一下"：文件不落盘，并计入 scope_violations 供度量（ADR-007 D4）。
                    violations = state.setdefault("scope_violations", [])
                    violations.append({"task_id": tid, "path": rel, "cycle": state.get("cycle", 1)})
                    del violations[:-50]
                    scope_blocks += 1
                    if scope_blocks >= SCOPE_BLOCK_LIMIT:
                        # 连续越界写入：把"再试一次"换成"交出去重排/裁定"，止损在 2 次以内。
                        raise ScopeDeadEnd(
                            f"{tid} 连续 {scope_blocks} 次写入被任务契约拒绝（最近一次 {rel}，"
                            f"允许范围 {'、'.join(allowed[:3]) or '未声明'}）。本任务连续尝试写允许范围外的文件；"
                            "如该文件确属任务目标，请放开写入路径或调整契约，否则请让任务只完成允许范围内的实现。")
                    answer = (f"拒绝写入 {rel}：不在本任务允许范围内（{'、'.join(allowed[:3])}）。"
                              "只写本任务需要的文件；确需越界请用 blocked 说明原因。")
                elif rel == product_checks.MANIFEST:
                    try:
                        product_checks.validate_manifest(
                            json.loads(value), state.get("web_product"),
                            required_kinds=state.get("required_check_kinds"),
                        )
                    except (ValueError, json.JSONDecodeError) as exc:
                        answer = f"拒绝写入 {rel}：{exc}"
                    else:
                        files[rel] = value
                        answer = "已暂存"
                elif budget_error:
                    answer = f"拒绝写入 {rel}：{budget_error}"
                else:
                    files[rel] = value
                    answer = "已暂存"
            else:
                if content is None:
                    answer = "文件不存在"
                elif isinstance(action.get("command"), list):
                    denied = _gate_command()
                    answer = denied if denied else product_checks.run_worker_command(root, files, action.get("command"))
                else:
                    answer = _shell(action.get("command"), content or "", path.suffix.lower())
        else:
            answer = "未知操作，或还没有写入文件"
        entry["result"] = answer
        if not final_turn and name in READ_ACTIONS and _read_streak(transcript) >= MAX_REPEATED_READS:
            # 第一次撞上重复读不判死。模型卡住多半是"想再确认一遍再动手"，
            # 这时候直接掐掉整个任务，代价是一个任务白跑一轮；而把这次读的结果换掉，
            # 等于强制它换个动作（再读也读不到新东西），并把"该动手了"写进上下文。
            # 纠正过一次还原地打转，才终止调用省额度。
            if not read_rescued:
                read_rescued = True
                if doc_only:
                    entry["result"] = ("本次读取已跳过：本任务只产出文档，事实都在设计规格里，"
                                       "同一处再读也不会出现新内容。请立刻用 write 写出文档，"
                                       "或直接 finish 提交。")
                else:
                    entry["result"] = ("本次读取已跳过：你已连续读到完全相同的内容，再读一次也还是这个结果。"
                                       "请立刻用 write 写出本任务需要的文件，或直接 finish 提交。")
            else:
                raise ToolCallLimit("执行 Agent 连续重复读取相同内容，未继续实现或提交，已结束本次调用以节省额度。")
    if check_error and (continued or not files):
        raise InvalidAcceptanceCheck(check_error)
    if not files:
        raise ToolCallLimit(f"执行 Agent 用完 {len(transcript)} 次工具操作，仍未暂存任何文件。")
    if continued:
        # 兜底提交：续跑仍未主动 finish、但已有暂存产物时，先提交当前内容交审查阶段核验，
        # 避免弱模型反复重写同一文件、始终不收尾而卡死整条链路。
        transcript.append({"action": {"action": "finish"}, "result": "budget_salvage"})
        return files, added, transcript
    raise ToolCallLimit(f"执行 Agent 达到工具调用上限（{len(transcript)} 次）")


def _issue(message, task_ids=(), path="", criterion=""):
    return {"message": message, "task_ids": sorted(set(task_ids)), "path": path, "criterion": criterion}


def _normalize_message(text):
    return re.sub(r"\s+", " ", str(text or "").strip()).lower()[:400]


def _issue_fingerprint(issue):
    """跨轮去重指纹：任务集合 + 位置 + 验收条件 + 归一化后的问题描述。"""
    return (tuple(sorted(issue.get("task_ids") or [])), issue.get("path", ""),
            issue.get("criterion", ""), _normalize_message(issue.get("message", "")))


def assert_spec_frozen(state):
    """规格一经发起交付即冻结：目标被改动必须重新走流程一，不能半路换靶子（ADR-007 D1）。

    复核优先用冻结清单（sha256 + chars，与流程一同口径）；旧会话只有裸哈希时退回哈希比对，
    两种口径都容忍"正文尾部空白差异"，避免历史会话一升级就被判漂移。
    """
    text = state.get("spec_text")
    manifest = state.get("spec_freeze")
    recorded = state.get("spec_version")
    if text is None or not (manifest or recorded):
        return
    if isinstance(manifest, dict) and discussion_obs.verify_spec_freeze(text, manifest):
        return
    if recorded and recorded in (discussion_obs.spec_fingerprint(text),
                                 hashlib.sha256(text.encode("utf-8")).hexdigest()):
        return
    raise ValueError("设计规格在交付过程中被修改，请重新发起交付")


def _task_scope(task, state=None):
    """本任务允许写入的 glob 范围；未声明时返回空列表，表示"未建契约"。

    未声明不强制（缺口由 batch.start 的 scope_missing 暴露），因为规则分解与
    历史会话没有 files_allowed；模型分解路径由 PM 提示词强制产出该字段。
    人工裁定批准的新增路径（contract_grants）会并入 allowed：否则"同意新增某文件"
    只是一句记录在 user_decisions 里的文字，Worker 照样被拒（F-1）。
    """
    allowed = [str(p).strip() for p in (task.get("files_allowed") or []) if str(p).strip()]
    forbidden = [str(p).strip() for p in (task.get("files_forbidden") or []) if str(p).strip()]
    if state:
        granted = state.get("contract_grants", {}).get(task.get("task_id"), [])
        allowed += [str(p).strip() for p in granted if str(p).strip() and str(p).strip() not in allowed]
    return allowed, forbidden


def _scope_narrow(task):
    """契约过窄（F-1）：allowed 全是精确文件、一个通配都没有。

    这种契约把任务锁死在"只能改这几个确切文件"上：一旦审查要求新增一个文件，
    任务就无解。写测试类任务尤其容易踩，所以单独作为指标暴露给编排者。
    """
    allowed, _ = _task_scope(task)
    if not allowed or any(any(ch in path for ch in "*?[") for path in allowed):
        return False
    title = str(task.get("title") or task.get("name") or "")
    return all(path.startswith(TESTS_PREFIX) for path in allowed) or "测试" in title


GRANT_PATH_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./\\-]*\.(?:py|js|ts|tsx|jsx|json|md|txt|html|css|yml|yaml|ini|cfg|sql|java|go|rs)")


def _contract_grants(answer):
    """从人工答复里抽取"被批准写入"的路径（F-1）。

    只有答复里出现授权语义（允许/批准/新增/放开/授权/可以写）时才认路径，
    避免把"不要改 tests/x.py"这种否定句误当成放行。
    """
    text = str(answer or "")
    if not text or not any(word in text for word in ("允许", "批准", "新增", "放开", "授权", "可以写")):
        return []
    seen, paths = set(), []
    for raw in GRANT_PATH_RE.findall(text):
        rel = raw.replace("\\", "/")
        while rel.startswith("./"):
            rel = rel[2:]
        rel = rel.lstrip("/")
        if rel and rel not in seen:
            seen.add(rel)
            paths.append(rel)
    return paths[:MAX_TASK_FILES]


def _norm_rel(raw):
    rel = str(raw or "").strip().replace("\\", "/")
    while rel.startswith("./"):
        rel = rel[2:]
    return rel.strip().lstrip("/")


def grant_paths(state, paths):
    """把人工显式授权的路径并入"被点任务"的契约（F-1 的正门）。

    优先于自然语言解析：前端输入框直接给路径，不依赖"允许/批准"这类措辞是否写得对。
    目标是当前 issue 指向的任务；没有 issue 时落到全部任务。
    """
    clean = []
    for raw in paths or []:
        rel = _norm_rel(raw)
        if rel and rel not in clean:
            clean.append(rel)
    if not clean:
        return []
    targets = sorted({tid for issue in state.get("issues", []) for tid in issue.get("task_ids", [])})
    if not targets:
        targets = sorted(task["task_id"] for task in state.get("tasks", []) if task.get("task_id"))
    table = state.setdefault("contract_grants", {})
    for tid in targets:
        bucket = table.setdefault(tid, [])
        for path in clean:
            if path not in bucket:
                bucket.append(path)
    _interaction(state, "contract_grant", tasks=targets, paths=clean)
    return clean


def _in_scope(rel, allowed, forbidden):
    """glob 范围判定：forbidden 优先；allowed 为空视为未约束。"""
    def hit(patterns):
        return any(fnmatch.fnmatchcase(rel, pattern) for pattern in patterns)

    if hit(forbidden):
        return False
    return not allowed or hit(allowed)


def _write_budget_error(files, rel, content):
    """写入预算校验：单任务文件数与累计行数（ADR-007 D3）。返回错误文案，空串表示通过。"""
    if rel not in files and len(files) >= MAX_TASK_FILES:
        return f"本任务最多写入 {MAX_TASK_FILES} 个文件，请拆分为多个任务"
    others = sum(text.count("\n") + 1 for name, text in files.items() if name != rel)
    if others + content.count("\n") + 1 > MAX_TASK_LOC:
        return f"本任务产出累计超过 {MAX_TASK_LOC} 行，请拆分为多个任务"
    return ""


def _tests_baseline(state, root):
    """冻结测试基线：首次调用写入，之后只允许新增文件（ADR-007 D5）。

    覆盖 tests/ 下的测试，以及业务目录里的同置测试（test_*.py），否则同置测试可以被
    返工改松而不触发篡改。返回 (当前基线, 被修改或删除的路径列表)。
    """
    current = {}
    for name in sorted(state.get("files") or {}):
        if not (str(name).startswith(TESTS_PREFIX)
                or (Path(name).name.startswith("test_") and Path(name).suffix == ".py")):
            continue
        try:
            current[name] = hashlib.sha256((root / name).read_bytes()).hexdigest()
        except OSError:
            current[name] = "<missing>"
    baseline = state.get("tests_baseline")
    if baseline is None:
        state["tests_baseline"] = current
        return current, []
    tampered = [name for name, digest in baseline.items() if current.get(name, "<deleted>") != digest]
    return baseline, tampered


def stage_external_suite(root, source, target=None, replace=False):
    """把配置里的卷子源目录搬进工作区，返回 (工作区相对目录名, 说明)。

    为什么必须搬：`external_suite` 是**工作区相对路径**，审查时找的是 `root / suite`。
    而题库通常躺在仓库里（`benchmarks/external/...`），不搬进来，第一次审查只会得到
    "外部卷子目录为空或不存在"然后判失败——那是最容易被读成"题做不出来"的假失败。

    规矩三条：目标必须在工作区内（不许 `..` 跳出去）；目标已存在就不覆盖（重开会话
    不该把上次的卷子再盖一遍）；缓存目录不搬（否则搬进来的 pyc 立刻算"动卷"）。

    `replace=True` 只给"人主动换卷子"用：目标目录已存在时先整个删掉再搬。默认 False
    保留"已有就不覆盖"的旧语义，避免重开会话时把上次的卷子悄悄换成另一份。
    """
    root = Path(root).resolve()
    name = str(target or "").replace("\\", "/").strip("/")
    if not name:
        name = Path(str(source or "").replace("\\", "/")).name
    if not name or name in (".", "..") or ".." in name.split("/") or ":" in name:
        return None, "外部卷子目标目录不合法：%r（必须是工作区内的相对路径）" % (target,)
    head = name.split("/")[0].lower()
    if head in EXTERNAL_RESERVED:
        return None, ("外部卷子目标目录不能叫 %s/：那是「测试不可变」基线的地盘，"
                      "两层写保护叠起来模型会一条测试都写不了。换个名字（exam/、features/）" % head)
    dest = (root / name).resolve()
    if not str(dest).startswith(str(root) + os.sep):
        return None, "外部卷子目标目录越出工作区：%r" % (target,)
    source = Path(str(source or "").replace("\\", "/"))
    if not source.is_absolute():
        source = Path(__file__).resolve().parent / source
    if not source.is_dir():
        return None, "外部卷子源目录不存在：%s" % source
    replaced = False
    if dest.is_dir() and any(dest.iterdir()):
        if not replace:
            return name, "工作区里已有 %s，未覆盖（要换卷子请先删掉这个目录）" % name
        shutil.rmtree(io_path(dest))
        replaced = True
    # 不 copytree：它内部一律走普通路径，卷子里只要有一条深目录叠到 260 字符就整份搬不进去。
    for path in sorted(source.rglob("*")):
        relative = path.relative_to(source)
        if any(part in EXTERNAL_IGNORE for part in relative.parts):
            continue
        landing = dest / relative
        if path.is_dir():
            os.makedirs(io_path(landing), exist_ok=True)
            continue
        os.makedirs(io_path(landing.parent), exist_ok=True)
        shutil.copyfile(io_path(path), io_path(landing))
    count = sum(len(files) for _, _, files in os.walk(io_path(dest)))
    verb = "已替换" if replaced else "已把"
    return name, "%s卷子 %s 搬进工作区 %s/（%d 个文件）" % (verb, source, name, count)


def _external_files(root, suite):
    """列出外部卷子目录下的文件（工作区相对路径 → sha256）。"""
    base = root / suite
    if not base.is_dir():
        return {}
    found = {}
    for path in sorted(base.rglob("*")):
        if not path.is_file():
            continue
        if any(part in EXTERNAL_IGNORE for part in path.relative_to(base).parts):
            continue
        rel = path.relative_to(root).as_posix()
        try:
            found[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            found[rel] = "<missing>"
    return found


def _external_baseline(state, root):
    """外部卷子只读基线（ADR-008）：新增、修改、删除都算动了卷子。

    与 `_tests_baseline()` 的差别是故意留的：那边只比对基线里已有的文件，执行期新增
    一张更松的测试并不算篡改。外部卷子是判分的唯一锚，一旦允许"补一张松卷"，
    "考卷不是答题人出的"这句话就不成立了，所以这里合并两边键集再比。
    """
    suite = str(state.get("external_suite") or "").strip()
    if not suite:
        return {}, []
    current = _external_files(root, suite)
    baseline = state.get("external_baseline")
    if baseline is None:
        state["external_baseline"] = current
        return current, []
    changed = sorted(name for name in set(baseline) | set(current)
                     if baseline.get(name) != current.get(name))
    return baseline, changed


def _in_external_suite(state, rel):
    """路径是否落在外部卷子目录内；这类写入一律拒绝，连新增也不允许。"""
    suite = str(state.get("external_suite") or "").strip().strip("/")
    if not suite:
        return False
    rel = str(rel or "").strip().replace("\\", "/").strip("/")
    return rel == suite or rel.startswith(suite + "/")


def _exec_external(argv, root):
    """执行一条卷子命令，返回 (退出码, 输出尾部, 是否超时)。"""
    try:
        with tempfile.TemporaryDirectory() as scratch:
            environment = {**product_checks.command_environment(Path(scratch)),
                           # 别在只读卷子里写 pyc：跑一次就在卷子里多出文件，
                           # 下次基线比对会读成"动了卷子"。执行侧先掐掉，比对侧还有兜底。
                           "PYTHONDONTWRITEBYTECODE": "1"}
            proc = subprocess.run(argv, cwd=root, env=environment,
                                  capture_output=True, encoding="utf-8", errors="replace",
                                  timeout=product_checks.PROJECT_CHECK_TIMEOUT)
    except subprocess.TimeoutExpired:
        return None, f"超过 {product_checks.PROJECT_CHECK_TIMEOUT} 秒未跑完", True
    except (OSError, ValueError) as exc:
        return None, str(exc), False
    return proc.returncode, ((proc.stdout or "") + (proc.stderr or ""))[-4000:], False


def _run_external_suite(root, suite):
    """跑外部卷子，结论只看退出码（ADR-008）。

    优先 pytest；`.feature` 走 behave；本机没装 pytest 时退回 unittest 发现。
    两条规则是硬的：
    - **一条用例都没收集到，算失败**。空卷子退出码是 0，若按退出码放行，
      "把卷子删空"就成了最省力的通过方式。
    - 未安装执行器要单独提示，别把 ImportError 混进"测试失败"，否则复盘分不清
      "题没过"和"机器没装工具"。
    """
    found = _external_files(root, suite)
    if not found:
        return {"kind": "external", "suite": suite, "ok": False, "returncode": None, "files": 0,
                "command": "", "detail": "外部卷子目录为空或不存在"}
    features = [name for name in found if name.endswith(".feature")]
    if features:
        return _suite_evidence(suite, len(found), [sys.executable, "-X", "utf8", "-m", "behave", suite],
                               *_exec_external([sys.executable, "-X", "utf8", "-m", "behave", suite], root))
    primary = [sys.executable, "-X", "utf8", "-m", "pytest", suite, "-q", "-p", "no:cacheprovider"]
    code, tail, timed_out = _exec_external(primary, root)
    evidence = _suite_evidence(suite, len(found), primary, code, tail, timed_out)
    if evidence["ok"] or not re.search(r"No module named '?pytest'?", evidence["detail"]):
        return evidence
    # 没装 pytest 时的降级：递归加载卷子里的 test_*.py。
    # 不用 `unittest discover`，因为它只递归带 __init__.py 的包目录——而卷子是只读的，
    # 我们不能为了让发现器高兴就往别人的题库里塞文件。
    fallback = [sys.executable, "-X", "utf8", "-c", _FALLBACK_LOADER, suite]
    code, tail, timed_out = _exec_external(fallback, root)
    evidence = _suite_evidence(suite, len(found), fallback, code, tail, timed_out)
    evidence["command"] = f"python -m unittest（递归加载 {suite}）"
    evidence["detail"] = "（本机未安装 pytest，已退回 unittest 加载）\n" + evidence["detail"]
    return evidence


_FALLBACK_LOADER = """import importlib.util, pathlib, sys, unittest
suite = pathlib.Path(sys.argv[1])
if not suite.is_absolute():
    suite = pathlib.Path.cwd() / suite
cases = []
for order, path in enumerate(sorted(suite.rglob("test_*.py"))):
    name = "exam_%d_%s" % (order, path.stem)
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(path.parent))
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        print("加载失败 %s: %s" % (path, exc))
        sys.exit(1)
    cases.append(unittest.TestLoader().loadTestsFromModule(module))
if not cases:
    print("Ran 0 tests")
    sys.exit(1)
result = unittest.TextTestRunner(verbosity=1).run(unittest.TestSuite(cases))
sys.exit(0 if result.wasSuccessful() else 1)
"""


def _suite_evidence(suite, files, argv, code, tail, timed_out):
    """把一次卷子执行归一成证据，并施加"没收集到用例就算失败"这条硬规则。"""
    detail = tail or "外部卷子无输出"
    if "No module named" in detail:
        runner = "behave" if any(arg == "behave" for arg in argv) else "pytest"
        detail = f"未安装 {runner}，无法执行外部卷子。\n" + detail
        return {"kind": "external", "suite": suite, "ok": False, "returncode": code, "files": files,
                "command": " ".join(argv[1:]), "collected": 0, "detail": detail}
    collected = _collected_cases(detail)
    if code == 0 and collected == 0:
        detail = "外部卷子没有收集到任何用例，按失败处理（空卷子不能算通过）。\n" + detail
        return {"kind": "external", "suite": suite, "ok": False, "returncode": code, "files": files,
                "command": " ".join(argv[1:]), "collected": 0, "detail": detail}
    return {"kind": "external", "suite": suite, "ok": code == 0, "returncode": code, "files": files,
            "command": " ".join(argv[1:]), "collected": collected, "detail": detail}


def _collected_cases(detail):
    """从输出里数用例条数；数不出来返回 -1（当作"未知"，不据此判空）。

    只看输出、不看命令行：降级加载器是个 `-c` 脚本，靠 argv 猜执行器猜不出来。
    """
    ran = re.findall(r"Ran (\d+) test", detail)
    if ran:
        return int(ran[-1])
    scenarios = re.findall(r"(\d+) scenario", detail)
    if scenarios:
        return int(scenarios[-1])
    passed = re.findall(r"(\d+) (?:passed|failed)", detail)
    return sum(int(value) for value in passed) if passed else -1


def _review_finding(finding, default_path):
    """把一条审查意见规范成 (message, path, line, repro)，兼容旧版纯字符串输出。"""
    if isinstance(finding, str):
        return finding.strip(), default_path, 0, ""
    if not isinstance(finding, dict):
        return "", default_path, 0, ""
    message = str(finding.get("message") or finding.get("text") or "").strip()
    path = str(finding.get("path") or default_path or "").strip()
    try:
        line = max(0, int(finding.get("line") or 0))
    except (TypeError, ValueError):
        line = 0
    return message, path, line, str(finding.get("repro") or "").strip()


def _admissible_findings(findings, default_path):
    """只采信带复现依据的意见；无 repro 的一律丢弃并留痕（ADR-007 D6）。

    丢弃是反幻觉措施：无路径、无命令、无测试编号的"我觉得有问题"不允许触发返工。
    """
    admitted, dropped = [], []
    for finding in findings:
        message, path, line, repro = _review_finding(finding, default_path)
        if not message:
            continue
        if not repro:
            dropped.append(message[:200])
            continue
        admitted.append((message, path, line, repro))
    return admitted, dropped


def _keep_ungrounded(approved, external_ok):
    """没有复现依据的审查意见，要不要保留？（ADR-008 原则 1）

    两种情况留、一种情况丢：

    - 模型**没有**明确说"不批准" → 本来就没有决策信号，丢掉；
    - 模型明确不批准，**且外部卷子没给出通过结论** → 留着。此时"不批准"是唯一信号，
      丢掉等于静默放行（ADR-007 D6 的原意就是这个）；
    - 模型明确不批准，但**外部卷子已经通过** → 丢掉。卷子是真跑出来的结论，
      "看着不像符合规格"是读代码猜的。让后者否决前者，等于把更硬的判据降级成噪音。

    这条不是放宽：卷子没通过时行为完全不变；卷子通过时，无据意见仍会进
    `review.dropped` 事件留痕，只是不再驱动返工。
    """
    return approved is not True and not external_ok


# 能真正跑起来的复现依据长什么样：命令、解释器、测试编号。
# 只写"第 104 行""todo.py 里没验证"这种位置指向的，不算复现——它证明的是
# "读到这里觉得不对"，不是"运行到这里会失败"。
_EXECUTABLE_REPRO = re.compile(
    r"(^|[\s`$>])(py|python|pytest|unittest|behave|npm|npx|node|cmd|powershell|pwsh|bash|sh|curl)\b"
    r"|::|test_[A-Za-z0-9_]",
    re.IGNORECASE,
)


def _repro_executable(repro):
    """审查意见的 repro 是不是"能跑的命令/测试编号"。

    S5 todo：模型给的 repro 只是"第 104 行"，却按"有 repro"被当成有据意见，
    一路驱动返工到批次上限。卷子已经真跑通过时，只有能跑起来的复现才算硬信号。
    """
    text = str(repro or "").strip()
    return bool(text) and bool(_EXECUTABLE_REPRO.search(text))


def _coverage_verdict(external, state):
    """卷子过了，但它到底覆盖了多少验收条件？

    只做最粗的比：收集到的用例数 / 规格里的验收条件数。
    分母取规格的验收条件（`spec.acceptance`）而不是 `state["criteria"]`——后者把
    规格级与任务级同一条件登记了两遍，直接拿来除会系统性低估覆盖。规格里没写
    acceptance 时才退回 criteria 条数。数不出来（`collected` 为 -1）时不判负。
    """
    spec = state.get("spec") or {}
    acceptance = [str(item).strip() for item in (spec.get("acceptance") or []) if str(item).strip()]
    criteria = len(acceptance) or len(state.get("criteria") or [])
    raw = (external or {}).get("collected")
    collected = int(raw) if isinstance(raw, int) else (-1 if raw is None else int(raw))
    if not external or not external.get("ok"):
        return {"ok": False, "collected": collected, "criteria": criteria, "ratio": None,
                "min_ratio": EXTERNAL_COVERAGE_MIN_RATIO}
    if collected < 0 or criteria <= 0:
        return {"ok": True, "collected": collected, "criteria": criteria, "ratio": None,
                "min_ratio": EXTERNAL_COVERAGE_MIN_RATIO}
    ratio = round(collected / criteria, 2)
    return {"ok": ratio >= EXTERNAL_COVERAGE_MIN_RATIO, "collected": collected,
            "criteria": criteria, "ratio": ratio, "min_ratio": EXTERNAL_COVERAGE_MIN_RATIO}


def _evidence_allows_veto(evidence):
    """这份证据里的外部卷子，够不够格给"无据意见"发否决权？

    三个条件叠起来才算：卷子跑过、退出码 0、覆盖够（没有覆盖记录时按旧行为放行，
    避免升级老会话时凭一条缺失记录就把所有题判死）。
    """
    entries = list(evidence or [])
    external = next((entry for entry in entries if entry.get("kind") == "external"), None)
    if not external or not external.get("ok"):
        return False
    coverage = next((entry for entry in entries if entry.get("kind") == "external_coverage"), None)
    return bool(coverage.get("ok")) if coverage else True


def _is_hard_issue(issue, external_ok):
    """这条 issue 该不该挡在交付口、该不该驱动返工。

    - `reason` 在 `SOFT_ISSUE_REASONS`：平台记录的提示，永远不硬；
    - 卷子没过：除提示外全部算硬（与改前一致，不静默放行）；
    - 卷子已通过：只有"能跑起来的复现"才算硬。模型只给"第 104 行"这种位置指向，
      证明的是读代码的印象，不足以推翻真跑通过的卷子（ADR-008 原则 1）；
      客观检查失败（语法/单测/命令）没有 repro 字段，照旧算硬。
    """
    if issue.get("reason") in SOFT_ISSUE_REASONS:
        return False
    if not external_ok:
        return True
    opinion = bool(issue.get("repro")) or bool(issue.get("ungrounded"))
    if not opinion:
        return True
    return _repro_executable(issue.get("repro"))


def _workspace_digest(root, state):
    """工作区内容摘要：文件清单 + 各文件字节内容，用于判断返工后是否有实质改动。"""
    digest = hashlib.sha256()
    for name in sorted(state["files"]):
        digest.update(name.encode("utf-8"))
        try:
            digest.update((root / name).read_bytes())
        except OSError:
            digest.update(b"<missing>")
    return digest.hexdigest()


def _merge(state, root, outputs, client):
    claims = {}
    for tid, (files, checks, _) in outputs.items():
        for name, content in files.items():
            claims.setdefault(name, {})[tid] = content
    merged, conflicts = {}, []
    for name, variants in sorted(claims.items()):
        if len(set(variants.values())) == 1:
            content = next(iter(variants.values()))
        elif client:
            answer = ask(client, "汇总 Agent", '合并同一路径的变更，保留各任务的实现。'
                         '返回 {"content":"合并后的完整内容"} 或 {"conflict":"无法解决的原因"}。',
                         {**_context(state), "path": name, "variants": variants,
                          "base": _read_workspace_text(root / name) if name in state["files"] else ""})
            content = answer.get("content")
            if not isinstance(content, str) or not content or len(content.encode()) > MAX_FILE_BYTES:
                conflicts.append(_issue(str(answer.get("conflict") or "汇总发生冲突"), variants, name))
                continue
        else:
            conflicts.append(_issue("多个任务修改了同一个文件", variants, name))
            continue
        merged[name] = content
    if conflicts:
        return conflicts
    for name, content in merged.items():
        _, path = _path(root, name)
        os.makedirs(io_path(path.parent), exist_ok=True)
        # 临时名比目标名短，并且所有 I/O 都走长路径前缀（见 local_workspace.io_path）：
        # 深层 Java 包路径本身已经 261 字符，普通 open/replace 在 Windows 上会报
        # "系统找不到指定的路径"，看上去像文件不存在，其实一步都没执行。
        tmp = path.parent / (".wfc-%s.tmp" % os.urandom(4).hex())
        try:
            workspace_write(tmp, content)
            workspace_replace(tmp, path)
        except OSError:
            # 目录已建好，临时文件写不进去就直接覆盖目标：宁可少一次原子替换，
            # 也不能让整轮合并挂在一个临时名上。
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
            workspace_write(path, content)
        state["files"][name] = sorted(set(state["files"].get(name, [])) | set(claims[name]))
    for tid, (_, checks, _) in outputs.items():
        for key, current in list(state["checks"].items()):
            kept = [check for check in current if check["task_id"] != tid]
            if kept:
                state["checks"][key] = kept
            else:
                del state["checks"][key]
        state["criteria"] = [c for c in state["criteria"] if c["origin"] != "executor" or c["task_id"] != tid]
        for check in checks:
            criterion = check.pop("criterion")
            key = criterion["id"]
            if not any(c["id"] == key for c in state["criteria"]):
                state["criteria"].append(criterion)
            if check not in state["checks"].setdefault(key, []):
                state["checks"][key].append(check)
    return []


def _test_module(path):
    """把测试文件路径映射为 unittest 报告的模块前缀。

    tests/ 下的模块沿用历史口径（去掉 tests/ 前缀，如 tests/test_home.py → test_home）；
    业务目录内的同置测试（test_*.py）用全路径点分名（backend/materials/test_x.py →
    backend.materials.test_x），与 _run_unit_tests 的发现方式一致，也避免同名模块冲突。
    """
    parts = Path(path).parts
    if len(parts) >= 2 and parts[0] == "tests" and Path(parts[-1]).suffix == ".py":
        return ".".join((*parts[1:-1], Path(parts[-1]).stem))
    if (len(parts) >= 2 and Path(parts[-1]).suffix == ".py" and parts[-1].startswith("test_")
            and all(part.isidentifier() for part in parts[:-1])
            and Path(parts[-1]).stem.isidentifier()):
        return ".".join((*parts[:-1], Path(parts[-1]).stem))
    return None


def _unit_test_ids(path, source):
    """解析测试源码，返回 unittest 会报告的完整测试 ID 集合（规范前缀 + 类 + 方法）。"""
    module = _test_module(path)
    if not module:
        return set()
    classes = (node for node in ast.parse(source).body if isinstance(node, ast.ClassDef))
    return {f"{module}.{cls.name}.{method.name}" for cls in classes for method in cls.body
            if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)) and method.name.startswith("test")}


def _available_check_targets(state, files):
    """列出暂存文件里真实可引用的 unit_test / project_command 目标，供模型选择而不是手写。"""
    test_paths, command_ids = [], []
    for rel in sorted(set(files) | set(state.get("files") or {})):
        source = files.get(rel)
        if source is None:
            continue
        if _test_module(rel):
            try:
                ids = sorted(_unit_test_ids(rel, source))[:40]
            except SyntaxError:
                ids = []
            if ids:
                test_paths.append({"path": rel, "module": _test_module(rel), "ids": ids})
        elif rel == product_checks.MANIFEST:
            try:
                command_ids = sorted(_command_ids(source))
            except (ValueError, TypeError):
                command_ids = []
    targets = {}
    if test_paths:
        targets["unit_test_paths"] = test_paths
    if command_ids:
        targets["project_command_ids"] = command_ids
    return targets


def _test_files(names):
    """工作区里的测试文件：tests/ 下的测试 + 业务目录里的同置测试（test_*.py）。"""
    return sorted(name for name in names
                  if _test_module(name) and Path(name).name.startswith("test_") and name.endswith(".py"))


def _clip_checks(value, limit=2000):
    """把被拒的原始提交裁到可控大小，避免回灌上下文时撑爆预算。"""
    text = json.dumps(value, ensure_ascii=False)
    if len(text) <= limit:
        return value
    return {"truncated": text[:limit]}


def _verified_test_id(check, tests):
    module = _test_module(check["path"])
    if not module:
        return None
    expected = check["expected"]
    passed = tests.get("passed", [])
    if expected.rsplit(".", 2)[0] == module and expected in passed:
        return expected
    # Older sessions can contain only a method name or use a tests. prefix.
    # Resolve within the declared module, leaving module-only and ambiguous references unverified.
    matches = {test_id for test_id in tests.get("collected", passed)
               if test_id.rsplit(".", 2)[0] == module
               and expected in (test_id.rsplit(".", 1)[-1], f"tests.{test_id}")}
    if len(matches) == 1:
        matched = next(iter(matches))
        if matched in passed:
            return matched
    return None


def _python_symbols(source):
    """Top-level symbols and Class.attribute/method names for python_symbol checks."""
    tree = ast.parse(source)
    names = set()

    def walk_body(body, prefix=""):
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                names.add(prefix + node.name)
            elif isinstance(node, ast.ClassDef):
                full = prefix + node.name
                names.add(full)
                walk_body(node.body, full + ".")
            elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    if isinstance(target, ast.Name):
                        names.add(prefix + target.id)
    walk_body(tree.body)
    return names


def _verify_check(root, check, tests, commands=()):
    path = file_path(root, check["path"])
    expected, method = check["expected"], check["method"]
    case = unittest.TestCase()
    if method == HUMAN_CHECK_METHOD:
        if not os.path.isfile(io_path(path)):
            raise AssertionError(f"{check['path']} 不存在，人工接管登记的产物文件缺失")
        if os.path.getsize(io_path(path)) > MAX_FILE_BYTES:
            raise AssertionError(f"{check['path']} 超过单文件上限")
        return ""
    if method == "unit_test":
        if not (test_id := _verified_test_id(check, tests)):
            raise AssertionError(f"{check['path']} 中的测试引用 {expected!r} 未匹配到唯一通过的测试方法")
        return test_id
    elif method == "project_command":
        if check["path"] != product_checks.MANIFEST:
            raise AssertionError(f"命令 {expected!r} 的验收路径须填写 {product_checks.MANIFEST}")
        if not any(r["command_id"] == expected and r["ok"] and r["command_kind"] in {"unit", "smoke", "browser"}
                   for r in commands):
            raise AssertionError(f"清单命令 {expected!r} 没有通过记录，请核对命令 ID 和执行结果")
    elif method == "syntax":
        case.assertEqual(expected, "syntax")
        case.assertTrue(any(item.get("path") == check["path"] and item.get("ok")
                            for item in tests.get("syntax", [])))
    elif method == "contains":
        case.assertIn(expected, workspace_read(path))
    elif method == "json_key":
        case.assertIn(expected, json.loads(workspace_read(path)))
    else:
        case.assertIn(expected, _python_symbols(workspace_read(path)))


def _local_review(state, root, recorder=None):
    issues, evidence = [], []
    _, tampered = _tests_baseline(state, root)
    _, external_changed = _external_baseline(state, root)
    if external_changed:
        # 外部卷子是判分的锚，被改动后所有"通过"都不再可信（ADR-008），比 tests/ 更严：
        # 连新增文件也算动卷。
        issues.append({**_issue("外部卷子在交付过程中被改动或新增：" + "、".join(sorted(external_changed)[:5]),
                               {task["task_id"] for task in state["tasks"]}, str(state.get("external_suite") or "")),
                       "reason": "external_tampered"})
    if tampered:
        # 测试是验收的锚，锚被改过之后所有"通过"都不再可信（ADR-007 D5）。
        owners = {tid for name in tampered for tid in state["files"].get(name, [])}
        issues.append({**_issue("测试文件在交付过程中被修改或删除：" + "、".join(sorted(tampered)[:5]),
                               owners, ""),
                       "reason": "test_tampered"})
    covered = {ref["req_id"] for task in state["tasks"] if task["task_id"] in state["done"]
               for ref in task.get("source_refs", [])}
    for req in state["spec"]["requirements"]:
        if req["req_id"] not in covered:
            issues.append(_issue(f"需求 {req['req_id']} 无已执行的任务：{req['text']}"))
    for name, owners in state["files"].items():
        path = root / name
        if not owners or path.suffix.lower() not in (".py", ".js", ".json"):
            continue
        try:
            outcome = _shell("syntax", workspace_read(path), path.suffix.lower())
        except (OSError, subprocess.TimeoutExpired) as exc:
            outcome = {"ok": False, "detail": str(exc)}
        evidence.append({"path": name, "kind": "syntax", **outcome})
        if not outcome["ok"]:
            issues.append(_issue(outcome["detail"], owners, name))
    tests = _test_files(state["files"])
    product = state.get("require_product_checks")
    needs_unittest = not product or any(check["method"] == "unit_test" for checks in state["checks"].values() for check in checks)
    test_result = _run_unit_tests(root, state["files"]) if needs_unittest and tests and state["allow_tests"] else {
        "kind": "unit_tests", "ok": False, "passed": [], "detail": "缺少可执行的 Python 单元测试，或本次未启用工作区测试运行",
    }
    if needs_unittest:
        evidence.append(test_result)
    commands = product_checks.run(root, state["web_product"], required_kinds=state.get("required_check_kinds")) if product and state["allow_tests"] else []
    evidence.extend(commands)
    # 外部卷子（ADR-008）：题库自带的测试，判分只看退出码；模型说什么都不参与这一步。
    external = _run_external_suite(root, state["external_suite"]) if state.get("external_suite") else None
    if external:
        evidence.append(external)
        if not external["ok"]:
            issues.append({**_issue(f"外部卷子未通过（{external['command'] or '未执行'}）：{external['detail'][-1200:]}",
                                   {task["task_id"] for task in state["tasks"] if task["task_id"] in state["done"]},
                                   str(external["suite"])),
                           "reason": "external_suite_failed"})
    external_ok = bool(external and external.get("ok"))
    if external:
        coverage = _coverage_verdict(external, state)
        evidence.append({"kind": "external_coverage", **coverage})
    else:
        # 没配外部卷子 = 这套判分锚根本没启用，不能留一条「覆盖不足」记录。
        # 原先无条件追加，而 `_coverage_verdict(None)` 返回 ok=False，
        # 于是**所有**普通项目（课程作业、原型）都会被判「外部卷子覆盖 未知 → 仍按阻断处理」，
        # 「无据意见」永不降级，返工一路空转到批次上限 —— 看起来像模型做不出来，
        # 其实是门禁按一条不存在的卷子在判。
        coverage = {"ok": True, "enabled": False, "collected": None, "criteria": 0,
                    "ratio": None, "min_ratio": EXTERNAL_COVERAGE_MIN_RATIO}
    # 降级只认"卷子真过 + 覆盖够"。只过不覆盖等于拿两条断言去放过十条验收条件，
    # 那种情况下意见退回旧行为（算硬），并由 review.coverage_short 留痕。
    soften_ok = external_ok and coverage["ok"]
    if external_ok and not coverage["ok"]:
        _emit(recorder, "review.coverage_short", stage="review", actor="platform", status="warn",
              data=coverage)
    softened = 0
    if needs_unittest and not test_result["ok"]:
        owners = {tid for name in tests for tid in state["files"][name]}
        if soften_ok:
            # S5 money：模型自己写的 test_below_half_unit_truncates 期待"截断"，
            # 规格要求 HALF_UP 舍入，于是自写单测红、外部卷子 5/5 绿。
            # 自写测试是学生自己出的题，写错题不该推翻别人的卷子（ADR-008 原则 1）。
            # 代价是"卷子没覆盖到的真 bug 会被放过"，所以失败用例名照样留在 issue 里供复核。
            softened += 1
            issues.append({**_issue(f"（提示，不阻断）自写单测未通过，外部卷子已通过：{test_result['detail'][-800:]}",
                                   owners),
                           "reason": "self_test_conflict"})
        else:
            issues.append(_issue(test_result["detail"], owners))
    verification_tests = {**test_result, "syntax": [item for item in evidence if item.get("kind") == "syntax"]}
    for command in commands:
        if not command["ok"]:
            manifest_tasks = state["files"].get(product_checks.MANIFEST) or [state["product_verification_id"]]
            issues.append(_issue(f'{command["command_id"]}：{command["detail"]}', manifest_tasks, product_checks.MANIFEST))
    if product and not (root / "README.md").is_file():
        issues.append(_issue("缺少项目启动说明 README.md", [task["task_id"] for task in state["tasks"] if task["kind"] == "doc"]))
    for criterion in state["criteria"]:
        key = criterion["id"]
        checks = state["checks"].get(key, [])
        criterion["method"] = "、".join(sorted({check["method"] for check in checks})) or "缺少验证"
        criterion["mapped_task_ids"] = sorted({check["task_id"] for check in checks})
        criterion["verified"] = bool(checks)
        tampered_checks = [check for check in checks if str(check.get("path") or "") in tampered]
        if tampered_checks:
            criterion["verified"] = False
            criterion["method"] = "测试已被修改"
            evidence.append({"kind": "acceptance", "criterion": key, "path": tampered_checks[0]["path"],
                             "method": "test_tampered", "expected": "", "ok": False,
                             "detail": "该条件依赖的测试文件在交付过程中被修改，验收结论不可采信"})
            continue
        if not checks:
            # 只报"缺少证据"等于让人猜是哪条没登记（S5 money 就是被这句话卡住的）。
            # 文案里带上条件 ID 与条件原文，人一眼能看出缺的是哪一条。
            label = str(criterion.get("text") or "").strip()
            where = f"{key}「{label}」" if label else key
            issues.append({**_issue(f"缺少可运行的逐项验收证据：{where}",
                                    [criterion["task_id"]] if criterion["task_id"] else [], criterion=key),
                           "reason": "acceptance_registration"})
        for check in checks:
            entry = {"kind": "acceptance", "criterion": key, "path": check["path"], "method": check["method"],
                     "expected": check["expected"]}
            try:
                test_id = _verify_check(root, check, verification_tests, commands)
                if test_id:
                    entry["matched_test_id"] = test_id
                evidence.append({**entry, "ok": True, "detail": "检查通过"})
            except (AssertionError, OSError, ValueError, SyntaxError, TypeError) as exc:
                detail = str(exc)[:1500]
                evidence.append({**entry, "ok": False, "detail": detail})
                literal = check["method"] in LITERAL_CHECK_METHODS
                if literal and soften_ok:
                    # 卷子已经真跑通过：这是可执行的真值,等价写法不该被判负。
                    # 保留 verified=True 与证据留痕,只把这条记成提示,不进返工。
                    softened += 1
                    issues.append({**_issue(f"（提示,不阻断）字面检查未命中：{detail}", [check["task_id"]],
                                            check["path"], key),
                                   "reason": "acceptance_literal_mismatch"})
                    continue
                if check["method"] == "unit_test" and soften_ok and not test_result["ok"]:
                    # 同一条原则落到 unit_test：自写单测与外部卷子结论冲突时，卷子算数。
                    softened += 1
                    issues.append({**_issue(f"（提示,不阻断）自写单测未通过，外部卷子已通过：{detail}",
                                            [check["task_id"]], check["path"], key),
                                   "reason": "self_test_conflict"})
                    continue
                criterion["verified"] = False
                issue = _issue(detail, [check["task_id"]], check["path"], key)
                if ((check["method"] == "unit_test" and test_result["ok"])
                        or (check["method"] == "project_command" and all(r["ok"] for r in commands))
                        or literal):
                    issue["reason"] = "acceptance_registration"
                issues.append(issue)
    if softened:
        _emit(recorder, "review.literal_softened", stage="review", actor="platform", status="warn",
              data={"count": softened, "external_suite": (external or {}).get("suite", ""),
                    "note": "外部卷子已通过,字面匹配未命中降为提示"})
    if product:
        linked = {ref["req_id"] for c in state["criteria"] if c["verified"]
                  and any(check["method"] in {"unit_test", "project_command", HUMAN_CHECK_METHOD}
                          for check in state["checks"].get(c["id"], []))
                  for ref in c["source_refs"]}
        for req in state["spec"]["requirements"]:
            if req["req_id"] not in linked:
                related = [task["task_id"] for task in state["tasks"] if any(
                    ref["req_id"] == req["req_id"] for ref in task.get("source_refs", []))]
                issues.append(_issue(f'需求 {req["req_id"]} 缺少通过的行为测试：{req["text"]}', related))
    return issues, evidence


def _acceptance_candidates(state, evidence):
    candidates = []
    paths = {_test_module(path): path for path in state["files"] if _test_module(path)}
    for item in evidence:
        if not item["ok"]:
            continue
        if item["kind"] == "unit_tests":
            for test_id in item["passed"]:
                if path := paths.get(test_id.rsplit(".", 2)[0]):
                    candidates.append({"method": "unit_test", "path": path, "expected": test_id})
        elif item["kind"] == "project_command" and item["command_kind"] in {"unit", "smoke", "browser"}:
            candidates.append({"method": "project_command", "path": product_checks.MANIFEST,
                               "expected": item["command_id"], "command_kind": item["command_kind"]})
        elif item["kind"] == "syntax":
            candidates.append({"method": "syntax", "path": item["path"], "expected": "syntax"})
        elif item["kind"] == "acceptance" and item.get("method") in {"contains", "python_symbol", "json_key"}:
            candidates.append({key: item[key] for key in ("method", "path", "expected")})
    return list({(c["method"], c["path"], c["expected"]): c for c in candidates}.values())


def _criterion_evidence_kind(text):
    """Return the evidence kind explicitly required by a command-level criterion."""
    if re.search(r"py_compile|语法检查|syntax", text, re.IGNORECASE):
        return "syntax"
    if re.search(r"\b(?:python(?:3(?:\.\d+)?)?|py)\s+-m\s+(?:unittest|pytest)\b|单元测试", text, re.IGNORECASE):
        return "unit"
    if re.search(r"浏览器|browser", text, re.IGNORECASE):
        return "browser"
    if re.search(r"启动|smoke", text, re.IGNORECASE):
        return "smoke"
    return None


def _acceptance_candidate_matches_criterion(candidate, criterion):
    text = criterion["text"]
    required_kind = _criterion_evidence_kind(text)
    if required_kind == "syntax":
        return (candidate["method"] == "syntax"
                and Path(candidate["path"]).name in text)
    if candidate["method"] == "project_command":
        return bool(required_kind and candidate.get("command_kind") == required_kind)
    if required_kind:
        return False
    return candidate["method"] not in {"project_command", "syntax"}


def _verified_acceptance_repair_candidate(state, key, candidate, root, evidence):
    criterion = next((item for item in state["criteria"] if item["id"] == key), None)
    if (criterion is None or candidate.get("method") not in {
            "contains", "python_symbol", "json_key", "unit_test", "project_command", "syntax"}
            or not isinstance(candidate.get("path"), str)
            or candidate["path"] not in state["files"]
            or not isinstance(candidate.get("expected"), str)):
        return None

    commands = [item for item in evidence if item.get("kind") == "project_command"]
    if candidate["method"] == "project_command":
        command = next((item for item in commands
                        if item.get("command_id") == candidate["expected"] and item.get("ok")), None)
        if not command:
            return None
        candidate = {**candidate, "command_kind": command["command_kind"]}

    if not _acceptance_candidate_matches_criterion(candidate, criterion):
        return None

    owner_ids = state["files"].get(candidate["path"], [])
    task_id = criterion["task_id"]
    if (task_id and task_id not in owner_ids
            and candidate["method"] not in {"project_command", "syntax"}):
        return None

    unit_tests = next((item for item in evidence if item.get("kind") == "unit_tests"), {})
    verification_tests = {**unit_tests,
                          "syntax": [item for item in evidence if item.get("kind") == "syntax"]}
    try:
        _verify_check(root, candidate, verification_tests, commands)
    except (AssertionError, OSError, ValueError, SyntaxError, TypeError, KeyError):
        return None

    owner = task_id or next(iter(owner_ids), None) or state.get("product_verification_id") or state["done"][0]
    return {name: candidate[name] for name in ("method", "path", "expected")} | {"task_id": owner}


def _evidence_file_sources(state, root, keys):
    criteria = {item["id"]: item for item in state["criteria"]}
    wanted = set()
    include_global_sources = any(not criteria[key]["task_id"] for key in keys)
    for key in keys:
        task_id = criteria[key]["task_id"]
        wanted.update(name for name, owners in state["files"].items()
                      if not task_id or task_id in owners)
    result = []
    remaining = 24_000
    for name in sorted(wanted):
        if Path(name).suffix.lower() not in {".md", ".txt", ".json", ".py", ".js", ".html", ".css"}:
            continue
        if include_global_sources and not (
            name == "README.md" or name.startswith("docs/") or name.startswith("tests/")
        ):
            continue
        if remaining <= 0:
            break
        try:
            content = workspace_read(file_path(root, name))
        except (OSError, UnicodeError, ValueError):
            continue
        if content:
            excerpt = content[:min(8_000, remaining)]
            result.append({"path": name, "content": excerpt, "truncated": len(content) > len(excerpt)})
            remaining -= len(excerpt)
    return result


def _repair_acceptance(state, client, root):
    work = state["acceptance_repair"]
    all_pending = list(work["pending"])
    criteria = {c["id"]: c for c in state["criteria"]}
    evidence = work["evidence"]
    candidates = _acceptance_candidates(state, evidence)
    resolved_checks = {}
    for key in all_pending:
        for candidate in candidates:
            if candidate["method"] not in {"project_command", "syntax"}:
                continue
            check = _verified_acceptance_repair_candidate(state, key, candidate, root, evidence)
            if check:
                resolved_checks[key] = [check]
                break

    model_keys = [key for key in all_pending if key not in resolved_checks][:ACCEPTANCE_REPAIR_BATCH]
    batch_keys = [key for key in all_pending if key in resolved_checks or key in model_keys]
    if model_keys and not client:
        _pause_model_stage(state, "请启用模型后继续补验收登记")
        return

    if model_keys:
        candidates = [candidate for candidate in candidates if any(
            _acceptance_candidate_matches_criterion(candidate, criteria[key])
            and (criteria[key]["task_id"] in state["files"].get(candidate["path"], [])
                 or candidate["method"] in {"project_command", "syntax"})
            for key in model_keys
        )]
        file_sources = _evidence_file_sources(state, root, model_keys)
        failed = [item for item in evidence if item["kind"] == "acceptance" and not item["ok"]
                  and item["criterion"] in model_keys]
        reply = _ask_with_timeout_retry(client, "验收证据登记 Agent",
            '优先从 candidates 按编号为每个条件选择能直接证明该条件的证据。'
            '也可从 file_sources 为条件提出检查对象，形如 {"method":"contains|python_symbol|json_key|unit_test|project_command|syntax",'
            '"path":"候选文件路径","expected":"文件片段、符号、JSON 键、完整测试 ID、通过命令 ID 或 syntax"}。'
            '文件片段和符号必须确实存在于候选文件，测试和命令必须精确引用已通过记录。'
            '不得用全量命令替代单项行为，除非条件本身要求运行该命令。'
            '按条件给出 {"mappings":{"验收条件ID":[证据编号或检查对象]}}，无法确认时省略该条件。'
            '对已有失败引用，仅在选中的证据能替代该条件下的全部失败引用时登记。',
            {"criteria": [criteria[key] for key in model_keys], "failed_checks": failed,
             "candidates": [{"id": i, **c} for i, c in enumerate(candidates, 1)],
             "file_sources": file_sources})
        mappings = reply.get("mappings")
        if not isinstance(mappings, dict) or any(
            key not in model_keys or not isinstance(ids, list)
            or any(not (type(i) is int and 1 <= i <= len(candidates)) and not isinstance(i, dict) for i in ids)
            for key, ids in mappings.items()
        ):
            raise IncompleteModelOutput("验收证据登记须引用当前批次的条件和可选证据编号")
    else:
        mappings = {}

    for key, ids in mappings.items():
        if not ids:
            continue
        bad = {(item["method"], item["path"], item["expected"]) for item in failed if item["criterion"] == key}
        current = state["checks"].get(key, [])
        kept = [check for check in current if (check["method"], check["path"], check["expected"]) not in bad]
        selected = []
        for item in ids:
            candidate = candidates[item - 1] if type(item) is int else item
            check = _verified_acceptance_repair_candidate(state, key, candidate, root, evidence)
            if check:
                selected.append(check)
        if selected:
            resolved_checks[key] = kept + [check for check in selected if check not in kept]

    for key, selected in resolved_checks.items():
        bad = {(item["method"], item["path"], item["expected"]) for item in evidence
               if item.get("kind") == "acceptance" and not item.get("ok") and item.get("criterion") == key}
        kept = [check for check in state["checks"].get(key, [])
                if (check["method"], check["path"], check["expected"]) not in bad]
        state["checks"][key] = kept + [check for check in selected if check not in kept]

    processed = set(batch_keys)
    work["pending"] = [key for key in work["pending"] if key not in processed]
    unresolved = [key for key in model_keys if key not in resolved_checks]
    if unresolved:
        remaining = list(dict.fromkeys([*unresolved, *work["pending"]]))
        work["pending"] = remaining
        state.update(status="waiting", issues=[_issue(
            f"验收条件 {key} 暂无可匹配的通过证据，需要补充测试或指定正确引用。",
            [criteria[key]["task_id"]] if criteria[key]["task_id"] else [], criterion=key)
            for key in unresolved], acceptance_retry_blocked=True,
            question="部分验收条件没有可直接匹配的证据，已暂停自动返工。请补充验证或修正引用后继续。")
        return
    if not work["pending"]:
        state.pop("acceptance_repair")
        state.pop("acceptance_retry_blocked", None)
        state.update(status="review", issues=[], question="", acceptance_repaired_cycle=state["cycle"])
    else:
        state.pop("acceptance_retry_blocked", None)
        state.update(status="acceptance", issues=[], question="")


def _read_workspace_text(path):
    """读工作区里的文本；文件不在或读不出来就返回空串。

    登记表（state["files"]）和磁盘会短暂不一致：写入被拒、文件被清理、换机器没带过来。
    这里一律按"读不到"处理，让上层记成缺件问题，而不是抛 FileNotFoundError 把整个
    会话请求打崩（那种崩溃在接口层会被误报成"会话不存在"或"编号无效"）。
    """
    try:
        return workspace_read(path)
    except (OSError, UnicodeError):
        return ""


def _review_checkpoint(state, root, recorder=None):
    issues, evidence = _local_review(state, root, recorder)
    pending = []
    for name, owners in state["files"].items():
        if not owners:
            continue
        try:
            source = workspace_read(root / name)
        except (OSError, UnicodeError):
            # 任务登记了这个产物、工作区里却没有：这是"交付缺件"，记成问题让它补上。
            # 不能让它裸着冒泡——以前一个 FileNotFoundError 一路传到接口层，用户看到的是
            # "会话不存在/编号无效"，明明会话好好的，只是少了个文件。
            issues.append(_issue(f"登记过的产物在工作区里找不到：{name}", owners, name))
            continue
        for start in range(0, max(1, len(source)), REVIEW_SOURCE_CHARS):
            pending.append({"path": name, "start": start, "end": min(start + REVIEW_SOURCE_CHARS, len(source))})
    if state.get("require_product_checks"):
        for start in range(0, max(1, len(evidence)), REVIEW_EVIDENCE_BATCH):
            pending.append({"start": start, "end": min(start + REVIEW_EVIDENCE_BATCH, len(evidence))})
    return {"cycle": state["cycle"], "plan_version": state["plan"]["version"], "issues": issues,
            "evidence": evidence, "pending": pending, "completed": 0}


def _review_context(state, checkpoint, item, root):
    spec = state["spec"]
    context = {key: spec[key] for key in ("product", "goal", "constraints")}
    context["spec_version"] = state["spec_version"]
    context["requirements"] = spec["requirements"]
    start, end = item["start"], item["end"]
    evidence = checkpoint["evidence"]
    criteria = {c["id"]: c["text"] for c in state["criteria"]}
    units = next((check for check in evidence if check["kind"] == "unit_tests"), {})
    context["unit_test_run"] = {"ok": units.get("ok"), "passed_count": len(units.get("passed", []))}
    evidence_guidance = (
        "unit_test_run 汇总实际单测执行；单条 acceptance 记录是该条件的引用核对结果。"
        "验收引用错误由平台记录，不要重复列为测试未运行或功能缺失。"
        "需引用规格或可见证据说明独立发现的实质缺陷；风格、加固、覆盖建议不计入问题。"
    )
    if name := item.get("path"):
        try:
            source = workspace_read(root / name)
        except (OSError, UnicodeError):
            # 同一处缺件已经在 _review_checkpoint 记成问题了，这里只把上下文补齐，不再炸一次。
            return {**context, "path": name, "source": "",
                    "missing": f"工作区里没有 {name}，本轮无法逐字审查"}
        checks = [check for check in evidence if check.get("path") == name]
        context.update(path=name, source=source[start:end], source_start_line=source.count("\n", 0, start) + 1,
                       source_partial=start != 0 or end != len(source),
                       checks=[{**{key: check[key] for key in ("criterion", "kind", "ok", "method", "expected",
                                                               "matched_test_id") if key in check},
                                **({"criterion_text": criteria[check["criterion"]]} if check.get("criterion") in criteria else {})}
                               for check in checks])
        return context, ("审查这段文件内容的缺陷，结合规格和验收结果。"
                         "若 source_partial 为真，只报告本段能确认的问题。" + evidence_guidance)
    checks = [{**{key: check[key] for key in check if key not in {"detail", "passed"}},
               "detail": check.get("detail", "")[-1500:]} for check in evidence[start:end]]
    for check in checks:
        check.pop("collected", None)
        if check.get("criterion") in criteria:
            check["criterion_text"] = criteria[check["criterion"]]
    context.update(checks=checks, files=sorted(state["files"]),
                   product_commands=[{key: check[key] for key in ("command_id", "command_kind", "ok")}
                                     for check in evidence if check["kind"] == "project_command"])
    return context, ("交叉核对本批项目证据及全部命令结果，确认启动、关键操作及数据符合规格。"
                     "网页项目需验证真实浏览器操作。" + evidence_guidance)


def _review(state, root, client, recorder=None):
    checkpoint = state.get("review_checkpoint")
    if (not checkpoint or checkpoint["cycle"] != state["cycle"]
            or checkpoint["plan_version"] != state["plan"]["version"]):
        checkpoint = state["review_checkpoint"] = _review_checkpoint(state, root, recorder)
    pending, issues = checkpoint["pending"], checkpoint["issues"]
    external_ok = _evidence_allows_veto(checkpoint["evidence"])
    hard = [issue for issue in issues if _is_hard_issue(issue, external_ok)]
    if state.get("require_product_checks") and not checkpoint["completed"]:
        hard_keys = {issue["criterion"] for issue in issues if _is_hard_issue(issue, external_ok)}
        registration = [issue for issue in issues if issue.get("reason") == "acceptance_registration"
                        and issue["criterion"] not in hard_keys]
        if registration and state.get("acceptance_repaired_cycle") != state["cycle"] and client:
            state["acceptance_repair"] = {"pending": list(dict.fromkeys(issue["criterion"] for issue in registration)),
                                          "evidence": checkpoint["evidence"]}
            state.pop("review_checkpoint")
            state.update(status="acceptance", issues=registration)
            return None
        if registration:
            state.pop("review_checkpoint")
            return issues, checkpoint["evidence"]
    if hard:
        # 客观硬失败（语法/单测/命令实际失败、交付物缺失、需求未覆盖）已足以阻断，
        # 不再消耗模型做主观复核，直接返回这些硬问题进入返工。
        state.pop("review_checkpoint")
        return issues, checkpoint["evidence"]
    if not client:
        # 没有审查模型 = 这一轮根本没做独立审查。它不是"提示"，不能用"只剩提示就交付"放行，
        # 所以单独给 reason，由 advance 当作阻断（离线模式仍然不许无审查交付）。
        issues.append({**_issue("离线模板产物需要独立代码审查，启用模型后可继续"),
                       "reason": "review_required"})
    elif pending:
        item = pending[0]
        context, instruction = _review_context(state, checkpoint, item, root)
        try:
            try:
                reviewed = _ask_with_timeout_retry(
                    client, "独立代码审查 Agent",
                    instruction + '仅在以下情况列问题：违反规格明确要求或验收条件；已登记的检查/测试/命令实际失败；交付物缺失或不可运行。'
                    '代码风格、命名、未用导入、加固建议、规格未禁止的存储或精度选择、测试覆盖建议、规格未提及的边界用例、文档措辞差异都不算问题。'
                    '返回 {"issues":[{"message":"问题","path":"文件路径","line":行号,"repro":"复现依据"}],"approved":true}。'
                    '每条问题必须给 repro：可复现的位置（文件+行号）、失败命令或测试编号；没有 repro 的意见会被直接丢弃，不要凭印象提意见。'
                    '没有上述实质问题就把 issues 留空并批准。', context)
            except ValueError as exc:
                raise IncompleteModelOutput(str(exc)) from exc
            findings = reviewed.get("issues")
            if not isinstance(findings, list) or not all(isinstance(text, (str, dict)) for text in findings):
                raise IncompleteModelOutput("审查 Agent 未返回有效问题列表")
            if not findings and not isinstance(reviewed.get("approved"), bool):
                raise IncompleteModelOutput("审查 Agent 未返回有效的批准状态")
            if not findings and reviewed.get("approved") is False:
                findings = [{"message": "审查 Agent 未批准此项交付",
                             "path": item.get("path", ""), "repro": "review.approved=false"}]
        except IncompleteModelOutput:
            start, end = item["start"], item["end"]
            min_span = 500 if "path" in item else 1
            if end - start <= min_span:
                raise
            middle = (start + end) // 2
            pending[:1] = [{**item, "end": middle}, {**item, "start": middle}]
            return None
        name = item.get("path", "")
        admitted, dropped = _admissible_findings(findings, name)
        external_ok = _evidence_allows_veto(checkpoint["evidence"])
        if dropped and _keep_ungrounded(reviewed.get("approved"), external_ok):
            # 明确的"不批准"是决策信号，不能因为缺复现依据就静默放行；
            # 这类意见保留并标记 ungrounded，用于返工与统计，而不是当成噪音丢掉。
            # 但外部卷子已经通过时不再保留：那是真跑出来的结论，优先于读代码的印象。
            admitted.extend((text, name, 0, "") for text in dropped)
            dropped = []
        known = {_issue_fingerprint(issue) for issue in issues}
        for message, path, line, repro in admitted:
            where = path or name
            text = message if not line else f"{message}（第 {line} 行）"
            issue = _issue(text, state["files"].get(where, []), where)
            fingerprint = _issue_fingerprint(issue)
            if fingerprint not in known:
                known.add(fingerprint)
                if repro:
                    issue["repro"] = repro
                else:
                    issue["ungrounded"] = True
                issues.append(issue)
        if dropped:
            # 无复现依据的意见不进入返工，只留痕：这是"审查不能靠印象"的可观测证据（ADR-007 D6）。
            _emit(recorder, "review.dropped", stage="review", actor="review-agent",
                  data={"cycle": state["cycle"], "count": len(dropped), "path": name,
                        "approved": reviewed.get("approved"), "samples": dropped[:3]})
        pending.pop(0)
        checkpoint["completed"] += 1
        if pending:
            return None
    state.pop("review_checkpoint")
    return issues, checkpoint["evidence"]


def _run_unit_tests(root, files):
    script = """import importlib, json, pathlib, sys, unittest
sys.path.insert(0, str(pathlib.Path.cwd()))
class Result(unittest.TextTestResult):
    def startTest(self, test):
        super().startTest(test)
        collected.append(test.id())

    def addSuccess(self, test):
        super().addSuccess(test)
        passed.append(test.id())
passed = []
collected = []
import_errors = []
loader = unittest.defaultTestLoader
suite = unittest.TestSuite()
if pathlib.Path('tests').is_dir():
    suite.addTests(loader.discover('tests'))
root = pathlib.Path.cwd()
for path in sorted(root.rglob('test_*.py')):
    rel = path.relative_to(root)
    parts = rel.with_suffix('').parts
    if rel.parts[0] == 'tests' or not all(part.isidentifier() for part in parts):
        continue
    if any(part.startswith('.') or part in {'__pycache__', 'node_modules'} for part in parts):
        continue
    try:
        module = importlib.import_module('.'.join(parts))
    except Exception as exc:
        import_errors.append(f"{rel.as_posix()}: {type(exc).__name__}: {exc}")
        continue
    suite.addTests(loader.loadTestsFromModule(module))
result = unittest.TextTestRunner(verbosity=2, resultclass=Result).run(suite)
print(json.dumps({"passed": passed, "collected": collected}))
if import_errors:
    print("\\n".join(import_errors), file=sys.stderr)
sys.exit(0 if passed and result.wasSuccessful() and not import_errors else 1)
"""
    try:
        with tempfile.TemporaryDirectory() as scratch:
            test_root = Path(scratch) / "workspace"
            test_root.mkdir()
            temp_dir = Path(scratch) / "temp"
            temp_dir.mkdir()
            if len(files) > 1000:
                return {"kind": "unit_tests", "ok": False, "passed": [], "detail": "工作区文件数量超过测试上限"}
            for name in sorted(files):
                source = file_path(root, name)
                if source.is_symlink() or not os.path.isfile(io_path(source)):
                    continue
                if os.path.getsize(io_path(source)) > MAX_FILE_BYTES:
                    return {"kind": "unit_tests", "ok": False, "passed": [], "detail": f"测试文件超过大小上限：{name}"}
                destination = test_root / name
                os.makedirs(io_path(destination.parent), exist_ok=True)
                shutil.copyfile(io_path(source), io_path(destination))
            proc = subprocess.run([sys.executable, "-I", "-X", "utf8", "-B", "-c", script], cwd=test_root,
                                  env=product_checks.command_environment(temp_dir), capture_output=True,
                                  encoding="utf-8", errors="replace", timeout=product_checks.PROJECT_CHECK_TIMEOUT)
        lines = proc.stdout.splitlines()
        ids = json.loads(lines[-1]) if lines else {"passed": [], "collected": []}
        return {"kind": "unit_tests", "ok": proc.returncode == 0 and bool(ids["passed"]),
                **ids, "detail": proc.stderr[-5000:]}
    except subprocess.TimeoutExpired as exc:
        output = (exc.stderr or b"").decode("utf-8", errors="replace")
        detail = f"单元测试超过 {exc.timeout} 秒。\n" + output[-4500:]
        return {"kind": "unit_tests", "ok": False, "passed": [], "detail": detail}
    except (OSError, ValueError) as exc:
        return {"kind": "unit_tests", "ok": False, "passed": [], "detail": str(exc)}


def _fallback_split(parent):
    """编排器不肯拆分工具超限任务时的确定性兜底：拆成"骨架 + 收尾"两个顺序步骤。"""
    criteria = list(parent.get("acceptance_criteria") or []) or ["任务验收条件满足"]
    deliverable = parent.get("deliverable") or parent.get("title") or "任务产物"
    return {"task_id": parent["task_id"], "parts": [
        {"title": parent.get("title", "任务") + "（骨架）",
         "description": "先搭建项目骨架与基础结构文件，为后续功能实现打底，不追求一次完成全部细节。",
         "deliverable": deliverable, "acceptance_criteria": ["骨架文件已创建，结构清晰且可被导入"]},
        {"title": parent.get("title", "任务"),
         "description": parent.get("description", ""), "deliverable": deliverable,
         "acceptance_criteria": criteria},
    ]}


def _backfill_refs(task, tasks, requirements):
    """为缺出处的跨切任务（文档/集成/骨架）补挂上溯需求引用，返回是否补挂成功。

    优先级：沿 depends_on 继承上游任务已引用的需求 → 标题/描述/交付物与需求文本
    字符重合度最高的需求 → 兜底第一条需求。仅用于返工兜底恢复，避免编排器反问死锁。
    """
    existing = {r.get("req_id") for r in task.get("source_refs", [])} & set(requirements)
    if existing:
        return False
    picked = []
    for dep in task.get("depends_on", []):
        parent = tasks.get(dep)
        if not parent:
            continue
        for ref in parent.get("source_refs", []):
            rid = ref.get("req_id")
            if rid in requirements and rid not in picked:
                picked.append(rid)
    if not picked:
        text = f"{task.get('title', '')} {task.get('description', '')} {task.get('deliverable', '')}"
        chars = set(text)
        best, best_score = None, 0
        for rid, req in requirements.items():
            score = len(chars & set(req.get("text", "")))
            if score > best_score:
                best, best_score = rid, score
        if best and best_score > 0:
            picked.append(best)
    if not picked:
        picked.append(next(iter(requirements)))
    task["source_refs"] = [
        {"req_id": rid, "section": requirements[rid].get("section", ""),
         "line": int(requirements[rid].get("line") or 0), "quote": requirements[rid].get("text", "")}
        for rid in picked[:2]
    ]
    return True


def _split_repair_tasks(tasks, splits, eligible):
    if not isinstance(splits, list):
        raise ValueError("子任务拆分须为数组")
    created = {}
    for split in splits:
        if not isinstance(split, dict) or not isinstance(split.get("task_id"), str):
            raise ValueError("拆分缺少原任务编号")
        tid = split["task_id"]
        if tid not in eligible or tid in created:
            raise ValueError(f"无法拆分任务 {tid}：仅可对本轮直接返工任务拆分一次")
        parts = split.get("parts")
        if not isinstance(parts, list) or not 2 <= len(parts) <= 4:
            raise ValueError(f"{tid} 须拆为 2–4 个可独立执行的步骤")
        parent = tasks[tid]
        dependencies = parent["depends_on"]
        part_ids = []
        for index, part in enumerate(parts):
            fields = ("title", "description", "deliverable")
            if not isinstance(part, dict) or any(not isinstance(part.get(key), str) or not part[key].strip() for key in fields):
                raise ValueError(f"{tid} 的每个步骤须有标题、说明和交付物")
            conditions = part.get("acceptance_criteria")
            if not isinstance(conditions, list) or not conditions or not all(isinstance(c, str) and c.strip() for c in conditions):
                raise ValueError(f"{tid} 的每个步骤须有明确的验收条件")
            last = index == len(parts) - 1
            part_id = tid
            if not last:
                suffix = index + 1
                part_id = f"{tid}-S{suffix}"
                while part_id in tasks:
                    suffix += 1
                    part_id = f"{tid}-S{suffix}"
            criteria = list(parent["acceptance_criteria"]) if last else []
            criteria.extend(c for c in dict.fromkeys(item.strip() for item in conditions) if c not in criteria)
            tasks[part_id] = {**parent, **{key: part[key].strip() for key in fields},
                              "task_id": part_id, "status": "ready", "depends_on": dependencies,
                              "acceptance_criteria": criteria}
            augment_task_scope(tasks[part_id])
            dependencies = [part_id]
            part_ids.append(part_id)
        created[tid] = part_ids
    return created


def _repair(state, pipeline, cfg, client, recorder):
    limit = repair_cycle_limit(state)
    if state["cycle"] >= limit:
        # F-4：人工答复会把 repair_until 重置成 cycle+2，等于无限续期。这里给一个与答复次数无关的硬上限。
        remaining = MAX_HUMAN_REPAIR_EXTENSIONS - int(state.get("human_repair_extensions") or 0)
        local_product = (isinstance(state.get("release_profile"), dict)
                         and state["release_profile"].get("key") == "local-web")
        delivery_hint = ("本地成品模式不能带已知问题交付，必须修复契约并完成全部验收。"
                         if local_product else "也可以对仅提示级问题选择带已知问题交付。")
        state.update(status="waiting", repair_cap_reached=True,
                     question=(f"已达返工总轮次上限（本次会话累计 {limit} 轮）。"
                               "普通答复不会重置上限；如需继续，请在“授权写入路径”填写新的写入路径"
                               "并在答复中明确同意，提交后人工追加一轮返工。"
                               + (f"本会话还可追加 {remaining} 次。" if remaining > 0
                                  else "本会话人工追加次数已用完，请修改规格后重新开始一轮。")
                               + delivery_hint))
        _emit(recorder, "repair.cap", stage="repair", actor="orchestrator", status="warn",
              data={"cycle": state["cycle"], "limit": limit,
                    "human_extensions": int(state.get("human_repair_extensions") or 0)})
        return
    if not client:
        state.update(status="waiting", question="请启用模型继续审查和修复。")
        return
    exhausted = {tid for issue in state["issues"]
                 if issue.get("reason") == "tool_limit" or issue["message"].startswith("执行 Agent 达到工具调用上限")
                 for tid in (issue.get("task_ids") or [])}
    truncated = _truncated_task_ids(state)
    must_split = exhausted | truncated
    issue_tasks = {tid for issue in state["issues"] for tid in (issue.get("task_ids") or [])}
    only_tool_limits = bool(exhausted) and all(
        issue.get("reason") == "tool_limit" or issue["message"].startswith("执行 Agent 达到工具调用上限")
        for issue in state["issues"])
    error = ""
    for _ in range(REPAIR_PLAN_ATTEMPTS):
        try:
            result = ask(client, f"第 {state['cycle'] + 1} 轮编排器 Agent",
                 '依据失败证据制定修复，返回 {"task_ids":["任务ID"],"question":"无法继续时向用户提出的问题",'
                 '"updates":[{"task_id":"已有任务ID","description":"修复指导","depends_on":["已有任务ID"],'
                 '"requirement_ids":["新增关联的规格需求ID"]}],'
                 '"splits":[{"task_id":"原任务ID","parts":[{"title":"步骤名","description":"实现说明",'
                 '"deliverable":"可独立提交的文件改动","acceptance_criteria":["可验证的条件"]}]}]}。'
                 '工具调用耗尽或模型输出被长度上限截断的任务必须通过 splits 拆成 2–4 个有顺序的真实任务，每个步骤单独执行。'
                 '被截断的任务拆分后每一步只产出少量内容（单个文件约 80–100 行以内，长文档按章节拆成多个文件），不要一步写整份长文档。'
                 '最后一步沿用原任务编号，负责最后一块改动和原任务全部验收条件；其余步骤提供各自验收。'
                 '若仅发生工具超限，只允许指定当前超限的任务，不得重拆已完成的前置任务。'
                 '拆分会自动设置步骤间的顺序；没有明确必要时不要改动已有依赖。'
                 '若有 previous_plan_error，请纠正其中指出的问题，再返回完整计划。'
                 '若无合理拆法，请给出 question。仅安排 allowed_project_commands 列出的程序，'
                 '未授权时只安排语法检查和编写测试，HTTP 验证可用 Python urllib.request。',
                 {**_fit_context(state, {**_context(state), "tasks": state["tasks"], "done_task_ids": state["done"],
                                            # 精简证据包（P1）：替代把整份 history/issues 塞进 prompt，
                                            # 每条带 task_id / cycle 引用，模型能回指但不会被"报告洪水"淹掉。
                                            "evidence": metrics.flow_evidence_packet(state, max_items=8),
                                            "required_split_task_ids": sorted(must_split),
                                            "previous_plan_error": error, **_tools_context(state)})})
            _apply_repair(state, pipeline, cfg, recorder, result, issue_tasks, exhausted, only_tool_limits)
            return
        except (ValueError, IncompleteModelOutput) as exc:
            error = str(exc)
    state.update(status="waiting", question=f"修复计划无法应用：{error}。请补充返工范围或任务依赖。")


def _apply_repair(state, pipeline, cfg, recorder, result, issue_tasks, exhausted, only_tool_limits):
    known = {task["task_id"] for task in state["tasks"]}
    tasks = {task["task_id"]: copy.deepcopy(task) for task in state["tasks"]}
    requirements = {req["req_id"]: req for req in state["spec"]["requirements"]}
    truncated = _truncated_task_ids(state)
    must_split = exhausted | truncated
    # 编排器只反问、不给结构化方案时的确定性兜底，避免 waiting↔repair 死循环。
    if result.get("question"):
        if must_split:
            fallback = [_fallback_split(tasks[tid]) for tid in sorted(must_split)
                        if tid in tasks and (tid in truncated or "-S" not in tid)]
            if fallback:
                result = {**result, "question": "", "splits": list(result.get("splits", [])) + fallback,
                          "task_ids": result.get("task_ids") or sorted(must_split)}
        else:
            backfilled = [tid for tid in sorted(issue_tasks)
                          if tid in tasks and _backfill_refs(tasks[tid], tasks, requirements)]
            if backfilled:
                result = {**result, "question": "", "task_ids": result.get("task_ids") or backfilled}
    if result.get("question"):
        state.update(status="waiting", question=str(result["question"]))
        return
    choices = result.get("task_ids")
    if not isinstance(choices, list) or not all(isinstance(tid, str) and tid in known for tid in choices):
        raise ValueError("修复编排返回了无效任务")
    rewrites = result.get("updates", [])
    if not isinstance(rewrites, list):
        raise ValueError("修复编排更新必须是数组")
    # 最小重做集：只认"证据指向的任务"和"被真正改写的任务"。
    # S5 取证：编排器只凭印象把 choices 列得很宽，一次返工就把 done 从 9 清到 3，
    # 等于一处小错整个项目重跑。choices 里没有 issue 依据、也没给 updates 的任务
    # 不参与重跑，只记事件留痕。
    direct = set(issue_tasks)
    extra_choices = set(choices) - issue_tasks
    for update in rewrites:
        if not isinstance(update, dict) or not isinstance(update.get("task_id"), str) or update["task_id"] not in tasks:
            raise ValueError("修复编排引用了不存在的任务")
        tid = update["task_id"]
        dependencies = update.get("depends_on")
        if dependencies is not None:
            if not isinstance(dependencies, list) or not all(isinstance(dep, str) and dep in tasks and dep != tid for dep in dependencies):
                raise ValueError("修复编排的依赖无效")
            tasks[tid]["depends_on"] = list(dict.fromkeys(dependencies))
        description = update.get("description")
        if isinstance(description, str) and description.strip():
            tasks[tid]["description"] = description.strip()
        req_ids = update.get("requirement_ids", [])
        if not isinstance(req_ids, list) or not all(isinstance(rid, str) and rid in requirements for rid in req_ids):
            raise ValueError("修复编排引用了未知的需求")
        refs = tasks[tid].setdefault("source_refs", [])
        old = {ref["req_id"] for ref in refs}
        for rid in dict.fromkeys(req_ids):
            if rid not in old:
                req = requirements[rid]
                refs.append({"req_id": rid, "section": req.get("section", ""), "line": req.get("line", 0), "quote": req["text"]})
        direct.add(tid)
    # 工具超限只能重做超限的任务。choices 里额外点的（尤其是已完成的前置任务）
    # 仍要当错误输入拒掉：这类"顺手指派"会把已完成任务一起重跑。
    out_of_scope = (set(choices) | direct) - exhausted
    if only_tool_limits and out_of_scope:
        unrelated = "、".join(sorted(out_of_scope))
        raise ValueError(f"仅可返工工具调用超限的任务，移除无关任务 {unrelated}")
    if not direct:
        state.update(status="waiting", question="请说明哪些任务应修复，或补充对应的需求与验收信息。")
        return
    splits = _split_repair_tasks(tasks, result.get("splits", []), direct)
    if must_split - splits.keys():
        missing = "、".join(sorted(must_split - splits.keys()))
        raise ValueError(f"编排器未能为 {missing} 生成独立子任务")
    impacted = direct | {tid for ids in splits.values() for tid in ids}
    # reset = 真正要重做的任务；impacted = 影响面（含下游），只用于告诉编排器改动的波及范围。
    # done 只按 reset 清，不按影响面清：下游任务若被编排器判为需要跟进，
    # 会通过 updates 进入 reset；只"顺带列进来"的不重做。
    reset = set(impacted)
    # 影响域回退（ADR-007 S4）：默认只带一层下游，连续两轮无进展才退回全量传递闭包。
    # 全量闭包的代价是"一处小错，整个项目重跑"，既烧额度又掩盖真实影响面。
    if state.get("stall_rounds", 0) >= REVIEW_STALL_LIMIT:
        while True:
            downstream = {task["task_id"] for task in tasks.values() if impacted.intersection(task["depends_on"])}
            if downstream <= impacted:
                break
            impacted.update(downstream)
        scope_mode = "global"
    else:
        impacted |= _direct_downstream(impacted, tasks.values())
        scope_mode = "direct"
    state.setdefault("impact_scope", []).append(
        {"cycle": state["cycle"], "mode": scope_mode, "tasks": sorted(impacted), "reset": sorted(reset)})
    done = sorted(set(state["done"]) - reset)
    if extra_choices:
        _emit(recorder, "repair.extra_choices", stage="repair", actor="orchestrator", status="warn",
              data={"tasks": sorted(extra_choices),
                    "note": "编排器只列了任务名、没给失败依据或改写指导，未纳入重跑"})
    if state["plan"].get("blocked"):
        replanned = pipeline.reorchestrate({**state, "tasks": list(tasks.values())}, cfg)
    else:
        replanned = pipeline.dynamic_replan({**state, "tasks": list(tasks.values()), "done_task_ids": done,
                                            "failed_task_ids": sorted(reset), "cause": "code_review"}, cfg, recorder=recorder)
    if not replanned.get("ok"):
        raise ValueError(str(replanned.get("error") or "无法重新编排任务"))
    blocked = replanned["plan"].get("blocked", [])
    if blocked:
        detail = "；".join(f"{item['task_id']}：{item['reason']}" for item in blocked[:6])
        raise ValueError(f"修复计划仍有阻塞：{detail}")
    state.setdefault("plan_history", []).append(state["plan"])
    current_tasks = {task["task_id"]: task for task in replanned["tasks"]}
    for criterion in state["criteria"]:
        if criterion["origin"] == "plan":
            criterion["source_refs"] = current_tasks[criterion["task_id"]]["source_refs"]
    known_criteria = {criterion["id"] for criterion in state["criteria"]}
    for tid in sorted({child for ids in splits.values() for child in ids}):
        task = current_tasks[tid]
        state["criteria"].extend(_criterion(f"{tid}-AC{i}", tid, text, "plan", task["source_refs"])
                                 for i, text in enumerate(task["acceptance_criteria"], 1)
                                 if f"{tid}-AC{i}" not in known_criteria)
    if splits:
        state.setdefault("task_splits", []).append({"cycle": state["cycle"] + 1, "tasks": splits})
    state.update(status="execute", plan=replanned["plan"], tasks=replanned["tasks"],
                 done=done, batch=0, cycle=state["cycle"] + 1)
    _emit(recorder, "repair.plan", stage="repair", actor="orchestrator",
          data={"cycle": state["cycle"], "tasks": sorted(direct), "splits": splits,
                "scope": scope_mode, "impacted": sorted(impacted),
                "batches": len(replanned["plan"].get("batches", [])), "done": len(done)})


PAYMENT_QUESTION = "模型服务额度/账户受限（HTTP 402 余额不足 / 403 免费额度耗尽 / 400 账户欠费或访问受限），已暂停。充值、解除限制或切换可用模型后可重试当前阶段。"


def _payment_issue(issue):
    if issue.get("reason") == "payment_required":
        return True
    message = issue.get("message", "")
    return issue.get("reason") in (None, "execution_error") and (
        message.startswith("HTTP 402:")
        or ("HTTP 403:" in message and "insufficient_quota" in message)
        or ("HTTP 400:" in message and any(k in message for k in ("Arrearage", "Access denied", "overdue-payment"))))


def payment_retry_stage(state):
    if state["status"] not in {"waiting", "repair"} or state.get("waiting_for_tests"):
        return None
    if stage := state.get("payment_retry_stage"):
        return stage
    if state["issues"] and all(_payment_issue(issue) for issue in state["issues"]):
        return "execute"
    return None


def can_retry_acceptance(state):
    return (state["status"] == "waiting" and not state.get("waiting_for_tests")
            and not state.get("payment_retry_stage") and bool(state["issues"])
            and all(issue.get("reason") == "invalid_acceptance_check" or (
                issue.get("reason") == "execution_error" and issue["message"] in {
                    "验收检查无效", "引用未知的验收条件或缺少新增条件说明", "批量验收检查必须是至多 24 项的数组",
                })
                    for issue in state["issues"]))


def can_resume_acceptance_review(state):
    if (state["status"] != "waiting" or not state.get("require_product_checks") or not state["allow_tests"]
            or len(state["done"]) != len(state["tasks"])):
        return False
    if state.get("acceptance_repair", {}).get("pending"):
        return not state.get("acceptance_retry_blocked")
    if not state["history"]:
        return False
    last = state["history"][-1]
    return (last["cycle"] == state["cycle"] and not last.get("superseded")
            and any(i.get("reason") == "acceptance_registration" or i["message"] == "缺少可运行的逐项验收证据"
                    for i in last["issues"]))


def review_retry_reason(state):
    if (state["status"] != "waiting" or not state["allow_tests"] or state.get("model_retry_stage")
            or payment_retry_stage(state) or not state["history"]):
        return ""
    last = state["history"][-1]
    if last["cycle"] != state["cycle"] or last.get("superseded"):
        return ""
    if any(
        item.get("kind") == "syntax" and not item.get("ok") and item.get("path", "").endswith(".py")
        and "UnicodeEncodeError" in item.get("detail", "") and "surrogates not allowed" in item.get("detail", "")
        and 'ast.py"' in item.get("detail", "")
        for item in last["evidence"]
    ):
        return "平台语法检查编码错误"
    if any(
        item.get("command_kind") == "browser" and not item.get("ok")
        and "BrowserType.launch: EPERM" in item.get("detail", "")
        and "mkdtemp" in item.get("detail", "") and "playwright-artifacts-" in item.get("detail", "")
        for item in last["evidence"]
    ):
        return "浏览器临时目录权限错误"
    unit_result = next((item for item in last["evidence"] if item.get("kind") == "unit_tests" and item.get("ok")), {})
    legacy_failures = {(item["criterion"], item["path"]) for item in last["evidence"]
                       if item.get("kind") == "acceptance" and not item.get("ok") and "method" not in item}
    if unit_result and any(
        check["method"] == "unit_test" and (criterion_id, check["path"]) in legacy_failures
        and _verified_test_id(check, unit_result) not in (None, check["expected"])
        for criterion_id, checks in state["checks"].items() for check in checks
    ):
        return "历史验收记录包含可按测试文件解析的旧版测试引用"
    return ""


def _brief_issue(issue, limit=90):
    text = re.sub(r"\s+", " ", str(issue.get("message") or "").strip())
    owners = "、".join(issue.get("task_ids") or [])
    if owners and owners not in text:
        text = f"{owners}：{text}"
    return text[:limit] + ("…" if len(text) > limit else "")


def waiting_guidance(state):
    """把等待态翻译成人能照着做的说明。

    原始 question 多是系统内部口吻（"请补充处理意见"），用户不知道在问什么、该回什么。
    这里统一产出：title（卡在哪）、detail（具体是什么问题）、needs（要用户做什么；
    系统自己能继续时明说不用写回复）、suggestions（可直接点选的回复草稿）。
    """
    question = re.sub(r"\s+", " ", str(state.get("question") or "").strip())
    issues = state.get("issues") or []
    briefs = [_brief_issue(issue) for issue in issues[:3]]
    more = len(issues) - len(briefs)
    issue_text = "；".join(briefs) + (f"；另有 {more} 条" if more > 0 else "")

    def guide(title, detail, needs, suggestions=()):
        detail = str(detail or "").strip()
        if len(detail) > 320:
            detail = detail[:320] + "…"
        return {"title": title, "detail": detail, "needs": needs,
                "suggestions": [item for item in suggestions if item]}

    if state.get("can_retry_payment") or payment_retry_stage(state) or "余额不足" in question or "账户受限" in question:
        reason = question or PAYMENT_QUESTION
        if reason == PAYMENT_QUESTION:
            reason = "模型服务额度或账户受限（余额不足、免费额度耗尽或账户欠费）"
        return guide("模型账户暂时不可用，流程已暂停",
                     f"{reason}。进度已保存，不会丢。",
                     "处理账户问题（充值、解除限制或换一个可用模型/API Key）后，点「重试当前阶段」；不需要写文字。")

    if state.get("can_retry_model") or state.get("model_retry_stage"):
        return guide("模型请求中断，进度已保存", question or "调用模型超时或中断。",
                     "直接点「重试当前阶段」，不用写回复。")

    if state.get("can_retry_review"):
        return guide("本轮审查被平台环境打断",
                     question or "本轮审查受环境问题影响，已完成的产物不受影响。",
                     "直接点「重新审查」，不用写回复。")

    if state.get("can_resume_acceptance_review"):
        return guide("验收证据还没登记完",
                     "已完成的任务不用重跑，只差把每条验收条件和证据对应起来。",
                     "直接点「核对验收证据」，让系统补登记，不用写回复。")

    if state.get("can_retry_acceptance"):
        return guide("上一批验收参数格式不对",
                     "模型提交的验收检查格式无效，系统已经会重新提交当前批次。",
                     "直接点「重试当前批次」，不用写回复。")

    if state.get("can_auto_continue"):
        return guide("系统可以自己继续",
                     f"卡住的原因：{issue_text or '模型输出被截断或工具调用次数用尽'}。系统会自动拆小任务或续跑。",
                     "点「自动继续处理」即可，不用写回复。")

    if state.get("waiting_for_tests"):
        return guide("需要你授权运行测试",
                     (question or "系统想在本地工作区运行项目命令和测试，核对交付物是否真的可用。")
                     + "不授权的话，系统只能做静态检查，无法验证功能。",
                     "勾选「信任本次代码并允许构建、启动和测试」，再点「允许并继续」。")

    if state.get("repair_cap_reached"):
        remaining = max(0, MAX_HUMAN_REPAIR_EXTENSIONS - int(state.get("human_repair_extensions") or 0))
        local_product = (isinstance(state.get("release_profile"), dict)
                         and state["release_profile"].get("key") == "local-web")
        detail = (f"已经返工到本次会话上限（{state.get('cycle', MAX_REPAIR_CYCLE)} 轮）仍未通过审查"
                  + (f"：{issue_text}" if issue_text else "。"))
        needs = ("普通答复不会重置上限。继续返工必须同时做两件事：在「授权写入路径」填一个新的写入路径，"
                 "并在答复里明确写同意（例如「同意追加一轮，继续修复」）。提交后只追加一轮；"
                 + (f"本会话还可追加 {remaining} 次。" if remaining > 0 else "本会话追加次数已用完，需要修改规格后重新开始。")
                 + ("" if local_product else "如果只是提示级问题，也可以点「带已知问题交付」把问题记入台账。"))
        return guide("已到自动返工上限，需要你授权才能再修一轮", detail, needs,
                     ("同意追加一轮，继续修复未通过的问题",
                      "同意追加一轮，把未通过的任务拆成更小的步骤再修",
                      "同意追加一轮，换一种实现思路重做未通过的任务"))

    if "没有实质改动" in question:
        return guide("返工后问题没有变化",
                     "审查发现工作区和上一轮几乎一样，这些问题还在：" + (issue_text or question),
                     "换一种改法，或者明确放宽其中某条要求。",
                     ("换一种实现思路修复这些问题",
                      "放宽未解决的问题对应的验收条件",
                      "把相关任务拆成更小的步骤重做"))

    if "返工在原地来回" in question:
        hint = question.split("。")[0].replace("返工在原地来回：", "").strip() or "同一处问题反复出现"
        return guide("返工在原地来回，继续自动修大概率还是同一处改动",
                     hint + (f"。当前问题：{issue_text}" if issue_text else "。"),
                     "请裁决方向：换一种实现思路，还是放宽这条要求。",
                     ("换一种实现思路修复该问题", "放宽该条验收要求，按现有实现验收"))

    blocked = (state.get("plan") or {}).get("blocked") or []
    if blocked or "阻塞任务" in question:
        items = "；".join(
            f"{item.get('task_id', '')}：{str(item.get('reason') or '')[:60]}" for item in blocked[:3])
        return guide("有些任务没能排进执行计划",
                     items or issue_text or question,
                     "补充这些任务缺的依赖、需求出处或验收条件，再点继续。",
                     ("补齐这些任务的依赖和验收条件后继续",
                      "把阻塞任务拆成更小的步骤",
                      "先跳过阻塞任务，完成其余任务"))

    if "没有可直接匹配的证据" in question or any(
            "暂无可匹配的通过证据" in str(issue.get("message") or "") for issue in issues):
        return guide("有些验收条件找不到能自动验证的证据",
                     issue_text or question,
                     "可以补一个能跑通的测试，也可以让系统修正引用，或把这条放宽为人工确认。",
                     ("为这些验收条件补充可执行的测试",
                      "按现有测试修正验收条件的引用",
                      "放宽这些验收条件，允许人工确认"))

    if "修复计划无法应用" in question:
        return guide("系统没能自动排出修复计划",
                     question.replace("修复计划无法应用：", "原因：")
                     .replace("。请补充返工范围或任务依赖。", ""),
                     "把返工范围说具体一点，或指定要修哪些任务。",
                     ("只修审查报告里列出的问题任务",
                      "把出问题的任务拆成更小的步骤",
                      "放宽未通过的验收条件"))

    if "哪些任务应修复" in question:
        return guide("需要你指定要返工的任务",
                     issue_text or "系统无法判断哪些任务需要修。",
                     "回复要返工的任务号（如 T-03、T-05），或补充对应的需求与验收信息。",
                     ("只修审查报告里列出的问题任务", "把出问题的任务拆成更小的步骤"))

    if question and not issues and "请补充处理意见" not in question and "当前修复未通过" not in question:
        return guide("流程需要你补充信息", question,
                     "直接回答上面的问题即可；也可以先点下面的建议，再改成自己的话。")

    detail = ("本轮审查仍有问题未通过：" + issue_text) if issue_text else (question or "系统无法继续自动修复。")
    return guide("自动修复没有通过审查", detail,
                 "写下你希望怎么处理；也可以直接点按钮，让系统按现有信息继续。",
                 ("按审查意见继续修复，不要修改测试",
                  "把出问题的任务拆成更小的步骤",
                  "放宽未通过的验收条件，按现有实现验收"))


def _pause_model_stage(state, error):
    stage = state["status"]
    state.update(status="waiting", model_retry_stage=stage,
                 question=f"{error}。进度已保存，可以重试当前阶段。")


def _now():
    return datetime.now(timezone.utc).isoformat()


def _interaction(state, action, **data):
    entry = {"action": action, "at": _now(), "status": state.get("status"), "batch": state.get("batch"), **data}
    state.setdefault("interactions", []).append(entry)
    return entry


def pause(state, reason=""):
    """在批次边界暂停推进。暂停不改执行状态，只阻止下一次 advance 调模型。"""
    if state.get("status") == "delivered":
        raise ValueError("已交付的会话不能再暂停")
    if state.get("status") == "waiting":
        raise ValueError("会话正在等待用户处理，无需暂停")
    if state.get("paused"):
        return {"paused": True, "already": True, "pause_reason": state.get("pause_reason", "")}
    entry = _interaction(state, "pause", reason=(reason or PAUSE_REASON_DEFAULT)[:200])
    state.update(paused=True, pause_reason=entry["reason"],
                 paused_at=entry["at"], paused_batch=state.get("batch"))
    return {"paused": True, **entry}


def resume(state):
    """清除暂停标记，下一次 advance 继续推进（不在此处自动跑批次，便于前端控制）。"""
    if state.get("status") == "delivered":
        raise ValueError("已交付的会话无需继续")
    if not state.get("paused"):
        return {"paused": False, "already": True}
    entry = _interaction(state, "resume", paused_batches=state.get("batch"))
    state.update(paused=False, pause_reason="", paused_at="", paused_batch=None)
    return {"paused": False, **entry}


def requires_signoff(state):
    """该会话是否卡在人工签收门上（course 档 delivered 且尚未签收）。"""
    local = isinstance(state.get("release_profile"), dict) and state["release_profile"].get("key") == "local-web"
    return (state.get("status") == "delivered" and (local or state.get("gate_profile", "course") == "course")
            and not state.get("signoff"))


def signoff(state, operator="human", cycle=0):
    """人工签收（ADR-007 S5）：交付完成的最后一道人工门，签收后才允许写回项目与打包下载。"""
    if state.get("status") != "delivered":
        raise ValueError("只有审查通过（delivered）的交付才能签收")
    if state.get("signoff"):
        return {"signoff": state["signoff"], "already": True}
    entry = _interaction(state, "signoff", by=str(operator or "human")[:80],
                         profile=state.get("gate_profile", "course"),
                         cycle=int(cycle or state.get("cycle") or 0),
                         files=len(state.get("files") or {}))
    state["signoff"] = {"by": entry["by"], "at": entry["at"], "cycle": entry["cycle"],
                        "profile": entry["profile"]}
    return {"signoff": state["signoff"]}


def _takeover_checks(state, task, root, files, checks):
    """接管任务的验收登记：默认逐条人工确认；也接受可执行证据，由审查阶段真跑。"""
    tid = task["task_id"]
    provided = checks if isinstance(checks, list) else []
    entries, unknown = [], []
    if provided:
        for check in _worker_checks(state, task, root, provided):
            criterion = check.pop("criterion")
            entries.append((criterion["id"], check))
        return entries
    for criterion in state["criteria"]:
        if criterion["task_id"] != tid or criterion["origin"] not in ("plan", "spec"):
            continue
        entries.append((criterion["id"], {"task_id": tid, "path": files[0],
                                          "method": HUMAN_CHECK_METHOD, "expected": criterion["text"]}))
    if not entries:
        unknown.append(tid)
    return entries


def takeover(state, root, task_id, files, note="", checks=None, actor="human", recorder=None):
    """人把某个任务自己做完：声明产物文件 + 验收登记，任务直接并入已完成集，跳过模型执行。"""
    if state.get("status") == "delivered":
        raise ValueError("已交付的会话不能再接管任务")
    tid = str(task_id or "").strip()
    task = next((item for item in state["tasks"] if item["task_id"] == tid), None)
    if task is None:
        raise ValueError(f"任务 {tid} 不存在")
    if tid in state["done"]:
        raise ValueError(f"任务 {tid} 已完成，无需接管")
    if tid in state.get("takeovers", {}):
        raise ValueError(f"任务 {tid} 已被接管")
    names = files if isinstance(files, list) else []
    if not names:
        raise ValueError("接管需要声明至少一个已完成的工作区文件")
    if len(names) > MAX_TAKEOVER_FILES:
        raise ValueError(f"一次最多接管 {MAX_TAKEOVER_FILES} 个文件")
    rels = []
    for name in names:
        rel, path = _path(root, name)
        if not os.path.isfile(io_path(path)):
            raise ValueError(f"{rel} 不在工作区，请先把人工完成的文件放进去")
        if os.path.getsize(io_path(path)) > MAX_FILE_BYTES:
            raise ValueError(f"{rel} 超过单文件上限")
        if rel not in rels:
            rels.append(rel)
    entries = _takeover_checks(state, task, root, rels, checks)
    for rel in rels:
        state["files"][rel] = sorted(set(state["files"].get(rel, [])) | {tid})
    for key, check in entries:
        current = [item for item in state["checks"].get(key, []) if item["task_id"] != tid]
        state["checks"][key] = current + [check]
    state["done"].append(tid)
    state["changes"][tid] = {"files": sorted(rels), "tools": [HUMAN_CHECK_METHOD]}
    state.setdefault("takeovers", {})[tid] = {"files": sorted(rels), "note": str(note or "")[:200],
                                              "actor": str(actor or "human")[:80], "at": _now()}
    entry = _interaction(state, "takeover", task_id=tid, files=sorted(rels),
                         checks=len(entries), note=str(note or "")[:200])
    _emit(recorder, "human.decision", stage="interaction", actor=str(actor or "human"),
          data={"action": "takeover", "task_id": tid, "files": sorted(rels), "checks": len(entries)})
    return {"takeover": tid, "files": sorted(rels), "checks": len(entries), **entry}


def issue_severity(issue):
    """问题分级（F-5）：阻断级必须修完；提示级才允许人工放行。

    阻断级的共同点是"结构性/安全性"，不是文风或覆盖率意见：契约死局、缺授权、
    验收参数无效、测试被篡改、规格漂移、合并冲突、额度受限。
    实现在 metrics（与复盘/证据包共用同一口径），这里只是转发。
    """
    return metrics.issue_severity(issue)


def blocking_issues(state):
    return metrics.blocking_issues(state)


def deliver_with_issues(state, note=""):
    """带已知问题交付（F-1/F-2 出口）：审查反复不收敛时，由人明确放行并留痕。

    只允许在 waiting 且确有未解决问题时调用——否则"带已知问题交付"会变成一个
    绕过审查的通用按钮。放行后仍受签收门约束（course 档还要人工签收）。
    F-5 起只放行提示级问题，阻断级必须修完，避免"一行契约死局也能被放过去"。
    """
    if isinstance(state.get("release_profile"), dict) and state["release_profile"].get("key") == "local-web":
        raise ValueError("本地成品模式不能用“带已知问题交付”替代完成的验收")
    if state.get("status") != "waiting":
        raise ValueError("只有等待人工处理时才能带已知问题交付")
    issues = state.get("issues") or []
    if not issues:
        raise ValueError("当前没有未解决问题，请直接继续推进")
    blocking = blocking_issues(state)
    if blocking:
        raise ValueError(
            f"仍有 {len(blocking)} 条阻断级问题（{blocking[0].get('message', '')[:60]}…），"
            "必须先修复或改契约；只有提示级问题允许带交付")
    state["known_issues"] = [
        {"message": _normalize_message(issue.get("message", "")), "tasks": list(issue.get("task_ids") or []),
         "reason": issue.get("reason", ""), "path": issue.get("path", ""), "severity": issue_severity(issue)}
        for issue in issues[:20]
    ]
    _interaction(state, "deliver_with_issues", count=len(state["known_issues"]), note=str(note or "").strip()[:500])
    state.update(status="delivered", issues=[], review_digest="", review_keys=[], stall_rounds=0, question="")
    return {"delivered_with_issues": len(state["known_issues"])}


def advance(state, root, pipeline, cfg, client=None, recorder=None, answer="", allow_tests=False,
            on_checkpoint=None, plan_client=None, action="", review_client=None, grants=None):
    """Advance one batch or decision. State is persisted by the caller.

    action：pause / resume 只改交互状态，不推进流水线；缺省按 status 正常推进。
    grants：人工显式授权的写入路径（F-1 正门），只在 waiting 答复时生效。
    暂停后 advance 一律不调模型，等 resume 后由下一次调用继续，保证批次边界可停。
    on_checkpoint(state)：每批成功产物落地后回调一次，供调用方把会话检查点写盘，
    避免长批次中断后丢失已完成任务。
    plan_client：规划角色专用客户端（分解、返工编排）；缺省退回 client。
    review_client：代码审查角色专用客户端；缺省退回 plan_client。换成异构模型是为了
    打断"实现者自己判自己"的相关性盲区（ADR-007 D6）。
    """
    action = str(action or "").strip().lower()
    if action == "pause":
        result = pause(state, answer)
        _emit(recorder, "human.decision", stage="interaction", actor="human",
              data={"action": "pause", "batch": state.get("batch"), "reason": state.get("pause_reason", "")})
        if on_checkpoint:
            on_checkpoint(state)
        return result
    if action == "resume":
        result = resume(state)
        _emit(recorder, "human.decision", stage="interaction", actor="human",
              data={"action": "resume", "batch": state.get("batch")})
        if on_checkpoint:
            on_checkpoint(state)
        return result
    if action == "signoff":
        result = signoff(state, operator=answer or "human", cycle=state.get("cycle") or 0)
        _emit(recorder, "human.decision", stage="interaction", actor="human",
              data={"action": "signoff", "by": state["signoff"]["by"], "profile": state["signoff"]["profile"],
                    "files": len(state.get("files") or {})})
        if on_checkpoint:
            on_checkpoint(state)
        return result
    if action == "deliver_with_issues":
        result = deliver_with_issues(state, answer)
        _emit(recorder, "human.decision", stage="interaction", actor="human",
              data={"action": "deliver_with_issues", "count": result["delivered_with_issues"],
                    "profile": state.get("gate_profile", "course")})
        if on_checkpoint:
            on_checkpoint(state)
        return result
    if state.get("paused"):
        return {"paused": True, "need_resume": True, "pause_reason": state.get("pause_reason", "")}
    plan_client = plan_client or client
    assert_spec_frozen(state)
    if stage := state.get("model_retry_stage"):
        if not client:
            state["question"] = "请启用模型服务后重试当前阶段。"
            return
        state.pop("model_retry_stage")
        state.update(status=stage, question="")
    stage = payment_retry_stage(state)
    if stage:
        if not client:
            state.update(status="waiting", payment_retry_stage=stage,
                         question="请启用模型服务后重试当前阶段。")
            return
        state.pop("payment_retry_stage", None)
        state.update(status=stage, question="", issues=[i for i in state["issues"] if not _payment_issue(i)])
    try:
        _advance(state, root, pipeline, cfg, client, recorder, answer, allow_tests, on_checkpoint,
                 plan_client, review_client, grants)
    except LLMPaymentRequired:
        state.update(payment_retry_stage=state["status"], status="waiting", question=PAYMENT_QUESTION)
    except (LLMTimeout, IncompleteModelOutput) as exc:
        _pause_model_stage(state, exc)


def _advance(state, root, pipeline, cfg, client, recorder, answer, allow_tests, on_checkpoint=None,
             plan_client=None, review_client=None, grants=None):
    plan_client = plan_client or client
    review_client = review_client or plan_client
    for task in state.get("tasks") or []:
        augment_task_scope(task)
    status = state["status"]
    if status == "delivered":
        return
    if status == "waiting":
        if reason := review_retry_reason(state):
            state["history"][-1].update(superseded=True, superseded_reason=reason)
            state.update(status="review", question="", issues=[])
            return
        if can_resume_acceptance_review(state):
            last = state["history"][-1] if state["history"] else None
            state.pop("acceptance_repaired_cycle", None)
            state.pop("acceptance_retry_blocked", None)
            if not state.get("acceptance_repair"):
                last.update(superseded=True, superseded_reason="验收登记重新核对")
                pending = list(dict.fromkeys(
                    issue["criterion"] for issue in last["issues"]
                    if issue.get("reason") == "acceptance_registration"
                    or issue["message"] == "缺少可运行的逐项验收证据"
                ))
                state["acceptance_repair"] = {"pending": pending, "evidence": last["evidence"]}
            state.update(status="acceptance", question="", issues=[])
            return
        if can_retry_acceptance(state):
            if not client:
                state["question"] = "请启用模型服务后重试当前批次。"
                return
            answer_text = answer.strip()
            # 重试前用户给的说明要留下来并带进执行上下文（user_answer）与授权表：
            # 只把状态改回 execute 等于原样再跑一遍，同一处验收参数照样填错。
            if answer_text or grants:
                state.setdefault("user_decisions", []).append(
                    {"cycle": state["cycle"], "question": state["question"],
                     "answer": answer_text or "重试当前批次"})
                grant_paths(state, list(grants or []) + _contract_grants(answer_text))
            if answer_text:
                state["answer"] = answer_text
            state.update(status="execute", question="")
            return
        if state.get("waiting_for_tests") and not allow_tests:
            raise ValueError("请勾选允许运行项目命令和测试后继续")
        if not answer.strip():
            # 自愈类失败（截断/工具超限）不需要人写处理意见：空答复直接按自动继续处理。
            if (state.get("issues") and all(_self_healing_issue(issue) for issue in state["issues"])
                    and not state.get("repair_cap_reached") and state.get("cycle", 1) < MAX_REPAIR_CYCLE):
                answer = "自动继续处理：拆小任务并小步写入"
            else:
                raise ValueError("请先填写答复")
        state.pop("acceptance_repair", None)
        state.pop("acceptance_repaired_cycle", None)
        next_status = "review" if state.pop("waiting_for_tests", False) and allow_tests else "repair"
        answer_text = answer.strip()
        grant_list = list(grants or []) + _contract_grants(answer_text)
        if state.get("repair_cap_reached"):
            if not grant_list:
                raise ValueError("已达返工轮次上限：请在“授权写入路径”填写新路径，并在答复中明确同意后再提交。")
            used = int(state.get("human_repair_extensions") or 0)
            if used >= MAX_HUMAN_REPAIR_EXTENSIONS:
                raise ValueError("人工追加返工轮次已用完，请重新开始一轮或带已知问题交付。")
            state["human_repair_extensions"] = used + 1
            state.pop("repair_cap_reached", None)
            state.setdefault("human_repair_extension_log", []).append({
                "cycle": state["cycle"], "count": used + 1, "paths": grant_list,
                "answer": answer_text,
            })
        state.setdefault("user_decisions", []).append({"cycle": state["cycle"], "question": state["question"], "answer": answer_text})
        # 显式授权的路径优先；答复文本里的授权语义只作兜底（F-1 正门 / 兜底两条路都留）。
        grant_paths(state, grant_list)
        state.update(status=next_status, answer=answer_text, question="", repair_until=state["cycle"] + 2,
                     allow_tests=bool(allow_tests) or state["allow_tests"])
        return
    if status == "repair":
        _repair(state, pipeline, cfg, plan_client, recorder)
        return
    if status == "acceptance":
        _repair_acceptance(state, client, root)
        return
    if status == "review":
        if not state["allow_tests"]:
            state.update(status="waiting", waiting_for_tests=True, issues=[],
                         question="请确认是否允许运行本次工作区的项目命令和测试。")
            return
        result = _review(state, root, review_client, recorder)
        if result is None:
            return
        issues, evidence = result
        state["history"].append({"cycle": state["cycle"], "evidence": evidence, "issues": issues})
        # 缺陷台账（旁路投影）：每轮从历次快照重算，所以老会话升级上来也能立刻看到"第几条开着"。
        # 只写 state 与事件，不参与判定；判定用的是下面 review.result 与停滞/振荡两处。
        state["defect_ledger"] = defect_ledger.build(
            state["history"], resolutions=state.get("defect_resolutions"))
        _emit(recorder, "review.ledger", stage="review", actor="review-agent",
              status="warn" if state["defect_ledger"]["summary"]["open"] else "ok",
              data=defect_ledger.summary(state["defect_ledger"]))
        _emit(recorder, "review.result", stage="review", actor="review-agent",
              status="warn" if issues else "ok",
              data={"cycle": state["cycle"], "issues": len(issues),
                    "blocking": len([issue for issue in issues if metrics.issue_severity(issue) == "blocking"])})
        # 阻断口径与 `_review` 里同一套（`_is_hard_issue`）：卷子没过 = 全硬；卷子过了 =
        # 只认可执行复现。用 severity 重判会造出两套标准，反而把无 repro 的意见整类放过。
        external_ok = _evidence_allows_veto(evidence)
        blocking = [issue for issue in issues
                    if _is_hard_issue(issue, external_ok) or issue.get("reason") in _UNDELIVERABLE_REASONS]
        soft = [issue for issue in issues if issue not in blocking]
        if soft:
            # 提示级问题不阻断交付，但必须留痕：复盘要能回答"这次是带着什么提示交出去的"。
            state["soft_issues"] = [
                {"message": _normalize_message(issue.get("message", "")),
                 "tasks": list(issue.get("task_ids") or []),
                 "reason": issue.get("reason") or "review_opinion",
                 "path": issue.get("path", "")}
                for issue in soft[:20]
            ]
            _emit(recorder, "review.soft_kept", stage="review", actor="platform", status="warn",
                  data={"cycle": state["cycle"], "count": len(soft),
                        "reasons": sorted({issue.get("reason") or "review_opinion" for issue in soft})})
        if not blocking:
            # 只剩提示级：交付。S5 之前这里写的是 `if not issues`，于是"降级成提示"的意见
            # 依然让流程永远进不了 delivered——返工次数被省了，东西还是交不出去。
            _emit(recorder, "review.soft_delivered", stage="review", actor="platform", status="warn",
                  data={"cycle": state["cycle"], "count": len(soft)})
            state.update(status="delivered", issues=[], review_digest="", review_keys=[], stall_rounds=0)
            return
        issues = blocking
        digest = _workspace_digest(root, state)
        keys = [list(k) for k in sorted(_issue_fingerprint(issue) for issue in issues)]
        unchanged = digest == state.get("review_digest") and keys == state.get("review_keys")
        stall_rounds = state.get("stall_rounds", 0) + (1 if unchanged else 0)
        if unchanged and stall_rounds >= REVIEW_STALL_LIMIT:
            summary = "；".join(_normalize_message(issue["message"]) for issue in issues[:5])
            state.update(status="waiting", issues=issues, stall_rounds=stall_rounds,
                         question="返工后工作区与上一轮审查相比没有实质改动，以下问题仍未解决：" + summary + "。请补充处理意见后继续。")
            return
        state.update(stall_rounds=stall_rounds, review_digest=digest, review_keys=keys)
        churn = defect_ledger.oscillation(state["defect_ledger"])
        if OSCILLATION_TO_HUMAN and churn["is_oscillating"]:
            # 与停滞不是同一类：停滞是"没动"，这里是"一直在动但不收敛"。
            # 继续返工只会重复同一处改动，交人裁决比再跑一轮更省。
            state.update(status="waiting", issues=issues,
                         question="返工在原地来回：" + (churn["hint"] or "同一处问题反复出现")
                                  + "。继续自动返工大概率还是同一处改动，请裁决是否换实现思路或放宽该条要求。")
            return
        _failed(state, issues)
        return
    batches = state["plan"]["batches"]
    if state["plan"].get("blocked"):
        issues = [_issue(str(item.get("reason") or "任务未进入执行计划"), [item["task_id"]])
                  for item in state["plan"]["blocked"]]
        state.update(status="waiting", issues=issues, question="请补充阻塞任务的依赖、出处或验收条件。")
        return
    if state["batch"] >= len(batches):
        state["status"] = "review"
        return
    tasks = {task["task_id"]: (i, task) for i, task in enumerate(state["tasks"], 1)}
    outputs = state.setdefault("batch_outputs", {})
    drafts = state.setdefault("worker_drafts", {})
    batch = batches[state["batch"]]
    tids = [tid for tid in batch["task_ids"] if tid not in state["done"] and tid not in outputs]
    if not tids:
        state["batch"] += 1
        return
    _emit(recorder, "batch.start", stage="execute", actor="orchestrator",
          data={"batch": state["batch"] + 1, "total_batches": len(batches), "tasks": tids,
                "parallel_limit": batch.get("parallel_limit", 0),
                "scope_missing": sorted(tid for tid in tids if not (tasks[tid][1].get("files_allowed") or [])),
                "scope_narrow": sorted(tid for tid in tids if _scope_narrow(tasks[tid][1])),
                "takeovers": sorted(set(tids) & set(state.get("takeovers", {})))})
    issues = []
    with ThreadPoolExecutor(max_workers=max(1, min(8, len(tids)))) as pool:
        jobs = {tid: pool.submit(_worker, state, tasks[tid][1], root, client, tasks[tid][0]) for tid in tids}
        for tid, job in jobs.items():
            _emit(recorder, "task.start", stage="execute", actor="execution-agent", data={"task_id": tid, "batch": state["batch"] + 1})
            try:
                outputs[tid] = job.result()
            except WorkerFailure as exc:
                issue = {**_issue(str(exc), [tid]), "reason": exc.reason, "actions": exc.actions}
                issues.append(issue)
                state.setdefault("execution_failures", []).append({"cycle": state["cycle"], **issue})
                if exc.reason in {"model_timeout", "invalid_acceptance_check"}:
                    drafts[tid] = exc.draft
                    continue
            drafts.pop(tid, None)
    if not drafts:
        state.pop("worker_drafts")
    timeout_issues = [issue for issue in issues if issue["reason"] == "model_timeout"]
    # 只有整批全部超时才整体暂停模型阶段；部分超时时先落地成功产物，失败任务进返工，不被同批卡死。
    if timeout_issues and not outputs:
        state["issues"] = issues
        _pause_model_stage(state, "执行 Agent 的模型请求重试后仍超时")
        return
    conflicts = []
    if outputs:
        conflicts = _merge(state, root, outputs, client)
    conflict_tids = {tid for conflict in conflicts for tid in conflict.get("task_ids", [])}
    issues.extend(conflicts)
    clean = {tid: value for tid, value in outputs.items() if tid not in conflict_tids}
    for tid, (files, _, trace) in clean.items():
        if tid not in state["done"]:
            state["done"].append(tid)
            state["changes"][tid] = {"files": sorted(files), "tools": [item["action"]["action"] for item in trace]}
            _emit(recorder, "task.done", stage="execute", actor="execution-agent", data={"task_id": tid, "files": sorted(files)})
    # 成功产物已登记，移出待重跑缓存；冲突任务保留，待返工重排后再执行。
    for tid in list(outputs):
        if tid not in conflict_tids:
            outputs.pop(tid, None)
    if not outputs:
        state.pop("batch_outputs")
    if on_checkpoint:
        on_checkpoint(state)
    _emit(recorder, "batch.end", stage="execute", actor="orchestrator",
          data={"batch": state["batch"] + 1, "done": len(clean), "failed": len(issues),
                "files": sum(len(files) for files, _, _ in clean.values()),
                "paused": bool(state.get("paused"))})
    if stats := state.get("context_stats"):
        # 上下文预算的实际体检结果（ADR-007 S2）：超限被裁剪过就一目了然。
        _emit(recorder, "context.budget", stage="execute", actor="orchestrator",
              data={"budget": MAX_CONTEXT_CHARS, **stats})
    if issues:
        for issue in issues:
            for tid in (issue.get("task_ids") or []):
                _emit(recorder, "task.fail", stage="execute", actor="execution-agent", status="warn",
                      data={"task_id": tid, "cycle": state["cycle"], "reason": issue["message"]})
        if any(_payment_issue(issue) for issue in issues):
            state.update(status="waiting", payment_retry_stage="execute", question=PAYMENT_QUESTION, issues=issues)
        else:
            _failed(state, issues)
        return
    state["batch"] += 1
    state["issues"] = [issue for issue in state["issues"] if issue.get("reason") != "model_timeout"]


def _failed(state, issues):
    state.update(issues=issues)
    if any(issue.get("reason") == "authorization_dead_end" for issue in issues):
        # F-3：不是代码问题，是缺授权。直接问人，而不是继续返工烧额度。
        state.update(status="waiting", waiting_for_tests=True,
                     question="执行 Agent 需要运行项目命令或测试，但本会话没有授权。请确认是否允许运行项目命令和测试后继续。")
        return
    state.update(status="repair")
    if issues and all(issue.get("reason") == "invalid_acceptance_check" for issue in issues):
        # 验收参数填错是模型自己就能改的格式问题：自动进入返工重新提交，不打断用户。
        # 只有返工轮次也耗尽时才停到等待态，保留「重试当前批次」作为最后出口。
        if state["cycle"] < MAX_REPAIR_CYCLE:
            state["repair_until"] = min(MAX_REPAIR_CYCLE, state["cycle"] + 2)
        else:
            state.update(status="waiting", question="验收参数多次未能纠正。可以重试当前批次。")
        return
    if state["cycle"] >= state.get("repair_until", 3):
        # 自愈类失败（输出被长度上限截断、工具调用耗尽）：拆小任务、小步写入就能恢复，
        # 继续自动返工到硬上限 MAX_REPAIR_CYCLE，不打断用户、不要求补处理意见。
        if (issues and all(_self_healing_issue(issue) for issue in issues)
                and state["cycle"] < MAX_REPAIR_CYCLE):
            state["repair_until"] = min(MAX_REPAIR_CYCLE, state["cycle"] + 2)
        else:
            state.update(status="waiting", question="当前修复未通过。请补充处理意见以继续。")
