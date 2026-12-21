"""决策点账本：把「多角色讨论」从收集意见改成结算分歧。

对标 am-workflow 的 discussion 协议，只搬三件事，因为它们才是"讨论能收敛"的原因：

1. 讨论的对象是**决策点**（D1…Dn），不是整篇文档。整篇文档没法被表决——
   "这份规格行不行"永远有人既同意一部分又反对另一部分，最后只能输出平均意见。
2. 表态是**五级**（支持 / 有保留支持 / 弃权 / 需更多信息 / 反对），不是同意/反对。
   关键在第四级：把"信息不足"从"有分歧"里拆出来。两者都闭不了，但处理方式不同——
   分歧要吵，缺口要去问。混在一起算票，就会出现"四个人都不确定"被判成"四个人不同意"。
3. 闭合由**确定性代码**算，不看模型怎么说自己收敛了。模型只负责表态，
   算不算一致是程序的事。这是 propose 与 decide 的分离。

本模块不调模型、不读文件、不依赖项目其它模块，纯函数好测。
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Sequence

# 五级表态。数值即严重度，越大越接近否决。
LEVEL_SUPPORT = 1      # 支持
LEVEL_RESERVED = 2     # 有保留支持（写明顾虑）
LEVEL_ABSTAIN = 3      # 弃权（写明原因）
LEVEL_NEED_INFO = 4    # 需更多信息（写明缺什么）
LEVEL_OPPOSE = 5       # 反对（写理由和替代建议）

STANCE_LEVELS: Dict[int, str] = {
    LEVEL_SUPPORT: "支持",
    LEVEL_RESERVED: "有保留支持",
    LEVEL_ABSTAIN: "弃权",
    LEVEL_NEED_INFO: "需更多信息",
    LEVEL_OPPOSE: "反对",
}

# 闭合规则。语义必须写死，否则"达成一致"会变成一句各说各话的形容词。
CLOSURE_RULES: Dict[str, str] = {
    "no_objection": "无反对即可：没有人反对、也没有人需要更多信息就算了结；弃权不阻塞。",
    "unanimous": "全体一致：所有参会者都表态「支持」或「有保留支持」才算了结。",
    "facilitator_rules": "主持人裁决：交锋达到规定次数后仍未一致的决策点，由主持人裁决并写明理由。",
}
DEFAULT_RULE = "no_objection"

# 交锋类型。照搬 am-workflow 的语义：光有"我不同意"不算交锋，
# 必须说清是主张、质疑、回应、追问还是答复，否则一轮下来只是复述立场。
EXCHANGE_KINDS: Dict[str, str] = {
    "claim": "主张",
    "challenge": "质疑",
    "respond": "回应",
    "question": "追问",
    "answer": "答复",
}

# 多轮上限。每一轮 = 交锋 1 次调用 + 重新表态 N 次调用，代价不低；
# 靠 round_plan 的停止条件提前退出，而不是靠调大上限把问题吵完。
MAX_DEBATE_ROUNDS = 2
# 放宽的硬上限。没有它，「再吵一轮」会变成一个永远能点、点了却没用的按钮：
# 上限封顶后游标照样往前走，round_plan 立刻以「轮次用尽」再停一次，
# 于是同一个提问无限重复，状态一步都不动。到顶就不再提供这个选项（见 escalation_options）。
MAX_DEBATE_ROUNDS_CAP = 4
# 每个决策点至少交锋几条，才认为"问过了"。达不到就一直空转，达不到就永远转不了待定。
EXCHANGES_PER_POINT = 2

# 议题膨胀是讨论不收敛的主因：点一多，每个点只能被草草表决。
# 只允许第 1 轮补充新点，每人最多两个，账本总数封顶。
NEW_POINTS_PER_ROUND = 2
MAX_POINTS = 12

# 点状态
STATUS_OPEN = "open"
STATUS_AGREED = "agreed"
STATUS_DEFERRED = "deferred"
# 吵不出结果时由人工选出来的两种归宿。它们都算"不再占用轮次"，
# 但都不算"达成一致"——所以必须单独成状态，不能并进 agreed。
STATUS_DISSENT = "dissent"   # 带着分歧整合
STATUS_RULED = "ruled"       # 主持人裁决
# 信息缺口被用户补上了。它既不能算 open（否则永远挂在"未了结"里，
# 而它欠的那件事已经有人答了），也不能并进 agreed（专家并没有改口）。
STATUS_ANSWERED = "answered"

_OPEN_STATUSES = (STATUS_OPEN,)

STATUS_LABELS: Dict[str, str] = {
    STATUS_AGREED: "已了结",
    STATUS_DEFERRED: "待定（信息缺口）",
    STATUS_ANSWERED: "缺口已补",
    STATUS_DISSENT: "已了结（带分歧）",
    STATUS_RULED: "已裁决",
    STATUS_OPEN: "未了结",
}

# 多轮吵完之后的三选一。这是 am-workflow 里最容易被忽略、却最关键的一步：
# 讨论的结局不该只有"收敛"和"卡住"两种，还得有"承认分歧但继续往下走"。
# 三个选项都必须能落成账本里的确定状态，否则选了等于没选。
ESCALATION_OPTIONS: List[Dict[str, str]] = [
    {
        "key": "merge_with_dissent",
        "label": "带着分歧整合",
        "effect": "未了结的点按多数意见落进方案，反对意见原样写进分歧记录，不假装一致。",
        "requires": "dissent",
        "requires_text": "必填：这些点为什么统一不了、反对方的原话是什么",
    },
    {
        "key": "continue_debate",
        "label": "放宽预算再吵一轮",
        "effect": "同一批决策点、同一份议程，把轮次上限和每个点的交锋预算各放宽一档再跑一遍；"
                  "账本不动，D1..Dn 编号不变。只治「话没说完被预算掐断」，"
                  "治不了「点本身拆错了」——那种情况只能靠整合或裁决收口。",
        "requires": "",
        "requires_text": "",
    },
    {
        "key": "facilitator_rules",
        "label": "授权主持人裁决",
        "effect": "由主持人直接定这些点的取舍，判定结果与依据进账本，被否决的一方保留异议。",
        "requires": "dissent",
        "requires_text": "必填：裁决依据（为什么这样定）",
    },
]
ESCALATION_DEFAULT = "merge_with_dissent"

# 改名之后仍要认旧说法：旧会话存档、旧前端、以及用户照抄历史记录里的词，
# 用的都是「追加一轮讨论」。认不出来就会被当成自由文本，悄悄落成默认的「整合」——
# 用户明确点了「再吵一轮」，账本却记成「同意带分歧往下走」，这是最坏的一种错。
ESCALATION_LABEL_ALIASES: Dict[str, str] = {"追加一轮讨论": "continue_debate"}


def escalation_options(
    *, allow_continue: bool = True, max_rounds: int = MAX_DEBATE_ROUNDS
) -> List[Dict[str, str]]:
    """当前真正可选的处理方式。

    「放宽预算再吵一轮」只在真能放宽的时候出现，两种情况下它不成立：
    轮次已经顶到 MAX_DEBATE_ROUNDS_CAP，或者调用方根本没有轮次游标
    （想法草稿那种一次跑完的讨论，选它等于要求「重新开一局」）。
    留在面板上的按钮必须点得动，否则比不提供更糟。
    """
    if allow_continue and max_rounds < MAX_DEBATE_ROUNDS_CAP:
        return [dict(item) for item in ESCALATION_OPTIONS]
    return [dict(item) for item in ESCALATION_OPTIONS if item["key"] != "continue_debate"]

# 标题归一：忽略标点、空白与大小写，用来识别"换一种写法的同一个决策点"。
_TITLE_NOISE = re.compile(r"[\s　，。、；：！？（）()【】\[\]「」『』“”‘’\"'`,.;:!?/\\|_\-—]+")


def _text(value: Any, limit: int = 200) -> str:
    """单行化：把换行压成空格，避免一条文本被拆成两行后错位。"""
    raw = str(value if value is not None else "")
    return re.sub(r"\s+", " ", raw).strip()[:limit]


def normalize_level(value: Any) -> Optional[int]:
    """把模型给的各种写法收敛到 1–5；认不出来返回 None（= 未表态）。

    认不出来就返回 None，而不是默认成"支持"：宁可判"还有人没表态"，
    也不能把一个乱码当赞成票——这正是假共识最常见的来路。
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value in STANCE_LEVELS else None
    raw = _text(value, 20)
    if not raw:
        return None
    if raw.isdigit():
        number = int(raw)
        return number if number in STANCE_LEVELS else None
    for level, label in STANCE_LEVELS.items():
        if raw == label:
            return level
    # 常见同义词：模型不一定照抄词表
    alias = {
        "同意": LEVEL_SUPPORT, "赞成": LEVEL_SUPPORT, "pass": LEVEL_SUPPORT,
        "有保留": LEVEL_RESERVED, "保留": LEVEL_RESERVED, "条件支持": LEVEL_RESERVED,
        "弃权": LEVEL_ABSTAIN, "abstain": LEVEL_ABSTAIN, "不表态": LEVEL_ABSTAIN,
        "需要更多信息": LEVEL_NEED_INFO, "信息不足": LEVEL_NEED_INFO, "need_info": LEVEL_NEED_INFO,
        "反对": LEVEL_OPPOSE, "block": LEVEL_OPPOSE, "reject": LEVEL_OPPOSE,
    }
    for key, level in alias.items():
        if key in raw.lower():
            return level
    return None


def title_key(title: Any) -> str:
    """标题归一，用于去重同一个决策点。"""
    return _TITLE_NOISE.sub("", str(title or "")).casefold()


def normalize_point(raw: Any, index: int) -> Optional[Dict[str, Any]]:
    """把一条决策点收敛成 {index, title, question, options, raised_by, status}。

    缺标题的点直接丢掉：没有标题的点没法被表决，也没法在方案里被引用。
    """
    if isinstance(raw, str):
        title = _text(raw, 80)
        if not title:
            return None
        return {
            "index": f"D{index}", "title": title, "question": title,
            "options": [], "raised_by": "", "status": STATUS_OPEN,
        }
    if not isinstance(raw, dict):
        return None
    title = _text(raw.get("title") or raw.get("name") or raw.get("question"), 80)
    if not title:
        return None
    options = raw.get("options")
    if not isinstance(options, list):
        options = []
    return {
        "index": f"D{index}",
        "title": title,
        "question": _text(raw.get("question") or title, 200),
        "options": [_text(item, 60) for item in options[:4] if _text(item, 60)],
        "raised_by": _text(raw.get("raised_by") or raw.get("from"), 20),
        "status": STATUS_OPEN,
    }


def merge_points(
    raw_points: Any,
    *,
    existing: Optional[Sequence[Dict[str, Any]]] = None,
    round_no: int = 1,
) -> List[Dict[str, Any]]:
    """把本轮提出的决策点并入账本：按标题归一去重，非首轮不再新增，总数封顶。

    返回合并后的完整账本。`existing` 里的点原样保留（含已有状态与表态）。
    """
    ledger: List[Dict[str, Any]] = [dict(point) for point in (existing or [])]
    seen = {title_key(point.get("title")) for point in ledger}

    if not isinstance(raw_points, list):
        return ledger

    added = 0
    for raw in raw_points:
        if round_no > 1:
            break                      # 只允许首轮补点，防止讨论越吵越长
        if len(ledger) >= MAX_POINTS:
            break
        if added >= NEW_POINTS_PER_ROUND:
            break
        point = normalize_point(raw, len(ledger) + 1)
        if point is None:
            continue
        key = title_key(point["title"])
        if key in seen:
            continue                   # 同义标题不重复建点
        seen.add(key)
        ledger.append(point)
        added += 1
    return ledger


def apply_stances(
    ledger: Sequence[Dict[str, Any]],
    *,
    voter: str,
    stances: Any,
    round_no: int = 1,
) -> Dict[str, Any]:
    """把一位参会者的表态写进账本，返回本次改动的摘要。

    表态按 index 对应到决策点；index 认不出来时退化为按标题匹配，
    再认不出来就计入 `ignored`——不静默丢弃，否则账本会缺票而没人知道。

    改立场必须留痕：`because` 是让他改主意的**那条交锋编号**。
    只记"我改成支持了"等于把收敛变成一句表态；记下"因为 D1-E2"，
    才分得清是被论据说服的，还是被"大家都同意"带过去的。
    """
    by_index = {str(point.get("index")): point for point in ledger}
    by_title = {title_key(point.get("title")): point for point in ledger}
    written: List[str] = []
    changed: List[Dict[str, Any]] = []
    ignored: List[str] = []

    rows = stances if isinstance(stances, list) else []
    for row in rows:
        if not isinstance(row, dict):
            continue
        point = by_index.get(_text(row.get("index"), 10))
        if point is None:
            point = by_title.get(title_key(row.get("title")))
        if point is None:
            ignored.append(_text(row.get("index") or row.get("title"), 40))
            continue
        level = normalize_level(row.get("level"))
        if level is None:
            ignored.append(str(point.get("index")))
            continue
        stance_map = point.setdefault("stances", {})
        previous = (stance_map.get(voter) or {}).get("level")
        because = _text(row.get("because"), 20)
        stance_map[voter] = {
            "level": level,
            "choice": _text(row.get("choice"), 60),
            "reason": _text(row.get("reason"), 300),
            "because": because,
            "round": round_no,
        }
        written.append(str(point.get("index")))
        if previous is not None and previous != level:
            record = {
                "voter": voter,
                "from": previous,
                "from_label": STANCE_LEVELS.get(previous, ""),
                "to": level,
                "to_label": STANCE_LEVELS.get(level, ""),
                "reason": _text(row.get("reason"), 300),
                "because": because,
                "round": round_no,
            }
            point.setdefault("changes", []).append(record)
            changed.append(record)

    return {"written": written, "changed": changed, "ignored": ignored}


def find_point(ledger: Sequence[Dict[str, Any]], point_index: Any) -> Optional[Dict[str, Any]]:
    """按编号取决策点，取不到再按标题退一步。"""
    key = _text(point_index, 10)
    for point in ledger:
        if str(point.get("index")) == key:
            return point
    wanted = title_key(point_index)
    if not wanted:
        return None
    for point in ledger:
        if title_key(point.get("title")) == wanted:
            return point
    return None


def add_exchange(
    ledger: Sequence[Dict[str, Any]],
    *,
    point_index: Any,
    speaker: str,
    kind: str = "challenge",
    content: Any,
    target: str = "",
    round_no: int = 0,
) -> Optional[Dict[str, Any]]:
    """往某个决策点上追加一条交锋，返回带编号的记录（编号即归因凭据）。

    编号形如 `D1-E2`。没有编号，重新表态时"我是因为哪句话改的立场"就无从指认，
    只能写"综合考虑"——那等于没归因。

    `round_no` 记这条论据出自第几轮交锋。不记的话，账本里只剩一个按追加顺序排列的
    平铺列表，多轮讨论在界面上就糊成一整段——"第 2 轮说了什么"只能靠编号猜。
    0 表示调用方没给（旧数据、或单轮场景），不是"第 0 轮"。
    """
    point = find_point(ledger, point_index)
    body = _text(content, 240)
    who = _text(speaker, 20)
    if point is None or not body or not who:
        return None
    if who == _text(target, 20):
        return None                      # 自己质疑自己不算交锋
    kind_key = kind if kind in EXCHANGE_KINDS else "claim"
    bucket = point.setdefault("exchanges", [])
    record = {
        "seq": f"{point.get('index')}-E{len(bucket) + 1}",
        "speaker": who,
        "target": _text(target, 20),
        "kind": kind_key,
        "kind_label": EXCHANGE_KINDS[kind_key],
        "content": body,
        "round": max(0, int(round_no or 0)),
    }
    bucket.append(record)
    return record


def exchange_counts(ledger: Sequence[Dict[str, Any]]) -> Dict[str, int]:
    """每个决策点已交锋的次数，供 settle 判断"吵够了没有"。"""
    return {
        str(point.get("index")): len(point.get("exchanges") or [])
        for point in ledger
        if point.get("exchanges")
    }


def round_plan(
    ledger: Sequence[Dict[str, Any]],
    voters: Sequence[str],
    *,
    round_no: int = 1,
    max_rounds: int = MAX_DEBATE_ROUNDS,
    exchanges_per_point: int = EXCHANGES_PER_POINT,
) -> Dict[str, Any]:
    """决定还要不要再吵一轮，以及吵哪几个点。

    四种停下来（或压根不开）的情形，缺一种就会变成"为多轮而多轮"：

    1. 没有未了结的点——已经收敛；
    2. 轮次用尽——上限兜底，防止模型互相恭维着聊下去；
    3. 未了结的点全都问过了（交锋次数用尽）——该转人工，不是继续空转；
    4. 未了结的点上没有任何反对或信息缺口——没有分歧可吵，再来一轮只是复述。

    「全员需更多信息」的点**不**在这里被排除：`answer` 这类交锋正是用来填信息缺口的
    （A 说"需确认支付资质"，B 答"走线下现金结算，无需资质"，缺口就闭合了）。
    所以先给它一轮问的机会，问过仍是全员缺信息，才由 settle 转待定。
    """
    opens = [point for point in ledger if point.get("status") == STATUS_OPEN]
    if not opens:
        return {"stop": True, "points": [], "reason": "没有未了结的决策点"}
    if round_no > max_rounds:
        return {"stop": True, "points": [], "reason": f"已达 {max_rounds} 轮上限"}

    counts = exchange_counts(ledger)
    contested = [
        point for point in opens
        if counts.get(str(point.get("index")), 0) < exchanges_per_point
        and any(level_of(point, voter) in (LEVEL_OPPOSE, LEVEL_NEED_INFO) for voter in voters)
    ]
    if contested:
        return {
            "stop": False,
            "points": [str(point.get("index")) for point in contested],
            "reason": "",
        }

    # 停下来的三种原因要分开报，否则报告会说错话：把"问够了"说成"没分歧"，
    # 会让人以为这点已经一致了，而它其实只是没人再问了。
    if all(all_need_info(point, voters) for point in opens):
        return {"stop": True, "points": [], "reason": "未了结的点全是信息缺口且已问过，再吵也闭不了"}
    if all(counts.get(str(point.get("index")), 0) >= exchanges_per_point for point in opens):
        return {"stop": True, "points": [], "reason": "未了结的点都已问过（交锋次数用尽），需人工裁决"}
    return {"stop": True, "points": [], "reason": "未了结的点上没有反对或信息缺口，无可交锋"}


def stance_changes(ledger: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """所有立场变化，按决策点展开，给报告和前端用。"""
    out: List[Dict[str, Any]] = []
    for point in ledger:
        for record in point.get("changes") or []:
            out.append({**record, "index": point.get("index"), "title": point.get("title")})
    return out


def level_of(point: Dict[str, Any], voter: str) -> Optional[int]:
    return ((point.get("stances") or {}).get(str(voter)) or {}).get("level")


def point_agreed(point: Dict[str, Any], rule: str, voters: Sequence[str]) -> bool:
    """按闭合规则判断这个决策点算不算达成一致。

    第一道门是"有没有人没表态"：缺票不算通过。这条比规则本身更重要——
    少了它，只要没人反对（包括没人说话），点就会自己"一致"了。
    """
    levels = [level_of(point, voter) for voter in voters]
    if not voters or any(level is None for level in levels):
        return False
    if rule == "no_objection":
        return all(level not in (LEVEL_NEED_INFO, LEVEL_OPPOSE) for level in levels)
    return all(level in (LEVEL_SUPPORT, LEVEL_RESERVED) for level in levels)


def all_need_info(point: Dict[str, Any], voters: Sequence[str]) -> bool:
    """全员都停在「需要更多信息」：这是信息缺口，不是分歧。

    分歧要吵，缺口要去问。这类点再讨论也闭不了，应转待定而不是继续占轮次。
    """
    levels = [level_of(point, voter) for voter in voters]
    if not voters or any(level is None for level in levels):
        return False
    return all(level == LEVEL_NEED_INFO for level in levels)


def settle(
    ledger: Sequence[Dict[str, Any]],
    *,
    rule: str = DEFAULT_RULE,
    voters: Sequence[str] = (),
    exchanges: Optional[Dict[str, int]] = None,
    exchanges_per_point: int = EXCHANGES_PER_POINT,
) -> Dict[str, Any]:
    """一轮表态之后结算账本：达成一致的落盘，缺口转待定，其余留场。

    `exchanges` 是每个点已交锋的次数；只有交锋用尽的「全员需更多信息」点才转待定，
    否则它还有机会在下一轮被问清楚。
    """
    rule = rule if rule in CLOSURE_RULES else DEFAULT_RULE
    exchanges = exchanges or {}
    agreed: List[str] = []
    deferred: List[str] = []
    open_points: List[str] = []

    for point in ledger:
        if point.get("status") != STATUS_OPEN:
            continue
        index = str(point.get("index"))
        if point_agreed(point, rule, voters):
            point["status"] = STATUS_AGREED
            agreed.append(index)
        elif all_need_info(point, voters) and exchanges.get(index, 0) >= exchanges_per_point:
            point["status"] = STATUS_DEFERRED
            deferred.append(index)
        else:
            open_points.append(index)

    return {"agreed": agreed, "deferred": deferred, "open": open_points, "rule": rule}


def to_rule(
    ledger: Sequence[Dict[str, Any]],
    exchanges: Dict[str, int],
    exchanges_per_point: int = EXCHANGES_PER_POINT,
) -> List[str]:
    """闭合规则是"主持人裁决"时：交锋次数已满、仍未一致的点交主持人。"""
    return [
        str(point.get("index")) for point in ledger
        if point.get("status") in _OPEN_STATUSES
        and exchanges.get(str(point.get("index")), 0) >= exchanges_per_point
    ]


def escalation(
    ledger_report: Dict[str, Any],
    *,
    rounds_used: int = 0,
    max_rounds: int = MAX_DEBATE_ROUNDS,
    allow_continue: bool = True,
) -> Dict[str, Any]:
    """轮次用尽仍有未了结的点时，把"接下来怎么办"变成一次显式选择。

    没有这一步，多轮讨论只有两种结局：把 open 当 agreed 写进方案（假收敛），
    或者原地卡住（白跑）。两者都在隐瞒分歧。所以必须由人来选一次，
    而且「整合」和「裁决」都强制填分歧记录——允许带分歧往下走，不允许分歧消失。
    """
    rows = ledger_report.get("points") or []
    opens = [row for row in rows if row.get("status") == STATUS_OPEN]
    if not opens:
        return {
            "needed": False,
            "question": "",
            "points": [],
            "options": [],
            "default": "",
            "rounds_used": rounds_used,
            "reason": "没有未了结的决策点，不需要人工介入",
        }
    options = escalation_options(allow_continue=allow_continue, max_rounds=max_rounds)
    for option in options:
        if option["key"] == "continue_debate":
            # 把"放宽到几轮"写清楚，否则用户不知道点一下换来多少预算。
            option["note"] = (
                f"当前 {rounds_used}/{max_rounds} 轮，"
                f"选它放宽到 {min(max_rounds + 1, MAX_DEBATE_ROUNDS_CAP)} 轮"
            )
    return {
        "needed": True,
        "question": f"还有 {len(opens)} 个决策点吵不出结果，请选一种处理方式",
        "points": [
            {
                "index": row.get("index"),
                "title": row.get("title"),
                "tally": row.get("tally") or {},
                "exchange_count": row.get("exchange_count", 0),
            }
            for row in opens
        ],
        "options": options,
        "default": ESCALATION_DEFAULT,
        "rounds_used": rounds_used,
        "max_rounds": max_rounds,
        "continue_available": any(item["key"] == "continue_debate" for item in options),
        "reason": "仍有未了结的决策点，且程序不能替人决定是否接受分歧",
    }


def apply_escalation(
    choice: str,
    ledger: Sequence[Dict[str, Any]],
    *,
    note: str = "",
    decider: str = "人工",
    max_rounds: int = MAX_DEBATE_ROUNDS,
) -> Dict[str, Any]:
    """把人工的三选一落到账本上。

    关键在两条拒绝：「整合」和「裁决」没写分歧记录就返回 ok=False。
    这不是表单校验，是这条流程唯一不能松的地方——一旦允许空着提交，
    分歧就会在导出环节彻底消失，而账本看起来一切正常。

    第三条拒绝是轮次上限：到顶之后「再吵一轮」不再成立。光靠界面不渲染按钮不够，
    直接调接口一样能进来，而这条路径的后果是无限重复提问、状态一步不动。
    """
    key = _text(choice, 40)
    known = {item["key"]: item for item in ESCALATION_OPTIONS}
    if key not in known:
        return {"ok": False, "choice": key, "resolved": [], "error": f"未知的处理方式：{key or '空'}"}
    option = known[key]
    opens = [point for point in ledger if point.get("status") == STATUS_OPEN]
    if not opens:
        return {"ok": False, "choice": key, "resolved": [], "error": "没有未了结的决策点"}
    reason = _text(note, 400)
    if key == "continue_debate":
        if max_rounds >= MAX_DEBATE_ROUNDS_CAP:
            return {"ok": False, "choice": key, "resolved": [],
                    "error": f"已到 {MAX_DEBATE_ROUNDS_CAP} 轮上限，不能再放宽；"
                             f"请在「带着分歧整合」和「授权主持人裁决」里选一个，"
                             f"这两个都要写明分歧记录"}
        # 不落状态，只表态"再来一轮"；轮次上限由调用方放宽。
        return {"ok": True, "choice": key, "label": option["label"],
                "resolved": [], "continue": True, "note": reason}
    if option.get("requires") and not reason:
        return {"ok": False, "choice": key, "resolved": [],
                "error": f"「{option['label']}」必须写明分歧记录，否则等于假装一致"}

    status = STATUS_DISSENT if key == "merge_with_dissent" else STATUS_RULED
    resolved: List[str] = []
    for point in opens:
        point["status"] = status
        point["escalation"] = {
            "choice": key,
            "label": option["label"],
            "note": reason,
            "by": _text(decider, 40),
        }
        resolved.append(str(point.get("index")))
    return {"ok": True, "choice": key, "label": option["label"],
            "resolved": resolved, "status": status, "note": reason}


def build_ledger(
    ledger: Sequence[Dict[str, Any]],
    *,
    rule: str = DEFAULT_RULE,
    voters: Sequence[str] = (),
) -> Dict[str, Any]:
    """汇总账本：逐点状态、统计、以及"为什么没收敛"的具体原因。

    统计里同时给 open / deferred / agreed 三个数，因为它们的处理方式不同：
    agreed 写进方案，deferred 进"待确认问题"，open 继续吵或交人工。
    只报一个"收敛度百分比"会把这三件事糊成一个数字。
    """
    rows: List[Dict[str, Any]] = []
    for point in ledger:
        status = str(point.get("status") or STATUS_OPEN)
        stances = point.get("stances") or {}
        tally: Dict[int, int] = {}
        for voter in voters:
            level = level_of(point, voter)
            if level is not None:
                tally[level] = tally.get(level, 0) + 1
        missing = [voter for voter in voters if level_of(point, voter) is None]
        exchanges = point.get("exchanges") or []
        rows.append({
            "index": point.get("index"),
            "title": point.get("title"),
            "question": point.get("question"),
            "status": status,
            "status_label": STATUS_LABELS.get(status, status),
            "tally": {STANCE_LEVELS[level]: count for level, count in sorted(tally.items())},
            "missing": missing,
            "stances": [
                {
                    "voter": voter,
                    "level": (stances.get(voter) or {}).get("level"),
                    "label": STANCE_LEVELS.get((stances.get(voter) or {}).get("level"), "未表态"),
                    "choice": (stances.get(voter) or {}).get("choice", ""),
                    "reason": (stances.get(voter) or {}).get("reason", ""),
                    "because": (stances.get(voter) or {}).get("because", ""),
                    "round": (stances.get(voter) or {}).get("round", 1),
                }
                for voter in voters
            ],
            "exchanges": list(exchanges),
            "exchange_count": len(exchanges),
            "changes": list(point.get("changes") or []),
            "escalation": point.get("escalation"),
        })

    return _summarize(rows, rule=rule, voters=voters, changes=stance_changes(ledger))


def _summarize(
    rows: Sequence[Dict[str, Any]],
    *,
    rule: str,
    voters: Sequence[str],
    changes: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    """只依赖 rows 出汇总：这样"人工改过状态之后重算"和"初次汇总"走同一条路。

    两条路各写一遍统计，迟早会出现表格显示已了结、标题还写着未收敛。
    """
    counts = {status: 0 for status in STATUS_LABELS}
    for row in rows:
        status = str(row.get("status") or STATUS_OPEN)
        # 文案必须跟着状态走：人工改过状态却留着旧文案，表格会写"未了结"、
        # 标题说"已处理"，两份记录当场打架。
        row["status"] = status
        row["status_label"] = STATUS_LABELS.get(status, status)
        counts[status] = counts.get(status, 0) + 1
    total = len(rows)
    residual = {
        status: [row.get("index") for row in rows if row.get("status") == status]
        for status in (STATUS_OPEN, STATUS_DEFERRED, STATUS_DISSENT, STATUS_RULED)
    }
    return {
        "rule": rule,
        "rule_text": CLOSURE_RULES.get(rule, ""),
        "voters": list(voters),
        "points": list(rows),
        "changes": list(changes),
        "residual": residual,
        "stats": {
            "points": total,
            "agreed": counts.get(STATUS_AGREED, 0),
            "deferred": counts.get(STATUS_DEFERRED, 0),
            # 用户补过答案的点：缺口已经闭合，不再算待定；但专家并没有改口，
            # 也不并进 agreed。单独计数，免得"待定 0 个"读成"全都同意了"。
            "answered": counts.get(STATUS_ANSWERED, 0),
            "open": counts.get(STATUS_OPEN, 0),
            # 分歧与裁决不计入 agreed：它们能往下走，但方案里必须留着异见。
            "dissent": counts.get(STATUS_DISSENT, 0),
            "ruled": counts.get(STATUS_RULED, 0),
            "agreed_ratio": round(counts.get(STATUS_AGREED, 0) / total, 4) if total else 0.0,
            "exchanges": sum(int(row.get("exchange_count") or 0) for row in rows),
            "changed_stances": len(changes),
        },
        # converged 只表示"没有点还挂着等下一轮、也没有靠人工带分歧放行"，
        # 不代表意见统一；判断是否真的全票一致要看 clean。
        "converged": bool(total) and counts.get(STATUS_OPEN, 0) == 0
                     and counts.get(STATUS_DISSENT, 0) == 0,
        "clean": bool(total) and counts.get(STATUS_AGREED, 0) == total,
    }


def refresh(report: Dict[str, Any]) -> Dict[str, Any]:
    """人工改过点状态后重算汇总（前端把选择发回来时用），避免统计与表格对不上。"""
    return _summarize(
        report.get("points") or [],
        rule=str(report.get("rule") or DEFAULT_RULE),
        voters=report.get("voters") or [],
        changes=report.get("changes") or [],
    )


def render_markdown(
    ledger_report: Dict[str, Any],
    product: str = "",
    options: Optional[Sequence[Dict[str, Any]]] = None,
) -> str:
    """把账本渲染成可读的矩阵，给导出和前端用。

    `options` 传当前真正可选的几种处理方式（通常直接给 escalation() 的 options）。
    不传就按默认三选一列——但导出的文档说"有三种选法"、界面上只给两个，
    是最容易让人怀疑账本本身不靠谱的那种不一致。
    """
    stats = ledger_report.get("stats") or {}
    title = f"# 决策点账本 · {product}" if product else "# 决策点账本"
    lines = [title, ""]
    lines.append(
        "> 共 {p} 个决策点 ｜ 已了结 {a} ｜ 待定 {d} ｜ 带分歧 {x} ｜ 已裁决 {u} ｜ 未了结 {o} ｜ 闭合规则：{r}".format(
            p=stats.get("points", 0), a=stats.get("agreed", 0),
            d=stats.get("deferred", 0), x=stats.get("dissent", 0),
            u=stats.get("ruled", 0), o=stats.get("open", 0),
            r=ledger_report.get("rule", ""),
        )
    )
    lines.append("")
    lines.append("| 编号 | 决策点 | 状态 | 表态分布 |")
    lines.append("| --- | --- | --- | --- |")
    for row in ledger_report.get("points") or []:
        tally = "、".join(f"{label}{count}" for label, count in (row.get("tally") or {}).items()) or "—"
        lines.append(f"| {row['index']} | {_text(row.get('title'), 30)} | {row['status_label']} | {tally} |")

    # 交锋记录单独成节：它是"改主意的依据"，塞进表格会看不出来谁在质疑谁
    rows = ledger_report.get("points") or []
    if any(row.get("exchanges") for row in rows):
        lines.append("")
        lines.append("## 交锋记录")
        for row in rows:
            if not row.get("exchanges"):
                continue
            lines.append("")
            lines.append(f"### {row['index']} {_text(row.get('title'), 40)}")
            for item in row["exchanges"]:
                target = f" → {item.get('target')}" if item.get("target") else ""
                lines.append(
                    f"- `{item.get('seq')}` [{item.get('kind_label')}] "
                    f"{item.get('speaker')}{target}：{_text(item.get('content'), 200)}"
                )

    changes = ledger_report.get("changes") or []
    if changes:
        lines.append("")
        lines.append("## 立场变化")
        lines.append("")
        lines.append("| 决策点 | 参会者 | 变化 | 因为哪条交锋 | 理由 |")
        lines.append("| --- | --- | --- | --- | --- |")
        for item in changes:
            lines.append(
                f"| {item.get('index')} | {item.get('voter')} | "
                f"{item.get('from_label')} → {item.get('to_label')} | "
                f"{item.get('because') or '未注明'} | {_text(item.get('reason'), 60)} |"
            )
    # 分歧记录必须单独成节并原样保留：它和"已了结"在同一个表格里会被读成"没问题了"，
    # 而这恰恰是带分歧整合最容易骗过自己的地方。
    dissent_rows = [row for row in rows if row.get("status") in (STATUS_DISSENT, STATUS_RULED)]
    if dissent_rows:
        lines.append("")
        lines.append("## 分歧记录")
        lines.append("")
        for row in dissent_rows:
            info = row.get("escalation") or {}
            lines.append(
                f"- **{row['index']} {_text(row.get('title'), 40)}** "
                f"（{row.get('status_label')}｜{info.get('label') or '人工处理'}"
                f"{(' by ' + info['by']) if info.get('by') else ''}）"
            )
            lines.append(f"  - 依据：{_text(info.get('note'), 300) or '未填写'}")
            for stance in row.get("stances") or []:
                if stance.get("level") == LEVEL_OPPOSE:
                    lines.append(
                        f"  - 异议｜{stance.get('voter')}：{_text(stance.get('reason'), 160)}"
                    )

    pending = [row for row in rows if row.get("status") == STATUS_OPEN]
    if pending:
        lines.append("")
        lines.append("## 待人工决定")
        lines.append("")
        lines.append("以下点吵不出结果，需要人工在下列处理方式里选一个（默认：带着分歧整合）：")
        lines.append("")
        for row in pending:
            tally = "、".join(f"{label}{count}" for label, count in (row.get("tally") or {}).items()) or "—"
            lines.append(f"- **{row['index']} {_text(row.get('title'), 40)}**｜{tally}｜交锋 {row.get('exchange_count', 0)} 条")
        lines.append("")
        for option in (options or ESCALATION_OPTIONS):
            lines.append(f"- `{option['key']}` **{option['label']}**：{option['effect']}")
            if option.get("requires"):
                lines.append(f"  - {option['requires_text']}")

    return "\n".join(lines)


# ── 讨论协议：提示词与输出校验 ───────────────────────────────────────────────
# 提示词和校验必须成对出现：提示词要求"必须对每个点表态"，校验就得把认不出 level
# 的条目丢掉而不是默认成支持。两处分家之后，改了一处另一处不会跟着改，
# 于是"提示词说必须表态、代码却把缺的票当赞成"这类错会静默存在很久。

# 五级语义只写一遍。两条讨论路径（想法草稿 / 需求工作流）的提示词都引用它，
# 免得改了一处、另一处还按旧语义问模型。
LEVEL_SPEC = """level 的含义：
1 支持；2 有保留支持（reason 里写明顾虑）；3 弃权（reason 里写明为什么不在你的视角）；
4 需更多信息（reason 里写明缺什么信息、谁能提供）；5 反对（reason 里写理由和替代建议）。"""

STANCE_SYSTEM = """你是多智能体讨论的参会者。下面给你讨论背景、完整的决策点清单和各方已有观点，请对每个决策点独立表态。只输出 JSON。

字段：
stances：数组，清单里每个决策点一条，每项 {"index": "D1", "level": 1到5的整数, "reason": 理由, "choice": 你支持的候选项}。

""" + LEVEL_SPEC + """

硬性要求：
1. 必须对清单里**每一个**决策点表态，一个都不能漏；漏掉的点会被判为未表态，整个点无法了结。
2. 不要因为别人都同意就附和。你的角色视角优先于共识。
3. 选 4 和 5 时 reason 不能空——这两级会让决策点无法了结，必须给出具体依据。"""

EXCHANGE_SYSTEM = """你是多智能体讨论的主持人，负责组织一轮**交锋**。下面只给你"还没定"的决策点，以及每个参会者的表态和理由。请让持不同意见的人互相质疑、回应，把论据摆到台面上。只输出 JSON。

字段：
exchanges：数组，每项 {"index": "D1", "speaker": 发言角色, "target": 被回应的角色, "kind": claim/challenge/respond/question/answer 之一, "content": 发言内容}。

硬性要求：
1. 只针对给出的决策点，不要引入新议题。
2. content 必须**点名回应某个具体理由**（例如"你担心校园场景没有支付资质，但本方案走线下现金结算"），不许泛泛地说"我认为可行"。
3. 必须给出**新论据**：数据、约束、替代方案、失败案例。复述立场不算交锋。
4. 每个决策点 2–3 条，speaker 与 target 必须不同，且都是给定角色之一。
5. 不要替任何人改立场，也不要写"大家一致同意"。这一轮只摆论据。"""

RESTANCE_SYSTEM = """你是多智能体讨论的参会者。刚才的**交锋**里有人对你的观点提出了新论据。现在请你重新表态。只输出 JSON。

字段：
stances：数组，每个决策点一条，每项 {"index": "D1", "level": 1到5的整数, "reason": 理由, "choice": 你支持的候选项, "because": 让你改变的那条交锋编号（如 D1-E2，没改变则留空）}。

硬性要求：
1. **只有新论据说服了你才改立场**。不要因为"大家都同意了"而改，也不要为了显得合作而改。
2. 改了立场，because 必须填引发改变的那条交锋编号，reason 写明是被哪句话说服的；because 空着会被视为无依据改立场。
3. 没改立场也要写 reason：说明现有论据为什么不足以改变你。
4. """ + LEVEL_SPEC.replace("level 的含义：", "level 含义与上一轮相同：")


def stances(value: Any) -> List[Dict[str, Any]]:
    """校验逐点表态：index 非空、level 能认出五级、反对与需信息必须带理由。

    认不出 level 的条目直接丢弃，不默认成支持——缺的那一票会让点判为未表态，
    这比"假装有人同意"安全得多。
    """
    raw = value.get("stances") if isinstance(value, dict) else value
    if not isinstance(raw, list):
        return []
    out: List[Dict[str, Any]] = []
    for item in raw[:24]:
        if not isinstance(item, dict):
            continue
        index = _text(item.get("index"), 10)
        level = normalize_level(item.get("level"))
        if not index or level is None:
            continue
        reason = _text(item.get("reason"), 300)
        if level in (LEVEL_NEED_INFO, LEVEL_OPPOSE) and not reason:
            continue
        out.append({
            "index": index,
            "level": level,
            "choice": _text(item.get("choice"), 60),
            "reason": reason,
        })
    return out


def restances(value: Any) -> List[Dict[str, Any]]:
    """重新表态：在普通表态之外多取一个 `because`（让他改主意的那条交锋编号）。

    改立场却不给依据时，`because` 留空而不是随手填一个——报告里
    "未注明"比一个编出来的编号诚实得多。
    """
    rows = stances(value)
    raw = value.get("stances") if isinstance(value, dict) else value
    by_index: Dict[str, Dict[str, Any]] = {}
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                by_index[_text(item.get("index"), 10)] = item
    return [
        {**row, "because": _text((by_index.get(row["index"]) or {}).get("because"), 20)}
        for row in rows
    ]


def exchanges(value: Any, roles: Sequence[str]) -> List[Dict[str, Any]]:
    """校验交锋：发言者必须在册、内容非空、不自我对话。

    认不出的 kind 归为 claim 而不是丢掉——内容本身还有信息量，
    丢掉只会让一轮交锋凭空少几条。
    """
    raw = value.get("exchanges") if isinstance(value, dict) else value
    if not isinstance(raw, list):
        return []
    known = {str(role) for role in roles}
    out: List[Dict[str, Any]] = []
    for item in raw[:16]:
        if not isinstance(item, dict):
            continue
        index = _text(item.get("index"), 10)
        speaker = _text(item.get("speaker"), 20)
        content = _text(item.get("content"), 240)
        if not index or not speaker or not content:
            continue
        if known and speaker not in known:
            continue
        target = _text(item.get("target"), 20)
        if known and target not in known:
            target = ""
        kind = _text(item.get("kind"), 12).lower()
        out.append({
            "index": index,
            "speaker": speaker,
            "target": target,
            "kind": kind or "claim",
            "content": content,
        })
    return out


def point_for_debate(point: Dict[str, Any], voters: Sequence[str]) -> Dict[str, Any]:
    """给交锋与重新表态用的决策点视图：带每人的表态和已有交锋。

    只给未了结的点，且只给必要字段——把整本账塞进提示词会让模型在
    已了结的点上继续发挥，多轮立刻变成跑题。
    """
    stances_map = point.get("stances") or {}
    return {
        "index": point.get("index"),
        "title": point.get("title"),
        "question": point.get("question"),
        "options": list(point.get("options") or []),
        "stances": [
            {
                "voter": voter,
                "level": level_of(point, voter),
                "label": STANCE_LEVELS.get(level_of(point, voter) or 0, "未表态"),
                "reason": (stances_map.get(voter) or {}).get("reason", ""),
            }
            for voter in voters
        ],
        "exchanges": [
            {
                "seq": item.get("seq"),
                "speaker": item.get("speaker"),
                "kind": item.get("kind_label"),
                "content": item.get("content"),
            }
            for item in (point.get("exchanges") or [])
        ],
    }
