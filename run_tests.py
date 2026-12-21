"""一键测试入口：按层跑、逐文件报耗时、失败即非零退出。

为什么不用 `unittest discover` 一把梭：
  1. discover 只给一个总数，看不出哪一层慢、哪一层脆；
  2. test_workflow_sessions 会起真实 HTTP 服务，混跑时偶发端口/临时目录冲突；
  3. 演示时需要"哪层红了"这个信息，而不是"总共红了"。

用法：
    py -3 -X utf8 run_tests.py                # 全部层，逐文件
    py -3 -X utf8 run_tests.py --layer 规划    # 只跑一层
    py -3 -X utf8 run_tests.py -k trace       # 只跑名字含 trace 的
    py -3 -X utf8 run_tests.py --list         # 只列清单，不执行
    py -3 -X utf8 run_tests.py --quick        # 跳过最慢的流程层

退出码：0 全绿，1 有失败，2 环境不对。
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))

# 分层不是按目录，是按"这一步在流水线里干什么"，报错时能直接定位到阶段。
LAYERS: dict[str, list[str]] = {
    "解析层": ["test_spec_parser", "test_idea_to_spec", "test_generalization", "test_idea_choices", "test_doc_templates", "test_spec_quality", "test_spec_coverage"],
    "讨论层": ["test_discussion", "test_requirements_ledger", "test_roles", "test_clarify_choices",
               "test_decision_answer", "test_workflow_point_answer", "test_discussion_obs",
               "test_discussion_workflow_obs", "test_experts"],
    "设计层": ["test_design_spec"],
    "规划层": ["test_pm_agent", "test_traceability", "test_dynamic_flow", "test_templates"],
    "编排层": ["test_orchestration"],
    "执行层": ["test_executor", "test_quality_checks", "test_export_gate", "test_versioning", "test_defect_ledger",
               "test_replay_defects", "test_web_ledger", "test_web_export", "test_local_workspace"],
    "本地成品层": ["test_local_product", "test_local_product_flow"],
    "流程层": ["test_pipeline", "test_workflow_sessions", "test_acceptance_registration", "test_spec_edit", "test_sandbox_deploy", "test_runs", "test_observability", "test_attention",
               "test_single_flow", "test_delivery_interaction", "test_flow2_context_metrics",
               "test_flow2_contract_closure", "test_flow2_evidence_contract",
               "test_flow2_gate_profile", "test_flow2_guardrails", "test_flow2_external_suite",
               "test_benchmark_adapters", "test_workflow_revision", "test_chat_offline",
               "test_project_rebind", "test_acceptance_items", "test_suite_mount_wiring"],
}

SLOW_LAYER = "流程层"


def _count_cases(module: str) -> int:
    path = os.path.join(ROOT, "tests", module + ".py")
    if not os.path.isfile(path):
        return 0
    with open(path, encoding="utf-8") as f:
        return len(re.findall(r"^\s+def test_", f.read(), re.M))


def _run(module: str, keyword: str = "") -> tuple[int, int, float, str]:
    """跑一个测试文件，返回（用例数, 失败数, 秒数, 结论行）。"""
    cmd = [sys.executable, "-X", "utf8", "-m", "unittest", f"tests.{module}"]
    if keyword:
        cmd += ["-k", keyword]
    env = dict(os.environ, SE_WORKFLOW_OFFLINE="1", PYTHONIOENCODING="utf-8")
    started = time.time()
    proc = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
    cost = time.time() - started
    out = (proc.stdout or "") + (proc.stderr or "")

    m = re.search(r"Ran (\d+) test", out)
    cases = int(m.group(1)) if m else 0
    # Python 3.12+ 对"一条都没跑"也返回非零并打 NO TESTS RAN；
    # 关键字筛选时这是正常情况，不能算失败。
    if cases == 0:
        return 0, 0, cost, "无匹配用例"
    if re.search(r"^OK", out, re.M):
        return cases, 0, cost, "OK"
    m = re.search(r"FAILED \(([^)]*)\)", out)
    detail = m.group(1) if m else "FAILED"
    fails = sum(int(n) for n in re.findall(r"=(\d+)", detail)) or 1
    return cases, fails, cost, f"FAILED ({detail})"


def main() -> int:
    ap = argparse.ArgumentParser(description="按层跑本项目的单元测试")
    ap.add_argument("--layer", default="", help="只跑某一层，如 规划层")
    ap.add_argument("-k", "--keyword", default="", help="用例名关键字过滤")
    ap.add_argument("--list", action="store_true", help="只列清单不执行")
    ap.add_argument("--quick", action="store_true", help=f"跳过 {SLOW_LAYER}")
    args = ap.parse_args()

    if sys.version_info < (3, 10):
        print(f"Python 版本过低：{sys.version.split()[0]}，需要 >= 3.10")
        return 2

    layers = {k: v for k, v in LAYERS.items() if not args.layer or k == args.layer}
    if not layers:
        print(f"没有这一层：{args.layer}；可选 {'/'.join(LAYERS)}")
        return 2

    print(f"项目根：{ROOT}")
    print(f"解释器：{sys.version.split()[0]}   模式：离线（SE_WORKFLOW_OFFLINE=1）\n")

    if args.list:
        total = 0
        for layer, modules in layers.items():
            n = sum(_count_cases(m) for m in modules)
            total += n
            print(f"[{layer}] {n} 条")
            for m in modules:
                print(f"    {m:<28} {_count_cases(m):>3} 条")
        print(f"\n合计 {total} 条")
        return 0

    total_cases = total_fails = 0
    total_cost = 0.0
    red: list[str] = []
    grand = time.time()

    for layer, modules in layers.items():
        if args.quick and layer == SLOW_LAYER:
            print(f"[{layer}] 已跳过（--quick）\n")
            continue
        print(f"[{layer}]")
        layer_cost = 0.0
        for m in modules:
            cases, fails, cost, verdict = _run(m, args.keyword)
            total_cases += cases
            total_fails += fails
            total_cost += cost
            layer_cost += cost
            mark = "✓" if not fails else "✗"
            print(f"  {mark} {m:<26} {cases:>3} 条  {cost:>6.2f}s  {verdict}")
            if fails:
                red.append(f"{layer}/{m}")
        print(f"  小计 {layer_cost:.2f}s\n")

    print("─" * 62)
    print(f"合计 {total_cases} 条 ｜ 失败 {total_fails} 条 ｜ 耗时 {total_cost:.2f}s ｜ 墙钟 {time.time() - grand:.2f}s")
    if total_fails:
        print(f"失败位置：{', '.join(red)}")
        print("复现：py -3 -X utf8 -m unittest <文件> -v")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
