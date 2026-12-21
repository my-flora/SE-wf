"""缺陷台账离线回放：不调模型、不烧额度，把"多轮混合缺陷"演一遍。

为什么需要它
------------
台账的价值只有在"多轮、混合缺陷、部分修好、部分反复"时才看得出来。而这三种情况
在本地几乎不会自然出现：`SE_WORKFLOW_OFFLINE=1` 走规则兜底，审查永远报 0 问题
（`runs/` 里 56 轮历史全是空 issues）；真跑一遍完整编码流程又要等很久、烧掉不少额度。

这个脚本用**真实代码**跑**构造的场景**：
  - `delivery_workflow.start / advance` —— 真的流程状态机，不重写
  - `defect_ledger.build / summary / oscillation / render_markdown` —— 真的台账
  - 只替换两处外部输入：`_review`（本轮审查报什么）和 `_workspace_digest`（工作区摘要）
    —— 这两处本来就是"模型说的话"和"磁盘的状态"，离线时无处可取

所以它验证的是**台账逻辑与接线**，不是"模型能不能审出真缺陷"。后者只能真跑。

用法
----
    py -3 scripts/replay_defects.py                  # 默认收敛场景
    py -3 scripts/replay_defects.py --scene oscillate # 振荡转人工场景
    py -3 scripts/replay_defects.py --md out.md       # 同时写出台账报告
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

os.environ.setdefault("SE_WORKFLOW_OFFLINE", "1")

import defect_ledger as ledger  # noqa: E402
import delivery_workflow as flow  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # 老解释器或已重定向
    pass


# ---------------------------------------------------------------- 场景数据
# 一个能想得清的小项目，缺陷才好归属：谁的文件、哪条验收。
SPEC = """# 产品：校园二手书交易平台
## 任务目标
让本校学生把闲置教材挂出来、按 ISBN 搜到并线上下单，线下自提。
## 功能模块
### 下单
- 库存为 0 时不允许下单
- 下单成功后库存减 1
- 未登录用户不能下单
"""

RESULT = {
    "spec": {
        "spec_id": "SPEC-REPLAY", "product": "校园二手书交易平台",
        "goal": "闲置教材挂卖与下单", "version": "1.0", "modules": [],
        "constraints": [], "acceptance": ["库存为 0 时不允许下单", "下单成功后库存减 1", "未登录用户不能下单"],
        "questions": [], "source_format": "markdown", "raw_chars": len(SPEC),
        "requirements": [
            {"req_id": "R1", "text": "库存为 0 时不允许下单", "module": "下单", "kind": "functional",
             "priority": "P1", "section": "功能模块", "line": 6},
            {"req_id": "R2", "text": "下单成功后库存减 1", "module": "下单", "kind": "functional",
             "priority": "P1", "section": "功能模块", "line": 7},
            {"req_id": "R3", "text": "未登录用户不能下单", "module": "下单", "kind": "functional",
             "priority": "P1", "section": "功能模块", "line": 8},
        ],
    },
    "tasks": [
        {"task_id": "T1", "title": "下单与库存扣减", "description": "POST /orders 扣库存",
         "module": "下单", "kind": "backend", "deliverable": "app/order.py",
         "acceptance_criteria": ["C1", "C2"], "depends_on": [], "suggested_role": "backend",
         "estimate_days": 1.5, "priority": "P1",
         "source_refs": [{"req_id": "R1", "section": "功能模块", "line": 6, "quote": "库存为 0"}],
         "status": "ready", "pending_reason": "", "origin": "llm"},
        {"task_id": "T2", "title": "下单页", "description": "下单按钮与登录拦截",
         "module": "下单", "kind": "frontend", "deliverable": "web/order.js",
         "acceptance_criteria": ["C3"], "depends_on": ["T1"], "suggested_role": "frontend",
         "estimate_days": 1.0, "priority": "P1",
         "source_refs": [{"req_id": "R3", "section": "功能模块", "line": 8, "quote": "未登录用户"}],
         "status": "ready", "pending_reason": "", "origin": "llm"},
    ],
    "plan": {
        "plan_id": "PLAN-01", "spec_version": "v1", "strategy": "max_parallel",
        "batches": [{"batch_index": 1, "parallel_limit": 2, "task_ids": ["T1"], "rationale": "先后端"},
                    {"batch_index": 2, "parallel_limit": 2, "task_ids": ["T2"], "rationale": "再前端"}],
        "parallel_groups": [["T1"], ["T2"]], "critical_path": ["T1", "T2"], "blocked": [],
        "rationale": [], "stats": {}, "generated_at": "2026-12-06T00:00:00+00:00",
        "valid": True, "errors": [], "version": 1, "supersedes": {},
        "config_fingerprint": "replay00001",
    },
}


def issue(message, path="", criterion="", task_ids=("T1",), reason=""):
    item = {"message": message, "path": path, "criterion": criterion, "task_ids": list(task_ids)}
    if reason:
        item["reason"] = reason
    return item


def evidence(criterion="", path="", method="unit_tests", test_id="", detail=""):
    item = {"kind": "acceptance", "ok": True, "method": method, "criterion": criterion}
    if path:
        item["path"] = path
    if test_id:
        item["matched_test_id"] = test_id
    if detail:
        item["detail"] = detail
    return item


def _round(cycle, issues, checks=()):
    return {"cycle": cycle, "issues": list(issues), "evidence": list(checks)}


# 场景 = 逐轮审查结果 + 返工额度 + 期望结论。
# `repair_until` 是流程自带的返工额度（默认 3 轮，撞线就转人工）。收敛场景要 6 轮才演得完，
# 这里显式放宽并在输出里标出来——用默认值时，多缺陷项目基本都会在第 3 轮被交回人工。
SCENES = {
    "converge": {
        "describe": "混合缺陷逐条关掉，其中一条只有「本轮未再报出」的弱结案",
        "repair_until": 6,
        "expect": {"status": "delivered", "open": 0, "closed": 4,
                   "verified_closed": 3, "unverified_closed": 1, "oscillating": False},
        "steps": [
        _round(1, [
            issue("改动写到了工作区外的 shared/config.json", path="shared/config.json",
                  reason="scope_dead_end", task_ids=("T1",)),
            issue("test_place_order 断言失败：期望库存 4，实际 3", path="app/order.py",
                  criterion="C2", task_ids=("T1",)),
            issue("验收条件 C3「未登录用户不能下单」没有对应测试", path="web/order.js",
                  criterion="C3", task_ids=("T2",)),
            issue("验收登记引用了不存在的测试 test_login_guard", path=".se/acceptance.json",
                  task_ids=("T2",)),
        ]),
        _round(2, [
            issue("验收条件 C3「未登录用户不能下单」没有对应测试", path="web/order.js",
                  criterion="C3", task_ids=("T2",)),
            issue("验收登记引用了不存在的测试 test_login_guard", path=".se/acceptance.json",
                  task_ids=("T2",)),
        ], [
            # 第 1 条越界写入：本轮范围复核通过 → 按 path 结案
            evidence(path="shared/config.json", method="scope_check", detail="仅改动工作区内文件"),
            # 第 2 条单测：本轮该条测试变绿 → 按 criterion 结案
            evidence(criterion="C2", test_id="tests/test_order.py::test_place_order",
                     detail="期望库存 4，实际 4"),
        ]),
        _round(3, [
            issue("验收登记引用了不存在的测试 test_login_guard", path=".se/acceptance.json",
                  task_ids=("T2",)),
        ], [
            evidence(criterion="C3", test_id="tests/test_order.py::test_guest_blocked",
                     detail="未登录请求返回 401"),
        ]),
        # 第 4 轮：登记那条不再报出，但本轮没有任何指向它的证据 → 弱结案
        _round(4, [], [
            evidence(criterion="C2", test_id="tests/test_order.py::test_place_order"),
        ]),
        _round(5, []),
        ],
    },
    "oscillate": {
        "describe": "同一文件一轮里关掉一条又新开一条，原地来回",
        "repair_until": None,
        "expect": {"status": "waiting", "open": 2, "oscillating": True},
        "steps": [
        _round(1, [
            issue("下单接口拼错变量名导致 500", path="app/order.py", criterion="C2", task_ids=("T1",)),
            issue("下单按钮文案与设计稿不一致", path="web/order.js", task_ids=("T2",)),
        ]),
        # 第 2 轮：app/order.py 上一条关掉、同文件又冒出并发出单问题 → 改一处坏一处
        _round(2, [
            issue("下单按钮文案与设计稿不一致", path="web/order.js", task_ids=("T2",)),
            issue("并发出单未加锁，库存被扣成负数", path="app/order.py", criterion="C2", task_ids=("T1",)),
        ], [
            evidence(criterion="C2", test_id="tests/test_order.py::test_place_order"),
        ]),
        ],
    },
}

SEVERITY_LABEL = {"blocking": "阻断", "warning": "提醒", "info": "提示"}


# ---------------------------------------------------------------- 回放
def run(scene_name):
    """按场景逐轮推进真实的 review 分支，返回每轮的快照与最终台账。"""
    scene = SCENES[scene_name]
    steps = scene["steps"]
    root = Path(tempfile.mkdtemp(prefix="replay-"))
    try:
        state = flow.start(SPEC, RESULT, allow_tests=True)
        if scene.get("repair_until"):
            state["repair_until"] = scene["repair_until"]
        rounds = []
        for index, step in enumerate(steps):
            if index:
                state["cycle"] = step["cycle"]
            state["status"] = "review"
            digest = f"digest-{step['cycle']}"
            with mock.patch.object(flow, "_review",
                                   return_value=(list(step["issues"]), list(step["evidence"]))), \
                    mock.patch.object(flow, "_workspace_digest", return_value=digest):
                flow.advance(state, root, None, None, allow_tests=True)
            data = state.get("defect_ledger") or {}
            rounds.append({
                "cycle": step["cycle"],
                "reported": len(step["issues"]),
                "status": state.get("status"),
                "question": state.get("question") or "",
                "summary": ledger.summary(data),
                "oscillating": ledger.oscillation(data)["is_oscillating"],
                "items": [dict(i) for i in data.get("items") or []],
            })
            if state.get("status") in ("waiting", "delivered", "approved"):
                break
        return {"rounds": rounds, "ledger": state.get("defect_ledger") or {},
                "status": state.get("status"), "question": state.get("question") or ""}
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _line(item):
    return "[%s %s] %s%s" % (
        "未关" if item["status"] == ledger.STATUS_OPEN else "已关",
        SEVERITY_LABEL.get(item["severity"], item["severity"]),
        item["path"] or "—",
        ("　" + item["message"]) if item["message"] else "",
    )


def _closure_note(item):
    closure = item.get("closure") or {}
    if item["status"] != ledger.STATUS_CLOSED:
        return ""
    if closure.get("strength") == ledger.CLOSURE_VERIFIED:
        return "　← 有证据结案（按%s）" % ("验收条件" if closure.get("matched_by") == "criterion" else "文件路径")
    return "　← 仅因本轮未再报出（弱结案）"


def render(rounds):
    out = []
    prev_items = {}
    for step in rounds:
        s = step["summary"]
        out.append("")
        out.append("第 %d 轮审查　报出 %d 条　→ 未关 %d / 已关 %d（有证据 %d · 弱结案 %d）%s"
                   % (step["cycle"], step["reported"], s["open"], s["closed"],
                      s["verified_closed"], s["unverified_closed"],
                      "　⚠ 检测到原地来回" if step["oscillating"] else ""))
        current = {i["key"]: i for i in step["items"]}
        for key, item in current.items():
            before = prev_items.get(key)
            if before is None:
                out.append("  新增  " + _line(item))
            elif before["status"] == ledger.STATUS_OPEN and item["status"] == ledger.STATUS_CLOSED:
                out.append("  关闭  " + _line(item) + _closure_note(item))
            elif before["status"] == ledger.STATUS_CLOSED and item["status"] == ledger.STATUS_OPEN:
                out.append("  复发  " + _line(item) + "　← 关了又开")
            elif item["status"] == ledger.STATUS_OPEN:
                out.append("  仍在  " + _line(item) + "　（第 %d 次被报出）" % (item["last_seen_cycle"]))
        for key, item in prev_items.items():
            if key not in current and item["status"] == ledger.STATUS_OPEN:
                after = next((i for i in step["items"] if i["key"] == key), None)
                target = after or item
                out.append("  关闭  " + _line(target) + _closure_note(target))
        prev_items = {i["key"]: i for i in step["items"]}
        if step["status"] == "waiting":
            out.append("  流程停下交人：%s" % (step["question"] or "（无提示语）"))
            out.append("  理由：继续派返工只会在同一处反复烧额度，这一步该由人换思路或放宽条件。")
    return "\n".join(out)


def verify(scene_name, result):
    exp = SCENES[scene_name]["expect"]
    data = result["ledger"]
    got = dict(ledger.summary(data))
    got["status"] = result["status"]
    got["oscillating"] = ledger.oscillation(data)["is_oscillating"]
    bad = []
    for field, want in exp.items():
        if got.get(field) != want:
            bad.append("%s 期望 %r 实际 %r" % (field, want, got.get(field)))
    return bad, got


def main(argv=None):
    parser = argparse.ArgumentParser(description="缺陷台账离线回放")
    parser.add_argument("--scene", default="converge", choices=sorted(SCENES))
    parser.add_argument("--md", default="", help="把台账（markdown）写到这个路径")
    parser.add_argument("--list", action="store_true", help="只列出可用场景")
    args = parser.parse_args(argv)

    if args.list:
        for name in sorted(SCENES):
            scene = SCENES[name]
            print("%-10s %d 轮　额度 %s　%s" % (
                name, len(scene["steps"]), scene.get("repair_until") or "默认(3)",
                scene.get("describe", "")))
        return 0

    scene = SCENES[args.scene]
    result = run(args.scene)
    print("场景：%s　%s" % (args.scene, scene.get("describe", "")))
    print("说明：走真实 advance()/台账代码，只替换审查结果与工作区摘要（离线无处可取），未调用模型。")
    if scene.get("repair_until"):
        print("　　　本场景把返工额度放宽到 %s 轮（流程默认 3 轮，撞线转人工）。" % scene["repair_until"])
    print(render(result["rounds"]))
    print("")
    print("最终台账")
    print(ledger.render_markdown(result["ledger"]))

    if args.md:
        path = Path(args.md)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# 缺陷台账回放 · %s\n\n```\n%s\n```\n\n%s\n" % (
            args.scene, render(result["rounds"]).strip(), ledger.render_markdown(result["ledger"])),
            encoding="utf-8")
        print("\n已写出：%s" % path)

    bad, got = verify(args.scene, result)
    print("")
    if bad:
        print("自检未通过：")
        for line in bad:
            print("  - " + line)
        print("  实际汇总：%s" % got)
        return 1
    print("自检通过：%s" % got)
    return 0


if __name__ == "__main__":
    sys.exit(main())
