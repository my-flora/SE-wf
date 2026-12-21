"""E2EDev 适配器（S4）。

题库给的是：`requirment_with_tests.json`（需求 + Gherkin 场景 + 每个场景的 step 实现）
和 `source_projcet/`（原始网页）。翻译成流程二能吃的形状：

- 需求文本 → `spec_text`
- `features/*.feature` + `features/steps/*.py` → `external_suite`

**一个场景判一次**，不是一条需求判一次。原因是卷子自己的写法：同一句
`Given the page is loaded` 在 6 份 step 文件里各定义一次，behave 同时加载多份会报
`AmbiguousStep`。E2EDev 官方 `run_behave_test.py` 也是"一次一个场景、把 steps.py 整份重写"，
这里照做。刷出来的 N 次判定汇成一句"该需求 N 个场景，通过 M 个"。

照抄官方脚本的三处做法，每一处都写清理由：

1. `file://…` 与 `file_path = "…"` 重写成页面的绝对 URI —— 卷子里写的是作者机器上的
   `/Users/lingyao/...`，不重写一条都跑不起来。这一步属于**搭台**，不属于改卷子：
   卷子原文一字未动，落地副本只在工作区里。
2. `time.sleep(n)` 压到 0.5 秒 —— 官方对多数项目也这么做，否则 6 个场景要等十几秒。
3. 项目源码平铺到工作区根，卷子放 `features/`（behave 要求同级有 `steps/`）。

比官方多做一件：写 `features/environment.py`，用真钩子 `after_scenario` 关浏览器。
卷子里那个模块级 `after_scenario()` behave 根本不调用，官方靠 psutil 事后杀进程；
用钩子更干净，一次场景一个浏览器。这个文件里还要关掉 Selenium Manager 的联网
（`SE_OFFLINE`）：实测不关会挂在 `Given the page is loaded` 直到超时。

自检的判据是"两面"：原项目必须**全过**，把 `index.html` 掏空必须**全挂**。
不用"抽掉 script.js"当判据——有的场景本来就只验 HTML 结构，抽了也该过（实测 feature_1
就是这样），拿它判负会得出假结论；它只打一行参考。

用法：

    py -3 benchmarks/adapters/e2edev.py --project benchmarks/external/e2edev/E2ESD_Bench_07 --requirement 1 --check
    py -3 benchmarks/adapters/e2edev.py ... --check --limit 2 --record benchmarks/records/score.csv
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import arena  # noqa: E402
import driver  # noqa: E402

SUITE_NAME = "features"
SKIP = ("annotation", "info", "annotation2.json", ".DS_Store")

ENVIRONMENT = '''"""behave 的钩子文件：开场关掉 Selenium Manager 的联网，收尾关掉浏览器。

两条都是真踩出来的：

1. `SE_OFFLINE`。Selenium 4 的 Manager 起浏览器前会去网上查驱动版本，这台机器的
   出网要过代理，实测它会挂在 `Given the page is loaded` 那一步直到超时（90 秒不返回）。
   本机 chromedriver 已经在 PATH 上，让它别去查。
2. `after_scenario`。卷子里写的是模块级 `after_scenario()`，behave 不认（钩子只认
   `environment.py`）；不关的话每跑一个场景就多一个 Chrome 进程，跑到第六个机器就开始喘。
"""

import os


def before_all(context):
    os.environ.setdefault("SE_OFFLINE", "true")


def after_scenario(context, scenario):
    driver = getattr(context, "driver", None)
    if driver is None:
        return
    try:
        driver.quit()
    except Exception:
        pass
    context.driver = None
'''


def prepare_driver():
    """driver 得和本机 Chrome 对上：现成的优先，版本不对就去镜像下匹配的。

    返回 (路径, 说明)；拿不到就是 (None, 为什么)。子进程的环境是白名单，只继承 PATH，
    所以匹配到的驱动目录必须塞进 PATH，别的变量传不进去。
    """
    offline = os.environ.get("SE_DRIVER_OFFLINE") == "1"
    return driver.ensure_driver(os.environ.get("CHROMEDRIVER_DIR"), allow_download=not offline)


def load_project(project_dir):
    project_dir = Path(project_dir)
    source = project_dir / "source_projcet"
    doc_path = project_dir / "requirment_with_tests.json"
    if not doc_path.is_file():
        raise SystemExit("缺 requirment_with_tests.json：%s" % doc_path)
    if not source.is_dir():
        raise SystemExit("缺 source_projcet/：%s" % source)
    doc = json.loads(doc_path.read_text(encoding="utf-8"))
    return project_dir, source, doc


def scenarios(project_dir, requirement_id):
    """一条需求的全部场景：优先用题库落盘的 .feature + step 原件，没有就退回 JSON。

    原件优先，是因为 JSON 里的 `step_code` 与 `annotation/<需求>/step_i.py` 未必逐字相同；
    能让卷子按它的原样跑，就别用我们的转述。
    """
    project_dir = Path(project_dir)
    annotation = project_dir / "source_projcet" / "annotation" / str(requirement_id)
    found = []
    if annotation.is_dir():
        for feature in sorted(annotation.glob("feature_*.feature")):
            number = re.search(r"(\d+)", feature.stem)
            step = annotation / ("step_%s.py" % number.group(1)) if number else None
            if step and step.is_file():
                found.append({
                    "name": feature.stem,
                    "feature": feature.read_text(encoding="utf-8"),
                    "steps": step.read_text(encoding="utf-8"),
                })
    if found:
        return found

    doc = json.loads((project_dir / "requirment_with_tests.json").read_text(encoding="utf-8"))
    detail = (doc.get("finegrained_rewith_test") or {}).get(str(requirement_id))
    if not detail:
        raise SystemExit("题库里没有需求 %s（有：%s）" % (
            requirement_id, "、".join(sorted(doc.get("finegrained_rewith_test") or {}))))
    for index, case in enumerate(detail.get("test_cases") or [], 1):
        gherkin = case.get("test_case") or [""]
        found.append({
            "name": "case_%d" % index,
            "feature": gherkin[0],
            "steps": case.get("step_code") or "",
        })
    return found


def rewrite_paths(code, uri):
    """把卷子里写死的页面路径换成这台机器上的绝对 URI。

    只动路径，不动断言、不动步骤措辞——动了的话"通过"就变成我们自己写出来的通过。
    """
    code = re.sub(r"file://[^\"'\s]+", lambda _: uri, code)
    code = re.sub(r"file_path\s*=\s*\"[^\"]*\"", lambda _: 'file_path = "%s"' % uri, code)
    code = re.sub(r"file_path\s*=\s*'[^']*'", lambda _: "file_path = '%s'" % uri, code)
    return re.sub(r"time\.sleep\s*\(\s*\d+(?:\.\d+)?\s*\)", "time.sleep(0.5)", code)


BLANK_PAGE = """<!DOCTYPE html>
<html><head><title>blank</title></head><body></body></html>
"""


def stage(root, project_dir, case, implementation=None, mutate=(), blank_page=False):
    """摆一个只有单个场景的舞台：源码平铺到根，features/ 下放这个场景。"""
    root = Path(root)
    source = Path(implementation) if implementation else Path(project_dir) / "source_projcet"
    arena.copy_tree(source, root, skip=SKIP)
    for name in mutate:
        target = root / name
        if target.is_dir():
            shutil.rmtree(target)
        elif target.exists():
            target.unlink()

    page = root / "index.html"
    if not page.is_file():
        raise SystemExit("源项目里没有 index.html，这个适配器只接静态站点：%s" % root)
    if blank_page:
        # 负控之二：把页面掏空。任何真在验界面的场景，都必须在这里挂。
        page.write_text(BLANK_PAGE, encoding="utf-8")
    uri = page.resolve().as_uri()

    features = root / SUITE_NAME
    (features / "steps").mkdir(parents=True, exist_ok=True)
    (features / ("%s.feature" % case["name"])).write_text(case["feature"], encoding="utf-8")
    (features / "steps" / ("%s.py" % case["name"])).write_text(
        rewrite_paths(case["steps"], uri), encoding="utf-8")
    (features / "environment.py").write_text(ENVIRONMENT, encoding="utf-8")
    return SUITE_NAME


def judge_case(project_dir, case, implementation=None, mutate=(), blank_page=False):
    with arena.workspace("e2edev-") as root:
        suite = stage(root, project_dir, case, implementation, mutate, blank_page)
        return arena.judge(root, suite)


def run_requirement(project_dir, requirement_id, implementation=None, mutate=(), limit=None,
                    blank_page=False):
    """跑一条需求的全部场景，返回 (通过数, 总数, 明细)。"""
    cases = scenarios(project_dir, requirement_id)
    if limit:
        cases = cases[:limit]
    rows = []
    for case in cases:
        evidence = judge_case(project_dir, case, implementation, mutate, blank_page)
        rows.append((case["name"], evidence))
    passed = sum(1 for _, evidence in rows if evidence.get("ok"))
    return passed, len(rows), rows


def check(project_dir, requirement_id, limit=None, record=None):
    project_dir, source, doc = load_project(project_dir)
    cases = scenarios(project_dir, requirement_id)
    summary = (doc.get("summary") or {}).get("overview", "")
    print("题库：E2EDev / %s 需求 %s" % (project_dir.name, requirement_id))
    print("项目：%s" % summary[:100])
    print("场景：%d 个（%s）" % (len(cases), "、".join(case["name"] for case in cases)))
    if limit:
        print("本次只跑前 %d 个" % limit)

    missing = arena.missing_modules(("behave", "selenium"))
    if missing:
        print("缺依赖：%s" % "、".join(missing))
        print("先装：py -3 -m pip install --user behave selenium")
        print("结论：**跑不起来**——缺的是执行器，不是卷子没判别力。")
        return 2

    found, note = prepare_driver()
    print("驱动：%s" % (note if found else "拿不到 —— %s" % note))
    if not found:
        return 2

    good, total, rows = run_requirement(project_dir, requirement_id, limit=limit)
    for name, evidence in rows:
        print("  原始实现 / %-10s %s" % (name, arena.brief(evidence, limit=90)))
    print("原始实现合计：%d/%d 通过" % (good, total))

    blank, total_blank, rows_blank = run_requirement(
        project_dir, requirement_id, limit=limit, blank_page=True)
    for name, evidence in rows_blank:
        print("  清空页面 / %-10s %s" % (name, arena.brief(evidence, limit=90)))
    print("清空页面后：%d/%d 通过（必须 0）" % (blank, total_blank))

    # 这一条只作参考，不进结论：有的场景只验 HTML 结构，抽掉 script.js 本来就该照样过。
    broken, total_broken, rows_broken = run_requirement(
        project_dir, requirement_id, mutate=("script.js",), limit=limit)
    print("抽掉 script.js 后：%d/%d 通过（仅供参考，不进结论）" % (broken, total_broken))

    ok = good == total and blank == 0
    print("结论：%s" % ("场景能判负、原项目能通过（卷子有判别力）" if ok
                       else "不成立——原项目没过，或清空页面后照样过"))
    if record:
        arena.append_record(record, {
            "run_id": "e2edev-check-%s-%s" % (project_dir.name, requirement_id),
            "benchmark": "e2edev",
            "task_id": "%s#%s" % (project_dir.name, requirement_id),
            "attempt": 0,
            "requirements_total": len(doc.get("finegrained_rewith_test") or {}),
            "external_pass": "%d/%d" % (good, total),
            "gate_result": "self-check",
            "note": "0 额度自检：原项目 %d/%d，清空页面 %d/%d，抽掉 script.js %d/%d；未跑模型" % (
                good, total, blank, total_blank, broken, total_broken),
        })
        print("已记一行：%s" % record)
    return 0 if ok else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description="E2EDev 适配器（0 额度自检）")
    parser.add_argument("--project", required=True, help="项目目录（E2ESD_Bench_XX）")
    parser.add_argument("--requirement", required=True, help="需求号，例如 1")
    parser.add_argument("--check", action="store_true", help="原项目必须全过、抽掉脚本必须挂")
    parser.add_argument("--limit", type=int, help="只跑前 N 个场景（调试用）")
    parser.add_argument("--record", help="记分表 CSV 路径")
    args = parser.parse_args(argv)
    if not args.check:
        parser.error("目前只实现了 --check（真跑属于 S5，会烧额度，得单独点头）")
    return check(args.project, args.requirement, args.limit, args.record)


if __name__ == "__main__":
    sys.exit(main())
