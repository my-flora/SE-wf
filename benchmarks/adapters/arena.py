"""评测适配器的共用零件（S3 / S4 都从这里取）。

设计约束来自 `docs/评测接入清单.md` §1：**题库出题、适配器翻译、退出码判分**。
这里只做三件事——搭台（把实现和只读卷子摆进一个干净工作区）、判一次、记一行。
流程二（`delivery_workflow.py`）一行都不改，这是这部分能站住的前提。
"""
from __future__ import annotations

import contextlib
import csv
import importlib.util
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

import delivery_workflow as dw  # noqa: E402  （先补 sys.path 再导入，顺序不能换）

# 记分表字段与 `docs/评测接入清单.md` §3 一致；顺序也是表面列顺序
RECORD_COLUMNS = (
    "run_id", "benchmark", "task_id", "attempt", "model", "gate_profile",
    "spec_version", "requirements_total", "requirements_covered",
    "tasks_total", "tasks_done", "unittest_pass", "external_pass", "deploy_ok",
    "repair_cycles", "human_interventions", "wall_clock_s", "gate_result", "note",
)


def copy_tree(src, dst, skip=()):
    """把 src 下的文件平铺进 dst；名字命中 skip 的目录整枝跳过。

    不用 `shutil.copytree`：它一遇到同名就整个失败，而"实现 + 卷子"要能叠在同一个根上。
    """
    src, dst = Path(src), Path(dst)
    if not src.is_dir():
        raise SystemExit("要复制的目录不存在：%s" % src)
    copied = 0
    for path in sorted(src.rglob("*")):
        if path.is_dir():
            continue
        if set(path.relative_to(src).parts) & set(skip):
            continue
        target = dst / path.relative_to(src)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
        copied += 1
    return copied


def missing_modules(names):
    """哪些执行器没装。装没装要在这里先说清，不然会一路跑到"卷子不成立"上去。

    实测过：缺 behave 时判定会一路走完，最后打印"不成立——原项目没过"，
    看的人会以为卷子没判别力，其实是没装执行器。
    """
    missing = []
    for name in names:
        try:
            found = importlib.util.find_spec(name) is not None
        except (ImportError, ValueError):
            found = False
        if not found:
            missing.append(name)
    return missing


def release(path, tries=40, pause=0.25):
    """删临时工作区：删不掉就等一会儿再删。

    Windows 上 `driver.quit()` 返回时 Chrome 的收尾还没做完，句柄还挂在
    `index.html` 上，`shutil.rmtree` 立刻删就是 WinError 32。这不是"删干净了"，
    也不该让一次已经跑完的判定因为收尾失败而整条崩掉——先等，实在删不掉也留住目录。
    """
    for _ in range(tries):
        try:
            shutil.rmtree(path)
            return True
        except FileNotFoundError:
            return True
        except (PermissionError, OSError):
            time.sleep(pause)
    shutil.rmtree(path, ignore_errors=True)
    return False


@contextlib.contextmanager
def workspace(prefix="arena-"):
    """一次判定的干净工作区；退出时尽力删，删不干净不抛。"""
    scratch = tempfile.mkdtemp(prefix=prefix)
    try:
        yield Path(scratch)
    finally:
        release(scratch)


def judge(root, suite):
    """判一次：走的就是流程二那条外部卷子通道，没有第二套判分。"""
    return dw._run_external_suite(root, suite)


def outcome(evidence):
    """从执行输出里数"过了几条、挂了几条"。数不出来返回 None，不留假精确。

    两种执行器各有一套说法：pytest 报 `N passed`，behave 报 `N scenarios passed`
    （只跑了一个场景时会写成 `N feature passed`，两种都得认）。
    """
    detail = evidence.get("detail") or ""
    scenarios = re.search(r"(\d+) scenarios? passed", detail) or re.search(r"(\d+) features? passed", detail)
    cases = re.search(r"(\d+) passed", detail)
    failed = re.search(r"(\d+) failed", detail)
    errors = re.search(r"(\d+) errors?", detail)
    if not (scenarios or cases or failed or errors):
        return None
    passed = int((scenarios or cases).group(1)) if (scenarios or cases) else 0
    return {
        "passed": passed,
        "failed": int(failed.group(1)) if failed else 0,
        "errors": int(errors.group(1)) if errors else 0,
    }


def append_record(path, row):
    """往记分表追加一行：表头自动建，缺的字段留空，不认识的字段直接报错。"""
    path = Path(path)
    unknown = sorted(name for name in row if name not in RECORD_COLUMNS)
    if unknown:
        raise SystemExit("记分表里没有这些字段：%s" % "、".join(unknown))
    row = {column: row.get(column, "") for column in RECORD_COLUMNS}
    blank = not path.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=RECORD_COLUMNS)
        if blank:
            writer.writeheader()
        writer.writerow(row)
    return path


def brief(evidence, limit=160):
    """一行证据摘要：结论 + 收集到多少用例 + 最后一句输出。"""
    tail = (evidence.get("detail") or "").strip().splitlines()
    head = "通过" if evidence.get("ok") else "拦住"
    collected = evidence.get("collected")
    last = tail[-1][:limit] if tail else "无输出"
    return "%s（收集 %s 条；%s）" % (head, "未知" if collected in (None, -1) else collected, last)
