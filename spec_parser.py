"""规格输入与解析：把"一份产品设计规格"变成结构化 DesignSpec。

支持两种输入：
1. Markdown（推荐，也是 examples/ 里的模板格式）；
2. JSON（给工程习惯的团队用，字段见 _parse_json）。

解析只做抽取与标注出处，不做任何猜测：
- 每条需求都带 section / line / 原文，供任务回溯；JSON 输入同样回填原文行号；
- 不在模板章节内的标题会被单独标出，其内容不会并入上一节，
  避免「附录 / 风险 / 术语表」被误当成需求；
- 未写「## 功能模块」时，三级及更深的标题按模块容错识别；
- 缺目标、缺模块、模块无需求、需求含"等/TBD/待定"→ 生成待确认问题，不自动补全。
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Dict, List, Optional, Tuple

from doc_templates import is_placeholder
from contracts import DesignSpec, Module, Question, Requirement
import acceptance_items

SECTION_KEYS = {
    "non_functional": ("非功能要求", "非功能需求", "非功能", "性能与安全", "质量要求", "non-functional"),
    "constraints": ("约束", "技术约束", "限制", "constraints"),
    "acceptance": ("验收条件", "验收标准", "acceptance"),
    # 「任务目标」是旧叫法，「项目目标」是更早的叫法，「产品目标」来自需求规格说明书模板：
    # 三个都得认，否则改个称呼，老存档或新模板的目标章节就整块读不出来（目标缺失 → 优先级没有依据）。
    "goal": ("任务目标", "项目目标", "产品目标", "目标", "背景", "goal", "背景与目标"),
    "modules": ("功能模块", "功能需求", "模块", "功能", "需求", "modules", "features"),
    # 需求规格说明书模板（用户给定的目录）里与功能需求并列的几章：
    # 都必须排在 modules 之前判定，否则「接口需求 / 数据需求 / 其他需求」里的「需求」二字会被当成功能需求。
    "interface": ("接口需求", "接口要求", "外部接口需求"),
    "data": ("数据需求", "数据要求"),
    "other": ("其他需求", "其它需求", "其他", "其它"),
    # 模板里不产生需求的说明性章节：内容原样收进 doc_sections，供重渲染时保留。
    "purpose": ("目的", "编写目的", "文档目的"),
    "scope": ("范围", "项目范围", "产品范围", "适用范围"),
    "terms": ("术语与缩写", "术语表", "术语", "名词解释", "缩略语"),
    "users": ("目标用户与场景", "目标用户", "用户与场景", "用户场景", "用户角色"),
    "assumptions": ("假设与依赖", "假设", "前提假设", "依赖"),
    "intro": ("引言", "前言", "概述"),
    "overall": ("总体描述", "总体概述"),
    "appendix": ("附录", "附件"),
}

# 「非功能要求」里含「功能」二字，必须先于 modules 判定，否则会被当成模块标题
SECTION_ORDER = (
    "non_functional", "interface", "data", "other", "constraints", "acceptance",
    "users", "assumptions", "purpose", "scope", "terms", "intro", "overall",
    "goal", "modules", "appendix",
)

# 模板里只记录原文、不产出需求的章节（键与 SECTION_KEYS 对齐）
PROSE_SECTIONS = ("intro", "overall", "purpose", "scope", "terms", "users", "assumptions", "appendix")

# 模板章节标题的编号前缀：「1 引言」「3.1 模块A」「7.1 约束」
_HEADING_NUMBER_RE = re.compile(r"^\d+(?:\.\d+)*[\.、．]?\s+")

# 文档里「变更记录 / 修订历史」这类章节虽是二级标题，但不是需求来源
SECTION_EXCLUDE = (
    "变更记录",
    "变更历史",
    "修订记录",
    "修订历史",
    "更新日志",
    "版本记录",
    "changelog",
    "change log",
)

PRIORITY_RE = re.compile(r"^\s*[\[（(]\s*(P[0-2])\s*[\]）)]\s*|^\s*(P[0-2])\s*[:：]\s*")
# 需求行尾的出处标注：`- [P0] 手机号登录｜原话：能用手机号登录就行`。
# 用全角竖线而不是半角 `|`，否则会和表格分隔符打架。
QUOTE_RE = re.compile(r"\s*[｜|]{1}\s*原话\s*[:：]\s*(.+?)\s*$")
# 需求行首显式编号：`- [P1] R-003 支持导出 PDF`。人工编辑过的规格会带上原编号，
# 这样删掉中间一条需求不会把后面的编号整体前移，任务里的需求引用不会跟着错位。
REQ_ID_RE = re.compile(r"^(R-\d{3,})\s+(.+)$")
BULLET_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)、])\s+(.*)$")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
# 不用 # 的中文章节标题：「一、项目目标」「二．功能模块」
CN_HEADING_RE = re.compile(r"^\s*([一二三四五六七八九十]+)\s*[、.．]\s*(.+)$")
# Markdown 表格行与分隔行（| --- | --- |）
TABLE_ROW_RE = re.compile(r"^\s*\|(.+)\|\s*$")
TABLE_SEP_RE = re.compile(r"^\s*\|?[\s:|-]*-[\s:|-]*\|?\s*$")
# 表格列名归类：哪一列是需求正文，哪一列是优先级
TABLE_TEXT_KEYS = ("需求", "描述", "功能", "说明", "内容", "requirement", "description", "feature")
TABLE_PRIORITY_KEYS = ("优先", "priority", "级别")
VAGUE_RE = re.compile(
    r"(等等|等$|之类|等相关|TBD|tbd|TODO|todo|待定|待确认|待补充|视情况|后续再议|另行说明)"
)
# 模板占位语（「（待补充）」「（请在这里填写…）」）：不是需求，解析时直接跳过，
# 否则模板留白会被解析成一条名为「（待补充）」的假需求。
# 范围声明（「本期不涉及：…」「本期无外部接口需求…」）：说明这一章为什么空着，
# 不是一条要开发的需求。保留在章节正文里让模板完整性检查算它「有内容」，
# 但不进入需求列表——否则会凭空多出一条没有任务能承接的假需求。
NONE_SCOPE_LINE_RE = re.compile(
    r"^(?:本期|本版本|本版|首版|第一版|当前版本)\s*(?:不涉及|无|暂不涉及|暂不|不含)"
)
# 标题里像「产品：xxx」的写法
PRODUCT_TITLE_RE = re.compile(r"^(?:产品|项目|系统)\s*[:：]\s*(.+)$")
# 一级标题末尾常见的文档后缀，取产品名时去掉
PRODUCT_SUFFIX_RE = re.compile(r"\s*(?:设计)?\s*(?:规格说明书|规格|需求文档|设计说明|说明书|PRD|prd)\s*$")


def _title_core(title: str) -> str:
    """去掉模板章节编号：「3.1 模块A」→「模块A」，「1 引言」→「引言」。"""
    return _HEADING_NUMBER_RE.sub("", str(title or "").strip()).strip()


def _section_of(title: str, exact: bool = False) -> str:
    t = _title_core(title).lower()
    # 「需求变更记录」含「需求」二字，会命中 modules，必须先在排除表里拦掉
    if any(w in t for w in SECTION_EXCLUDE):
        return ""
    for key in SECTION_ORDER:
        for w in SECTION_KEYS[key]:
            if exact:
                # 精确匹配用于「这个标题到底是不是章节」的判断：
                # 模块名「信用约束」含「约束」，子串匹配会把它当成章节，整块需求就丢了
                if t == w.lower():
                    return key
            elif w.lower() in t:
                return key
    return ""


def _clean(text: str) -> str:
    t = text.strip().strip("*_` ").strip()
    # 去掉标题行尾随的 ### 标记
    t = re.sub(r"\s*#+\s*$", "", t).strip()
    return t


def _has_word(text: str) -> bool:
    """片段里至少有一个字母、数字或汉字，纯标点不算需求。"""
    return bool(re.search(r"[0-9A-Za-z\u4e00-\u9fff]", text or ""))


def _product_from_title(title: str) -> str:
    """从一级标题里取产品名：「产品：xxx」取冒号后，并去掉常见文档后缀。"""
    t = _clean(title)
    m = PRODUCT_TITLE_RE.match(t)
    name = m.group(1).strip() if m else t
    # 「需求规格说明书 · 校园二手教材」「需求规格 · 校园二手教材」这种写法：
    # 前缀是文档类型，产品名在分隔符后面
    prefix = re.match(
        r"^(?:需求规格说明书|产品设计规格书|需求|设计)?\s*(?:规格说明书|规格|说明书|文档|PRD)\s*[·:：\-—]\s*(.+)$",
        name, re.I)
    if prefix:
        name = prefix.group(1).strip()
    name = PRODUCT_SUFFIX_RE.sub("", name).strip()
    return name or t


def _split_quote(text: str) -> Tuple[str, str]:
    """把行尾的「｜原话：…」拆出来，返回 (需求正文, 原话)。

    原话是给追溯门禁核对的凭据，不能混进需求正文——否则正文和用户原话
    永远「看起来一样」，门禁就永远通过。
    """
    m = QUOTE_RE.search(text or "")
    if not m:
        return text, ""
    quote = m.group(1).strip().strip("「」\"'“”‘’ ")
    return text[: m.start()].rstrip(), quote


def _take_priority(text: str) -> Tuple[str, str]:
    m = PRIORITY_RE.match(text)
    if not m:
        return "P1", text.strip()
    pri = m.group(1) or m.group(2)
    return pri, text[m.end() :].strip()


def _split_inline(text: str) -> List[str]:
    """按句读切句；只丢空白与纯标点，"登录"这类短需求也要保留，避免静默丢条。"""
    parts = re.split(r"[；;。]\s*", text)
    return [p.strip() for p in parts if _has_word(p)]


def _table_cells(line: str) -> List[str]:
    """把 `| a | b | c |` 切成 ['a','b','c']。"""
    body = line.strip()
    if body.startswith("|"):
        body = body[1:]
    if body.endswith("|"):
        body = body[:-1]
    return [c.strip() for c in body.split("|")]


def _is_sep_row(cells: List[str]) -> bool:
    """识别 `| --- | :---: |` 这种表头分隔行：每个非空单元都只有冒号和短横。"""
    hits = 0
    for cell in cells:
        compact = cell.replace(" ", "")
        if not compact:
            continue
        if re.fullmatch(r":?-{1,}:?", compact):
            hits += 1
        else:
            return False
    return hits > 0


def _table_columns(header: List[str]) -> Tuple[int, int]:
    """从表头里定位「需求正文列」和「优先级列」的下标，找不到返回 -1。"""
    text_idx, pri_idx = -1, -1
    for i, name in enumerate(header):
        low = name.lower()
        if pri_idx < 0 and any(k in low for k in TABLE_PRIORITY_KEYS):
            pri_idx = i
        elif text_idx < 0 and any(k in low for k in TABLE_TEXT_KEYS):
            text_idx = i
    return text_idx, pri_idx


class _LineIndex:
    """给 JSON 输入回填行号：按原文出现顺序定位条目，找不到则返回 0。"""

    def __init__(self, text: str) -> None:
        self._lines = [ln.strip() for ln in text.splitlines()]
        self._cursor = 0

    def find(self, text: str) -> int:
        needle = (text or "").strip()
        if not needle:
            return 0
        for pos in range(self._cursor, len(self._lines)):
            if needle in self._lines[pos]:
                self._cursor = pos + 1
                return pos + 1
        for pos in range(0, self._cursor):
            if needle in self._lines[pos]:
                return pos + 1
        return 0


def parse_spec(text: str) -> DesignSpec:
    raw = text or ""
    stripped = raw.lstrip()
    if stripped.startswith("{") or stripped.startswith("["):
        spec, notes = _parse_json(stripped, raw)
    else:
        spec, notes = _parse_markdown(raw)
    # 第 8 章的表格由 acceptance_items 统一解析：流式解析会把表格行按竖线切成碎片，
    # 一份 5 条验收能变成 20 条假条目。这里用结构化结果覆盖，并保留条目字段。
    structured = acceptance_items.parse(raw)
    if structured["mode"] == "table" and structured["items"]:
        spec.acceptance = [acceptance_items.render_line(item) for item in structured["items"]]
        spec.acceptance_items = structured["items"]
    elif structured["mode"] == "bullets":
        spec.acceptance_items = []
    # 全量指纹：只取前 400 字时，后半段改动（新增模块）不会改变 spec_id，
    # 靠它判断「规格是否变了」会漏判。规格文本最长几千字，全量 hash 无成本。
    spec.spec_id = "SPEC-" + hashlib.md5((spec.product + "|" + raw).encode("utf-8")).hexdigest()[:8].upper()
    markers = re.findall(r"(?m)^<!-- req-high-water: (\d{1,12}) -->$", raw)
    spec.req_high_water = max([int(n) for n in markers] + [int(r.req_id[2:]) for r in spec.requirements], default=0)
    spec.raw_chars = len(raw)
    spec.questions = _build_questions(spec, notes)
    return spec


def verify_roundtrip(markdown: str, expect_modules: int = 0, expect_requirements: int = 0) -> Dict[str, Any]:
    """生成端与解析端对账。

    生成（`idea_to_spec._to_markdown`）和解析（`parse_spec`）各自都算正常，
    但中间的 Markdown 序列化长期没人校验：文本里一个换行、一个句内分号，
    都会让"模型生成的 N 条需求"变成"下游读到的 M 条"，且优先级会被静默降级。
    这里把差值显式算出来，供生成方决定是否提示。
    """
    spec = parse_spec(markdown or "")
    functional = [r for r in spec.requirements if r.kind == "functional"]
    got_modules, got_reqs = len(spec.modules), len(functional)
    gaps: List[str] = []
    if expect_modules and got_modules != expect_modules:
        gaps.append(f"模块解析出 {got_modules} 个，生成 {expect_modules} 个")
    if expect_requirements and got_reqs != expect_requirements:
        if got_reqs < expect_requirements:
            gaps.append(f"需求少了 {expect_requirements - got_reqs} 条（生成 {expect_requirements}，解析 {got_reqs}）")
        else:
            gaps.append(f"需求多了 {got_reqs - expect_requirements} 条（生成 {expect_requirements}，解析 {got_reqs}），多为句内分号被切开")
    blocking = [q.question for q in spec.questions if q.severity == "blocking"]
    return {
        "ok": not gaps and not blocking,
        "modules": got_modules,
        "requirements": got_reqs,
        "expected_modules": expect_modules,
        "expected_requirements": expect_requirements,
        "gaps": gaps,
        "blocking": blocking,
    }


# ---------------------------------------------------------------- Markdown


def _parse_markdown(text: str) -> Tuple[DesignSpec, Dict[str, Any]]:
    lines = text.splitlines()
    product = ""
    goal_parts: List[str] = []
    constraints: List[str] = []
    acceptance: List[str] = []
    modules: List[Module] = []
    reqs: List[Requirement] = []
    unknown_sections: List[str] = []
    doc_parts: Dict[str, List[str]] = {}
    notes = {}

    section = ""
    section_level = 0  # 当前章节标题级别：用来判断未知标题是"新章节"还是"子标题"
    modules_level = 0  # 「功能模块」章节级别：模块标题必须比它更深
    current_module = "通用"
    module_index: Dict[str, Module] = {}
    reserved = set(re.findall(r"(?m)^\s*(?:[-*+]\s+)?(?:\[P[012]\]\s*)?(R-\d{3,})\s+", text))
    req_seq = 0

    def add_module(name: str, summary: str = "") -> Module:
        key = name.strip()
        if key in module_index:
            return module_index[key]
        m = Module(module_id=f"M{len(modules) + 1:02d}", name=key, summary=summary)
        modules.append(m)
        module_index[key] = m
        return m

    def add_req(body: str, module: str, kind: str, sec_label: str, lineno: int) -> None:
        nonlocal req_seq
        pri, body_clean = _take_priority(body)
        body_clean, quote = _split_quote(body_clean)
        body_clean = _clean(body_clean)
        if not body_clean:
            return
        explicit = REQ_ID_RE.match(body_clean)
        if explicit:
            rid = explicit.group(1)
            body_clean = _clean(explicit.group(2))
            if not body_clean:
                return
            req_seq = max(req_seq, int(rid[2:]))
        else:
            req_seq += 1
            while f"R-{req_seq:03d}" in reserved:
                req_seq += 1
            rid = f"R-{req_seq:03d}"
        reqs.append(
            Requirement(
                req_id=rid,
                text=body_clean,
                module=module,
                kind=kind,
                priority=pri,
                section=sec_label,
                line=lineno,
                quote=_clean(quote),
            )
        )
        if kind == "functional":
            add_module(module).requirement_ids.append(rid)

    table_header: Optional[List[str]] = None
    for idx, raw_line in enumerate(lines, start=1):
        line = raw_line.rstrip()
        if not line.strip():
            continue
        # 模板占位语不是需求：「（待补充）」「（暂未填写功能需求）」这类留白行直接跳过，
        # 否则空白章节会被解析出一条假需求，或者把「（待补充）」塞进任务描述。
        probe = re.sub(r"^\s*(?:[-*+]|\d+[.)、])\s+", "", line).strip()
        if NONE_SCOPE_LINE_RE.match(probe):
            notes[section] = (notes.get(section, "") + "\n" + probe).strip()
            continue
        if is_placeholder(probe) or line.startswith("<!-- req-high-water:"):
            continue

        # 表格：表头与 | --- | 分隔行都不入需求，数据行按列取值后当成普通需求文本
        if TABLE_ROW_RE.match(line):
            cells = _table_cells(line)
            if table_header is None:
                table_header = cells
                continue
            if _is_sep_row(cells):
                continue
            text_idx, pri_idx = _table_columns(table_header)
            cell_text = cells[text_idx] if 0 <= text_idx < len(cells) else ""
            if not cell_text.strip():
                # 表头没写「需求 / 描述」这类列名时取最长单元兜底，避免整行丢失
                cell_text = max(cells, key=len) if cells else ""
            pri = ""
            if 0 <= pri_idx < len(cells):
                pm = re.search(r"P[0-2]", cells[pri_idx], re.I)
                if pm:
                    pri = pm.group(0).upper()
            line = (f"[{pri}] " + cell_text) if pri else cell_text
            table_row = True
        else:
            table_header = None
            table_row = False

        hm = HEADING_RE.match(line)
        if hm:
            level = len(hm.group(1))
            title = _clean(hm.group(2))
            if not title:
                continue
            sec = _section_of(title)
            exact = _section_of(title, exact=True)
            # 一级标题里带"产品：xxx"时直接取产品名
            if level == 1 and not product:
                product = _product_from_title(title)
            # 一级标题几乎都是文档标题（「需求规格 · 校园二手教材」）。里面的「需求」
            # 二字若按子串命中 modules，整篇就会以 modules 开头，后面每个二级标题
            # 都被当成模块——「## 产品」会变成模块 M01，这种错会一路传到任务分解。
            if level == 1 and not exact:
                continue
            if exact:
                section, section_level = exact, level
                if exact == "modules":
                    modules_level = level
                    current_module = "通用"
                continue
            # 说明性章节（引言 / 总体描述 / 附录 …）下的子标题仍属于该章：
            # 「### 9.2 需求来源与原话」含「需求」二字，如果走模糊匹配会被改判成功能需求，
            # 附录里的原话清单就会变成一堆假需求。
            if section in PROSE_SECTIONS and level > section_level:
                continue
            # 「功能模块」下更深一级的标题 = 一个模块。这条必须排在模糊章节匹配之前：
            # 模块叫「信用约束」「验收看板」都很常见，不能因为名字里带章节词就被当成章节。
            if section == "modules" and level > modules_level:
                current_module = _title_core(title)
                add_module(current_module)
                continue
            # 容错：没写「## 功能模块」时，三级及更深的标题按模块识别
            if not section and level >= 3:
                section, section_level = "modules", level - 1
                modules_level = level - 1
                current_module = _title_core(title)
                add_module(current_module)
                continue
            if sec:
                section, section_level = sec, level
                if sec == "modules":
                    modules_level = level
                    current_module = "通用"
                continue
            # 其它未知标题：同级或更浅说明是"新章节"，关掉当前章节，
            # 否则「附录 / 风险 / 术语表」的正文会被并进上一节当成需求
            if level <= section_level:
                section, section_level = "", 0
                unknown_sections.append(title)
            continue

        # 不用 # 的中文章节标题：「一、项目目标」「二．功能模块」
        cm = CN_HEADING_RE.match(line)
        if cm:
            title = _clean(cm.group(2))
            # 只认短且不含标点的标题，避免把正文里「一、……」开头的段落当章节
            if title and len(title) <= 24 and not re.search(r"[，。；：,;]", title):
                sec = _section_of(title)
                if sec:
                    section, section_level = sec, 2
                    if sec == "modules":
                        modules_level, current_module = 2, "通用"
                    continue
                if section:
                    section, section_level = "", 0
                    unknown_sections.append(title)
                    continue

        if table_row:
            body = None
        else:
            bm = BULLET_RE.match(line)
            body = bm.group(1) if bm else None

        if section == "goal":
            if body is not None:
                goal_parts.append(_clean(body))
            else:
                goal_parts.append(_clean(line))
        elif section == "modules":
            if body is not None:
                add_req(body, current_module, "functional", "功能模块/" + current_module, idx)
            else:
                # 段落式写法，按句号/分号切
                for piece in _split_inline(line):
                    add_req(piece, current_module, "functional", "功能模块/" + current_module, idx)
        elif section == "non_functional":
            if body is not None:
                add_req(body, "非功能", "non_functional", "非功能要求", idx)
            else:
                for piece in _split_inline(line):
                    add_req(piece, "非功能", "non_functional", "非功能要求", idx)
        elif section == "constraints":
            target = body if body is not None else line
            for piece in _split_inline(_clean(target)) or [_clean(target)]:
                if piece:
                    constraints.append(piece)
        elif section == "acceptance":
            target = body if body is not None else line
            for piece in _split_inline(_clean(target)) or [_clean(target)]:
                if piece:
                    acceptance.append(piece)
        elif section in ("interface", "data", "other"):
            # 需求规格说明书模板里的三章：一行一条需求，与功能需求一样带编号/优先级/原话
            module_name, label = {"interface": ("接口", "接口需求"), "data": ("数据", "数据需求"),
                                  "other": ("其他", "其他需求")}[section]
            if body is not None:
                add_req(body, module_name, section, label, idx)
            else:
                for piece in _split_inline(line):
                    add_req(piece, module_name, section, label, idx)
        elif section in PROSE_SECTIONS:
            # 说明性章节：原文原样收着，供人工编辑后重渲染保留（不产出需求）。
            # 附录由渲染端按待确认问题/原话自动生成，不入 doc_sections，避免重渲染重复。
            if section != "appendix" and line.strip():
                doc_parts.setdefault(section, []).append(line.strip())

    if not modules and reqs:
        add_module("通用")
    spec = DesignSpec(
        spec_id="",
        product=product or "未命名产品",
        goal=" ".join(goal_parts).strip(),
        modules=modules,
        requirements=reqs,
        constraints=constraints,
        acceptance=acceptance,
        source_format="markdown",
        section_notes=notes,
        doc_sections={k: "\n".join(v).strip() for k, v in doc_parts.items() if any(x.strip() for x in v)},
    )
    return spec, {"unknown_sections": unknown_sections}


# ---------------------------------------------------------------- JSON


def _parse_json(text: str, raw: str) -> Tuple[DesignSpec, Dict[str, Any]]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise ValueError(f"规格 JSON 无法解析：{e}") from e
    if isinstance(data, list):
        data = {"modules": [{"name": "通用", "requirements": data}]}
    if not isinstance(data, dict):
        raise ValueError("规格 JSON 顶层应为对象")

    product = str(data.get("product") or data.get("name") or "未命名产品")
    goal = str(data.get("goal") or "")
    modules: List[Module] = []
    reqs: List[Requirement] = []
    index = _LineIndex(raw)  # JSON 没有天然行号，按原文回填出处
    seq = 0

    def push(text: str, module: str, kind: str, section: str, priority: str = "", quote: str = "") -> None:
        nonlocal seq
        body, inline_quote = _split_quote(str(text))
        body = _clean(body)
        if not body:
            return
        seq += 1
        rid = f"R-{seq:03d}"
        reqs.append(
            Requirement(
                req_id=rid,
                text=body,
                module=module,
                kind=kind,
                priority=priority or "P1",
                section=section,
                line=index.find(body),
                quote=_clean(quote or inline_quote),
            )
        )
        if kind == "functional":
            for m in modules:
                if m.name == module:
                    m.requirement_ids.append(rid)

    raw_modules = data.get("modules") or []
    for i, m in enumerate(raw_modules, start=1):
        if isinstance(m, str):
            m = {"name": m, "requirements": []}
        name = str(m.get("name") or f"模块{i}")
        mod = Module(module_id=f"M{i:02d}", name=name, summary=str(m.get("summary") or ""))
        modules.append(mod)
        for r in m.get("requirements") or []:
            if isinstance(r, dict):
                push(r.get("text") or r.get("title") or "", name, "functional", f"功能模块/{name}",
                     str(r.get("priority") or ""), str(r.get("quote") or ""))
            else:
                push(r, name, "functional", f"功能模块/{name}")

    # 非功能需求进 requirements（kind=non_functional），与 Markdown 路径一致；
    # 约束 / 验收条件只进各自列表，绝不混进 requirements——否则 check_coverage 会
    # 把「只用小程序」「能搜到」当成待覆盖的需求，而等价的 Markdown 输入不会这样。
    for item in data.get("non_functional") or []:
        push(item, "非功能", "non_functional", "非功能要求")

    constraints: List[str] = []
    for item in data.get("constraints") or []:
        piece = _clean(str(item))
        if piece:
            constraints.append(piece)

    acceptance: List[str] = []
    for item in data.get("acceptance") or []:
        piece = _clean(str(item))
        if piece:
            acceptance.append(piece)

    if not modules:
        modules.append(Module(module_id="M01", name="通用", summary=""))

    spec = DesignSpec(
        spec_id="",
        product=product,
        goal=goal,
        modules=modules,
        requirements=reqs,
        constraints=constraints,
        acceptance=acceptance,
        source_format="json",
    )
    return spec, {"unknown_sections": []}


# ---------------------------------------------------------------- 待确认问题


def _build_questions(spec: DesignSpec, notes: Optional[Dict[str, Any]] = None) -> List[Question]:
    qs: List[Question] = []
    n = 0

    def add(target: str, question: str, severity: str = "normal") -> None:
        nonlocal n
        n += 1
        qs.append(Question(q_id=f"Q-{n:02d}", target=target, question=question, severity=severity))

    if not spec.goal:
        add("任务目标", "规格里没有写任务目标，任务分解缺少优先级依据，请补充一句话目标。", "blocking")
    if not spec.requirements:
        add("功能模块", "未识别到任何功能需求条目，请按模板补充「## 3 功能需求 / ### 3.1 模块名 / - 需求」结构。", "blocking")
    unknown = [s for s in ((notes or {}).get("unknown_sections") or []) if s]
    if unknown:
        add(
            "章节结构",
            "以下章节不在模板章节内，内容未纳入解析：" + "、".join(unknown)
            + "。若其中含需求，请改挂到「功能需求 / 非功能需求 / 接口需求 / 数据需求 / 其他需求 / 验收标准」下。",
        )
    for m in spec.modules:
        if not m.requirement_ids:
            add(m.name, f"模块「{m.name}」下没有具体需求条目，本期是否包含该模块？")
    if not spec.acceptance:
        add("验收条件", "没有验收条件，任务级验收标准只能按通用规则生成，建议补充整体验收口径。")
    if not spec.constraints:
        add("约束", "没有技术约束，默认按通用 Web 技术栈排期。")
    for r in spec.requirements:
        if VAGUE_RE.search(r.text):
            add(r.req_id, f"需求「{r.text[:24]}…」表述含“等/待定/TODO”类未闭合措辞，请确认边界。")
    return qs
