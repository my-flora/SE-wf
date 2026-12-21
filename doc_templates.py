"""两份交付文档的统一模板：需求规格说明书 / 产品设计规格书。

以前「模板」只是各处的口头约定：工作流提示词里写一句章节名，离线兜底自己拼一份，
人工编辑后的重渲染又是一种写法，导出的还是另一份结构。同一份规格换个出口就换个长相，
评审也无从按模板检查「少没少章节」。

这里把模板收成唯一来源，下面五处都读它：
- 生成提示词（requirements_workflow._draft / design_spec.DESIGN_SYSTEM）；
- 离线兜底（requirements_workflow._draft 的快速模板 / design_spec.template）；
- Markdown 渲染（spec_edit.render_markdown / design_spec.render）；
- 评审门禁（requirements_workflow._review_issues 的模板章节检查 / design_spec.review）；
- 界面上的空白模板下载（/api/doc-template）。

只做文本与结构判定，不碰模型、不碰磁盘。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Sequence, Tuple

import acceptance_items

REQ_DOC_TITLE = "需求规格说明书"
DESIGN_DOC_TITLE = "产品设计规格书"

PLACEHOLDER = "（待补充）"

# 模板与确定性门禁的版本：改章节结构或检查项时手动 +1。
# 批准时把这两个数写进记录（rules_stamp），以后规则升级被问到「为什么当时放行了」有据可查；
# 只留痕，不参与任何判定。
TEMPLATE_VERSIONS = {"requirements": 1, "design": 1}
GATE_VERSION = 1


def rules_stamp(kind: str) -> Dict[str, str]:
    """批准时记下的规则版本。kind 为 requirements（需求规格）或 design（施工图）。"""
    label = "需求规格模板" if kind == "requirements" else "设计规格模板"
    return {"template": f"{label} v{TEMPLATE_VERSIONS.get(kind, 1)}",
            "gate": f"门禁清单 v{GATE_VERSION}"}

# 需求规格说明书：用户给定的目录（推荐结构）——
# 引言 / 总体描述 / 功能需求 / 非功能需求 / 接口需求 / 数据需求 / 其他需求 / 验收标准 / 附录
REQ_CHAPTERS: Tuple[str, ...] = (
    "引言",
    "总体描述",
    "功能需求",
    "非功能需求",
    "接口需求",
    "数据需求",
    "其他需求",
    "验收标准",
    "附录",
)

# 产品设计规格书：用户给定的目录——
# 1 产品概述 2 需求背景 3 功能规格 4 非功能需求 5 界面原型与交互说明
# 6 技术实现方案 7 验收标准 8 数据模型（可选） 9 版本历史 10 附录
DESIGN_CHAPTERS: Tuple[str, ...] = (
    "产品概述",
    "需求背景",
    "功能规格",
    "非功能需求",
    "界面原型与交互说明",
    "技术实现方案",
    "验收标准",
    "数据模型（可选）",
    "版本历史",
    "附录",
)
# 数据模型标注了「可选」，不计入必填章节
DESIGN_REQUIRED: Tuple[str, ...] = tuple(n for n in DESIGN_CHAPTERS if n != "数据模型（可选）")

_NUMBER_PREFIX = re.compile(r"^\d+(?:\.\d+)*[\.、．]?\s+")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*$")
_PLACEHOLDER_RE = re.compile(
    r"^[（(]\s*(待补充|待填写|未填写|请补充|请填写|待定|暂无|待补|tbd|todo)", re.I
)


def is_placeholder(line: str) -> bool:
    """只匹配留白标记，不把含有待确认说明的真实需求删掉。"""
    s = re.sub(r"^\s*(?:[-*+]|\d+[.)、])\s+", "", line.strip())
    s = re.sub(r"^(?:[\[（(]\s*P[012]\s*[\]）)]|P[012][:：])\s*", "", s)
    s = re.sub(r"^R-\d{3,}\s+", "", s).split("｜原话")[0].split("|原话")[0].strip(" *_。.!！…")
    return bool(_PLACEHOLDER_RE.match(s) or re.fullmatch(
        r"[（(]?(待补充|待填写|未填写|请补充|请填写|待定|暂无|待补|暂未填写功能需求|请在这里填写.*|TBD|TODO|具体内容后续确定)[）)]?(?:[：:].*)?", s, re.I))


def strip_numbering(title: str) -> str:
    """「3.1 模块A」→「模块A」，「1 引言」→「引言」，「1. 产品概述」→「产品概述」。"""
    return _NUMBER_PREFIX.sub("", str(title or "").strip()).strip()


def heading_chapters(markdown: str, level: int = 2) -> List[Tuple[str, str]]:
    """按指定级别的标题切章：返回 [(去掉编号的标题, 正文文本)]。

    正文包含本章内的子标题行（`###` / `####`），方便判断章节是否有实质内容。
    比 `level` 更浅的标题（比如一级标题）会结束当前章。
    """
    out: List[Tuple[str, List[str]]] = []
    cur: List[str] | None = None
    for raw in str(markdown or "").splitlines():
        m = _HEADING_RE.match(raw)
        if m:
            lv = len(m.group(1))
            if lv <= level:
                if lv == level:
                    cur = []
                    out.append((strip_numbering(m.group(2)), cur))
                else:
                    cur = None
                continue
        if cur is not None:
            cur.append(raw)
    return [(title, "\n".join(lines)) for title, lines in out]


def _meaningful_lines(body: str) -> List[str]:
    """章节正文里真正算数内容（剥掉子标题、占位语、表格分隔行、空行）。"""
    out: List[str] = []
    for raw in str(body or "").splitlines():
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        s = re.sub(r"^[-*+]\s+", "", s).strip()
        if not s or is_placeholder(s):
            continue
        if re.fullmatch(r"\|?[\s:|-]+\|?", s) and "-" in s:
            continue
        out.append(s)
    return out


def _subsections(body: str) -> List[Tuple[str, str]]:
    """章内 `###` 子章节：返回 [(去编号子标题, 正文)]。没有子标题就返回空列表。"""
    out: List[Tuple[str, List[str]]] = []
    cur: List[str] | None = None
    for raw in str(body or "").splitlines():
        m = re.match(r"^###\s+(.+?)\s*$", raw)
        if m:
            cur = []
            out.append((strip_numbering(m.group(1)), cur))
            continue
        if cur is not None:
            cur.append(raw)
    return [(title, "\n".join(lines)) for title, lines in out]


def requirements_structure(markdown: str) -> Dict[str, Any]:
    """需求规格说明书的模板结构检查。

    - 章级：REQ_CHAPTERS 九章缺一章、或某章正文只剩占位语，都算不合格；
    - 子章节：章内出现 `### 1.1 目的` 这类子标题时，每个子章节也必须有实质内容
      （只在子标题存在时检查：手写稿若整段写在章标题下，不强制拆子标题）。
    uses_template 判断这份文档是否按新模板写的（老格式：任务目标/功能模块/…）——
    老存档不强制新模板，避免旧会话一编辑就被「缺 引言」卡死。
    """
    text = str(markdown or "")
    secs = dict(heading_chapters(text, 2))
    missing: List[str] = []
    empty: List[str] = []
    empty_subs: List[str] = []
    for title in REQ_CHAPTERS:
        if title not in secs:
            missing.append(title)
            continue
        body = secs[title]
        if not _meaningful_lines(body):
            empty.append(title)
            continue
        # 第 8 章光有表格表头不算写了验收：必须有数据行，否则「覆盖 0 条验收」却过结构检查。
        if title == "验收标准" and not acceptance_items.parse("## 8 验收标准\n" + body)["items"]:
            empty.append(title)
            continue
        for sub_title, sub_body in _subsections(body):
            if not _meaningful_lines(sub_body):
                empty_subs.append(f"{title} · {sub_title}")
    uses = bool(re.search(r"^#\s*(?:需求规格说明书|需求规格)", text, re.M)) or any(
        name in secs for name in ("引言", "总体描述", "接口需求", "数据需求", "其他需求")
    )
    return {"uses_template": uses, "missing": missing, "empty": empty,
            "empty_subs": empty_subs,
            "ok": not missing and not empty and not empty_subs,
            "chapters": [t for t, _ in heading_chapters(text, 2)]}


def design_structure(markdown: str) -> Dict[str, Any]:
    """产品设计规格书的模板结构检查（数据模型可选，不计入必填）。"""
    text = str(markdown or "")
    titles = [t for t, _ in heading_chapters(text, 2)]

    def find(name: str) -> str:
        for title in titles:
            if title == name or title.startswith(name) or name.startswith(title):
                return title
        return ""

    secs = dict(heading_chapters(text, 2))
    missing: List[str] = []
    empty: List[str] = []
    for name in DESIGN_REQUIRED:
        title = find(name)
        if not title:
            missing.append(name)
        elif not _meaningful_lines(secs.get(title, "")):
            empty.append(name)
    uses = bool(re.search(r"^#\s*(?:产品设计规格书|设计规格|施工图)", text, re.M)) or any(
        find(name) for name in ("产品概述", "需求背景", "界面原型与交互说明", "版本历史")
    )
    return {"uses_template": uses, "missing": missing, "empty": empty,
            "ok": not missing and not empty, "chapters": titles}


# ---------------------------------------------------------------- 提示词用的模板说明

REQUIREMENTS_PROMPT = """输出必须严格按下面的「需求规格说明书」模板（Markdown；标题文字、编号与顺序原样保留，一章不少）：
# 需求规格说明书 · <产品名>
## 1 引言
### 1.1 目的
### 1.2 范围
### 1.3 术语与缩写
## 2 总体描述
### 2.1 产品目标
### 2.2 目标用户与场景
### 2.3 假设与依赖
## 3 功能需求
### 3.1 <模块名>
- [P0] 需求正文｜原话：用户原话
## 4 非功能需求
- [P1] 可验证的非功能指标（性能/安全/可用性/可维护性/兼容性）
## 5 接口需求
- [P1] 外部系统接口、协议、数据交换要求
## 6 数据需求
- [P1] 数据实体、字段、保存期限、精度要求
## 7 其他需求
### 7.1 约束
- 技术/业务/合规约束
### 7.2 其他
- [P2] 其他补充需求
## 8 验收标准
| 编号 | 前置条件 | 动作 | 期望结果 | 验证方式 | 优先级 |
| --- | --- | --- | --- | --- | --- |
| AC-1 | 起点状态（可空） | 谁做了什么操作 | 外部能观察到的结果 | 接口/界面/数据库 | P0 |
## 9 附录
### 9.1 待确认问题
### 9.2 需求来源与原话
每一章都必须有实质内容，禁止写「（待补充）」「待填写」这类占位语：
- **第 8 章必须是表格**（列不可删）：一行一条验收，编号 `AC-N` 不重复；`动作` 写「谁做什么」，`期望结果` 写外部能观察到的状态/字段值/金额/消息，不写「功能正常」「体验良好」这类无法判定的描述；第 3 章每个功能模块至少要有一条验收覆盖。
- 讨论没谈到的章节由你按产品类型给出可施工的基线（例如非功能需求给响应时间/容量/权限/数据安全的具体口径，接口与数据需求写清实体、字段、存储与外部依赖），拿不准的标「默认约定，待确认」并同步写进 9.1。
- 确实不涉及的章节（例如没有外部系统对接）也要写明「本期不涉及：理由」，不能留空章。"""

# 离线/无模型兜底时，用户没提到的「非功能 / 接口 / 数据 / 其他」四章用显式的不涉及说明补齐，
# 而不是留「（待补充）」——它们只是一句范围声明，解析器不会把它当成需求条目。
KIND_NOTE_TEXTS: Dict[str, str] = {
    "non_functional": "本期不涉及额外非功能指标：用户输入未提出，按第 8 章验收标准核对（待确认）。",
    "interface": "本期不涉及外部接口需求：用户输入未提出外部系统对接（待确认）。",
    "data": "本期不涉及额外数据需求：数据范围以第 3 章功能需求中的数据操作为准（待确认）。",
    "constraints": "本期不涉及额外约束：以第 3 章功能需求列表为范围边界（待确认）。",
    "other": "本期不涉及其他需求：用户输入未提出额外要求（待确认）。",
}


def offline_doc_sections(product: str = "", goal: str = "", features: Sequence[str] = (),
                         constraints: Sequence[str] = ()) -> Dict[str, str]:
    """无模型兜底：只用用户已经写过的内容，把说明性章节补成可读陈述。

    只陈述能从输入直接核对的事实（范围由功能与约束列出），不确定的地方显式写
    「待确认」，既不留「（待补充）」空章，也不替用户编出未提过的功能。
    """
    name = str(product or "").strip() or "未命名产品"
    feats = [str(f).strip() for f in (features or []) if str(f).strip()]
    cons = [str(c).strip() for c in (constraints or []) if str(c).strip()]
    scope = (f"本期交付：{'、'.join(feats[:8])}。" if feats else "本期范围以第 3 章功能需求为准。")
    scope += ("范围边界与不做事项见 7.1 约束。" if cons else "用户未提出额外范围约束（待确认）。")
    return {
        "purpose": f"明确「{name}」要解决的问题与可验收的需求边界，供研发、测试与验收共同对照。",
        "scope": scope,
        "terms": "本期无特殊术语与缩写；文中术语按通用软件工程含义理解。",
        "users": "以 2.1 产品目标中描述的使用对象为准（待确认）",
        "assumptions": "假设：需求条目均来自用户输入，未答复事项以第 9.1 节待确认问题为准；依赖：无外部系统依赖（待确认）。",
    }

DESIGN_PROMPT = """设计规格书按下面的「产品设计规格书」模板组织（生成内容会由系统按模板渲染，标题编号与顺序固定）：
# 产品设计规格书 · <产品名>
版本号：V1.0.0 ／ 负责人：xxx ／ 日期：YYYY-MM-DD
## 1. 产品概述
## 2. 需求背景
## 3. 功能规格
### 3.1 模块A（承接需求 / 职责 / 依赖 / 功能点 / 接口 / 数据）
## 4. 非功能需求
## 5. 界面原型与交互说明
## 6. 技术实现方案（运行形态 / 技术栈 / 部署 / 架构说明）
## 7. 验收标准（需求 → 验收方式 → 交付物）
## 8. 数据模型（可选）
## 9. 版本历史
## 10. 附录（术语表 / 流程图 / 参考文献）"""


# ---------------------------------------------------------------- 空白模板（界面下载用）

def requirements_blank(product: str = "〈产品名〉") -> str:
    """空白需求规格说明书模板：按用户给的目录逐章留出填写位与写法示例。"""
    name = str(product or "〈产品名〉").strip() or "〈产品名〉"
    return f"""# 需求规格说明书 · {name}

> 填写说明：按 1–9 章逐章填写，没有内容的章节写「本期不涉及」并说明理由，不要留空章。
> 第 3 章每条需求一行：`- [P0] 需求正文｜原话：用户原话`（原话可省略）；`### 3.x` 是功能模块名。
> 第 8 章填表格：一行一条验收，列不要删；「期望结果」必须是外部能观察到的状态、字段值、金额或消息。

## 1 引言

### 1.1 目的
{PLACEHOLDER}：这份需求规格要解决什么问题、给谁看。

### 1.2 范围
{PLACEHOLDER}：本期做什么、明确不做什么。

### 1.3 术语与缩写
{PLACEHOLDER}：关键术语、缩写及其含义。

## 2 总体描述

### 2.1 产品目标
{PLACEHOLDER}：一句话产品目标，尽量带可度量的指标。

### 2.2 目标用户与场景
{PLACEHOLDER}：目标用户画像与典型使用场景。

### 2.3 假设与依赖
{PLACEHOLDER}：前提假设与外部依赖。

## 3 功能需求

### 3.1 模块名
- [P0] 需求正文（可独立验收）｜原话：用户当时怎么说

## 4 非功能需求
- [P1] 性能 / 安全 / 可用性 / 可维护性 / 兼容性等可验证指标

## 5 接口需求
- [P1] 外部系统接口、协议、数据交换要求（没有就写「本期无外部接口需求」）

## 6 数据需求
- [P1] 数据实体、字段、保存期限、精度要求

## 7 其他需求

### 7.1 约束
- 技术约束 / 业务约束 / 合规约束

### 7.2 其他
- [P2] 其他补充需求

## 8 验收标准

> 一行一条验收，表格列不要删。`动作` 写「谁做什么」，`期望结果` 写外部能观察到的状态/字段值/金额/消息。

| 编号 | 前置条件 | 动作 | 期望结果 | 验证方式 | 优先级 |
| --- | --- | --- | --- | --- | --- |
| AC-1 | （待填写）起点状态，可空 | （待填写）谁做了什么 | （待填写）外部可观察的结果 | 接口 / 界面 / 数据库 | P0 |

## 9 附录

### 9.1 待确认问题
- {PLACEHOLDER}：尚未确认的事项

### 9.2 需求来源与原话
- R-001：对应的用户原话
"""


def design_blank(product: str = "〈产品名〉", owner: str = "〈负责人〉", date: str = "YYYY-MM-DD") -> str:
    """空白产品设计规格书模板：按用户给的章节与头部信息留出填写位。"""
    name = str(product or "〈产品名〉").strip() or "〈产品名〉"
    return f"""# 产品设计规格书 · {name}

版本号：V1.0.0
负责人：{owner or "〈负责人〉"}
日期：{date or "YYYY-MM-DD"}

## 1. 产品概述
{PLACEHOLDER}：产品定位、核心价值、目标用户。

## 2. 需求背景
{PLACEHOLDER}：业务背景、要解决的问题，以及对应的需求规格版本。

## 3. 功能规格

### 3.1 模块A
- 承接需求：需求规格第 3 章里的模块名
- 职责：一句话说明这个模块负责什么
- 依赖：无
- 功能点：该模块要交付的功能点
- 接口：`POST /api/xxx` 入参：… 出参：…
- 数据：涉及的实体

## 4. 非功能需求
- 性能 / 安全 / 可靠性等需求在实现上如何落地（每行一条，可写「见需求规格第 4 章」）

## 5. 界面原型与交互说明
{PLACEHOLDER}：页面结构、关键交互流程、原型图链接或说明。

## 6. 技术实现方案
- 运行形态：单体 Web 服务 / 前后端分离 / 命令行 …
- 技术栈：语言 + 框架 + 存储
- 部署：本地 / 容器 / 云
- 架构说明：分层、关键流程、与其它模块的协作方式

## 7. 验收标准
| 需求 | 验收方式 | 交付物 |
| --- | --- | --- |
| 模块A | 怎么验才算过 | 交付物 |

## 8. 数据模型（可选）
### 实体名
- 字段：id、name

## 9. 版本历史
| 版本号 | 日期 | 负责人 | 说明 |
| --- | --- | --- | --- |
| V1.0.0 | YYYY-MM-DD | 〈负责人〉 | 初稿 |

## 10. 附录

### 10.1 术语表
{PLACEHOLDER}：术语及解释。

### 10.2 流程图
{PLACEHOLDER}：关键流程或 Mermaid 图。

### 10.3 参考文献
{PLACEHOLDER}：需求规格文档、外部资料链接。
"""


def blank_template(kind: str, **kwargs: Any) -> Dict[str, str]:
    """按类型给出空白模板与建议文件名。"""
    key = str(kind or "").strip().lower()
    if key in ("requirements", "requirement", "spec", "需求规格"):
        markdown = requirements_blank(kwargs.get("product") or "〈产品名〉")
        return {"kind": "requirements", "filename": "需求规格说明书模板.md", "markdown": markdown}
    if key in ("design", "设计规格", "设计"):
        markdown = design_blank(
            kwargs.get("product") or "〈产品名〉",
            owner=kwargs.get("owner") or "〈负责人〉",
            date=kwargs.get("date") or "YYYY-MM-DD",
        )
        return {"kind": "design", "filename": "产品设计规格书模板.md", "markdown": markdown}
    raise ValueError("模板类型只能是 requirements 或 design")
