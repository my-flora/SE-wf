"""设计规格（施工图）：需求规格之后、编排器之前的那一份产物。

效果图和施工图不是同一份东西：效果图说「做成什么样」，业主看得懂就行；
施工图说「怎么搭」，工人得照着干。本项目原来把两者合成一份——评审通过的需求
文档被原样交给编排器，PM Agent 只能自己猜模块边界、接口和数据结构，猜错就返工。
本模块把中间这一跳补上。

只做三件事，全部是确定性代码：

1. `template()` / `generate()`：从需求规格产出施工图（离线骨架 / 模型生成两条路）；
2. `parse()`：把施工图解析成结构化数据（运行形态 / 模块与接口 / 数据模型 / 验收映射）；
3. `audit()`：可施工性评审——用判据判断「这张图能不能拿去施工」，不看模型自称完备。

生成侧统一走「先得到结构化 dict，再由 `render()` 渲染成 Markdown」，
这样解析侧面对的是自己写出来的格式，而不是模型随手写的排版。
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import doc_templates
import spec_parser

# 施工图模板的十个部分（用户给定的《产品设计规格书》目录；数据模型标记为可选）。
SECTIONS: Tuple[str, ...] = doc_templates.DESIGN_CHAPTERS

_SECTION_ALIASES: Dict[str, Tuple[str, ...]] = {
    "overview": ("产品概述", "产品简介"),
    "background": ("需求背景", "背景"),
    "modules": ("功能规格", "功能模块", "模块划分", "模块设计", "模块与接口", "模块设计说明"),
    "nfr": ("非功能需求", "非功能实现", "非功能方案", "非功能实现方案", "性能与安全实现"),
    "ui": ("界面原型与交互说明", "界面原型", "交互说明", "界面设计"),
    "runtime": ("技术实现方案", "技术方案", "技术实现", "运行形态", "运行环境", "部署形态", "技术形态", "技术栈与运行形态"),
    "acceptance": ("验收标准", "任务级验收映射", "验收映射", "任务映射", "验收对应关系", "验收对照"),
    "models": ("数据模型", "数据结构", "数据表设计", "数据表"),
    "history": ("版本历史", "版本记录", "修订历史", "变更记录"),
    "appendix": ("附录",),
}

_MODULE_FIELDS = {
    "serves": ("承接需求", "承接模块", "对应需求", "对应模块", "服务需求"),
    "duty": ("职责", "说明", "作用"),
    "deps": ("依赖", "上游", "依赖模块"),
    "features": ("功能点", "功能清单"),
    "interfaces": ("接口", "对外接口", "API"),
    "data": ("数据", "涉及数据", "涉及实体"),
}

# 判据编号写进报告里：只说「不可施工」，评审时没法照着改。
BLOCKING_CODES = {
    "req_no_module": "需求规格里的模块没有设计模块承接（漏做）",
    "scope_creep": "设计里出现需求规格没有的模块（多做，且没经过需求评审）",
    "module_no_interface": "模块没有对外接口（无法确定任务边界）",
    "acceptance_missing": "有模块没有任务级验收映射（无法判定完成）",
    "module_dep_missing": "模块依赖了施工图里不存在的模块（依赖悬空）",
    "module_dep_cycle": "模块依赖成环（排不出施工顺序）",
    "interface_conflict": "同一接口被多个模块声明（归属不清，会重复实现）",
}
WARNING_CODES = {
    "stack_undecided": "技术栈未定",
    "runtime_undecided": "运行形态未定",
    "interface_draft": "接口仍是草案（入参/出参待补）",
    "no_data_model": "没有数据模型",
    "no_nfr": "没有非功能实现方案",
    "template_missing": "设计规格书缺少或留空了模板章节",
    "skeleton_incomplete": "离线骨架尚未填写（不是模型生成的设计）",
    "interface_unstructured": "接口没有可识别的方法与路径（无法作为契约）",
    "interface_incomplete": "接口缺少入参或出参（任务边界仍模糊）",
}

_UNDECIDED = ("待定", "未定", "tbd", "todo", "待补", "暂无", "n/a", "na")
_DRAFT = ("草案", "待补", "待定", "tbd", "todo")


def _text(value: Any, limit: int = 400) -> str:
    raw = str(value if value is not None else "")
    return re.sub(r"\s+", " ", raw).strip()[:limit]


def _undecided(value: Any) -> bool:
    raw = _text(value, 120).lower()
    if not raw or raw in ("-", "—", "无"):
        return True
    return any(token in raw for token in _UNDECIDED)


def _bullets(block: str) -> List[Tuple[str, str]]:
    """把「- 键：值」拆成 (键, 值)。没有冒号的行也保留，键为空。"""
    out: List[Tuple[str, str]] = []
    for line in block.splitlines():
        raw = line.strip()
        if not raw.startswith(("-", "*", "+")):
            continue
        body = raw[1:].strip()
        if not body:
            continue
        match = re.match(r"^([^：:]{1,12})[：:]\s*(.*)$", body)
        if match:
            out.append((match.group(1).strip(), match.group(2).strip()))
        else:
            out.append(("", body))
    return out


def _split_sections(markdown: str) -> Dict[str, str]:
    """按二级标题切块，标题去掉编号后命中别名表就归到对应键。"""
    blocks: Dict[str, List[str]] = {}
    current = ""
    for line in str(markdown or "").splitlines():
        head = re.match(r"^##\s+(.+?)\s*$", line)
        if head:
            title = doc_templates.strip_numbering(_text(head.group(1), 40))
            current = ""
            for key, aliases in _SECTION_ALIASES.items():
                if any(alias in title for alias in aliases):
                    current = key
                    break
            if current:
                blocks.setdefault(current, [])
            continue
        if current:
            blocks[current].append(line)
    return {key: "\n".join(lines) for key, lines in blocks.items()}


def _parse_runtime(block: str) -> Dict[str, str]:
    runtime = {"form": "", "stack": "", "deploy": "", "arch": ""}
    for key, value in _bullets(block):
        if any(token in key for token in ("形态", "运行")):
            runtime["form"] = runtime["form"] or value
        elif any(token in key for token in ("技术栈", "技术", "语言", "框架")):
            runtime["stack"] = runtime["stack"] or value
        elif any(token in key for token in ("架构", "分层", "结构")):
            runtime["arch"] = runtime["arch"] or value
        elif any(token in key for token in ("部署", "发布", "环境")):
            runtime["deploy"] = runtime["deploy"] or value
    return runtime


def _parse_modules(block: str) -> List[Dict[str, Any]]:
    modules: List[Dict[str, Any]] = []
    current: Optional[Dict[str, Any]] = None
    for line in block.splitlines():
        head = re.match(r"^###\s+(.+?)\s*$", line)
        if head:
            title = doc_templates.strip_numbering(_text(head.group(1), 40))
            ident, name = "", title
            match = re.match(r"^(M\d+)\s*[·:：.、-]?\s*(.+)$", title)
            if match:
                ident, name = match.group(1), match.group(2).strip()
            current = {"id": ident, "name": name or title, "serves": [], "duty": "",
                       "deps": [], "features": [], "interfaces": [], "data": []}
            modules.append(current)
            continue
        if current is None:
            continue
        for key, value in _bullets(line):
            if not value:
                continue
            field = ""
            for name, aliases in _MODULE_FIELDS.items():
                if any(alias in key for alias in aliases):
                    field = name
                    break
            if not field:
                continue
            if field == "interfaces":
                current["interfaces"].append(value)
            elif field == "features":
                current["features"].append(value)
            elif field == "duty":
                current["duty"] = current["duty"] or value
            elif field == "serves":
                # 「承接需求」不能按顿号切：顿号可能就长在需求名里
                # （「下单、支付与退款」是一个模块，不是两个）。原样收下整串，
                # 到 audit() 有了需求清单再按名字认领（_serves_hits）。
                current["serves"].append(value)
            else:
                parts = [item.strip() for item in re.split(r"[、,，;；/]", value) if item.strip()]
                current[field].extend(parts or [value])
    for index, module in enumerate(modules, start=1):
        if not module.get("id"):
            module["id"] = f"M{index}"
    return modules


def _parse_models(block: str) -> List[Dict[str, Any]]:
    models: List[Dict[str, Any]] = []
    current: Optional[Dict[str, Any]] = None
    for line in block.splitlines():
        head = re.match(r"^###\s+(.+?)\s*$", line)
        if head:
            current = {"name": _text(head.group(1), 40), "fields": []}
            models.append(current)
            continue
        if current is None:
            continue
        for key, value in _bullets(line):
            if not value:
                continue
            if any(token in key for token in ("字段", "属性", "列")):
                current["fields"].extend(
                    [item.strip() for item in re.split(r"[、,，;；/]", value) if item.strip()])
            elif not key:
                current["fields"].append(value)
    return models


def _table_rows(block: str) -> List[List[str]]:
    rows: List[List[str]] = []
    for line in block.splitlines():
        raw = line.strip()
        if not raw.startswith("|"):
            continue
        cells = [cell.strip() for cell in raw.strip("|").split("|")]
        if all(re.fullmatch(r":?-{2,}:?", cell or "-") for cell in cells):
            continue
        rows.append(cells)
    return rows


def _parse_acceptance(block: str) -> List[Dict[str, str]]:
    rows = _table_rows(block)
    if not rows:
        return []
    header = rows[0]
    idx = {"requirement": 0, "criteria": 1, "deliverable": 2}
    for position, cell in enumerate(header):
        if any(token in cell for token in ("需求", "模块", "任务", "功能")):
            idx["requirement"] = position
        elif any(token in cell for token in ("验收", "判据", "标准", "怎么验")):
            idx["criteria"] = position
        elif any(token in cell for token in ("交付", "产物", "文件", "任务")):
            idx["deliverable"] = position
    out: List[Dict[str, str]] = []
    for row in rows[1:]:
        if not any(cell.strip() for cell in row):
            continue

        def pick(key: str) -> str:
            position = idx[key]
            return _text(row[position], 300) if position < len(row) else ""

        out.append({"requirement": pick("requirement"),
                    "criteria": pick("criteria"),
                    "deliverable": pick("deliverable")})
    return out


def _block_text(value: Any, limit: int = 1200) -> str:
    """保留换行的正文块（概述 / 背景 / 界面说明 / 附录）：只裁掉首尾空白与超长部分。"""
    raw = str(value if value is not None else "").replace("\r\n", "\n").replace("\r", "\n").strip()
    return raw[:limit]


def _parse_meta(markdown: str) -> Dict[str, str]:
    """解析设计规格书头部的「版本号 / 负责人 / 日期」。"""
    meta = {"version": "", "owner": "", "date": ""}
    keys = {"版本号": "version", "版本": "version", "负责人": "owner", "日期": "date"}
    for line in str(markdown or "").splitlines()[:12]:
        m = re.match(r"^\s*(版本号|版本|负责人|日期)\s*[:：]\s*(.+?)\s*$", line)
        if m and not meta[keys[m.group(1)]]:
            meta[keys[m.group(1)]] = _text(m.group(2), 60)
    return meta


def parse(markdown: str) -> Dict[str, Any]:
    """把设计规格书解析成结构化数据。解析不到的部分留空，由 audit 报出来。"""
    text = str(markdown or "")
    blocks = _split_sections(text)
    product = ""
    head = re.search(
        r"^#\s*(?:产品设计规格书|设计规格（施工图）|设计规格|施工图)\s*(?:[·:：]\s*(.+?))?\s*$",
        text, re.M)
    if head and head.group(1):
        product = _text(head.group(1), 60)
    nfr = [_text(value, 200) for key, value in _bullets(blocks.get("nfr", "")) if value]
    history: List[Dict[str, str]] = []
    for row in _table_rows(blocks.get("history", ""))[1:]:
        if not any(cell.strip() for cell in row):
            continue
        cells = list(row) + [""] * 4
        history.append({"version": cells[0].strip(), "date": cells[1].strip(),
                        "owner": cells[2].strip(), "note": cells[3].strip()})
    modules = _parse_modules(blocks.get("modules", ""))
    for module in modules:
        module["contracts"] = [parse_interface(item) for item in module.get("interfaces") or []]
    return {
        "product": product,
        "meta": _parse_meta(text),
        "overview": _block_text(blocks.get("overview", "")),
        "background": _block_text(blocks.get("background", "")),
        "runtime": _parse_runtime(blocks.get("runtime", "")),
        "modules": modules,
        "ui": _block_text(blocks.get("ui", "")),
        "models": _parse_models(blocks.get("models", "")),
        "acceptance_map": _parse_acceptance(blocks.get("acceptance", "")),
        "nfr": nfr,
        "history": history,
        "appendix": _block_text(blocks.get("appendix", ""), 2000),
        "sections": sorted(blocks.keys()),
        "raw_chars": len(text),
    }


def _norm(name: str) -> str:
    return re.sub(r"[\s　·:：.、\-—_（）()【】\[\]]+", "", _text(name, 60))


def _matches(left: str, right: str) -> bool:
    a, b = _norm(left), _norm(right)
    if not a or not b:
        return False
    return a == b or a in b or b in a


def _serves_hits(served: str, wants: List[str]) -> List[str]:
    """一行「承接需求」实际指向哪几个需求模块。

    顿号在这个字段里是双重身份：既分隔多个需求，也可能本身就是需求名的一部分
    （「下单、支付与退款」是一个模块名，不是两个）。解析阶段手里没有需求清单，
    按标点切分必然会把一个名字切成两半；这里有了清单，改按名字认领：
    整串先对名字，能对上就认这一个；对不上再看串里出现了哪些真实需求名。
    返回空 = 这一行承接了需求规格里不存在的东西。
    """
    text = str(served or "").strip()
    if not text:
        return []
    norm = _norm(text)
    if not norm:
        return []
    whole = [want for want in wants if _norm(want) == norm]
    if whole:
        return whole
    hits = [want for want in wants if _norm(want) and _norm(want) in norm]
    if hits:
        return hits
    # 兜底沿用旧的宽松口径（双向包含）：「顾客登录与短信通知（支撑能力）」这类
    # 带解释的写法，只要挂着一个真实需求名就算承接。
    return [want for want in wants if _matches(text, want)]


def _real_interface(text: Any) -> bool:
    """接口里除了「待补/草案」还剩东西吗？

    只写「待补」等于没接口——任务拆不出边界。但「`GET /api/x`（草案）入参：待补」
    是有接口、只是没细化，两者不能一样处理，否则要么放过空壳，要么挡住骨架。
    """
    stripped = re.sub(r"(待补|待定|待确认|草案|暂无|tbd|todo|n/?a)", "", _text(text, 200), flags=re.I)
    return bool(re.sub(r"[\s`*_\-—:：,，。;；()（）\[\]{}<>/|]+", "", stripped))


_INTERFACE_RE = re.compile(
    r"\b(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\b\s*[:：]?\s*(/[^\s`'\"，,。；;（）()]*)", re.I)
_INPUT_RE = re.compile(
    r"(?:入参|请求参数|请求体|参数|request|input)\s*[:：]\s*(.*?)"
    r"(?=(?:出参|返回|响应|response|output)\s*[:：]|$)", re.I)
_OUTPUT_RE = re.compile(r"(?:出参|返回|响应|output|response)\s*[:：]\s*(.*)$", re.I)


def parse_interface(text: Any) -> Dict[str, Any]:
    """把一条自由文本接口拆成契约字段。

    施工图里的接口原先是整段字符串，评审只能看「有没有」，看不出两个模块是不是
    抢了同一个路径、有没有写清入参出参。这里只做能确定的拆分，拆不出就留空，
    由评审判据报出来——不替设计补内容。
    """
    raw = _text(text, 240)
    contract: Dict[str, Any] = {"raw": raw, "method": "", "path": "",
                                "input": "", "output": "", "draft": False}
    match = _INTERFACE_RE.search(raw)
    if match:
        contract["method"] = match.group(1).upper()
        contract["path"] = match.group(2).rstrip("/，,。；;")
    input_match = _INPUT_RE.search(raw)
    if input_match:
        contract["input"] = _text(input_match.group(1), 160)
    output_match = _OUTPUT_RE.search(raw)
    if output_match:
        contract["output"] = _text(output_match.group(1), 160)
    contract["draft"] = any(token in raw.lower() for token in _DRAFT)
    return contract


def _contract_key(contract: Dict[str, Any]) -> str:
    """同一接口的判定键：方法 + 归一路径。拆不出方法或路径就不参与冲突判定。"""
    method = str(contract.get("method") or "")
    path = str(contract.get("path") or "")
    if not method or not path:
        return ""
    return method + " " + (re.sub(r"/{2,}", "/", path).rstrip("/") or "/")


def _dep_lookup(modules: Sequence[Dict[str, Any]]) -> Dict[str, int]:
    """模块编号与模块名 → 模块下标。编号大小写不敏感（M1 / m1 都认）。"""
    lookup: Dict[str, int] = {}
    for index, module in enumerate(modules):
        for key in (_norm(module.get("id") or ""), _norm(module.get("name") or "")):
            if key:
                lookup.setdefault(key.lower(), index)
    return lookup


def _resolve_dep(dep: Any, lookup: Dict[str, int]) -> Optional[int]:
    """把「依赖」解析成模块下标。

    依赖可以写模块编号（M1）也可以写模块名。编号写错时必须判死：一旦允许子串兜底，
    M1 会认成 M10，「依赖不存在」就永远报不出来。
    """
    key = _norm(dep).lower()
    if not key:
        return None
    if key in lookup:
        return lookup[key]
    if re.fullmatch(r"m\d+", key):
        return None
    for candidate, index in lookup.items():
        if candidate and (candidate in key or key in candidate):
            return index
    return None


def _cycle_groups(edges: List[List[int]]) -> List[List[int]]:
    """模块依赖图里的环：Tarjan 强连通分量，迭代实现（深图不炸递归）。"""
    size = len(edges)
    order = [-1] * size
    low = [0] * size
    on_stack = [False] * size
    stack: List[int] = []
    groups: List[List[int]] = []
    counter = 0
    for start in range(size):
        if order[start] != -1:
            continue
        work: List[Tuple[int, int]] = [(start, 0)]
        while work:
            node, child = work[-1]
            if child == 0:
                order[node] = low[node] = counter
                counter += 1
                stack.append(node)
                on_stack[node] = True
            descended = False
            while child < len(edges[node]):
                nxt = edges[node][child]
                child += 1
                work[-1] = (node, child)
                if order[nxt] == -1:
                    work.append((nxt, 0))
                    descended = True
                    break
                if on_stack[nxt]:
                    low[node] = min(low[node], order[nxt])
            if descended:
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[node])
            if low[node] == order[node]:
                group: List[int] = []
                while True:
                    item = stack.pop()
                    on_stack[item] = False
                    group.append(item)
                    if item == node:
                        break
                if len(group) > 1 or node in edges[node]:
                    groups.append(sorted(group))
    return groups


def audit(design: Dict[str, Any], requirements_markdown: str) -> Dict[str, Any]:
    """可施工性评审：能不能拿去派活，由判据说话。

    四类**阻断**都是「照这张图施工会出事」的情形：漏做、多做、任务边界不清、无法判定完成。
    技术栈/运行形态未定只算**警告**——它们在本项目里本来就由编排与执行阶段收敛，
    把它们做成阻断，等于用一条假门禁挡住正常流程。
    """
    spec = spec_parser.parse_spec(requirements_markdown)
    want_modules = [module.name for module in spec.modules]
    got_modules = [module.get("name") or "" for module in design.get("modules") or []]
    serves_all: List[str] = []
    for module in design.get("modules") or []:
        serves_all.extend(module.get("serves") or [])

    blocking: List[Dict[str, str]] = []
    warnings: List[Dict[str, str]] = []

    # 1) 漏做：需求模块没人承接
    # 用 _serves_hits 把每条「承接需求」认领成真实的需求模块名，再判漏没漏。
    # 直接拿原串去双向子串比，会把「承接了下单」当成承接了「下单、支付与退款」，
    # 半截承接也能盖章。
    served_modules = {hit for served in serves_all for hit in _serves_hits(served, want_modules)}
    missing = [name for name in want_modules
               if name not in served_modules
               and not any(_matches(name, got) for got in got_modules)]
    if missing:
        blocking.append({"code": "req_no_module",
                         "detail": "这些需求模块在施工图里没有模块承接：" + "、".join(missing[:8])})

    # 2) 多做：设计里冒出需求规格没有的模块
    #
    # 支撑模块（登录、短信、通知、鉴权这类横切能力）的模块名天然不等于任何需求模块名，
    # 它靠自己那行「承接需求」声明来历。原先拿模块名去比全局 serves 汇总，
    # 等于要求「顾客登录与短信通知」这个字符串出现在某个需求模块名里——合法支撑模块永远过不去，
    # 于是越写实的施工图越被自己的门禁挡死。这里改成按模块逐个判：
    # 名字对得上 → 不算膨胀；名字对不上但「承接需求」全部落在真实需求模块上 → 算支撑模块，不算膨胀；
    # 承接为空、或承接了需求规格里根本没有的东西 → 仍然阻断。
    extra: List[str] = []
    if want_modules:
        for module in design.get("modules") or []:
            name = module.get("name") or ""
            if any(_matches(name, want) for want in want_modules):
                continue
            serves = [str(item).strip() for item in module.get("serves") or [] if str(item).strip()]
            # 每条「承接需求」都要能认领到真实需求模块，否则算承接了不存在的东西。
            # _serves_hits 会先按整串对名字（「下单、支付与退款」不会被当两个），
            # 认不到才退回旧的宽松口径，避免把带解释的支撑模块写法判死。
            if serves and all(_serves_hits(served, want_modules) for served in serves):
                continue
            extra.append(name)
    if extra:
        blocking.append({"code": "scope_creep",
                         "detail": "这些模块不在需求规格里，属于范围膨胀：" + "、".join(extra[:8])})

    # 3) 任务边界不清：模块没有接口（只有「待补」也算没有）
    naked = [module.get("name") or f"模块{i + 1}"
             for i, module in enumerate(design.get("modules") or [])
             if not [item for item in module.get("interfaces") or [] if _real_interface(item)]]
    if naked:
        blocking.append({"code": "module_no_interface",
                         "detail": "这些模块没有对外接口，任务拆不出边界：" + "、".join(naked[:8])})

    # 4) 无法判定完成：模块没有验收映射
    mapped = [row.get("requirement") or "" for row in design.get("acceptance_map") or []]
    unmapped = [name for name in want_modules
                if not any(_matches(name, item) for item in mapped)]
    if unmapped:
        blocking.append({"code": "acceptance_missing",
                         "detail": "这些模块没有任务级验收映射：" + "、".join(unmapped[:8])})

    # 5) 依赖不成立：依赖指向不存在的模块，或模块之间成环。
    # deps 一直在解析和渲染，却从没被校验过：错图会一路带到编排层，再以
    # 「任务依赖成环」的形式爆出来，报错落点和真实错处差了一层。这两类都在这里拦。
    modules = design.get("modules") or []
    names = [module.get("name") or module.get("id") or f"模块{i + 1}"
             for i, module in enumerate(modules)]
    lookup = _dep_lookup(modules)
    adjacency: List[List[int]] = [[] for _ in modules]
    unresolved: List[str] = []
    for index, module in enumerate(modules):
        for dep in module.get("deps") or []:
            text = str(dep).strip()
            if not text or text in ("-", "—", "无"):
                continue
            target = _resolve_dep(text, lookup)
            if target is None:
                unresolved.append(f"{names[index]}→{text}")
            else:
                adjacency[index].append(target)
    if unresolved:
        blocking.append({"code": "module_dep_missing",
                         "detail": "这些模块依赖了施工图里不存在的模块：" + "、".join(unresolved[:8])})
    cycles = _cycle_groups(adjacency)
    if cycles:
        shown = [" → ".join([names[i] for i in group] + [names[group[0]]]) for group in cycles[:3]]
        blocking.append({"code": "module_dep_cycle",
                         "detail": "模块依赖成环，排不出施工顺序：" + "；".join(shown)})

    # 6) 接口本身：同一路径被两个模块抢，或拆不出方法/路径、缺入参出参。
    # 接口原先只判「有没有」——整段自由文本都能算有。这里能确定的才拆，拆不出就报。
    contract_rows: List[Tuple[str, Dict[str, Any]]] = []
    for index, module in enumerate(modules):
        title = names[index]
        for item in module.get("interfaces") or []:
            contract_rows.append((title, parse_interface(item)))
    owners: Dict[str, List[str]] = {}
    for title, contract in contract_rows:
        key = _contract_key(contract)
        if key:
            owners.setdefault(key, [])
            if title not in owners[key]:
                owners[key].append(title)
    conflicts = [f"{key}（{'、'.join(names_list)}）"
                 for key, names_list in owners.items() if len(names_list) > 1]
    if conflicts:
        blocking.append({"code": "interface_conflict",
                         "detail": "同一接口被多个模块声明，归属不清：" + "；".join(conflicts[:5])})

    unstructured = list(dict.fromkeys(
        title for title, contract in contract_rows
        if _real_interface(contract.get("raw")) and not (contract.get("method") and contract.get("path"))))
    if unstructured:
        warnings.append({"code": "interface_unstructured",
                         "detail": "这些接口没有可识别的方法与路径，无法作为契约：" + "、".join(unstructured[:8])})

    incomplete: List[str] = []
    for title, contract in contract_rows:
        if contract.get("draft") or not (contract.get("method") and contract.get("path")):
            continue
        missing_parts = [label for label, value in
                         (("入参", contract.get("input")), ("出参", contract.get("output")))
                         if not _real_interface(value)]
        if missing_parts:
            incomplete.append(f"{title}（缺{'/'.join(missing_parts)}）")
    if incomplete:
        warnings.append({"code": "interface_incomplete",
                         "detail": "接口缺少入参或出参，任务边界仍模糊：" + "、".join(incomplete[:8])})

    runtime = design.get("runtime") or {}
    if _undecided(runtime.get("stack")):
        warnings.append({"code": "stack_undecided", "detail": "技术栈未定：" + _text(runtime.get("stack") or "空", 80)})
    if _undecided(runtime.get("form")):
        warnings.append({"code": "runtime_undecided", "detail": "运行形态未定：" + _text(runtime.get("form") or "空", 80)})
    draft = [module.get("name") or "" for module in design.get("modules") or []
             if any(any(token in _text(item, 200).lower() for token in _DRAFT)
                    for item in module.get("interfaces") or [])]
    if draft:
        warnings.append({"code": "interface_draft",
                         "detail": "接口仍是草案，入参/出参待补：" + "、".join(draft[:8])})
    if not design.get("models"):
        warnings.append({"code": "no_data_model", "detail": "施工图没有数据模型"})
    if not design.get("nfr"):
        warnings.append({"code": "no_nfr", "detail": "施工图没有非功能实现方案"})

    total = len(want_modules) or 1
    covered = total - len(missing)
    return {
        "ok": not blocking,
        "blocking": blocking,
        "warnings": warnings,
        "coverage": {
            "requirement_modules": len(want_modules),
            "covered": max(covered, 0),
            "ratio": round(max(covered, 0) / total, 4),
            "design_modules": len(got_modules),
            "acceptance_rows": len(design.get("acceptance_map") or []),
        },
        "codes": {**BLOCKING_CODES, **WARNING_CODES},
    }


def render(design: Dict[str, Any], *, product: str = "", source: str = "",
           meta: Optional[Dict[str, Any]] = None, history: Optional[List[Dict[str, Any]]] = None) -> str:
    """把结构化设计数据按《产品设计规格书》模板渲染成 Markdown（10 章，编号固定），
    `parse()` 才敢照着读。

    meta 是文档头：{"version","owner","date"}；不传则用 V1.0.0 / 未填写 / 未填写，
    保证纯函数可复现（当前日期由调用方传入，不在这里读时钟）。
    """
    runtime = design.get("runtime") or {}
    meta = meta or {}
    version = _text(meta.get("version") or "V1.0.0", 20) or "V1.0.0"
    owner = _text(meta.get("owner") or "未填写", 40) or "未填写"
    date = _text(meta.get("date") or "未填写", 20) or "未填写"
    product_name = _text(product or design.get("product") or "未命名产品", 60)

    lines: List[str] = [
        f"# 产品设计规格书 · {product_name}",
        "",
        f"版本号：{version}",
        f"负责人：{owner}",
        f"日期：{date}",
        "",
    ]
    if source:
        lines.append(f"> 由需求规格生成：{_text(source, 120)}")
        lines.append("> 本文件是「怎么搭」，不是「做成什么样」；需求以需求规格为准，本文不得新增范围。")
        lines.append("")

    lines.append("## 1. 产品概述")
    lines.append("")
    lines.append(_block_text(design.get("overview"), 1200) or "待补")
    lines.append("")

    lines.append("## 2. 需求背景")
    lines.append("")
    lines.append(_block_text(design.get("background"), 1200) or "待补")
    lines.append("")

    lines.append("## 3. 功能规格")
    lines.append("")
    for index, module in enumerate(design.get("modules") or [], start=1):
        name = _text(module.get("name") or f"模块{index}", 40)
        lines.append(f"### 3.{index} {name}")
        serves = "、".join(_text(item, 40) for item in module.get("serves") or []) or "—"
        lines.append(f"- 承接需求：{serves}")
        lines.append(f"- 职责：{_text(module.get('duty') or '待补', 200)}")
        deps = "、".join(_text(item, 20) for item in module.get("deps") or []) or "无"
        lines.append(f"- 依赖：{deps}")
        features = [_text(item, 160) for item in module.get("features") or [] if _text(item, 160)]
        for item in features or ["待补"]:
            lines.append(f"- 功能点：{item}")
        interfaces = [_text(item, 200) for item in module.get("interfaces") or [] if _text(item, 200)]
        for item in interfaces or ["待补"]:
            lines.append(f"- 接口：{item}")
        data = "、".join(_text(item, 40) for item in module.get("data") or []) or "无"
        lines.append(f"- 数据：{data}")
        lines.append("")

    lines.append("## 4. 非功能需求")
    lines.append("")
    for item in design.get("nfr") or ["待补"]:
        lines.append(f"- {_text(item, 200)}")
    lines.append("")

    lines.append("## 5. 界面原型与交互说明")
    lines.append("")
    lines.append(_block_text(design.get("ui"), 1200) or "待补")
    lines.append("")

    lines.append("## 6. 技术实现方案")
    lines.append("")
    lines.append(f"- 运行形态：{_text(runtime.get('form') or '待定', 120)}")
    lines.append(f"- 技术栈：{_text(runtime.get('stack') or '待定', 200)}")
    lines.append(f"- 部署：{_text(runtime.get('deploy') or '待定', 160)}")
    lines.append(f"- 架构说明：{_text(runtime.get('arch') or '待补', 300)}")
    lines.append("")

    lines.append("## 7. 验收标准")
    lines.append("")
    lines.append("| 需求 | 验收方式 | 交付物 |")
    lines.append("| --- | --- | --- |")
    for row in design.get("acceptance_map") or []:
        lines.append("| {a} | {b} | {c} |".format(
            a=_text(row.get("requirement") or "—", 60),
            b=_text(row.get("criteria") or "—", 160),
            c=_text(row.get("deliverable") or "—", 80),
        ))
    lines.append("")

    lines.append("## 8. 数据模型（可选）")
    lines.append("")
    if design.get("models"):
        for model in design.get("models") or []:
            lines.append(f"### {_text(model.get('name') or '实体', 40)}")
            fields = "、".join(_text(item, 40) for item in model.get("fields") or []) or "待补"
            lines.append(f"- 字段：{fields}")
            lines.append("")
    else:
        lines.append("（可选：暂无数据模型）")
        lines.append("")

    rows = [row for row in (history or []) if isinstance(row, dict)]
    if not rows:
        rows = [{"version": version, "date": date, "owner": owner,
                 "note": _text(meta.get("note") or "初稿", 120)}]
    lines.append("## 9. 版本历史")
    lines.append("")
    lines.append("| 版本号 | 日期 | 负责人 | 说明 |")
    lines.append("| --- | --- | --- | --- |")
    for row in rows:
        lines.append("| {a} | {b} | {c} | {d} |".format(
            a=_text(row.get("version") or version, 20),
            b=_text(row.get("date") or date, 20),
            c=_text(row.get("owner") or owner, 40),
            d=_text(row.get("note") or "初稿", 120),
        ))
    lines.append("")

    lines.append("## 10. 附录")
    lines.append("")
    appendix = _block_text(design.get("appendix"), 1200)
    if appendix:
        lines.append(appendix)
    else:
        lines.append("### 10.1 术语表")
        lines.append("待补")
        lines.append("")
        lines.append("### 10.2 流程图")
        lines.append("待补")
        lines.append("")
        lines.append("### 10.3 参考文献")
        lines.append("待补")
    lines.append("")
    return "\n".join(lines)


def _profile_runtime(profile):
    if not isinstance(profile, dict) or profile.get("key") != "local-web":
        return None
    stack = profile.get("stack") or {}
    return {
        "form": "本机 Web 应用（单用户）",
        "stack": (f"{stack.get('python', 'Python 3.10+')} · {stack.get('framework', 'FastAPI')}"
                  f" + {stack.get('templating', 'Jinja2')} + {stack.get('interactivity', 'HTMX')}"
                  f" · {stack.get('database', 'SQLite')} + {stack.get('orm', 'SQLAlchemy')}"
                  f" + {stack.get('migrations', 'Alembic')}"),
        "deploy": "本地 Windows，一键启动脚本；首次启动联网安装依赖",
    }


def template(requirements_markdown: str, *, product: str = "",
             meta: Optional[Dict[str, Any]] = None,
             history: Optional[List[Dict[str, Any]]] = None,
             profile=None) -> str:
    """离线骨架：按需求规格机械推导一份施工图，接口与验收都标「草案」。

    它故意留白——技术栈、入参出参、验收判据都要人补。若这里直接编满，
    「施工图」就成了又一份自说自话的文档，评审等于没评。
    """
    spec = spec_parser.parse_spec(requirements_markdown)
    modules: List[Dict[str, Any]] = []
    for index, module in enumerate(spec.modules, start=1):
        reqs = [req for req in spec.requirements if req.module == module.name and req.kind == "functional"]
        slug = re.sub(r"[^0-9a-zA-Z\u4e00-\u9fa5]+", "-", module.name).strip("-").lower() or f"m{index}"
        modules.append({
            "id": f"M{index}",
            "name": module.name,
            "serves": [module.name],
            "duty": module.summary or "、".join(_text(req.text, 60) for req in reqs[:2]) or "待补",
            "deps": [],
            "features": [_text(req.text, 120) for req in reqs[:8]],
            "interfaces": [f"`GET /api/{slug}`（草案）入参：待补 出参：待补"],
            "data": [module.name],
        })
    acceptance = [{"requirement": module.name,
                   "criteria": _text(module.summary, 120) or "按需求规格该模块的验收条件逐条核对",
                   "deliverable": f"{module.name} 相关代码与自测"} for module in spec.modules]
    doc = spec.doc_sections or {}
    overview = spec.goal or "待补"
    background = doc.get("overall") or doc.get("purpose") or "待补"
    design = {
        "product": product or spec.product,
        "overview": overview,
        "background": _block_text(background, 600),
        "runtime": _profile_runtime(profile) or {"form": "待定", "stack": "待定", "deploy": "待定", "arch": "待补"},
        "modules": modules,
        "nfr": [_text(item, 200) for item in spec.constraints] or ["待补"],
        "ui": "待补",
        "models": [{"name": module.name, "fields": ["id", "待补"]} for module in spec.modules],
        "acceptance_map": acceptance,
        "appendix": "待补",
    }
    history = history or [{"version": "V1.0.0", "date": (meta or {}).get("date") or "未填写",
                           "owner": (meta or {}).get("owner") or "未填写",
                           "note": "离线骨架（未调用模型）"}]
    return render(design, product=product or spec.product, source="离线骨架（未调用模型）",
                  meta=meta, history=history)


DESIGN_SYSTEM = """你是架构师，负责把「需求规格」翻译成「设计规格（施工图）」。只输出 JSON 对象。

硬性约束：
1. 不得新增需求规格里没有的模块；模块必须能对上需求规格的功能模块名。
2. 每个模块必须给出对外接口，写清方法、路径、入参、出参；拿不准就写「草案」，不要编造不存在的业务。
3. 每个需求模块必须有一条任务级验收映射：需求 → 验收方式 → 交付物。
4. 技术栈与运行形态按项目实际需要给出，确实无法判断才写「待定」。
5. 文档按《产品设计规格书》模板组织：产品概述、需求背景、功能规格（模块+功能点+接口）、
   非功能需求、界面原型与交互说明、技术实现方案（运行形态/技术栈/部署/架构说明）、
   验收标准、数据模型（可选）、版本历史、附录（术语表/流程图/参考文献）。

字段：
{"overview":"产品概述（定位、核心价值、目标用户）",
 "background":"需求背景（要解决的问题、对应需求规格版本）",
 "runtime":{"form":"单体 Web 服务/前后端分离/命令行…","stack":"语言+框架+存储","deploy":"本地/容器/云","arch":"分层与关键流程"},
 "modules":[{"id":"M1","name":"模块名","serves":["对应需求规格里的模块名"],
   "duty":"一句话职责","deps":["M0"],"features":["功能点"],"interfaces":["`POST /api/x` 入参：… 出参：…"],
   "data":["实体名"]}],
 "nfr":["性能/安全/兼容性怎么落地"],
 "ui":"界面原型与交互说明（页面/关键流程；无界面写「不适用」并说明）",
 "acceptance_map":[{"requirement":"需求模块名","criteria":"怎么验才算过","deliverable":"交付物"}],
 "models":[{"name":"实体名","fields":["id","name"]}],
 "appendix":"术语表 / 流程图 / 参考文献"}"""


def _string_list(value: Any, limit: int = 8, width: int = 200) -> List[str]:
    if not isinstance(value, list):
        return []
    out: List[str] = []
    for item in value[:limit]:
        text = _text(item, width)
        if text:
            out.append(text)
    return out


def normalize(raw: Any, requirements_markdown: str, *, product: str = "") -> Dict[str, Any]:
    """校验模型输出。结构不对就丢字段，不替模型补编内容。"""
    data = raw if isinstance(raw, dict) else {}
    runtime_raw = data.get("runtime") if isinstance(data.get("runtime"), dict) else {}
    modules: List[Dict[str, Any]] = []
    for index, item in enumerate(data.get("modules") or []):
        if not isinstance(item, dict):
            continue
        name = _text(item.get("name"), 40)
        if not name:
            continue
        modules.append({
            "id": _text(item.get("id"), 8) or f"M{index + 1}",
            "name": name,
            "serves": _string_list(item.get("serves"), 6, 40),
            "duty": _text(item.get("duty"), 200),
            "deps": _string_list(item.get("deps"), 8, 20),
            "features": _string_list(item.get("features"), 12, 160),
            "interfaces": _string_list(item.get("interfaces"), 8, 240),
            "data": _string_list(item.get("data"), 8, 40),
        })
    models: List[Dict[str, Any]] = []
    for item in data.get("models") or []:
        if not isinstance(item, dict) or not _text(item.get("name"), 40):
            continue
        models.append({"name": _text(item.get("name"), 40),
                       "fields": _string_list(item.get("fields"), 20, 40)})
    acceptance: List[Dict[str, str]] = []
    for item in data.get("acceptance_map") or []:
        if not isinstance(item, dict):
            continue
        row = {"requirement": _text(item.get("requirement"), 60),
               "criteria": _text(item.get("criteria"), 200),
               "deliverable": _text(item.get("deliverable"), 80)}
        if row["requirement"]:
            acceptance.append(row)
    return {
        "product": _text(data.get("product"), 60) or product,
        "overview": _block_text(data.get("overview"), 1200),
        "background": _block_text(data.get("background"), 1200),
        "runtime": {"form": _text(runtime_raw.get("form"), 120),
                    "stack": _text(runtime_raw.get("stack"), 200),
                    "deploy": _text(runtime_raw.get("deploy"), 160),
                    "arch": _text(runtime_raw.get("arch"), 300)},
        "modules": modules,
        "nfr": _string_list(data.get("nfr"), 10, 200),
        "ui": _block_text(data.get("ui"), 1200),
        "models": models,
        "acceptance_map": acceptance,
        "appendix": _block_text(data.get("appendix"), 1200),
    }


def generate(client: Any, requirements_markdown: str, *, product: str = "",
             source: str = "", meta: Optional[Dict[str, Any]] = None,
             history: Optional[List[Dict[str, Any]]] = None,
             profile=None) -> Dict[str, Any]:
    """模型生成施工图。失败不抛给主流程——调用方拿到 error 后可以退回骨架。"""
    if client is None:
        return {"ok": False, "error": "未配置模型", "markdown": "", "design": {}}
    try:
        payload = {
            "product": product,
            "requirements_spec": requirements_markdown,
        }
        if isinstance(profile, dict) and profile.get("key") == "local-web":
            payload["delivery_profile"] = {
                "key": profile.get("key"),
                "stack": profile.get("stack") or {},
                "constraints": profile.get("constraints") or [],
                "instruction": "这是本地成品模式：必须采用给定技术栈，不能写“待定”或改用其他框架/数据库。",
            }
        raw = client.chat_json(DESIGN_SYSTEM, json.dumps(payload, ensure_ascii=False))
    except Exception as exc:  # noqa: BLE001 - 生成失败由调用方降级，不在这里断链
        return {"ok": False, "error": _text(exc, 200), "markdown": "", "design": {}}
    design = normalize(raw, requirements_markdown, product=product)
    if _profile_runtime(profile) is not None:
        design["runtime"] = _profile_runtime(profile)
    if not design["modules"]:
        return {"ok": False, "error": "模型没有给出任何设计模块", "markdown": "", "design": design}
    markdown = render(design, product=design["product"] or product, source=source or "模型生成",
                      meta=meta, history=history)
    return {"ok": True, "error": "", "markdown": markdown, "design": design}


def review(requirements_markdown: str, design_markdown: str, *, skeleton: bool = False) -> Dict[str, Any]:
    """评审入口：解析 + 判据 + 模板章节检查，返回可直接展示给评审人的报告。

    skeleton=True 表示这份文档是离线骨架（机械推导、故意留白）。骨架没填的章节
    不能算「模板缺章」——那是两种问题：一个是文档结构错了，一个是还没开始写。
    """
    design = parse(design_markdown)
    report = audit(design, requirements_markdown)
    structure = doc_templates.design_structure(design_markdown)
    report["template"] = structure
    blank = list(dict.fromkeys(list(structure["missing"]) + list(structure["empty"])))
    if blank and skeleton:
        report["warnings"].append({
            "code": "skeleton_incomplete",
            "detail": "离线骨架尚未填写，需人工补齐：" + "、".join(blank),
        })
    elif blank:
        report["warnings"].append({
            "code": "template_missing",
            "detail": "设计规格书缺少或留空了模板章节：" + "、".join(blank),
        })
    report["design"] = design
    return report


def effective_phase(record: Dict[str, Any], requirements_markdown: str) -> Dict[str, Any]:
    """按当前需求正文重算施工图状态。

    「需求改了要作废」原先只挂在编辑需求规格那一条写入路径上；补待定答复、
    重新生成等其他入口漏掉时，页面会显示「已通过」而编排门禁却按指纹拦人。
    把判定挪到读路径：指纹对不上就是 stale，不依赖谁记得调作废接口。
    """
    record = record if isinstance(record, dict) else {}
    reason = "需求规格已修改，旧施工图作废，请重新生成并通过评审"
    if record.get("stale") or str(record.get("phase") or "") == "stale":
        return {"phase": "stale", "stale": True,
                "reason": str(record.get("stale_reason") or reason)}
    text = str(requirements_markdown or "")
    recorded = str(record.get("requirements_digest") or "")
    if text.strip() and recorded and digest(text) != recorded:
        return {"phase": "stale", "stale": True, "reason": reason}
    return {"phase": str(record.get("phase") or ""), "stale": False, "reason": ""}


def digest(markdown: str) -> str:
    """需求规格的内容指纹：需求改了一个字，施工图就该作废重评。"""
    import hashlib
    return hashlib.sha256(str(markdown or "").encode("utf-8")).hexdigest()[:32]
