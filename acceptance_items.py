"""需求规格「第 8 章 验收标准」的结构化解析与校验。

为什么单独一个模块：这份格式同时被三处消费，规则必须只有一份——
- `doc_templates.requirements_structure()`：判断第 8 章是不是真有条目（不是只有表头）；
- `spec_parser.parse_spec()`：产出结构化条目，供施工图/命题引用；
- `requirements_workflow._review_issues()`：判断每条是否「可判定」。

标准格式（Markdown 表格，一行一条验收）：

    | 编号 | 前置条件 | 动作 | 期望结果 | 验证方式 | 优先级 |
    | --- | --- | --- | --- | --- | --- |
    | AC-1 | 顾客已登录，存在未过期时段 | 选菜品提交订单并支付 | 订单进入待接单，店家后台可见 | 接口 | P0 |

为什么用表格而不是自由段落：表格的列就是断言要素。「前置/动作/期望」齐全，
才能机械地写出「给定…当…那么…」的用例；缺哪列一眼可见，不用靠模型去猜。

兼容：老规格的 `- [P1] 一句话` 列表仍识别为 `bullets` 模式，不报错、不阻断，
只是拿不到结构化字段（旧存档不能被新规则判死）。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Tuple

# 表头标准列。顺序可变，靠列名映射，不靠位置。
COLUMNS: Tuple[str, ...] = ("编号", "前置条件", "动作", "期望结果", "验证方式", "优先级")
# 缺了这三列的验收条目无法机械转成用例（前置可空，因为很多验收没有前提）。
REQUIRED_COLUMNS: Tuple[str, ...] = ("编号", "动作", "期望结果")

# 列名别名：模型/人手写时常见的同义写法。
_ALIASES: Dict[str, Tuple[str, ...]] = {
    "编号": ("编号", "id", "验收编号", "条目编号", "用例编号", "编号/ID"),
    "前置条件": ("前置条件", "前置", "前提", "前提条件", "给定", "given", "初始条件"),
    "动作": ("动作", "操作", "步骤", "当", "when", "操作步骤", "行为"),
    "期望结果": ("期望结果", "期望", "预期", "预期结果", "结果", "那么", "then", "验收结果"),
    "验证方式": ("验证方式", "验证", "校验方式", "检查方式", "怎么验", "验证手段"),
    "优先级": ("优先级", "级别", "priority", "等级"),
}

_KEY_TO_FIELD = {
    "编号": "id",
    "前置条件": "precondition",
    "动作": "action",
    "期望结果": "expected",
    "验证方式": "verify",
    "优先级": "priority",
}

_ACCEPTANCE_HEADING = re.compile(
    r"^#{2,3}\s*(?:\d+(?:\.\d+)*[\.、．]?\s*)?验收(?:标准|条件)\s*$", re.M)
_NEXT_HEADING = re.compile(r"^#{1,2}\s+\S", re.M)
_BULLET = re.compile(r"^[-*+]\s+(?:\[(P\d)\]\s*)?(.+?)\s*$")
_SEPARATOR = re.compile(r"^\|?[\s:|-]+\|?$")
_BLANK = re.compile(
    r"^[（(]\s*(待补充|待填写|未填写|请补充|请填写|待定|暂无|待补|tbd|todo)", re.I)


def _blank(value: str) -> bool:
    """空值，或仍是模板占位语（「（待填写）谁做了什么」这种不算写了）。"""
    text = str(value or "").strip()
    return not text or bool(_BLANK.match(text))


def _section(markdown: str) -> str:
    """切出「验收标准/验收条件」那一章的正文；没有这一章返回空串。"""
    text = str(markdown or "")
    head = _ACCEPTANCE_HEADING.search(text)
    if not head:
        return ""
    rest = text[head.end():]
    nxt = _NEXT_HEADING.search(rest)
    return rest[:nxt.start()] if nxt else rest


def _cells(line: str) -> List[str]:
    """拆表格行；`\\|` 是单元格内的竖线，不当分隔符。"""
    body = line.strip()
    if body.startswith("|"):
        body = body[1:]
    if body.endswith("|"):
        body = body[:-1]
    parts = re.split(r"(?<!\\)\|", body)
    return [part.replace("\\|", "|").strip() for part in parts]


def _column_key(cell: str) -> str:
    """表头单元格 → 标准列名；认不出返回空串。"""
    plain = re.sub(r"[\s*`]", "", str(cell or "")).lower()
    for key, names in _ALIASES.items():
        for name in names:
            if plain and plain == name.replace(" ", "").lower():
                return key
    # 兜底：包含关系（「验收编号(必填)」这类带注的写法）
    for key, names in _ALIASES.items():
        for name in names:
            if plain and name.replace(" ", "").lower() in plain:
                return key
    return ""


def parse(markdown: str) -> Dict[str, Any]:
    """解析验收标准章节。

    Returns:
        {"mode": "table"|"bullets"|"none", "items": [...], "problems": [...], "columns": [...]}
        - items 每项：{id, precondition, action, expected, verify, priority, raw}
        - problems 是「不可判定」的具体原因（缺列、必填为空、编号重复），供审查门禁直接展示。
    """
    body = _section(markdown)
    if not body.strip():
        return {"mode": "none", "items": [], "problems": [], "columns": []}

    lines = [line for line in body.splitlines() if line.strip()]
    header_at = None
    for index, line in enumerate(lines):
        if line.strip().startswith("|") and any(
                _column_key(cell) for cell in _cells(line)):
            header_at = index
            break

    if header_at is None:
        items = _parse_bullets(lines)
        return {"mode": "bullets" if items else "none", "items": items,
                "problems": [], "columns": []}

    header = _cells(lines[header_at])
    mapping = {index: _column_key(cell) for index, cell in enumerate(header)}
    columns = [key for key in mapping.values() if key]
    problems: List[str] = []
    missing = [name for name in REQUIRED_COLUMNS if name not in columns]
    if missing:
        problems.append("验收表缺少列：" + "、".join(missing)
                        + "（必需列：编号 / 动作 / 期望结果）")

    items: List[Dict[str, str]] = []
    seen: Dict[str, int] = {}
    start = header_at + 1
    if start < len(lines) and _SEPARATOR.match(lines[start].strip()) and "-" in lines[start]:
        start += 1
    for offset, line in enumerate(lines[start:], start=start):
        if not line.strip().startswith("|"):
            continue
        cells = _cells(line)
        if not any(cells):
            continue
        row: Dict[str, str] = {"raw": line.strip()}
        for index, key in mapping.items():
            if not key:
                continue
            row[_KEY_TO_FIELD[key]] = cells[index] if index < len(cells) else ""
        label = row.get("id") or ("第 %d 行" % (offset + 1))
        for name in REQUIRED_COLUMNS:
            if _blank(row.get(_KEY_TO_FIELD[name])):
                problems.append("%s 的「%s」为空" % (label, name))
        if row.get("id"):
            seen[row["id"]] = seen.get(row["id"], 0) + 1
            if seen[row["id"]] == 2:
                problems.append("验收编号重复：%s" % row["id"])
        items.append(row)

    if not items and not problems:
        problems.append("验收表只有表头，没有任何验收条目")
    return {"mode": "table", "items": items, "problems": problems, "columns": columns}


def _parse_bullets(lines: List[str]) -> List[Dict[str, str]]:
    """老格式：`- [P1] 一句话`。只保留原文，不假装有前置/动作/期望。"""
    items: List[Dict[str, str]] = []
    for line in lines:
        match = _BULLET.match(line.strip())
        if not match:
            continue
        priority, text = match.group(1) or "", match.group(2).strip()
        if not text:
            continue
        items.append({"id": "", "precondition": "", "action": text,
                      "expected": text, "verify": "", "priority": priority,
                      "raw": line.strip(), "legacy": "1"})
    return items


def render_line(item: Dict[str, str]) -> str:
    """把一条结构化验收渲染成一行可读文本（供旧的 `acceptance: List[str]` 兼容）。"""
    if item.get("legacy"):
        prefix = "[%s] " % item["priority"] if item.get("priority") else ""
        return prefix + str(item.get("expected") or "").strip()
    parts = []
    if item.get("precondition"):
        parts.append("前置：" + item["precondition"])
    if item.get("action"):
        parts.append("动作：" + item["action"])
    if item.get("expected"):
        parts.append("期望：" + item["expected"])
    if item.get("verify"):
        parts.append("验证：" + item["verify"])
    head = item.get("id") or "验收"
    if item.get("priority"):
        head += "（%s）" % item["priority"]
    return head + "：" + "；".join(parts)


def problems(markdown: str) -> List[str]:
    """审查门禁用：只对结构化表格报错；老格式返回空列表（不阻断旧存档）。"""
    parsed = parse(markdown)
    return parsed["problems"]
