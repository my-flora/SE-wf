"""NL2Repo-Bench 适配器（S3）。

作用只有一件：把题库给的三样东西翻译成流程二能吃的形状。

| 题库给的 | 翻译成 | 怎么用 |
|---|---|---|
| `start.md` | `spec_text` | **原样**传给 `start()`。改一个字，题就成了我们自己出的 |
| `tests/` | `external_suite` | 只读卷子，判分只看退出码 |
| `test_commands.json` | 只用来核对 | 不执行它，见下 |

两件刻意不做的事，写在最前面免得下次误会：

1. **不跑 `pip install -e .`**。`_run_external_suite()` 只做 `python -m pytest <suite>`，
   靠 `-m` 把工作区根目录放进 `sys.path`。所以这里只接得住"源码在根目录、能直接 import"
   的任务；需要安装才能 import 的任务，得先让 `product_checks` 的 setup/build 通道跑完安装
   （未做，属于 N6 那条线）。接不住就说接不住，不假装能跑。
2. **不调模型**。`--check` 只验正反两面：参考实现必须过、空工作区必须挂。
   这一步 0 额度，跑完只能证明"卷子有判别力、题在本地可解"，不能证明"我们的流程能做题"。

用法：

    py -3 benchmarks/adapters/nl2repo.py --task benchmarks/external/nl2repo/six --check
    py -3 benchmarks/adapters/nl2repo.py --task ... --check --record benchmarks/records/score.csv
    py -3 benchmarks/adapters/nl2repo.py --task ... --dump-spec D:\\Temp\\six.md
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import arena  # noqa: E402
import product_checks  # noqa: E402  （arena 已把仓库根放进 sys.path）

SUITE_NAME = "exam"
REQUIRED = ("start.md", "tests", "test_files.json", "test_commands.json")


def load_task(task_dir):
    """读一份任务，缺件就明说缺什么——不猜、不补。"""
    task_dir = Path(task_dir)
    if not task_dir.is_dir():
        raise SystemExit("找不到任务目录：%s" % task_dir)
    missing = [name for name in REQUIRED if not (task_dir / name).exists()]
    if missing:
        raise SystemExit("不是完整的 NL2Repo 任务，缺：%s" % "、".join(missing))
    return {
        "task_dir": task_dir,
        "task_id": task_dir.name,
        "spec_text": (task_dir / "start.md").read_text(encoding="utf-8"),
        "declared": json.loads((task_dir / "test_files.json").read_text(encoding="utf-8")),
        "commands": json.loads((task_dir / "test_commands.json").read_text(encoding="utf-8")),
        "suite_files": sorted(p.name for p in (task_dir / "tests").rglob("*") if p.is_file()),
    }


def stage(root, task_dir, implementation=None):
    """摆台：卷子进 `exam/`，实现平铺到根。两者都在同一个工作区里，实现改不到卷子。"""
    root = Path(root)
    arena.copy_tree(Path(task_dir) / "tests", root / SUITE_NAME)
    if implementation is not None:
        arena.copy_tree(implementation, root)
    return SUITE_NAME


def judge(task_dir, implementation=None):
    with arena.workspace("nl2repo-") as root:
        suite = stage(root, task_dir, implementation)
        return arena.judge(root, suite)


def contamination(task_dir, module):
    """空工作区里能不能 import 到这个包？能，说明判定被宿主环境污染了。

    这是 `six` 那次自检踩出来的真坑：pytest 的依赖里就装着 `six`，于是"空工作区"也能
    `import six`，198 条用例全过——**假过**。真实评测靠 docker 干净镜像避免这件事，
    我们没有，所以只能把"测到了"这件事本身也变成一条检查。返回污染来源路径；干净则 None。

    环境必须与通道一致：`command_environment()` 是白名单，它不继承 `PYTHONNOUSERSITE`，
    用户站点是开着的。若用本进程的环境探，会得到"import 不进来"的假干净结论——
    这一条是真踩出来的，别改成 `os.environ`。
    """
    with arena.workspace("nl2repo-probe-") as root:
        stage(root, task_dir, None)
        proc = subprocess.run(
            [sys.executable, "-c", "import %s as m; print(getattr(m, '__file__', ''))" % module],
            cwd=str(root), capture_output=True, encoding="utf-8", errors="replace",
            env=product_checks.command_environment(root))
        if proc.returncode != 0:
            return None
        location = (proc.stdout or "").strip()
        if not location:
            return "<内置模块>"
        return None if location.startswith(str(root.resolve())) else location


def check(task_dir, record=None, dump_spec=None, module=None):
    task = load_task(task_dir)
    module = module or task["task_id"]
    print("任务：%s（包名 %s）" % (task["task_id"], module))
    print("题面：start.md %d 字（原样当 spec_text，不改写）" % len(task["spec_text"]))
    print("卷子：%d 个文件 %s → 工作区 %s/" % (
        len(task["suite_files"]), "、".join(task["suite_files"][:4]), SUITE_NAME))
    print("题库的命令：%s" % " && ".join(task["commands"]))
    if dump_spec:
        Path(dump_spec).write_text(task["spec_text"], encoding="utf-8")
        print("题面已写出：%s" % dump_spec)

    missing = arena.missing_modules(("pytest",))
    if missing:
        print("缺依赖：pytest（卷子是 pytest 卷子，缺它只能退回 unittest 发现，收集不到用例）")
        print("先装：py -3 -m pip install --user pytest")
        print("结论：**跑不起来**——缺的是执行器，不是卷子没判别力。")
        return 2

    dirty = contamination(task["task_dir"], module)
    if dirty:
        print("环境污染：宿主已能 import %s（来自 %s）" % (module, dirty))
        print("结论：**无法判定**——空工作区也能 import，判负这一面证明不了。")
        print("      要得到有效结论，得在干净环境（venv/容器）里跑，或者换一个宿主没装的任务。")
        return 3

    reference_dir = task["task_dir"] / "reference"
    if not reference_dir.is_dir():
        raise SystemExit("缺 reference/：没有参考实现就证不了「题可做」")

    reference = judge(task["task_dir"], reference_dir)
    empty = judge(task["task_dir"], None)
    print("参考实现：%s" % arena.brief(reference))
    print("空工作区：%s" % arena.brief(empty))

    ok = bool(reference["ok"]) and not empty["ok"]
    print("结论：%s" % ("卷子有判别力、题在本地可解" if ok
                       else "不成立——参考实现没过，或空工作区被放行"))
    if record:
        arena.append_record(record, {
            "run_id": "nl2repo-check-%s" % task["task_id"],
            "benchmark": "nl2repo",
            "task_id": task["task_id"],
            "attempt": 0,
            "external_pass": "%d/%d" % (reference.get("collected") or 0, reference.get("collected") or 0),
            "gate_result": "self-check",
            "note": "0 额度自检：参考实现过、空工作区挂；未跑模型，delivered 未验",
        })
        print("已记一行：%s" % record)
    return 0 if ok else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description="NL2Repo-Bench 适配器（0 额度自检）")
    parser.add_argument("--task", required=True, help="任务目录（含 start.md / tests / reference）")
    parser.add_argument("--check", action="store_true", help="跑正反两面自检")
    parser.add_argument("--record", help="记分表 CSV 路径")
    parser.add_argument("--dump-spec", help="把题面原样写到一个文件，方便粘给流程二")
    parser.add_argument("--module", help="工作区里应当被 import 的包名（默认取任务目录名）")
    args = parser.parse_args(argv)
    if not args.check:
        parser.error("目前只实现了 --check（真跑属于 S5，会烧额度，得单独点头）")
    return check(args.task, args.record, args.dump_spec, args.module)


if __name__ == "__main__":
    sys.exit(main())
