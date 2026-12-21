"""Independent checks for the quick executor and the fixed web benchmark."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent


def _node_error(content):
    """跑一次 node --check，返回 stderr（空串表示通过）。

    不能再用 `node --check -`：stdin 没有扩展名，Node 一律按 CommonJS 解析，
    于是每个带 `import/export` 的前端模块都被判 `Unexpected token 'export'`，
    再加一条 `Failed to load the ES module: [stdin]` 警告。dc 的点餐链里
    每条 .js 都这么记了一条假错误，白占「未验证/警告」的位置。
    改成落到临时文件、按 .mjs 和 .cjs 各检一次：任一种能过就算语法没错。
    """
    with tempfile.TemporaryDirectory() as tmp:
        last = ""
        for suffix in (".mjs", ".cjs"):
            probe = Path(tmp) / ("probe" + suffix)
            probe.write_text(content, encoding="utf-8", newline="")
            result = subprocess.run(["node", "--check", str(probe)], capture_output=True,
                                    encoding="utf-8", errors="replace", timeout=8)
            if not result.returncode:
                return ""
            last = result.stderr or result.stdout or ""
        # 去掉 Node 加载模块时的环境警告，只留真正的语法报错
        lines = [ln for ln in last.splitlines()
                 if "Failed to load the ES module" not in ln and "trace-warnings" not in ln]
        return "\n".join(lines) or last


def syntax_error(path, content):
    """返回错误描述；"" 表示通过，None 表示检查器不可用（跳过，不算语法错误）。"""
    try:
        if path.endswith(".py"):
            compile(content, path, "exec")
        elif path.endswith(".js"):
            if not shutil.which("node"):
                # 检查器不可用 = 跳过，不能记成语法错：机器没装 Node 不该让交付挂掉。
                return None
            detail = _node_error(content)
            if detail:
                return detail[:450]
    except (SyntaxError, ValueError, OSError, subprocess.TimeoutExpired) as error:
        return str(error)[:450]
    return ""


def browser_checks(html, sample=None, label=None):
    env = {key: os.environ[key] for key in (
        "PATH", "SystemRoot", "WINDIR", "USERPROFILE", "HOME", "TEMP", "TMP",
        "LOCALAPPDATA", "APPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "NODE_PATH", "WORKFLOW_BROWSER_CHANNEL",
        "PLAYWRIGHT_BROWSERS_PATH") if key in os.environ}
    home = Path(os.environ["LOCALAPPDATA"]).parent.parent if os.environ.get("LOCALAPPDATA") else Path.home()
    bundled = home / ".cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules"
    if bundled.is_dir():
        env.setdefault("NODE_PATH", str(bundled))
    try:
        result = subprocess.run(["node", str(ROOT / "scripts/check_preview.cjs")],
                                input=json.dumps(dict(html=html, sample=sample, label=label)),
                                capture_output=True, encoding="utf-8", errors="replace", env=env, timeout=45)
        if result.returncode:
            raise ValueError(result.stderr[:250])
        return json.loads(result.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        return [dict(name="浏览器环境", ok=None, detail=str(error)[:250])]


def report(tasks, plan, results, root, kind, spec, browser=False, evidence=None):
    """生成检查报告。

    evidence 是外部绑定的业务验收结果（列表，元素含 name/ok/detail），
    由交付链路在真实测试通过后写入。没有证据就明确记为未完成（ok=False），
    不再用 ok=None 的占位冒充"待核对"，避免无证据的节点被当成可交付。
    """
    checks = []
    def record(name, ok, detail):
        checks.append(dict(name=name, ok=ok, detail=detail))

    record("需求输入", bool(spec.strip()), "已提供规格" if spec.strip() else "缺少规格")
    missing = [t["task_id"] for t in tasks if not t.get("acceptance_criteria")]
    record("任务验收条件", bool(tasks) and not missing, "缺少条件：" + "、".join(missing) if missing else "已核对任务验收条件")
    order = {tid: i for i, batch in enumerate(plan.get("batches", [])) for tid in batch["task_ids"]}
    invalid = [t["task_id"] for t in tasks if t["task_id"] not in order or any(
        dep not in order or order[dep] >= order[t["task_id"]] for dep in t.get("depends_on") or [])]
    record("依赖顺序", bool(order) and not invalid, "需核对：" + "、".join(invalid) if invalid else "已核对批次顺序")
    remaining = [r["task_id"] for r in results if r["status"] != "done"]
    record("任务完成", bool(results) and not remaining, "未完成：" + "、".join(remaining) if remaining else "已核对执行状态")
    entry = Path(root, "main.py" if kind == "python" else "index.html")
    record("入口文件", entry.is_file(), entry.name)
    for row in results:
        for path in row.get("files", []):
            if path.endswith((".py", ".js")):
                error = syntax_error(path, Path(root, path).read_text(encoding="utf-8"))
                if error is None:
                    record(row["task_id"] + " 语法", None, path + " 检查器不可用，已跳过语法检查")
                else:
                    record(row["task_id"] + " 语法", not error, path + " " + error)
    if entry.is_file() and kind != "python" and browser:
        checks.extend(browser_checks(entry.read_text(encoding="utf-8")))
    else:
        record("应用启动", None, "尚未运行浏览器或应用启动测试")
    if isinstance(evidence, list) and evidence:
        failed = [e.get("name") or e.get("id") or "未命名" for e in evidence if not e.get("ok")]
        record("业务验收", not failed,
               "已绑定证据：" + "、".join(str(e.get("name") or e.get("id") or "未命名") for e in evidence)
               if not failed else "证据未通过：" + "、".join(str(name) for name in failed))
    else:
        record("业务验收", False, "未绑定业务验收证据，按未完成处理")
    return checks
