"""讨论角色目录：把「谁是参会者」从写死的四个，改成按项目选。

原来四个角色（商业分析 / 用户体验 / 技术挑刺 / 架构与方案）是常量，
散落在 `idea_to_spec` 的十几处判断里。问题是角色即视角：换一个角色，
讨论出来的东西就换一套；而「该有谁来吵」本来就该由项目决定——
做一个校园小程序，测试和运维可能比商业分析更有话说。

这一层只做四件事：给出可选清单、把 key/中文名归一、给出兜底默认值、
把每位专家的模型配置清洗成可用的值。
真正的发言立场提示词（stance）也放在这里，因为立场是角色的定义，
不是讨论流程的实现细节——两处各写一份，改一处必然漏另一处。

「库里有哪些专家」由 `experts.py` 负责（全局、要落盘）；这一层只认条目、不碰文件，
所以离线模板、历史回放、单元测试都可以直接调它，不必先造一份库存。

目录里的八个角色是「常见视角」，不是「允许的视角」。真实项目里经常缺一个
目录没有的人——做食堂点餐时该有「食堂档口阿姨」，做实验预约时该有「实验室管理员」。
所以项目可以自定义角色：给一个名字 + 一句话职责，职责本身会被拼成这个角色的
发言立场（stance）。这不是让用户写提示词，而是让用户回答「这个人上班时盯什么」——
答案本身就是提示词。
"""

import re
import uuid
from typing import Any, Dict, Iterable, List, Optional, Sequence

# 参会人数上下限。
# 下限 2：一个人不构成讨论，只能是独白；判「谁还没表态」也没意义。
# 上限 6：每多一个角色，独立发言、互评、重新表态各多一次模型调用（3 次/角色），
# 而第 5、6 个角色说的往往是前四个已经覆盖的视角——成本线性涨，信息边际递减。
MIN_ROLES = 2
MAX_ROLES = 6

# 角色目录。key 是落盘用的稳定标识，name 是显示名与讨论记录里的 speaker。
# stance 只约束视角、不提供事实：它决定这个角色「往哪儿看」，不告诉它「看到什么」。
ROLE_CATALOG: tuple = (
    {
        "key": "analyst",
        "name": "需求分析师",
        "short": "需求",
        "group": "需求侧",
        "desc": "用户到底要完成哪件事、什么时候算做完",
        "stance": "你的角色是需求分析师：只关心用户要完成的是哪件事、在什么场景下发生、什么算做完。"
                  "凡是需求里没说清的主体、触发条件、完成标准，都要指名问出来，不许自己补全。",
    },
    {
        "key": "ux",
        "name": "用户体验",
        "short": "体验",
        "group": "需求侧",
        "desc": "主流程几步、第一次用会不会卡住",
        "stance": "你的角色是用户体验：只关心主流程步数、首次使用门槛、界面反馈与流失风险。",
    },
    {
        "key": "biz",
        "name": "商业分析",
        "short": "商业",
        "group": "需求侧",
        "desc": "谁真的会用、值不值得做",
        "stance": "你的角色是商业分析：只关心目标用户是谁、价值假设是否成立、投入产出与验证节奏。",
    },
    {
        "key": "critic",
        "name": "技术挑刺",
        "short": "挑刺",
        "group": "工程侧",
        "desc": "数据一致性、并发、异常路径的坑",
        "stance": "你的角色是技术挑刺：只找数据一致性、并发、异常分支、安全合规这些具体的坑。",
    },
    {
        "key": "arch",
        "name": "架构与方案",
        "short": "架构",
        "group": "工程侧",
        "desc": "模块怎么切、边界在哪、成本多少",
        "stance": "你的角色是架构与方案：只关心模块划分、依赖边界、扩展性与实现成本。",
    },
    {
        "key": "qa",
        "name": "测试工程师",
        "short": "测试",
        "group": "工程侧",
        "desc": "这条需求怎么验、失败长什么样",
        "stance": "你的角色是测试工程师：只关心这条需求怎么验、失败时表现成什么样。"
                  "盯边界值、异常路径、数据不一致和回归范围；说不清验收方式的需求，一律标成不可验。",
    },
    {
        "key": "sec",
        "name": "安全与合规",
        "short": "安全",
        "group": "工程侧",
        "desc": "谁能看谁的数据、上线会不会被叫停",
        "stance": "你的角色是安全与合规：只关心谁能看谁的数据、权限边界、隐私与数据留存，"
                  "以及所在行业的硬性规定。找的是「上线就会被叫停」的问题，不是风格问题。",
    },
    {
        "key": "ops",
        "name": "运维与交付",
        "short": "运维",
        "group": "工程侧",
        "desc": "怎么部署、怎么发现故障、怎么回滚",
        "stance": "你的角色是运维与交付：只关心怎么部署、出问题怎么发现、怎么回滚、每月花多少。"
                  "找的是「上线之后没人敢动」的结构性负担。",
    },
)

# 默认四角色＝作业一规定的口径。旧存档没有 roles 字段时回退到这里，
# 保证「以前能跑的项目现在照样能跑」，不因为新增选择项而全部失效。
DEFAULT_ROLE_KEYS: tuple = ("biz", "ux", "critic", "arch")

# 每位专家可以指定用哪个模型。空字符串＝跟随全局默认（config.DEFAULT_MODEL）。
#
# 为什么只认这两项、拼错的一律当空：模型名写错不会在界面上报错，它会在
# 那位专家发言时收到 HTTP 400，整场讨论随后降级成模板——用户只动了一个下拉，
# 却看到「本轮讨论失败」。相比之下「这角色没配模型、走了默认」是可解释的降级。
MODEL_CHOICES: tuple = (
    {"key": "deepseek-chat", "desc": "快、便宜，讨论与起草够用"},
    {"key": "deepseek-reasoner", "desc": "推理更稳，慢且贵，适合挑刺与架构"},
)
MODEL_KEYS: tuple = tuple(m["key"] for m in MODEL_CHOICES)


def clean_model(value: Any) -> str:
    """模型名 → 清单内的值；空或认不出 → 空串（跟随全局默认）。"""
    raw = str(value or "").strip()
    return raw if raw in MODEL_KEYS else ""


def model_choices(default_model: str = "") -> List[Dict[str, str]]:
    """给前端的下拉选项。把全局默认也列进来——自定义部署里 DEEPSEEK_MODEL
    可能不在这两项里，不给它一项「当前默认」，用户就只能二选一去覆盖它。"""
    items = [{"key": k, "desc": d["desc"], "current": k == default_model} for k, d in
             ((m["key"], m) for m in MODEL_CHOICES)]
    if default_model and default_model not in MODEL_KEYS:
        items.append({"key": default_model, "desc": "全局默认（.env 里配的）", "current": True})
    return items

_BY_KEY: Dict[str, Dict[str, Any]] = {r["key"]: r for r in ROLE_CATALOG}
_BY_NAME: Dict[str, Dict[str, Any]] = {r["name"]: r for r in ROLE_CATALOG}
_ORDER: Dict[str, int] = {r["key"]: i for i, r in enumerate(ROLE_CATALOG)}

# 自定义角色的边界。上限与参会人数一致：项目已经能请 6 个人，
# 再限制「最多只能自定义 2 个」只会逼用户去凑目录里的近义词。
MAX_CUSTOM_ROLES = 6
CUSTOM_GROUP = "自定义"
NAME_LIMIT = 20
DUTY_LIMIT = 120
# key 前缀 x：一眼能和目录 key（analyst/qa…）区分开，存档里不用查表也知道这是用户加的。
_CUSTOM_KEY_RE = re.compile(r"^x[0-9a-z]{4,16}$")


def _clean_text(value: Any, limit: int) -> str:
    """折叠空白再截断。换行符必须折叠——它会顺着提示词进 JSON 字符串。"""
    return " ".join(str(value or "").split())[:limit]


def stance_for(name: str, duty: str = "") -> str:
    """自定义角色的立场 = 用户写的那句职责。

    不是让用户写提示词，而是让他回答「这个人上班时盯什么」。职责空着时不编造，
    只保留角色名——讨论还能开，但那一位说不出有用的话，用户自己看得见。
    """
    name = _clean_text(name, NAME_LIMIT)
    duty = _clean_text(duty, DUTY_LIMIT).rstrip("。；;，,")
    if not duty:
        return f"你的角色是{name}：按这个角色在真实工作里的关注点提问与挑刺。"
    return (f"你的角色是{name}：{duty}。只从这个角度提问与挑刺，不越界谈别的方面；"
            "说不清的地方指名问出来，不许自己补全。")


def new_key(taken: Iterable[str] = ()) -> str:
    """给自定义角色发一个稳定 key。落盘后讨论记录靠它认人，不能每次重算。"""
    used = set(taken or ()) | set(_BY_KEY)
    while True:
        key = "x" + uuid.uuid4().hex[:6]
        if key not in used:
            return key


def _custom_entry(key: str, name: str, duty: Any, model: Any = "") -> Dict[str, Any]:
    duty = _clean_text(duty, DUTY_LIMIT)
    return {
        "key": key,
        "name": name,
        "short": name[:4],
        "group": CUSTOM_GROUP,
        "desc": duty,
        "duty": duty,
        "model": clean_model(model),
        "stance": stance_for(name, duty),
        "custom": True,
    }


def clean_custom(raw: Any) -> List[Dict[str, Any]]:
    """存档里的自定义角色 → 干净条目。

    脏数据必须在这里挡住：重名会让讨论记录里两个人同名（账本按名字认投票人），
    空职责会让那位在会上一句话说不出来，而这两种错在页面上都看不出来。
    与内置角色重名的一律丢弃——想用「测试工程师」就选内置那个，别另造一个同名的。
    """
    if not isinstance(raw, (list, tuple)):
        return []
    out: List[Dict[str, Any]] = []
    seen_key, seen_name = set(_BY_KEY), {n.lower() for n in _BY_NAME}
    for item in raw:
        if not isinstance(item, dict) or len(out) >= MAX_CUSTOM_ROLES:
            continue
        name = _clean_text(item.get("name"), NAME_LIMIT)
        if not name or name.lower() in seen_name:
            continue
        key = str(item.get("key") or "").strip()
        # key 不合法就整条丢弃，不现场补一个：补出来的 key 每次读取都不同，
        # roles 里存的那个 key 永远对不上，那位角色会「凭空消失」且没有任何报错。
        if not _CUSTOM_KEY_RE.match(key) or key in seen_key:
            continue
        out.append(_custom_entry(key, name, item.get("duty"), item.get("model")))
        seen_key.add(key)
        seen_name.add(name.lower())
    return out


def _entry_from(item: Any, table: Dict[str, Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """一条输入 → 目录条目。认不出返回 None（宁可少一个人，也不编一个人）。"""
    if isinstance(item, dict):
        key = str(item.get("key") or "").strip()
        name = _clean_text(item.get("name"), NAME_LIMIT)
        if not name:
            return None
        if key in _BY_KEY:
            return _BY_KEY[key]
        if name in _BY_NAME:
            return _BY_NAME[name]
        if key in table:
            return table[key]
        # 内联定义（前端直接把 {key,name,duty} 传上来）：只要 key 合法就收。
        if not _CUSTOM_KEY_RE.match(key):
            return None
        return _custom_entry(key, name, item.get("duty"), item.get("model"))
    raw = str(item or "").strip()
    if not raw:
        return None
    if raw in _BY_KEY:
        return _BY_KEY[raw]
    if raw in _BY_NAME:
        return _BY_NAME[raw]
    return table.get(raw)


def _collect(items: Optional[Sequence[Any]], custom: Any = None) -> List[Dict[str, Any]]:
    """选择列表 → 有序条目：内置按目录序在前，自定义按用户添加序在后。

    顺序不许乱：同一份选择两次生成的讨论，区块顺序得一样，否则用户会以为
    「这次多了个人」——其实只是排序变了。
    """
    table = {e["key"]: e for e in clean_custom(custom)}
    for item in list(items or []) + list(custom or []):
        if isinstance(item, dict):
            entry = _entry_from(item, table)
            if entry:
                table.setdefault(entry["key"], entry)
    picked: List[Dict[str, Any]] = []
    seen = set()
    for item in items or []:
        entry = _entry_from(item, table)
        if entry and entry["key"] not in seen:
            seen.add(entry["key"])
            picked.append(entry)
    builtin = sorted((e for e in picked if not e.get("custom")), key=lambda e: _ORDER[e["key"]])
    return builtin + [e for e in picked if e.get("custom")]


def _as_key(item: Any) -> str:
    """把 key 或中文名都归一成 key；认不出的返回空串。

    旧存档与旧日志里存的是中文名（商业分析），新的落盘写 key（biz）。
    两种都要认，否则一升级，历史讨论记录里的 speaker 全部对不上目录。
    """
    entry = _entry_from(item, {})
    return entry["key"] if entry else ""


def normalize(items: Optional[Sequence[Any]] = None, custom: Any = None) -> List[str]:
    """任意输入 → 合法、去重、按目录顺序排列的 key 列表。"""
    return [e["key"] for e in _collect(items, custom)]


def specs(items: Optional[Sequence[Any]] = None, custom: Any = None,
          models: Optional[Dict[str, str]] = None) -> List[Dict[str, Any]]:
    """选择列表 → 带职责与模型的角色规格，供讨论层直接用（内置也有 duty，取 desc）。

    models 是内置角色的模型覆盖表（key → model）。自定义角色的模型存在条目自己身上，
    这张表不参与——否则用户改了内置的模型，两个同名配置会互相打架，以谁为准说不清。

    空输入保持 DEFAULT_ROLE_KEYS 的次序，不按目录序重排：老存档的讨论记录里
    「商业分析」一直在第一位，这里换个顺序，历史回放看起来就像换了个人先说话。
    """
    chosen = [_BY_KEY[k] for k in DEFAULT_ROLE_KEYS] if not items else _collect(items, custom)
    overrides = models or {}
    return [
        {
            "key": e["key"],
            "name": e["name"],
            "duty": e.get("duty") or e.get("desc") or "",
            "model": e.get("model") or clean_model(overrides.get(e["key"])),
            "custom": bool(e.get("custom")),
        }
        for e in chosen[:MAX_ROLES]
    ]


def resolve(items: Optional[Sequence[Any]] = None, custom: Any = None) -> List[str]:
    """落盘的 key → 讨论用的角色名（已截到上限）。

    空输入回退默认四角色：调用方大多只想知道「这一轮谁来说话」，
    没选过就该按默认口径走；「必须选过」是产品侧的闸门，由接口层判断，
    不该在这里抛异常——否则离线模板、测试、历史回放全都要先造一份角色表。
    """
    if not items:
        return default_names()
    return [e["name"] for e in _collect(items, custom)[:MAX_ROLES]] or default_names()


def is_known(name: Any, custom: Any = None) -> bool:
    return bool(_as_key(name)) or any(e["name"] == str(name or "").strip() for e in clean_custom(custom))


def stance_of(name: Any, custom: Any = None) -> str:
    entry = _entry_from(name, {e["key"]: e for e in clean_custom(custom)})
    return entry["stance"] if entry else ""


def name_of(key: Any, custom: Any = None) -> str:
    entry = _entry_from(key, {e["key"]: e for e in clean_custom(custom)})
    return entry["name"] if entry else ""


def default_names() -> List[str]:
    return [_BY_KEY[k]["name"] for k in DEFAULT_ROLE_KEYS]


def default_keys() -> List[str]:
    return list(DEFAULT_ROLE_KEYS)


def clamp_warning(items: Sequence[Any], custom: Any = None) -> str:
    """选得过多时的说明，用于回给接口层。没超上限返回空字符串。"""
    entries = _collect(items, custom)
    if len(entries) <= MAX_ROLES:
        return ""
    dropped = "、".join(e["name"] for e in entries[MAX_ROLES:])
    return f"最多 {MAX_ROLES} 个讨论角色，已忽略：{dropped}"


def catalog(custom: Any = None, models: Optional[Dict[str, str]] = None) -> List[Dict[str, Any]]:
    """给前端的专家库清单（不含提示词正文——那是后端实现细节）。

    自定义专家排在最后并带 custom 标记：前端要给它画「编辑 / 删除」，
    而这两颗按钮出现在内置专家上会让人以为能改「测试工程师」的职责。

    每项都带 model（空串＝跟随全局默认）。内置专家的职责来自目录、改不了，
    但用哪个模型是可配置的——同一场内，挑刺那位用推理模型、其余用快模型，
    是最省钱也最合理的分工。
    """
    overrides = models or {}
    items = [
        {
            "key": r["key"],
            "name": r["name"],
            "short": r["short"],
            "group": r["group"],
            "desc": r["desc"],
            "duty": r["desc"],
            "model": clean_model(overrides.get(r["key"])),
            "default": r["key"] in DEFAULT_ROLE_KEYS,
            "custom": False,
        }
        for r in ROLE_CATALOG
    ]
    items.extend(
        {
            "key": e["key"],
            "name": e["name"],
            "short": e["short"],
            "group": CUSTOM_GROUP,
            "desc": e["duty"],
            "duty": e["duty"],
            "model": e.get("model", ""),
            "default": False,
            "custom": True,
        }
        for e in clean_custom(custom)
    )
    return items
