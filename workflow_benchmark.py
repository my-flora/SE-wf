"""Fixed local CRUD microbenchmark. Each arm gets the same input and call ceiling."""
import secrets
import re
import tempfile
import time
from pathlib import Path

from executor import execute
from llm import DeepSeekClient, LLMError
from quality_checks import browser_checks

CASES = ["救助上报", "点餐清单", "图书登记", "待办事项", "活动报名", "维修工单", "库存登记", "读书笔记", "课程收藏", "访客登记"]
GROUPS = ["A", "B", "C"]


class MeteredClient(DeepSeekClient):
    calls = 0
    tokens = 0

    def _post(self, payload):
        if self.calls >= 6:
            raise LLMError("已达每组 6 次请求上限")
        self.calls += 1
        result = super()._post(payload)
        tokens = (result.get("usage") or {}).get("total_tokens")
        if self.tokens is not None:
            self.tokens = self.tokens + tokens if isinstance(tokens, int) else None
        return result


def generate(root, client, spec, group):
    if group == "A":
        html = client.chat([{"role": "user", "content": spec + "\n直接输出完整 HTML，不要代码围栏。"}])
        fence = re.fullmatch(r"```(?:html)?\s*(.*?)\s*```", html.strip(), re.S | re.I)
        return fence[1] if fence else html.strip()
    tasks = [
        dict(task_id="UI", kind="frontend", title="记录表单和列表", description="只生成 HTML 和 CSS，交互由下一任务完成", acceptance_criteria=["控件齐全"]),
        dict(task_id="JS", kind="backend", title="记录交互", description="只生成浏览器原生 JS，绑定约定控件", depends_on=["UI"], acceptance_criteria=["新增、删除并持久化"]),
    ]
    plan = {"batches": [dict(batch_index=i, task_ids=[task["task_id"]]) for i, task in enumerate(tasks, 1)]}
    result = execute(tasks, plan, spec, root, client=client, verify=group == "C")
    if not result["ok"]:
        raise ValueError(next(row["error"] for row in result["task_results"] if row["status"] == "failed"))
    return Path(root, "index.html").read_text(encoding="utf-8")


def evaluate(case, group, config):
    if case not in CASES or group not in GROUPS or not config.available:
        raise ValueError("请先配置在线模型并选择有效的评测样例和组别")
    client = MeteredClient(config)
    spec = (f"# {case}网页\n页面显示「{case}」。仅用原生 HTML、CSS、JS，离线运行。"
            "文本框 #item 和按钮 #save 添加记录，拒绝纯空白，在 #records 展示原文，"
            "每条带 [data-delete] 删除按钮。新增、删除均需刷新后保留，初始列表为空。")
    started = time.monotonic()
    rounds = []
    sample = case + secrets.token_hex(4)
    for attempt in range(2 if group == "C" else 1):
        with tempfile.TemporaryDirectory() as root:
            try:
                html = generate(root, client, spec, group)
                checks = browser_checks(html, sample, case)
            except (LLMError, ValueError, OSError) as error:
                checks = [dict(name="生成失败", ok=False, detail=str(error)[:240])]
        rounds.append(checks)
        if not any(c["ok"] is False for c in checks) or client.calls >= 6:
            break
        spec += "\n验收失败，请重做：" + "、".join(c["name"] for c in checks if c["ok"] is False)
    return dict(case=case, group=group, model=config.model, rounds=rounds, calls=client.calls,
                tokens=client.tokens, seconds=round(time.monotonic() - started, 2))
