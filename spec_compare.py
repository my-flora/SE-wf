"""只读版本对比。按显式编号匹配需求，保留未解析的原文。"""
from collections import Counter
from dataclasses import dataclass
from difflib import SequenceMatcher
from itertools import zip_longest
import re

from doc_templates import strip_numbering

_ID = re.compile(r"^\s*(?:(?:[-*+]|\d+[.)、])\s+)?(?:\[P[012]\]\s*)?(R-\d{3,})\s+\S")
_HEADING = re.compile(r"^ {0,3}(#{2,6})\s+(.+)")
_FENCE = re.compile(r"^ {0,3}([~]{3,}|\x60{3,})")
_BLOCK = re.compile(r"^\s*(?:[#>|]|[-*+]\s|\d+[.)、]\s|[-=*_`~]{3,})")


@dataclass
class Row:
    line: int
    raw: str
    value: str
    chapter: tuple
    title: str
    module: str
    rid: str = ""
    note: str = ""

    def key(self):
        return ("id", self.rid) if self.rid else ("text", self.value)

    def location(self):
        return " / ".join(filter(None, (self.title, self.module, f"第 {self.line} 行")))


def _read(text):
    chapters = {}
    seen = Counter()
    key, title, module = ("", 0), "文档正文", ""
    fence = ""
    continuing = False
    lines = text.splitlines()
    for i, raw in enumerate(lines):
        marker = _FENCE.match(raw)
        protected = bool(fence or marker or raw.startswith(("    ", "\t")))
        if fence:
            if raw.strip().rstrip(fence[0]) == "" and len(raw.strip()) >= len(fence):
                fence = ""
        elif marker:
            fence = marker[1]
        heading = None if protected else _HEADING.match(raw)
        if heading:
            if heading[1] == "##":
                title, module = heading[2].strip(), ""
                name = strip_numbering(title) or title
                seen[name] += 1
                key = (name, seen[name])
            else:
                module = heading[2].strip()
        match = None if protected else _ID.match(raw)
        # 保留缩进、代码块、Markdown 硬换行及段落之间的空行。
        value = raw
        note = ""
        if not protected:
            if raw.strip():
                if not raw.endswith(("  ", "\\ ")):
                    value = raw.rstrip(" ")
            else:
                prev = lines[i-1] if i else ""
                following = lines[i+1] if i+1 < len(lines) else ""
                if re.match(r"^ {0,3}#{1,6}\s+", prev):
                    note = "标题下方的空行"
                elif (not prev.strip() or i+1 == len(lines)
                      or re.match(r"^ {0,3}#{1,6}\s+", following)):
                    note = "空行"
                if note:
                    value = ""
        rows = chapters.setdefault(key, [])
        # 以段落对齐普通说明，列表、标题、代码和显式编号仍独立比较。
        prose = bool(raw.strip() and not (protected or match or _BLOCK.match(raw)))
        if prose and continuing:
            rows[-1].raw += "\n" + raw
            rows[-1].value += "\n" + value
        else:
            rows.append(Row(i+1, raw, value, key, title, module, match[1] if match else "", note))
        continuing = prose
    return chapters


def _highlight(a, b):
    # 限制超长单行的逐字匹配开销，仍返回完整文本。
    if len(a) * len(b) > 4_000_000:
        return [[a, True]], [[b, True]]
    left, right = [], []
    for op, i, j, k, m in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if i < j:
            left.append([a[i:j], op != "equal"])
        if k < m:
            right.append([b[k:m], op != "equal"])
    return left, right


def compare_document(before, after):
    old, new = _read(before), _read(after)
    sides = [[row for rows in doc.values() for row in rows] for doc in (old, new)]
    duplicates = {rid for rows in sides for rid, n in Counter(r.rid for r in rows).items() if n > 1}
    for rows in sides:
        for row in rows:
            if row.rid in duplicates:
                row.rid = ""
    first, last = ({r.rid: r for r in rows if r.rid} for rows in sides)
    groups, formats, touched = {}, [], set()
    counts = {name: dict(added=0, removed=0, changed=0) for name in ("requirements", "text")}

    def record(a, b, note="", moved=False):
        row = b or a
        kind = "added" if not a else "removed" if not b else "changed"
        item = dict(kind=kind, id=row.rid, chapter=row.title,
                    source=a.location() if a else "", target=b.location() if b else "",
                    before=a.raw if a else "", after=b.raw if b else "")
        touched.update(r.chapter for r in (a, b) if r and r.chapter[1])
        if note:
            item["note"] = note
            formats.append(item)
            return
        if a and b:
            item["left"], item["right"] = _highlight(a.raw, b.raw)
            item["moved"] = moved
        counts["requirements" if row.rid else "text"][kind] += 1
        groups.setdefault(row.chapter, []).append((row.line, item))

    def compare_pair(a, b, reordered=False):
        row = a or b
        if not a or not b:
            action = "删除" if a else "新增"
            record(a, b, action + row.note if row.note else "")
        elif reordered or (a.rid and (a.chapter, a.module) != (b.chapter, b.module)):
            record(a, b, moved=True)
        elif a.value != b.value:
            record(a, b)
        elif a.raw != b.raw:
            record(a, b, "调整行尾空格")

    # 唯一编号在全文范围匹配。章节内的相对次序用序列对齐，插入不会导致后续编号被判为移动。
    aligned = set()
    keys = list(dict.fromkeys([*new, *old]))
    common_old = [key for key in old if key in new]
    common_new = [key for key in new if key in old]
    order = SequenceMatcher(None, common_old, common_new)
    moved = {key for op, i, j, _, _ in order.get_opcodes() if op != "equal"
             for key in common_old[i:j]}
    for key in keys:
        left, right = old.get(key, []), new.get(key, [])
        if key in moved:
            compare_pair(left[0], right[0], reordered=True)
            left, right = left[1:], right[1:]
        matcher = SequenceMatcher(None, [r.key() for r in left], [r.key() for r in right])
        for op, i, j, k, m in matcher.get_opcodes():
            if op == "equal":
                for a, b in zip(left[i:j], right[k:m]):
                    if a.rid:
                        aligned.add(a.rid)
                    else:
                        compare_pair(a, b)
                continue
            x = [r for r in left[i:j] if not r.rid]
            y = [r for r in right[k:m] if not r.rid]
            # 单独处理排版空行，避免将其与插入的正文拼成一条修改。
            for formatting in (False, True):
                for a, b in zip_longest((r for r in x if bool(r.note) == formatting),
                                        (r for r in y if bool(r.note) == formatting)):
                    compare_pair(a, b)
    for rid in dict.fromkeys([*last, *first]):
        compare_pair(first.get(rid), last.get(rid), rid not in aligned)
    if before != after and not groups and not formats:
        formats.append(dict(kind="changed", chapter="文档正文", note="换行符或文末换行变化",
                            source="", target="", before="", after="", id=""))
    chapters = [dict(title=(new.get(key) or old[key])[0].title,
                     items=[item for _, item in sorted(groups[key], key=lambda pair: pair[0])])
                for key in keys if key in groups]
    return dict(identical=before == after, content_identical=not chapters,
                summary=dict(**counts, chapters=len(touched), formats=len(formats)),
                chapters=chapters, format_changes=formats)
