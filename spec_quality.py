"""只读检查，审批、导出和编辑器共用同一套规则。"""
from collections import Counter
from datetime import datetime
import hashlib
import re

import doc_templates as templates
import spec_risk
import spec_coverage
from spec_parser import parse_spec


RULES = {
    "QC-01": ("章节缺失检查", "error"),
    "QC-02": ("空白章节检查", "error"),
    "QC-03": ("空白子章节检查", "error"),
    "QC-04": ("无效占位语检查", "error"),
    "QC-05": ("重复需求编号检查", "error"),
    "QC-06": ("重复需求内容检查", "warning"),
    "QC-07": ("模糊需求描述检查", "warning"),
    "QC-08": ("验收标准存在性检查", "error"),
    "QC-09": ("验收标准明确性检查", "warning"),
    "QC-10": ("基础需求解析检查", "error"),
    "QC-11": ("子章节编号规范检查", "warning"),
    "QC-12": ("功能模块缺失检查", "risk"),
    "QC-13": ("核心需求删除检查", "risk"),
    "QC-14": ("一般需求删除检查", "risk"),
    "QC-15": ("验收标准引用一致性检查", "warning"),
    "QC-16": ("原始需求关联覆盖检查", "pending"),
    "QC-17": ("已关联需求有效性检查", "pending"),
    "QC-18": ("已关联需求内容变更检查", "pending"),
    "QC-19": ("待补充需求检查", "pending"),
    "QC-20": ("需求互相矛盾检查", "warning"),
}


# 同一模块里两条需求一个说"允许"、一个说"禁止"，大概率是需求打架，不是覆盖。
# 只看这些明确对立的口径；不在表里的词一律不猜，避免把"支持退款"和"禁止重复退款"误判。
_CONFLICT_PAIRS = (
    (("允许", "支持", "可以", "开放"), ("禁止", "不允许", "不得", "不可", "仅限")),
    (("需登录", "必须登录", "登录后"), ("游客", "免登录", "无需登录", "未登录")),
    (("免费", "不收费"), ("收费", "付费")),
    (("自动",), ("手动", "人工")),
)
_STOP_TERMS = {"支持", "可以", "进行", "系统", "用户", "能够", "需求", "功能", "实现",
               "提供", "需要", "允许", "禁止", "不得", "不能"}


def _terms(text):
    tokens = re.findall(r"[\u4e00-\u9fff]+|[a-z0-9]+", str(text).lower())
    return {t[i:i + 2] for t in tokens for i in range(len(t) - 1)} - _STOP_TERMS


def _conflicts(requirements, positions, issue):
    """同一模块内互相矛盾的两条需求。

    只报"可能矛盾"，因为系统读不懂业务意图：到底是改了主意，还是两条各自
    适用于不同场景，只有人能判断。报出来是让人做裁决，不是替人下结论。
    """
    grouped = {}
    for r in requirements:
        grouped.setdefault(getattr(r, "module", "") or "", []).append(r)
    for reqs in grouped.values():
        for index, left in enumerate(reqs):
            for right in reqs[index + 1:]:
                shared = _terms(left.text) & _terms(right.text)
                if not shared:
                    continue
                for allow, forbid in _CONFLICT_PAIRS:
                    left_allow = any(word in left.text for word in allow)
                    left_forbid = any(word in left.text for word in forbid)
                    right_allow = any(word in right.text for word in allow)
                    right_forbid = any(word in right.text for word in forbid)
                    if not ((left_allow and right_forbid) or (left_forbid and right_allow)):
                        continue
                    issue("QC-20",
                          f"{left.req_id} 与 {right.req_id} 口径相反："
                          f"「{left.text[:24]}」对「{right.text[:24]}」",
                          "确认哪条为准：删掉一条，或补上各自的适用条件（对象、场景、角色）",
                          positions.get(left.line, ""), left.line, left.req_id)
                    break


def inspect_spec(text, require_template=True, project_name="", *, baseline=None, upstream=(), scope="", store=None):
    if not isinstance(text, str) or len(text) > 100_000:
        raise ValueError("请输入不超过 100000 字的规格正文")
    spec = parse_spec(text)
    issues = []
    chapters = [{"name": name, "line": 0, "status": "ok"} for name in templates.REQ_CHAPTERS]
    locations = {c["name"]: c for c in chapters}
    positions = {}
    subs = {}
    current = ""

    source = text.splitlines()
    acceptance_lines = False

    def issue(rule_id, reason, advice, chapter="", line=0, rid=""):
        level = RULES[rule_id][1]
        original = source[line-1] if line and 0 < line <= len(source) else ""
        match = re.search(r"\bR-\d{3,}\b", original)
        if not rid and match:
            rid = match[0]
        c = locations.get(chapter)
        if c and (level == "error" or c["status"] == "ok"):
            c["status"] = level
        issues.append(dict(rule_id=rule_id, original_text=original, reason=reason, advice=advice, chapter=chapter,
                           line=line or (c or {}).get("line", 0), req_id=rid, level=level))

    for n, raw in enumerate(source, 1):
        if raw.startswith("## "):
            current = templates.strip_numbering(raw[3:])
            if current in locations:
                locations[current]["line"] = n
        elif raw.startswith("### "):
            subs[current + " · " + templates.strip_numbering(raw[4:])] = n
        positions[n] = current
        if current in ("验收标准", "验收条件") and raw.strip() and not raw.startswith("#"):
            acceptance_lines = True
        if require_template and templates.is_placeholder(raw):
            issue("QC-04", "无效占位语", "补充正文，或说明本期不涉及的理由", current, n)
        if current in ("验收标准", "验收条件") and re.search(r"正常运行|正常使用|符合预期|运行良好|满足需求", raw):
            issue("QC-09", "验收标准不明确", "写明操作、输入和可观察的预期结果", current, n)

    structure = templates.requirements_structure(text)
    if require_template:
        # 整章只有占位符时保留准确的行号，避免同一处同时报空章和占位。
        placeholder_chapters = {i["chapter"] for i in issues if i["reason"] == "无效占位语"}
    else:
        placeholder_chapters = set()
    for name in structure["missing"] + structure["empty"]:
        missing = name in structure["missing"]
        if require_template:
            if not missing and name in placeholder_chapters:
                continue
            issue("QC-01" if missing else "QC-02", ("缺少章节：" if missing else "以下章节还是空的：") + name, "补齐该章正文", name)
        else:
            locations[name]["status"] = "legacy"
    if require_template:
        for sub in structure["empty_subs"]:
            issue("QC-03", "以下小节还是空的：" + sub, "补齐小节内容", sub.split(" · ")[0], subs.get(sub))
    seen, bodies = set(), {}
    for r in spec.requirements:
        loc = (positions.get(r.line, ""), r.line, r.req_id)
        if r.req_id in seen:
            issue("QC-05", "重复需求编号 " + r.req_id, "为此条分配唯一编号", *loc)
        seen.add(r.req_id)
        if r.text in bodies:
            issue("QC-06", "需求内容与 " + bodies[r.text] + " 重复", "核对是否可合并", *loc)
        bodies[r.text] = r.req_id
        if re.search(r"速度要?快|尽快|友好|易用|高效|流畅|足够快|响应迅速", r.text) and not re.search(r"\d", r.text):
            issue("QC-07", "需求描述模糊", "补充适用条件和可测量指标", *loc)
    for q in spec.questions:
        if q.severity == "blocking":
            issue("QC-10", q.question, "补充必要信息", "总体描述" if q.target == "任务目标" else "功能需求")
    _conflicts(spec.requirements, positions, issue)
    if not spec.acceptance:
        issue("QC-08", "规格须有明确的验收条件", "填写可验证的验收标准", "验收标准")
    numbered = require_template and spec_risk.numbering(source, issue)
    items = spec_risk.inventory(text, spec)
    references = spec_risk.check_references(source, positions, items, issue)
    coverage = spec_coverage.build(spec, items, upstream, scope=scope, records=(store or {}).get("records"),
                                   previous=baseline and baseline["text"])
    coverage["revision"] = (store or {}).get("revision", 0)
    analysis = spec_risk.analyze(spec, items, baseline)
    errors = sum(i["level"] == "error" for i in issues)
    incomplete = set(structure["missing"] + structure["empty"])
    incomplete.update(s.split(" · ")[0] for s in structure["empty_subs"])
    # 已有编号保持原样，旧文档中的单行列表按解析结果补上编号，正文其余部分原样导出。
    lines = text.split("\n")
    for r in spec.requirements:
        if r.line and r.line <= len(lines):
            raw = lines[r.line-1]
            match = re.match(r"^(\s*[-*+]\s+(?:\[P[012]\]\s+)?)(.*)$", raw)
            if match and not re.match(r"R-\d{3,}\s+", match[2]):
                lines[r.line-1] = f"{match[1]}{r.req_id} {match[2]}"
    counts = Counter(i["rule_id"] for i in issues)
    counts.update(r["rule_id"] for r in analysis["risks"])
    # 模块删除只计一个风险事件，规则明细仍需说明涉及的核心和一般需求。
    for risk in analysis["risks"]:
        if risk["rule_id"] == "QC-12":
            counts.update("QC-13" if item["priority"] == "P0" else "QC-14" for item in risk["items"])
    for code, state in zip(("QC-16", "QC-17", "QC-18", "QC-19"), ("待确认", "关联失效", "待复核", "待补充")):
        counts[code] = coverage["counts"].get(state, 0)
    chapter_counts = Counter(i["chapter"] for i in issues)
    for c in chapters:
        name = c["name"]
        c["issue_count"] = chapter_counts[name]
        c["integrity"] = ("未检查" if not require_template else "缺失" if name in structure["missing"]
                          else "空章" if name in structure["empty"] else "空小节" if name in incomplete else "完整")
    skipped = set()
    if not references:
        skipped.add("QC-15")
    if not coverage["total"]:
        skipped.update(("QC-16", "QC-19"))
    if not any(r["ids"] for r in coverage["rows"]):
        skipped.update(("QC-17", "QC-18"))
    elif not counts["QC-18"] and not any(r["originals"] for r in coverage["rows"]):
        skipped.add("QC-18")
    if not numbered:
        skipped.add("QC-11")
    if not analysis["comparison_available"]:
        skipped.update(("QC-12", "QC-13", "QC-14"))
    if not require_template:
        skipped.update(("QC-01", "QC-02", "QC-03", "QC-04"))
    if not spec.requirements:
        skipped.update(("QC-05", "QC-06", "QC-07"))
    if not acceptance_lines and not counts["QC-09"]:
        skipped.add("QC-09")
    rules = []
    for code, (name, level) in RULES.items():
        status = "skipped" if code in skipped else level if counts[code] else "ok"
        rules.append(dict(rule_id=code, name=name, level=level, count=counts[code], status=status))
    version = hashlib.sha256(text.encode("utf8")).hexdigest()[:12]
    metadata = dict(project_name=str(project_name or "").strip()[:200] or spec.product or "未命名项目",
                    checked_at=datetime.now().astimezone().isoformat(sep=" ", timespec="seconds"),
                    version=version, method="自动化规则检测")
    statistics = dict(types=dict(Counter(r.kind for r in spec.requirements)),
                      priorities=dict(Counter(r.priority for r in spec.requirements)),
                      modules=dict(Counter(r.module or "通用" for r in spec.requirements if r.kind == "functional")))
    status = "error" if errors else "warning" if issues else "ok"
    conclusion = {"error": "自动检查未通过，需要修改", "warning": "自动检查通过，建议优化", "ok": "自动检查通过"}[status]
    if not errors and analysis["risks"]:
        conclusion = "规则检查通过，存在变更风险，建议人工确认"
    if errors and analysis["risks"]:
        conclusion += " · 存在变更风险"
    if coverage["pending"]:
        conclusion += " · " + "、".join(f"{k} {coverage['counts'][k]} 项" for k in spec_coverage.PENDING
                                         if coverage["counts"].get(k))
    elif coverage["total"]:
        conclusion += " · 需求关联完整"
    if not require_template:
        conclusion = "旧版兼容模式 · " + conclusion
    return dict(**analysis, coverage=coverage, metadata=metadata, statistics=statistics, rule_results=rules, conclusion=conclusion,
                export_text="\n".join(lines), version=version, chapters=chapters,
                complete=len(chapters)-len(incomplete), total=len(spec.requirements),
                errors=errors, warnings=len(issues)-errors, issues=issues, legacy=not require_template)
