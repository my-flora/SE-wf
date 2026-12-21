"""按题自动挂卷子：把"每道题得有人配卷子"这件事压成"人配一次，之后自动"。

背景（ADR-008）：外部卷子是判分的唯一锚，但它不会自己出现在工作区里——
`app.py` 只认 `project.json` 的 `external_suite_source`，没配就是"卷子目录为空"，
审查直接判失败。手工给每个项目填路径，是这条链上唯一还没自动化的环节。

做法：**规格指纹 → 卷子** 的登记表（`benchmarks/external/index.json`）。
同一份规格永远对应同一份卷子，且挂上的卷子路径被 sha 锁定，模型改不了。

    # 首次：人认定一次（这道题的卷子是哪一份），登记进索引
    py -3 benchmarks/adapters/attach_suite.py --project projects/<pid> --register

    # 之后：所有同规格的项目自动挂上，零人工
    py -3 benchmarks/adapters/attach_suite.py --projects projects
    py -3 benchmarks/adapters/attach_suite.py --projects projects --dry-run

为什么不是"按题名自动猜"：
题名是自然语言（"账目小工具" vs 卷子目录 `money`），猜错的代价是"绿得莫名其妙"，
比不判更贵。指纹匹配没有歧义：同一份规格，同一份卷子；新规格就老老实实报
`unregistered` 等人登记一次，并在输出里说清要登记什么。

三条硬规则：
1. **已经有配置的不覆盖**。人手配过的路径优先级最高，脚本只填空。
2. **查不到登记就报 unregistered**，不猜、不模糊匹配。
3. **卷子必须先过入职检查**（`verify_suite.py`：参考实现过 + 笨实现挂）。
   不过检查的卷子不挂——挂上去等于给假绿盖章。
"""
import argparse
import hashlib
import json
import re
import sys
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
INDEX_PATH = REPO / "benchmarks" / "external" / "index.json"
SUITE_MARKER = ("tests", "exam")


# ---------------------------------------------------------------- 规格指纹

def _workflow_spec_text(project_dir):
    """需求会话里存着的规格正文（`projects/_workflow/<session>/state.json` 的 `state.draft`）。

    前端生成/贴进来的规格落在这里，project.json 里通常没有 `entry.spec_text`。
    原先只认 project.json 和 `spec*.md`，于是「按指纹自动挂卷子」对新项目永远返回
    no_spec —— 看起来像"这个项目根本没配卷子"，其实是连指纹都算不出来，
    自动挂载这道能力从来没被触发过。
    """
    root = Path(str(project_dir or ""))
    pid = root.name
    if not pid:
        return ""
    for state_path in sorted((REPO / "projects" / "_workflow").glob("*/state.json")):
        try:
            data = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if str(data.get("project_id") or "") != pid:
            continue
        if str(data.get("kind") or "") != "requirements":
            continue
        text = str((data.get("state") or {}).get("draft") or "").strip()
        if text:
            return text
    return ""


def spec_text_of(project, project_dir=None):
    """取规格正文：优先 `entry.spec_text`（前端贴规格的落点），其次 `spec*.md`，
    最后回落需求会话里的草稿。"""
    for holder in ("entry", "workflow"):
        block = project.get(holder)
        if isinstance(block, dict):
            text = str(block.get("spec_text") or "").strip()
            if text:
                return text
    if project_dir is not None:
        for path in sorted(Path(project_dir).glob("spec*.md")):
            text = path.read_text(encoding="utf-8", errors="ignore").strip()
            if text:
                return text
        return _workflow_spec_text(project_dir)
    return ""


def spec_fingerprint(project, project_dir=None):
    """规格指纹：按行 strip 后归一化再 sha256，只取前 12 位。

    归一化是为了"同一份规格换个换行风格/多余空行"仍能命中；不做同义词归一——
    改了一个字的规格就该是另一道题，宁可让人重新登记一次。
    """
    text = spec_text_of(project, project_dir)
    if not text:
        return ""
    lines = [line.strip() for line in text.replace("\r\n", "\n").split("\n")]
    normalized = "\n".join(line for line in lines if line)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:12]


# ---------------------------------------------------------------- 卷子清单

def _suite_files(path):
    """一个目录里有没有可跑的卷子：pytest 的 test_*.py 或 behave 的 *.feature。"""
    return list(path.rglob("test_*.py")), list(path.rglob("*.feature"))


_PYTEST_CASE = re.compile(r"^\s*def\s+test\w*\s*\(", re.M)
_BEHAVE_CASE = re.compile(r"^\s*Scenario(?: Outline)?\s*:", re.M)


def count_cases(tests, features):
    """数"用例条数"，不是文件个数。

    `cases` 以前直接给 `len(tests)+len(features)`，一份 10 条断言的卷子和一份
    1 条断言的卷子都显示"1"，人自然觉得卷子没意义。这里按真实定义数，
    数不出来（文件读不了）就退回文件数，且不抛异常——清单页不该因为一个坏文件整页崩。
    """
    total = 0
    for path in tests:
        try:
            total += len(_PYTEST_CASE.findall(path.read_text(encoding="utf-8", errors="replace")))
        except OSError:
            total += 1
    for path in features:
        try:
            total += len(_BEHAVE_CASE.findall(path.read_text(encoding="utf-8", errors="replace")))
        except OSError:
            total += 1
    return total or (len(tests) + len(features))


def discover_suites():
    """扫题库，返回可挂的卷子清单（题名、相对路径、类型、用例条数、文件数）。"""
    suites = []
    for root in (REPO / "benchmarks" / "external", REPO / "benchmarks" / "toys",
                 REPO / "benchmarks" / "suites"):
        if not root.is_dir():
            continue
        for candidate in sorted(path for path in root.rglob("*") if path.is_dir()):
            rel_parts = candidate.relative_to(root).parts
            if any(part.startswith("_") for part in rel_parts):
                continue  # _template 之类的脚手架不当作可挂卷子
            if candidate.name not in SUITE_MARKER and not candidate.name.endswith("_tests"):
                continue
            if not candidate.is_dir() or candidate == INDEX_PATH.parent:
                continue
            tests, features = _suite_files(candidate)
            if not tests and not features:
                continue
            suites.append({
                "name": candidate.parent.name.lower(),
                "path": str(candidate.relative_to(REPO)).replace("\\", "/"),
                "kind": "behave" if features and not tests else "pytest",
                "cases": count_cases(tests, features),
                "files": len(tests) + len(features),
            })
    return suites


# ---------------------------------------------------------------- 索引读写

def load_index(path=INDEX_PATH):
    if not Path(path).is_file():
        return {"version": 1, "specs": {}}
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    data.setdefault("version", 1)
    data.setdefault("specs", {})
    return data


def save_index(index, path=INDEX_PATH):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(index, ensure_ascii=False, indent=1, sort_keys=True),
                          encoding="utf-8")


# ---------------------------------------------------------------- 挂载

def attach(project, index, project_dir=None, dry_run=False):
    """按规格指纹把卷子写进项目配置；返回一行结果，供 CLI 打印与测试断言。"""
    if str(project.get("external_suite_source") or "").strip():
        return {"status": "skipped", "reason": "already_configured"}
    fingerprint = spec_fingerprint(project, project_dir)
    if not fingerprint:
        return {"status": "unmatched", "reason": "no_spec"}
    entry = index.get("specs", {}).get(fingerprint)
    if not entry:
        return {"status": "unregistered", "fingerprint": fingerprint}
    source = str(entry.get("suite_source") or "").strip()
    if not source or not (REPO / source).exists():
        return {"status": "broken", "reason": "suite_missing", "path": source}
    project["external_suite_source"] = source
    project["external_suite"] = str(entry.get("suite_target") or Path(source).parent.name)
    return {"status": "attached", "path": source, "fingerprint": fingerprint,
            "instance": entry.get("instance", ""), "dry_run": dry_run}


def register(project, project_dir=None, instance="", index_path=INDEX_PATH):
    """把当前项目已有的卷子配置登记成"这份规格 → 这份卷子"。

    前提是项目已经配好 `external_suite_source`（人手认定过一次），否则没有可登记的卷子。
    """
    source = str(project.get("external_suite_source") or "").strip()
    if not source:
        return {"status": "failed", "reason": "no_suite_configured"}
    fingerprint = spec_fingerprint(project, project_dir)
    if not fingerprint:
        return {"status": "failed", "reason": "no_spec"}
    index = load_index(index_path)
    index["specs"][fingerprint] = {
        "suite_source": source,
        "suite_target": str(project.get("external_suite") or Path(source).parent.name),
        "instance": instance or str(project.get("name") or ""),
        "registered_at": datetime.now().isoformat(timespec="seconds"),
    }
    save_index(index, index_path)
    return {"status": "registered", "fingerprint": fingerprint, "path": source}


def unregister(project, project_dir=None, index_path=INDEX_PATH):
    """撤掉「这份规格 → 这份卷子」的登记。

    只清项目配置不够：编排开始时按指纹会自动挂回来，
    人以为卸下了、下次一跑又挂上，比不让卸更糟。
    """
    fingerprint = spec_fingerprint(project, project_dir)
    if not fingerprint:
        return {"status": "failed", "reason": "no_spec"}
    index = load_index(index_path)
    if fingerprint not in index.get("specs", {}):
        return {"status": "absent", "fingerprint": fingerprint}
    index["specs"].pop(fingerprint, None)
    save_index(index, index_path)
    return {"status": "removed", "fingerprint": fingerprint}


def main(argv=None):
    parser = argparse.ArgumentParser(description="按规格指纹自动挂外部卷子（人配一次，之后自动）")
    parser.add_argument("--projects", default=str(REPO / "projects"), help="项目根目录（扫 */project.json）")
    parser.add_argument("--project", help="只处理一个项目目录")
    parser.add_argument("--register", action="store_true", help="把该项目已有的卷子配置登记进索引")
    parser.add_argument("--instance", default="", help="登记时的题名（默认取项目名）")
    parser.add_argument("--dry-run", action="store_true", help="只报会挂什么，不写文件")
    parser.add_argument("--json", action="store_true", help="按 JSON 输出，便于流水线消费")
    parser.add_argument("--index", default=str(INDEX_PATH), help="索引文件路径（测试用）")
    args = parser.parse_args(argv)

    if args.register:
        if not args.project:
            parser.error("--register 需要同时给 --project")
        target = Path(args.project)
        config_path = target / "project.json"
        project = json.loads(config_path.read_text(encoding="utf-8"))
        result = register(project, project_dir=target, instance=args.instance, index_path=args.index)
        result["project"] = target.name
        print(json.dumps(result, ensure_ascii=False) if args.json
              else "%s %s → %s" % (result["status"], target.name, result.get("path", result.get("reason", ""))))
        return 0 if result["status"] == "registered" else 1

    index = load_index(args.index)
    targets = ([Path(args.project)] if args.project
               else [path.parent for path in sorted(Path(args.projects).glob("*/project.json"))])
    report = []
    for target in targets:
        config_path = target / "project.json"
        if not config_path.is_file():
            continue
        project = json.loads(config_path.read_text(encoding="utf-8"))
        result = attach(project, index, project_dir=target, dry_run=args.dry_run)
        result["project"] = target.name
        if result["status"] == "attached" and not args.dry_run:
            config_path.write_text(json.dumps(project, ensure_ascii=False, indent=2), encoding="utf-8")
        report.append(result)

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=1))
        return 0
    for item in report:
        if item["status"] == "attached":
            print("%-13s %s → %s%s" % (item["status"], item["project"], item["path"],
                                       "（dry-run）" if item["dry_run"] else ""))
        elif item["status"] == "unregistered":
            print("%-13s %s（规格指纹 %s，先认一次卷子再 --register）"
                  % (item["status"], item["project"], item["fingerprint"]))
        else:
            print("%-13s %s（%s）" % (item["status"], item["project"], item.get("reason", "")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
