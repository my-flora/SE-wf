"""S5：真跑流程二做题（**会烧额度**，默认不接 --check 以外的用法是故意的）。

和 S3/S4 的区别只有一句：S3/S4 验的是"卷子有没有判别力"（喂参考实现），
这里验的是"**我们的流程能不能把题做出来**"（喂题面，让模型自己做）。

流程二 `delivery_workflow.py` 一行不改。这里只做四件事：

1. 题面（toy 的 `spec.md`）原样当 `spec_text` 交给 `pipeline.run` 编排；
2. 卷子摆进工作区 `exam/`（只读，和 `app.py` 建会话时的摆法一致）；
3. 循环 `advance` 到 `delivered`，每一批的墙钟和返工次数都记下来；
4. 用同一条外部卷子通道 `_run_external_suite` 判分——**没有第二套判分**。

所以这里跑出来的分数，等于"流程二在无人值守下把这道题做到什么程度"。

用法：

    # 先探一次：只编排 + 跑第一批，确认链路通、估一下耗时（仍然会调模型）
    py -3 benchmarks/adapters/flow2.py --task calc --runs 1 --probe

    # 正式跑：3 题 × 2 次
    py -3 benchmarks/adapters/flow2.py --task calc --task money --task todo --runs 2 \
        --record benchmarks/records/score.csv

    # 0 额度自检：只验"搭台 + 判分"这条线，不调模型
    py -3 benchmarks/adapters/flow2.py --task calc --dry-run
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import arena  # noqa: E402  （arena 已把仓库根放进 sys.path）

REPO = arena.REPO
TOYS = REPO / "benchmarks" / "toys"
SUITE = "exam"

# 无人值守跑分时的"操作员答复"。**只用这一句，每道题每次跑都相同**——
# 一旦按题改答复，量到的就是"人教会模型做题"，不是流程自己做题。
# 这句话只回答流程会问的那几类问题（能不能跑测试、能不能新增文件、卡住了怎么办），
# 不提供任何题目相关的提示（题面在 spec.md 里，答复里不重复）。
AUTO_ANSWER = (
    "按当前规格与约束继续。允许运行本项目已有的命令与测试；"
    "不得修改 tests/ 下已有文件，需要新增用例请单独建任务；"
    "如果同一问题连续两轮没有实质进展，就按当前状态收敛并说明原因。"
)

import delivery_workflow as dw  # noqa: E402
from config import DecomposeConfig, OrchestrateConfig  # noqa: E402
from config import load_llm_config, load_plan_llm_config, load_review_llm_config  # noqa: E402
from llm import DeepSeekClient, LLMError  # noqa: E402
from pipeline import Pipeline  # noqa: E402


def toy_names():
    return sorted(p.name for p in TOYS.iterdir() if p.is_dir() and (p / "spec.md").is_file())


def stage(task_dir, root):
    """摆台：卷子进 `exam/`，实现在根目录（执行引擎自己往根上写）。

    和 `nl2repo.stage()` 是同一套位置约定：卷子用 `parents[1]` 找实现，位置就是契约。
    """
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    arena.copy_tree(Path(task_dir) / "tests", root / SUITE)
    return SUITE


def _clients():
    """三个角色各一个客户端：执行 / 规划 / 审查（审查与实现异构，ADR-007 D6）。"""
    exec_cfg = load_llm_config()
    plan_cfg = load_plan_llm_config()
    review_cfg = load_review_llm_config()
    if not exec_cfg.available:
        raise SystemExit("没有可用的模型配置（DEEPSEEK_API_KEY / SE_WORKFLOW_OFFLINE），"
                         "真跑做不了；要看搭台和判分用 --dry-run")
    client = DeepSeekClient(exec_cfg)
    plan_client = DeepSeekClient(plan_cfg) if plan_cfg.available else client
    review_client = DeepSeekClient(review_cfg) if review_cfg.available else plan_client
    return exec_cfg, plan_cfg, client, plan_client, review_client


def run_once(task, attempt, args, clients):
    """跑一次完整流程二；返回一行记录（dict）。异常也变成一行记录，不吞。"""
    task_dir = TOYS / task
    spec_text = (task_dir / "spec.md").read_text(encoding="utf-8")
    exec_cfg, plan_cfg, client, plan_client, review_client = clients

    scratch = Path(tempfile.mkdtemp(prefix="flow2-%s-" % task))
    root = scratch / "workspace"
    suite = stage(task_dir, root)

    row = {
        "run_id": "%s-%s-%d" % (getattr(args, "run_prefix", "s5"), task, attempt),
        "benchmark": "flow2",
        "task_id": task,
        "attempt": attempt,
        "model": exec_cfg.model,
        "gate_profile": "demo",
        "spec_version": "",
    }
    started = time.time()
    pipeline = Pipeline(plan_cfg)
    oc = OrchestrateConfig()
    try:
        result = pipeline.run(spec_text, DecomposeConfig(), oc)
        if not result.get("ok"):
            row.update(gate_result="plan_failed", note="编排没出计划：%s" % (result.get("error") or "")[:200])
            return row, root
        row["tasks_total"] = len(result.get("tasks") or [])
        row["requirements_total"] = len((result.get("spec") or {}).get("acceptance") or [])

        state = dw.start(spec_text, result, gate_profile="demo", external_suite=suite)
        row["spec_version"] = (state.get("spec_freeze") or {}).get("sha256", "")[:12]

        batches = 0
        asked = 0
        states = []
        trail = []
        while state.get("status") != "delivered" and batches < args.max_batches:
            if time.time() - started > args.timeout:
                row.update(note="超过 %ds 未到 delivered" % args.timeout)
                break
            before = state.get("status")
            if before == "waiting":
                # 流程在等人答话：用固定那句答复继续，并如实记一次人工干预
                states.append({"batch": batches, "status": before,
                               "question": (state.get("question") or "")[:300]})
                asked += 1
            dw.advance(state, root, pipeline, oc, client, None,
                       AUTO_ANSWER if before == "waiting" else "",
                       allow_tests=args.allow_tests,
                       plan_client=plan_client, review_client=review_client)
            batches += 1
            trail.append({
                "batch": batches,
                "from": before,
                "to": state.get("status"),
                "cycle": state.get("cycle"),
                "done": len(state.get("done") or []),
                "issues": [i.get("message", "")[:80] for i in (state.get("issues") or [])][:3],
                "question": (state.get("question") or "")[:200],
            })
            if state.get("paused"):
                # 暂停是"额度/网络"类错误的落点，继续 advance 只会空转
                row.update(gate_result="paused", note="%s：%s" % (before, state.get("pause_reason", ""))[:200])
                break

        row["wall_clock_s"] = round(time.time() - started, 1)
        row["repair_cycles"] = max(0, int(state.get("cycle") or 1) - 1)
        row["tasks_done"] = len(state.get("done") or [])
        row["human_interventions"] = asked
        row["_waiting"] = states
        row["_trail"] = trail

        # 卷子与"流程有没有交付"是两个维度，分开报 —— 混在一起会把
        # "代码其实做对了、流程自己卡住" 误读成 "题没做出来"。
        evidence = arena.judge(root, suite)
        cases = arena.outcome(evidence) or {}
        total = cases.get("passed", 0) + cases.get("failed", 0) + cases.get("errors", 0)
        row["external_pass"] = "%d/%d" % (cases.get("passed", 0), total) if total else "?"
        solvable = bool(evidence.get("ok"))
        delivered = state.get("status") == "delivered"
        row["gate_result"] = ("delivered_pass" if delivered and solvable else
                              "delivered_fail" if delivered else
                              "undelivered_pass" if solvable else "undelivered_fail")
        tail = "到 delivered 用了 %d 批" % batches if delivered else "停在 %s/%d 批" % (
            state.get("status"), batches)
        row["note"] = "%s；卷子%s（%s）" % (tail, "通过" if solvable else "未过", row["external_pass"])
        return row, root
    except (LLMError, RuntimeError, ValueError, KeyError) as exc:
        row["wall_clock_s"] = round(time.time() - started, 1)
        row["gate_result"] = "error"
        row["note"] = "%s: %s" % (type(exc).__name__, str(exc)[:180])
        return row, root
    except Exception as exc:  # 没预料到的，也要留一行，别静默
        row["wall_clock_s"] = round(time.time() - started, 1)
        row["gate_result"] = "crash"
        row["note"] = "%s: %s" % (type(exc).__name__, str(exc)[:180])
        row["_trace"] = traceback.format_exc()[-800:]
        return row, root


def dry_run(task):
    """0 额度自检：只验搭台和判分，确认脚本本身没写错。"""
    task_dir = TOYS / task
    with arena.workspace("flow2-dry-") as root:
        suite = stage(task_dir, root)
        # 用参考实现填进去，应该通过；用 naive 填，应该被拦
        arena.copy_tree(task_dir / "reference", root)
        good = arena.judge(root, suite)
    with arena.workspace("flow2-dry-") as root:
        suite = stage(task_dir, root)
        arena.copy_tree(task_dir / "naive", root)
        bad = arena.judge(root, suite)
    ok = good.get("ok") and not bad.get("ok")
    print("%s：参考实现 %s ｜ 笨实现 %s ｜ %s" % (
        task, arena.brief(good), arena.brief(bad), "脚本没问题" if ok else "搭台或判分写错了"))
    return 0 if ok else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description="S5：真跑流程二做题（会烧额度）")
    parser.add_argument("--task", action="append", help="toy 名；可重复。缺省跑全部")
    parser.add_argument("--runs", type=int, default=1, help="每题跑几次（默认 1）")
    parser.add_argument("--record", help="记分表 CSV 路径")
    parser.add_argument("--dry-run", action="store_true", help="只验搭台+判分，不调模型（0 额度）")
    parser.add_argument("--probe", action="store_true", help="只跑编排 + 第一批，用来估耗时")
    parser.add_argument("--timeout", type=int, default=1800, help="单次墙钟上限（秒）")
    parser.add_argument("--max-batches", type=int, default=12, help="advance 最多推进多少批")
    parser.add_argument("--no-tests", dest="allow_tests", action="store_false",
                        help="不允许模型跑项目命令和测试（默认允许：流程卡在'等你允许跑测试'这道门上时就推进不下去）")
    parser.add_argument("--keep", help="把工作区留在该目录（默认临时目录，跑完保留不删）")
    parser.add_argument("--out", help="把结果行写成 JSON，方便贴给报告")
    parser.add_argument("--run-prefix", default="s5",
                        help="run_id 前缀（默认 s5）。重跑要换前缀，否则会和历史行撞号")
    args = parser.parse_args(argv)
    args.allow_tests = True if not hasattr(args, "allow_tests") else args.allow_tests
    if args.probe:
        args.max_batches = 1

    tasks = args.task or toy_names()
    unknown = [name for name in tasks if name not in toy_names()]
    if unknown:
        parser.error("没有这道 toy：%s（现有：%s）" % ("、".join(unknown), "、".join(toy_names())))
    if args.dry_run:
        return max(dry_run(name) for name in tasks)

    clients = _clients()
    print("执行模型 %s ｜ 规划 %s ｜ 审查 %s" % (
        clients[0].model, clients[1].model, load_review_llm_config().model or clients[1].model))
    rows = []
    for name in tasks:
        for attempt in range(1, args.runs + 1):
            print("\n[%s 第 %d 次] 开始 %s" % (name, attempt, time.strftime("%H:%M:%S")))
            row, root = run_once(name, attempt, args, clients)
            print("  结果：%s ｜ %s ｜ %ss" % (row.get("gate_result"), row.get("note", ""),
                                          row.get("wall_clock_s", "?")))
            for item in row.get("_waiting") or []:
                print("    等待过答复（第 %s 批 ｜ %s）：%s" % (
                    item["batch"], item["status"], (item["question"] or "（无追问文本）")[:160]))
            if row.get("_trail") and (row.get("gate_result") or "").startswith("undelivered"):
                print("    最后 3 批的走向：")
                for step in row["_trail"][-3:]:
                    print("      #%s %s→%s cycle=%s done=%s issues=%s" % (
                        step["batch"], step["from"], step["to"], step["cycle"],
                        step["done"], step["issues"] or "无"))
                    if step["question"]:
                        print("        追问：%s" % step["question"][:140])
            if row.get("_trace"):
                print("  异常栈尾部：\n" + row["_trace"])
            if args.record:
                arena.append_record(args.record, {k: v for k, v in row.items() if not k.startswith("_")})
            if args.keep:
                target = Path(args.keep) / ("%s-%d" % (name, attempt))
                target.parent.mkdir(parents=True, exist_ok=True)
                # 先清空：否则上一次跑的产物会留在里面，证据里混进"不是这轮写的文件"
                if target.exists():
                    arena.release(target)
                arena.copy_tree(root, target)
                print("  工作区留在：%s" % target)
            else:
                arena.release(root.parent)
            rows.append(row)
    if args.out:
        Path(args.out).write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
        print("\n结果已写出：%s" % args.out)
    passed = sum(1 for r in rows if r.get("gate_result") == "delivered_pass")
    print("\n合计 %d 次：交付且卷子通过 %d ｜ 其余 %d" % (len(rows), passed, len(rows) - passed))
    if args.probe:
        # 探路只截一批，本来就到不了 delivered，不算失败
        return 0
    return 0 if passed == len(rows) else 1


if __name__ == "__main__":
    sys.exit(main())
