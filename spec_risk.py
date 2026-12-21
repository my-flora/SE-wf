"""只读比较同一份规格的保存基准与当前内容。风险仅供复核。"""
from collections import Counter, defaultdict
import hashlib
import re

from doc_templates import REQ_CHAPTERS, strip_numbering
from spec_compare import _read
from spec_parser import parse_spec, PRIORITY_RE


def numbering(lines, issue):
    """只在有编号的三级标题间检查。倒序与真正缺号分别判断。"""
    groups = defaultdict(list)
    chapter = ""
    for line, raw in enumerate(lines, 1):
        if raw.startswith("## "):
            chapter = strip_numbering(raw[3:])
        elif chapter in REQ_CHAPTERS:
            m = re.match(r"^###\s+(\d{1,6})[.．](\d{1,6})(?!\d)", raw)
            if m:
                groups[chapter].append((int(m[1]), int(m[2]), line))
    for chapter, entries in groups.items():
        parent = REQ_CHAPTERS.index(chapter) + 1
        seen = set()
        prev = 0

        def warn(reason, n):
            issue("QC-11", reason, "核对是否误删小节，或调整子章节编号", chapter, n)

        for p, k, line in entries:
            if p != parent:
                warn(f"子章节 {p}.{k} 应属于第 {parent} 章，请核对编号", line)
                continue
            if k in seen:
                warn(f"子章节编号重复：{p}.{k}", line)
            elif k <= prev:
                warn(f"子章节编号顺序异常：{p}.{k}", line)
            prev = k
            seen.add(k)
        expected = 1
        for p, k, line in sorted(entries):
            if p == parent and k >= expected:
                if k > expected:
                    gap = f"{p}.{expected}" + (f" 至 {p}.{k-1}" if k > expected+1 else "")
                    warn("子章节编号不连续，缺少 " + gap, line)
                expected = k + 1
    return bool(groups)


def check_references(lines, positions, items, issue):
    explicit = {r["id"] for r in items if r["id"]}
    checked = False
    for n, line in enumerate(lines, 1):
        if positions[n] not in ("验收标准", "验收条件"):
            continue
        for rid in dict.fromkeys(re.findall(r"(?<![A-Za-z0-9_-])R-\d{3,}(?![A-Za-z0-9_-])", line)):
            checked = True
            if rid not in explicit:
                issue("QC-15", f"验收标准引用的 {rid} 未找到显式需求编号",
                      "核对需求是否已删除、改号或尚未编号，并更新引用", "验收标准", n, rid)
    return checked


def choose_baseline(text, saved, versions):
    """打开已保存稿时回看前一份不同内容。编辑中的稿件始终和保存稿比较。"""
    if not isinstance(text, str) or not isinstance(saved, str) or not saved.strip():
        return None
    def norm(s):
        return s.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    if norm(saved) != norm(text):
        return dict(text=saved, source="当前保存稿")
    for i in reversed(range(len(versions))):
        previous = versions[i].get("text")
        if previous and norm(previous) != norm(saved):
            return dict(text=previous, source=f"历史版本 V{i+1}")
    return None


def inventory(text, spec):
    # 和版本对比共用原文行，解析器临时分配的编号不能作为跨版本标识。
    rows = {r.line: r for section in _read(text).values() for r in section}
    items = []
    for r in spec.requirements:
        row = rows.get(r.line)
        raw = row.raw if row else ""
        body = re.sub(r"^\s*(?:[-*+]|\d+[.)、])\s+", "", raw)
        priority = r.priority if PRIORITY_RE.match(body) else "未明确"
        rid = r.req_id if row and row.rid == r.req_id else ""
        items.append(dict(id=rid, priority=priority, module=r.module, kind=r.kind,
                          text=r.text, original=raw or r.text))
    return items


def metrics(spec):
    return dict(modules=len(spec.modules), total=len(spec.requirements),
                types=dict(Counter(r.kind for r in spec.requirements)),
                priorities=dict(Counter(r.priority for r in spec.requirements)))


def analyze(spec, items, baseline):
    result = dict(baseline=None, comparison_available=False, risks=[], risk_count=0,
                  change_summary=dict(current=metrics(spec)))
    if not baseline:
        return result
    old = baseline["text"]
    if not isinstance(old, str) or len(old) > 100_000:
        raise ValueError("比较基准无效")
    previous = parse_spec(old)
    prior = inventory(old, previous)
    result.update(baseline=dict(source=baseline["source"], version=hashlib.sha256(old.encode()).hexdigest()[:12]),
                  comparison_available=True)
    result["change_summary"]["before"] = metrics(previous)
    existing = {r["id"] for r in items if r["id"]}
    counts = Counter(r["id"] for r in prior)
    texts = Counter(r["text"] for r in items)
    modules = {m.name for m in spec.modules}
    by_module = defaultdict(list)
    removed, uncertain = [], []
    for r in prior:
        if r["kind"] == "functional":
            by_module[r["module"]].append(r)
        rid = r["id"]
        if not rid or counts[rid] > 1:
            if texts[r["text"]]:
                texts[r["text"]] -= 1
            else:
                uncertain.append(r)
        elif rid not in existing:
            (uncertain if texts[r["text"]] else removed).append(r)

    risks = result["risks"]
    grouped = set()
    for module, members in by_module.items():
        if module in modules or any(not r["id"] or r["id"] in existing or
                                    counts[r["id"]] > 1 or texts[r["text"]] for r in members):
            continue
        grouped.update(r["id"] for r in members)
        risks.append(dict(rule_id="QC-12", level="高风险", reason="功能模块被删除：" + module,
                          advice="确认该模块及关联需求是否已移出项目范围", items=members))
    levels = {"P0": "高风险", "P1": "中风险", "P2": "低风险"}
    for r in removed:
        if r["id"] in grouped:
            continue
        core = r["priority"] == "P0"
        risks.append(dict(rule_id="QC-13" if core else "QC-14",
                          level=levels.get(r["priority"], "待确认"),
                          reason=("核心需求被删除：" if core else "需求被删除：") + r["id"],
                          advice="确认是否仍需保留原业务要求", items=[r]))
    if uncertain:
        risks.append(dict(rule_id="QC-14", level="待确认", reason="部分需求无法按编号可靠匹配",
                          advice="请核对无编号、重复编号或改号的条目", items=uncertain))
    result["risk_count"] = len(risks)
    result["change_summary"]["removed"] = len(removed)
    return result
