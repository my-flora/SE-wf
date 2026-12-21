"""Execute user-authorized project commands in a disposable copy."""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

from local_workspace import file_path, io_path, tracked_files, write_text as workspace_write
from config import PROJECT_COMMAND_TIMEOUT, WORKER_COMMAND_TIMEOUT, KILL_WAIT_TIMEOUT

MANIFEST = "workflow-checks.json"
PROJECT_CHECK_TIMEOUT = PROJECT_COMMAND_TIMEOUT
KINDS = {"setup", "build", "unit", "smoke", "browser"}
EXECUTABLES = {"node", "npm", "pnpm", "yarn", "uv", "pytest", "go", "cargo", "dotnet", "java", "mvn", "gradle"}
PROJECT_PYTHON = "project_python"
MAX_COMMAND_TIMEOUT = 1200
MAX_STAGE_FILE_BYTES = 32 * 1024 * 1024        # 单文件拷进暂存副本的上限
MAX_STAGE_TOTAL_BYTES = 256 * 1024 * 1024      # 整份暂存副本的上限


def available_executables():
    return ["python", PROJECT_PYTHON, *(name for name in sorted(EXECUTABLES) if shutil.which(name))]


def evidence(name, kind, ok, detail):
    return {"kind": "project_command", "command_kind": kind, "command_id": name, "ok": ok, "detail": detail}


def _project_python(root):
    root = Path(root).resolve()
    venv = root / ".venv"
    if venv.is_symlink() or getattr(venv, "is_junction", lambda: False)():
        raise ValueError("项目虚拟环境不能是链接")
    candidate = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if candidate.is_symlink() or getattr(candidate, "is_junction", lambda: False)():
        raise ValueError("项目 Python 不能是链接")
    if not candidate.is_file():
        raise ValueError("项目虚拟环境不存在，请先运行 setup")
    return [str(candidate.resolve())]


def _argv(command, root=None):
    if not isinstance(command, list) or not 1 <= len(command) <= 30 or any(
        not isinstance(arg, str) or not arg or len(arg) > 500 or re.search(r'[&|<>^%!\r\n\x00"]', arg)
        for arg in command
    ):
        raise ValueError("项目命令须提供参数数组，不接受 Shell 表达式")
    executable, *args = command
    if executable == PROJECT_PYTHON:
        if root is None:
            return [PROJECT_PYTHON, *args]
        return [*_project_python(root), *args]
    if executable in {"python", "python3"}:
        return [sys.executable, "-E", "-s", *args]
    if executable not in EXECUTABLES:
        raise ValueError("不支持的项目命令：" + executable)
    resolved = shutil.which(executable)
    if not resolved:
        raise ValueError("本机缺少运行工具：" + executable)
    return [str(Path(resolved).resolve()), *args]


def command_environment(temp_dir):
    environment = {key: os.environ[key] for key in (
        "PATH", "SystemRoot", "WINDIR", "PATHEXT", "USERPROFILE", "HOME",
        "APPDATA", "LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)",
        "PLAYWRIGHT_BROWSERS_PATH", "WORKFLOW_BROWSER_CHANNEL"
    ) if key in os.environ}
    temp_path = str(temp_dir.resolve())
    environment.update(PYTHONIOENCODING="utf-8", CI="true", TEMP=temp_path, TMP=temp_path, TMPDIR=temp_path)
    return environment


def _execute(root, command, timeout=PROJECT_CHECK_TIMEOUT):
    args = _argv(command, root=root)
    options = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
               else {"start_new_session": True})
    with tempfile.TemporaryDirectory(dir=root.parent) as temp_dir, tempfile.TemporaryFile(dir=temp_dir) as output:
        with subprocess.Popen(args, cwd=root, env=command_environment(Path(temp_dir)), stdin=subprocess.DEVNULL,
                              stdout=output, stderr=subprocess.STDOUT, **options) as proc:
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                if os.name == "nt":
                    killer = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"
                    try:
                        subprocess.run([str(killer), "/PID", str(proc.pid), "/T", "/F"],
                                       timeout=KILL_WAIT_TIMEOUT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    except (OSError, subprocess.TimeoutExpired):
                        proc.kill()
                else:
                    os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
                return False, f"命令运行超过 {timeout} 秒"
            size = output.seek(0, os.SEEK_END)
            output.seek(max(size - 5000, 0))
            detail = output.read().decode("utf-8", errors="replace").strip()
            return proc.returncode == 0, detail or f"退出码 {proc.returncode}"


def _copy(root, destination):
    """把工作区文件拷进暂存副本。

    带大小上限：单文件或总量超限就抛 ValueError（由调用方转成一条可读的失败原因），
    不硬拷——之前直接用 shutil.copyfile 撞上超大文件会 MemoryError，把整个流程打断。
    """
    total = 0
    for name, source in tracked_files(root):
        try:
            size = os.stat(io_path(source)).st_size
        except OSError as exc:
            raise ValueError(f"无法读取待拷贝文件 {name}：{exc}") from exc
        if size > MAX_STAGE_FILE_BYTES:
            raise ValueError(
                "文件过大，无法安全拷进命令暂存副本：%s（%.1f MB > 单文件上限 %.0f MB）"
                % (name, size / 1048576, MAX_STAGE_FILE_BYTES / 1048576)
            )
        total += size
        if total > MAX_STAGE_TOTAL_BYTES:
            raise ValueError(
                "工作区总量过大，停止拷贝：累计已超过 %.0f MB（上限）"
                % (MAX_STAGE_TOTAL_BYTES / 1048576)
            )
        target = file_path(destination, name)
        # 工作区里的 Maven 包路径能到 261 字符，普通 copyfile 会报"找不到指定路径"，
        # 让一整轮验收在拷贝阶段就失败。source/target 两侧都走长路径。
        os.makedirs(io_path(target.parent), exist_ok=True)
        shutil.copyfile(io_path(source), io_path(target))


def run_worker_command(root, changes, command):
    try:
        with tempfile.TemporaryDirectory() as scratch:
            stage = Path(scratch)
            _copy(root, stage)
            for name, content in changes.items():
                path = file_path(stage, name)
                os.makedirs(io_path(path.parent), exist_ok=True)
                workspace_write(path, content)
            ok, detail = _execute(stage, command, timeout=WORKER_COMMAND_TIMEOUT)
        return {"ok": ok, "detail": detail}
    except MemoryError:
        # 兜底：即使上面的上限没能拦住，也不要让 MemoryError 穿到编排层变成 crash。
        return {"ok": False, "detail": "内存不足：拷贝或执行工作区副本时耗尽内存，已中止本次命令"}
    except (ValueError, OSError) as exc:
        return {"ok": False, "detail": str(exc)}


def validate_manifest(data, web_product, required_kinds=None):
    """Validate a workflow-checks manifest object and return its commands."""
    commands = data.get("commands") if isinstance(data, dict) else None
    if not isinstance(commands, list) or not 1 <= len(commands) <= 12:
        raise ValueError("workflow-checks.json 应包含 1–12 个 commands")
    names, kinds = set(), set()
    for entry in commands:
        if not isinstance(entry, dict):
            raise ValueError("检查项须为对象")
        name, kind = entry.get("id"), entry.get("kind")
        if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,40}", name) or name in names:
            raise ValueError("检查 ID 须唯一，使用字母、数字、下划线或短横线")
        if not isinstance(kind, str) or kind not in KINDS:
            raise ValueError("检查类型须为 setup、build、unit、smoke 或 browser")
        _argv(entry.get("argv"))
        if "timeout" in entry:
            if type(entry["timeout"]) is not int or not 1 <= entry["timeout"] <= MAX_COMMAND_TIMEOUT:
                raise ValueError("检查 timeout 须为 1–%d 的整数秒" % MAX_COMMAND_TIMEOUT)
        names.add(name)
        kinds.add(kind)
    required = set(required_kinds or ({"unit", "smoke"} | ({"browser"} if web_product else set())))
    if web_product:
        required.add("browser")
    if required - kinds:
        raise ValueError("缺少产品检查：" + "、".join(sorted(required - kinds)))
    return commands


def _manifest(root, web_product, required_kinds=None):
    data = json.loads((root / MANIFEST).read_text(encoding="utf-8"))
    return validate_manifest(data, web_product, required_kinds=required_kinds)


def _browser_executed(detail):
    # Recognize runner summaries. Browser commands can also be standalone scripts.
    skipped = re.search(r"(?m)^OK \([^\r\n]*\bskipped=[1-9]\d*\b[^\r\n]*\)\s*$", detail)
    no_unittest = re.search(r"(?m)^Ran 0 tests? in ", detail)
    pytest_summary = re.search(r"(?m)^\s*=*\s*(?:\d+ \w+(?:, )?)+ in \d[^\r\n]*$", detail)
    if skipped or no_unittest:
        return False
    if pytest_summary:
        summary = pytest_summary.group()
        return not re.search(r"\b[1-9]\d* skipped\b", summary) and bool(re.search(r"\b[1-9]\d* passed\b", summary))
    return True


def run(root, web_product, required_kinds=None):
    try:
        commands = _manifest(root, web_product, required_kinds=required_kinds)
        with tempfile.TemporaryDirectory() as scratch:
            stage = Path(scratch)
            _copy(root, stage)
            results = []
            for entry in commands:
                name, kind = entry["id"], entry["kind"]
                if any(not r["ok"] and r["command_kind"] in {"setup", "build"} for r in results):
                    results.append(evidence(name, kind, False, "前置准备或构建失败"))
                    continue
                ok, detail = _execute(stage, entry["argv"], timeout=entry.get("timeout", PROJECT_CHECK_TIMEOUT))
                if ok and kind == "browser" and not _browser_executed(detail):
                    ok, detail = False, "浏览器验收未完整执行。请检查浏览器及测试依赖。\n" + detail
                results.append(evidence(name, kind, ok, detail))
            return results
    except (ValueError, OSError) as exc:
        return [evidence(MANIFEST, "configuration", False, str(exc))]
