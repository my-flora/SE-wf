"""玩具题库自检（ADR-008 Step 2）：卷子必须"分得清好坏"。

不调模型、不联网、不花额度。判据只有两条：

- **参考实现必须过**：否则卷子本身有问题，题根本做不到，跑出来的失败全是假的；
- **笨实现必须挂**：否则卷子太松，交一版看起来对的就能过，"判分"就是摆设。

跑的是 S1 那条真实通道 `delivery_workflow._run_external_suite`，不是另写一套判分，
所以这里绿了，说明通道本身有判别力。

用法：
    py -3 benchmarks/toys/run_toys.py
"""
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))

import delivery_workflow as dw  # noqa: E402  （先补 sys.path 再导入，顺序不能换）

TOYS = {"calc": "calc.py", "money": "money.py", "todo": "todo.py", "webpage": "app.py"}


def stage(toy, variant, workdir):
    """把某个实现 + 卷子摆成工作区形态：实现放根目录，卷子平铺在 exam/ 下。

    卷子平铺是有意的：玩具的用例用 `parents[1]` 找实现，位置就是契约的一部分。
    "嵌套子目录也能加载"由 `tests/test_flow2_external_suite.py` 单独覆盖。
    """
    shutil.copyfile(HERE / toy / variant / TOYS[toy], workdir / TOYS[toy])
    suite = workdir / "exam"
    suite.mkdir(parents=True)
    for path in sorted((HERE / toy / "tests").glob("test_*.py")):
        shutil.copyfile(path, suite / path.name)


def judge(toy, variant):
    with tempfile.TemporaryDirectory() as scratch:
        workdir = Path(scratch)
        stage(toy, variant, workdir)
        return dw._run_external_suite(workdir, "exam")


def main():
    failures, rows = [], []
    for toy in sorted(TOYS):
        reference = judge(toy, "reference")
        naive = judge(toy, "naive")
        ok = reference["ok"] and not naive["ok"]
        rows.append((toy, reference, naive, ok))
        if not ok:
            failures.append((toy, reference, naive))

    print("玩具     参考实现    笨实现    卷子判定")
    print("-" * 52)
    for toy, reference, naive, ok in rows:
        print(f"{toy:<8} {'通过' if reference['ok'] else '没过':<10} "
              f"{'拦住' if not naive['ok'] else '放过了':<8} {'✅' if ok else '❌'}")
    print("-" * 52)

    if failures:
        for toy, reference, naive in failures:
            print(f"\n[{toy}] 卷子不合格：")
            if not reference["ok"]:
                print("  参考实现都没过，题不可做：")
                print("  " + reference["detail"].replace("\n", "\n  ")[:1200])
            if naive["ok"]:
                print("  笨实现被放过了，卷子太松：")
                print(f"  命令：{naive['command']}")
        return 1

    print(f"{len(TOYS)} 个玩具：参考实现全过、笨实现全拦 —— 卷子有判别力。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
