"""Turn a short product idea into an editable, user-confirmed DesignSpec draft.

两条路径：
1. 模型路径（主）：把想法交给 LLM 扩成「产品名 / 目标 / 模块 / 需求 / 约束 / 验收」，
   支持任意领域——不依赖行业关键词表。产出仍是 Markdown 草稿，用户确认后才算数。
2. 快速模板（兜底）：未配置模型或调用失败时，只做结构引导 + 让用户勾选，
   绝不替用户编造功能。
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Sequence

from config import LLMConfig
from llm import DeepSeekClient, LLMError
from spec_parser import verify_roundtrip
import doc_templates
import roles as role_catalog  # 参会者是项目级选择，讨论层只负责按名单执行
import discussion as decision_ledger
from discussion import EXCHANGE_SYSTEM, RESTANCE_SYSTEM, STANCE_SYSTEM  # 讨论协议与账本同源


def draft_from_idea(idea: str, details: str = "", roles: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    idea = str(idea or "").strip()
    details = str(details or "").strip()
    if len(idea) < 3:
        raise ValueError("请至少用几个字描述你想做什么")
    if len(idea) > 4000 or len(details) > 6000:
        raise ValueError("想法或补充信息太长，请缩短后再试")

    # This interaction should feel immediate; do not wait for a remote model.
    # Only user-selected options are added to the draft in the next step.
    warning = ""
    mode = "快速模板"
    data: Dict[str, Any] = _fallback(idea, details)

    product = _string(data.get("product"), 100) or _guess_product(idea)
    goal = _string(data.get("goal"), 1000) or idea
    modules = _modules(data.get("modules"))
    non_functional = _strings(data.get("non_functional"), 20, 300)
    constraints = _strings(data.get("constraints"), 20, 300)
    acceptance = _strings(data.get("acceptance"), 20, 300)
    questions = _strings(data.get("questions"), 12, 300)
    purpose = _string(data.get("purpose"), 600)
    scope = _string(data.get("scope"), 800)
    terms = _strings(data.get("terms"), 8, 200)
    users = _strings(data.get("users"), 8, 60)
    scenarios = _strings(data.get("scenarios"), 6, 200)
    assumptions = _strings(data.get("assumptions"), 6, 200)
    interface = _strings(data.get("interface"), 6, 200)
    data_reqs = _strings(data.get("data"), 6, 200)
    other = _strings(data.get("other"), 6, 200)

    if not any(m["requirements"] for m in modules):
        modules = []
        questions = _dedupe([
            "请从上方选项中选择目标用户；不确定时可以先跳过。",
            "请勾选第一版确定需要的功能；不确定的功能先不要选。",
            "请选择已确定的平台和首期范围；不确定的内容可以跳过。",
            *questions,
        ])
    elif not questions:
        questions = ["请检查下面的规格草稿，确认功能范围和优先级符合你的想法。"]

    # 离线兜底：用户没写的章节用「只陈述已有输入」的默认陈述 + 显式不涉及说明补齐，
    # 不留（待补充）——否则这份草稿会被模板完整性门禁拦下，用户又没法在离线模式下补。
    features = [r["text"] for m in modules for r in m["requirements"]]
    derived = doc_templates.offline_doc_sections(product, goal, features, constraints)
    notes = dict(doc_templates.KIND_NOTE_TEXTS)
    markdown = _to_markdown(
        product, goal, modules, non_functional, constraints, acceptance,
        purpose=purpose or derived["purpose"], scope=scope or derived["scope"],
        terms=terms or [derived["terms"]], users=users or [derived["users"]],
        scenarios=scenarios, assumptions=assumptions or [derived["assumptions"]],
        interface=interface, data=data_reqs, other=other, questions=questions,
        section_notes=notes,
    )
    result = {
        "ok": True,
        "mode": mode,
        "warning": warning,
        "draft_markdown": markdown,
        "questions": questions,
        "choice_questions": choice_questions(idea),
        "choice_context": classify_idea(idea)["label"],
        "has_requirements": bool(modules),
        "notice": "先选定你确认的用户、功能和范围，选项会自动写入规格摘要。",
    }
    result.update(discussion_template(idea, roles))
    result["selected_proposal"] = ""
    return result


def classify_idea(idea: str) -> Dict[str, Any]:
    """Choose suggestions from the idea's topic; everything remains opt-in."""
    profiles = [
        ("餐饮点单", r"点餐|订餐|外卖|餐饮|食堂|餐厅|菜品", ["顾客", "餐厅/商家", "配送人员", "平台运营人员"], ["浏览菜单和菜品", "搜索菜品", "加入购物车并提交订单", "在线支付", "查看订单状态", "商家管理菜单和订单", "优惠券或促销活动"], ["微信小程序", "手机 App", "Web 网站"], ["先完成从选菜到下单的流程", "先服务一家门店", "支持多门店", "暂不确定"]),
        ("网上购物", r"购物|商城|电商|买东西|商品|网购|淘宝|京东|拼多多", ["买家", "商家", "仓库/发货人员", "平台运营人员"], ["浏览商品", "搜索和筛选商品", "加入购物车", "提交订单并支付", "查看物流和订单", "商家管理商品和库存", "优惠券或促销活动"], ["微信小程序", "手机 App", "Web 网站"], ["先支持一个商家", "先打通购物下单流程", "支持多商家", "暂不确定"]),
        ("内容社区", r"社区|短视频|笔记|社交|论坛|内容平台|分享生活|小红书|抖音|快手|哔哩哔哩|(?i:b站)|微博|知乎|公众号", ["内容浏览者", "内容创作者", "社区管理员", "多种用户"], ["浏览推荐内容", "发布图文或视频", "搜索和筛选内容", "点赞、收藏或评论", "关注用户", "个人主页", "内容审核与管理"], ["手机 App", "微信小程序", "Web 网站"], ["先做内容浏览和发布", "先服务一个兴趣主题", "加入互动功能", "暂不确定"]),
        ("学习教育", r"学习|教育|课程|作业|课堂|考试|培训|辅导|背单词", ["学生/学习者", "老师/讲师", "家长", "教务管理人员"], ["浏览课程或学习资料", "报名或加入课程", "学习进度记录", "练习与提交作业", "测验和成绩反馈", "老师发布内容", "学习提醒"], ["微信小程序", "手机 App", "Web 网站"], ["先完成一个课程的学习流程", "先服务一个班级", "先提供练习和反馈", "暂不确定"]),
        ("出行旅游", r"旅游|旅行|出行|景点|攻略|酒店|订房|车票|机票", ["游客/旅客", "酒店或商家", "导游/服务人员", "平台运营人员"], ["浏览景点或行程", "搜索目的地和服务", "收藏旅行计划", "预订酒店或门票", "查看订单和行程", "发布评价", "商家管理服务"], ["手机 App", "微信小程序", "Web 网站"], ["先覆盖一个目的地", "先完成查询和预订流程", "先做行程规划", "暂不确定"]),
        ("预约服务", r"预约|预订|挂号|排期|理发|维修|家政|咨询", ["预约用户", "服务提供者", "门店管理员", "平台运营人员"], ["浏览服务项目", "选择时间并提交预约", "查看或取消预约", "接收预约状态通知", "在线支付", "服务方管理预约和排期"], ["微信小程序", "手机 App", "Web 网站"], ["先服务一家门店", "先完成预约和取消流程", "支持多个服务人员", "暂不确定"]),
        ("健康运动", r"健康|健身|运动|跑步|饮食|体重|康复|医疗|问诊", ["普通用户/患者", "教练/医生", "机构管理员", "多种用户"], ["记录身体或运动数据", "查看趋势和统计", "制定训练或健康计划", "预约教练或医生", "接收计划提醒", "服务人员管理方案"], ["手机 App", "微信小程序", "Web 网站"], ["先围绕一个健康目标", "先完成记录和查看流程", "先服务个人用户", "暂不确定"]),
        ("任务与效率", r"待办|任务管理|日程|日历|笔记|备忘|效率|时间管理|清单", ["个人用户", "团队成员", "团队负责人", "多种用户"], ["创建和编辑任务", "设置截止时间和提醒", "按状态或日期查看", "记录笔记和附件", "与成员共享任务", "统计完成情况"], ["Web 网站", "手机 App", "微信小程序"], ["先完成个人任务闭环", "先支持一个小团队", "先做提醒和状态管理", "暂不确定"]),
        ("项目协作", r"项目管理|团队协作|协同|看板|研发管理|项目进度", ["项目成员", "项目负责人", "访客/评审人", "团队管理员"], ["创建项目和任务", "分配负责人和截止日期", "查看任务看板", "记录讨论和文件", "跟踪进度和风险", "配置成员权限"], ["Web 网站", "桌面端", "手机 App"], ["先服务一个项目组", "先完成任务分配和进度跟踪", "先做看板和提醒", "暂不确定"]),
        ("游戏", r"游戏|玩家|关卡|角色扮演|竞技", ["玩家", "游戏运营人员", "内容/关卡设计人员", "多种用户"], ["创建角色或开始游戏", "完成核心玩法", "关卡或任务进度", "保存游戏进度", "玩家互动或排行榜", "运营活动管理"], ["手机 App", "PC 客户端", "Web 游戏"], ["先完成一段核心玩法", "先做单人体验", "先加入多人互动", "暂不确定"]),
        ("校园信息服务", r"校园|失物招领|社团|校内|宿舍", ["学生", "老师/教职工", "校园管理员", "多种用户"], ["发布信息或需求", "浏览和搜索校内信息", "联系发布者", "收藏和订阅信息", "举报不实内容", "管理员审核信息"], ["微信小程序", "手机 App", "Web 网站"], ["先面向一个学校", "先完成发布和查找流程", "先加入消息提醒", "暂不确定"]),
    ]
    for label, pattern, users, features, platforms, scopes in profiles:
        if re.search(pattern, idea):
            return {"label": label, "users": users, "features": features, "platforms": platforms, "scopes": scopes}

    product = _guess_product(idea)
    return {
        "label": f"按「{product}」生成的通用建议",
        "users": ["直接使用产品的人", "提供内容或服务的人", "产品管理员", "多种用户"],
        "features": [f"浏览{product}相关内容或服务", f"搜索和筛选{product}相关信息", f"发布或提交{product}相关内容", f"处理{product}相关请求", "查看进度或结果", "接收状态提醒", "管理员维护内容和用户"],
        "platforms": ["Web 网站", "微信小程序", "手机 App", "暂不确定"],
        "scopes": [f"先完成{product}最核心的使用流程", "先面向一类用户", "先支持一个场景或区域", "暂不确定"],
    }


DRAFT_SYSTEM = """你是多智能体讨论的主持人（Moderator）。第一轮讨论已经真实发生：输入里的 debate 是各位参会角色各自独立发言（views）与互评（critiques）的完整实录。你负责基于这场辩论产出可执行的规格，只输出 JSON。

字段（与《需求规格说明书》9 章一一对应，每一章都必须写出实质内容）：
product：产品名，20 字内，不要带书名号。
purpose：字符串，1.1 目的，1–2 句：这份规格要解决什么问题、给研发/测试/验收谁看。
scope：字符串，1.2 范围：本期做什么、明确不做什么。
terms：数组，1.3 术语与缩写，0–5 条，每条写成「术语：解释」；没有就写 ["本期无特殊术语与缩写"]。
goal：一句话目标，含目标用户与核心价值（2.1 产品目标）。
users：数组，2–4 类主要使用者，写短名称（如「留学生」「授课教师」「助教」），用于 2.2 目标用户。
scenarios：数组，2–4 条典型使用场景，每条一句话（2.2 目标用户与场景）。
assumptions：数组，2–4 条，2.3 假设与依赖：前提假设与外部依赖。
modules：数组，6–8 个，每项 {"name": 模块名, "summary": 一句话说明, "requirements": [{"text": 需求, "priority": "P0|P1|P2", "quote": 用户原话片段}]}。
non_functional：数组，2–4 条，4 非功能需求：可验证的指标（性能/安全/隐私/可用性/兼容性/容量），写清阈值或口径，如「章节答疑首字返回 ≤5 秒」「上传资料仅本人可见」。
interface：数组，1–3 条，5 接口需求：外部系统、协议、数据交换要求（如大模型 API、文件存储、OCR 服务）；确实无外部对接写 ["本期不涉及：全部功能本地完成，不依赖第三方系统"]。
data：数组，1–3 条，6 数据需求：数据实体、关键字段、保存期限、精度与可见范围（如上传的 PDF、OCR 文本与页序映射、章节范围）。
constraints：数组，技术或范围约束，2–4 条（7.1 约束）。
other：数组，0–3 条，7.2 其他需求；没有就留空数组。
acceptance：数组，整体验收条件，3–5 条（8 验收标准）。
questions：数组，只列真正需要用户拍板的点，0–3 条（9.1 待确认问题）；凡是你按「默认约定」补的章节口径，在这里用一句话请用户确认；不要问能自己判断的事。
platforms：数组，1–3 个建议平台。
proposals：数组，2–3 个可比较的建设方案，每项 {"name": 方案名, "goal": 一句话目标, "capabilities": [核心能力 3–5 条], "boundary": [边界，不做的事 2–4 条], "risks": [主要风险 2–4 条], "conditions": 适用条件一句话}。
evaluations：数组，3–6 条评价记录，每项 {"role": 评价角色（参会角色之一）, "proposal": 被评方案名, "verdict": "支持|质疑", "comment": 评价内容, "risk": {"content": 风险或分歧点, "severity": "高|中|低", "trigger": 触发条件, "need_human": true|false}}；至少有一条「质疑」，comment 必须引用互评或观点里的具体内容，点明与哪个方案存在分歧。
open_questions：数组，讨论后仍未决、需要用户拍板的问题，2–4 条。

硬性要求：
0. 每一章都要有实质内容，严禁留空，严禁输出「（待补充）」「待填写」这类占位语。讨论没谈到的章节（尤其非功能、接口、数据、目标用户、假设）要按该产品类型的工程基线补全，并标注「默认约定，待确认」同时写进 questions；确实不涉及的章节写成「本期不涉及：理由」。
1. 每个模块 3–4 条需求，需求必须写成「谁 + 对什么对象 + 做什么 + 得到什么结果」，可被判定是否完成。
2. 严禁通用空话：不许出现「浏览核心内容」「提交核心操作」「查看处理进度」「管理个人信息」「注册或登录」这类不针对本产品的表述。
3. 模块名必须来自这段想法里的业务对象（例如"宠物档案""疫苗记录""寄养预约"），不能是"用户模块""核心模块""业务模块"。
4. 想法里没提到的功能不要凭空加；确实需要但没提的，写进 questions 让用户确认。
4.1 每条需求都必须带 quote：逐字抄用户原话或用户勾选过的选项，一个字都不许改写、概括或拼接。找不到可引用的原话，就不要写这条需求——宁可少写一条，也不要编一句出处。
5. 优先级只用 P0/P1/P2：P0 是本产品不做就不能用的，P1 是首版应有，P2 是可延后。
6. proposals 之间要有真实差异（范围、能力或实现方式不同，不能只是换个名字）；方案取舍必须尊重 debate 里的互评结论——被反驳的思路不要原样进方案；evaluations 必须针对 proposals 里的方案名评价。
7. 默认生成的规格草稿对应 proposals 的第一个方案；如果用户消息里指定了已选方案，则规格必须对齐该方案的能力与边界。
8. 风险必须写全：content（风险内容）、severity（高/中/低）、trigger（什么情况下会发生）、need_human（是否需要人裁决）。没有风险的点，risk.content 留空字符串。
9. non_functional / interface / data 不是凑数项：必须针对这个产品真实会碰到的性能、隐私、文件、模型调用等口径，不许只写「性能好」「安全可靠」这类空话。"""

ROLE_VIEW_SYSTEM = """你是多智能体讨论中的一位独立参会者。此刻讨论室里只有你和你的角色，你看不到、也不该猜测其他角色会说什么。基于你的专业立场对这个想法独立发言，只输出 JSON。

字段：
points：数组，2–3 条观点，每项 {"content": 观点, "basis": 依据（引用想法原文片段或由它推导的事实）, "risk": {"content": 风险或待确认项, "severity": "高|中|低", "trigger": 触发条件, "need_human": true|false}}。
direction：一句话主张：你认为第一版应该怎么建（范围怎么取舍）。

硬性要求：
1. 观点必须针对这个想法的具体业务对象，严禁「关注用户体验」「注意技术风险」这类放之四海皆准的空话。
2. 想法里没提的事实不要编造；不确定的写进 risk（need_human=true 表示要用户拍板）。
3. 没有风险的点 risk.content 留空字符串。"""

# 各角色的独立发言立场（附在系统提示后，只约束视角不提供事实）。
# 立场正文在 roles.py：角色是项目级可选项，立场跟着角色走，不在这里另抄一份。
ROLE_STANCES = {r["name"]: r["stance"] for r in role_catalog.ROLE_CATALOG}

CRITIQUE_SYSTEM = """你是多智能体讨论的互评环节参会者。其他角色刚刚独立给出了观点（你自己的观点不在其中），你要逐条审查他们的观点并表态。只输出 JSON。

字段：
critiques：数组，1–3 条，每项 {"target_role": 被评角色, "stance": "支持|反驳|补充", "content": 评语, "risk": {"content": 风险或待确认项, "severity": "高|中|低", "trigger": 触发条件, "need_human": true|false}}。

硬性要求：
1. target_role 只能是下面给你看的角色，不能是自己。
2. 零历史冷审：只依据 peers 里给出的观点与想法原文，不猜测其他角色会说什么，不引用未提供的聊天记录；禁止 @ 其他角色或互相带节奏。
3. content 必须复述对方观点的关键词再表态，不许「同意楼上」式空泛；反驳必须给理由和替代建议。
4. 支持也要说出支持的具体依据，不是客套。没有风险的点 risk.content 留空字符串。"""

RISK_LEVELS = ("高", "中", "低")
STANCES = ("支持", "反驳", "补充")

AGENDA_SYSTEM = """你是多智能体讨论的主持人，负责把各方立场合并成一份决策点清单。只输出 JSON。

字段：
points：数组，3–6 个决策点，每项 {"title": 短标题（不超过 12 字）, "question": 要决定什么, "options": ["候选一", "候选二"], "raised_by": 提出者角色}。

硬性要求：
1. 只保留**影响实现、必须由会议了结**的问题。界面配色、命名风格这类实现细节不要列为决策点。
2. 各方立场一致、无需选择的内容不要列——列了也只会被全票通过，白占一轮。
3. 每个决策点必须有明确的问题和至少两个候选项；只有唯一做法的不是决策点，是结论。
4. raised_by 必须是下面给出的参会角色之一。
5. 决策点要来自想法里的具体业务对象，严禁「是否要做移动端」这类放之四海皆准的问题。"""

# 作业一规定的四个讨论角色，作为**默认口径**：老项目、没选过角色的项目都走这一组。
# 项目可以另选（roles.py 的目录），但默认值不许动——否则历史讨论记录解读不了。
DISCUSSION_ROLES = tuple(role_catalog.default_names())
EVAL_VERDICTS = ("支持", "质疑")

# 用户最容易被"套模板"的地方：这些空话一旦占比过高，说明模型没读懂想法
GENERIC_PHRASES = ("浏览核心内容", "提交核心操作", "查看处理进度", "管理个人信息", "核心内容或服务")
MODULE_NOISE_RE = re.compile(r"^\s*(?:\d{1,2}\s*[.、)）]|[（(]\s*\d{1,2}\s*[)）]|[一二三四五六七八九十]{1,3}\s*[、.）)])\s*")


def draft_from_idea_llm(idea: str, details: str = "", llm_cfg: Optional[LLMConfig] = None,
                        proposal: str = "", roles: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    """模型路径：任意领域想法 → 真多体讨论（三阶段）→ 建设方案 + 多方评价 + 规格草稿。

    讨论不是一次调用让模型同时扮演多个角色，而是：
      R1a 独立发言：每个角色一次独立调用，互相不可见（N 次）；
      R1b 互评：每角色看到别人的观点后独立表态 支持/反驳/补充（N 次）；
      R2 收敛：主持人看着完整辩论稿生成规格/方案/评价（1 次）；
      之后 build_draft 还有第三轮 rebuttals+consensus（由 app.py 编排）。
    roles 是项目选定的参会角色；传空则用默认四角色（作业一口径）。
    proposal 非空时表示用户已从方案中选定了一个，规格对齐该方案重新生成。
    任一角色调用最终失败即抛 LLMError（由调用方降级到快速模板），不返回半成品。
    """
    import time as _time

    idea = str(idea or "").strip()
    details = str(details or "").strip()
    proposal = str(proposal or "").strip()[:120]
    # 参会角色：项目选过就按项目走，没选过（或传空）回退默认四角色。
    # 名单在这里定死一次，后面所有阶段都只看这一份——中途再各自 resolve，
    # 一旦两处取到不同结果，就会出现「A 发言了但没被记票」这种自相矛盾的记录。
    role_names = role_catalog.resolve(roles)
    # 立场表：内置查目录，自定义角色的立场由用户写的那句职责现拼（见 _stance_map）。
    stances = _stance_map(roles)
    if len(idea) < 3:
        raise ValueError("请至少用几个字描述你想做什么")
    if len(idea) > 4000 or len(details) > 6000:
        raise ValueError("想法或补充信息太长，请缩短后再试")
    if llm_cfg is None or not llm_cfg.available:
        raise LLMError("未配置 DEEPSEEK_API_KEY，无法用模型生成规格")

    client = DeepSeekClient(llm_cfg)
    # 每位专家可以配自己的模型；主持人（议程/交锋）始终用全局默认。
    model_map = _model_map(roles)
    client_for = _client_factory(llm_cfg, model_map)
    idea_payload = json.dumps({"idea": idea, "details": details}, ensure_ascii=False)
    call_log: List[Dict[str, Any]] = []

    # —— R1a 独立发言：每个角色各自独立调用，互相不可见 ——
    views: Dict[str, Dict[str, Any]] = {}
    for role in role_names:
        t0 = _time.time()
        data = client_for(role).chat_json(
            ROLE_VIEW_SYSTEM + "\n\n" + stances.get(role, ""),
            idea_payload,
        )
        call_log.append({"stage": "propose", "role": role, "model": model_map.get(role) or llm_cfg.model,
                         "ms": int((_time.time() - t0) * 1000)})
        v = _view(data)
        if not v["points"]:
            raise LLMError(f"{role}角色没有给出有效观点")
        views[role] = v

    # —— R1a2 议程 + R1a3 逐点表决：把「各说各的」变成「哪一条还没定」 ——
    # 这一步是收敛的前提。整篇文档没法被表决：「这份规格行不行」永远有人既同意一部分
    # 又反对另一部分，最后只能输出平均意见。合并成 3–6 个决策点，才谈得上逐点结算。
    positions = [
        {"role": role, "points": views[role]["points"], "direction": views[role]["direction"]}
        for role in role_names
    ]
    ledger: List[Dict[str, Any]] = []
    ledger_error = ""
    ledger_warning = ""
    try:
        t0 = _time.time()
        agenda = client.chat_json(
            AGENDA_SYSTEM,
            json.dumps({"idea": idea, "details": details, "positions": positions}, ensure_ascii=False),
        )
        call_log.append({"stage": "agenda", "role": "Moderator", "model": llm_cfg.model, "ms": int((_time.time() - t0) * 1000)})
        ledger = decision_ledger.merge_points(_agenda_points(agenda, role_names), round_no=1)
        if not ledger:
            ledger_error = "主持人没有给出可表决的决策点（标题为空或候选项不足两个）"
        elif len(ledger) < 3:
            # 点太少说明分歧被合并掉了：两个点里塞十个争议，表决等于没做。
            ledger_warning = f"只合出 {len(ledger)} 个决策点，低于 3 个，可能有分歧被合并掩盖"
        if ledger:
            point_view = [
                {"index": p["index"], "title": p["title"], "question": p["question"], "options": p["options"]}
                for p in ledger
            ]
            for role in role_names:
                t0 = _time.time()
                data = client_for(role).chat_json(
                    STANCE_SYSTEM + f"\n\n你的角色是「{role}」：{stances.get(role, '')}",
                    json.dumps({"idea": idea, "points": point_view, "positions": positions},
                               ensure_ascii=False),
                )
                call_log.append({"stage": "stance", "role": role,
                                 "model": model_map.get(role) or llm_cfg.model,
                                 "ms": int((_time.time() - t0) * 1000)})
                decision_ledger.apply_stances(ledger, voter=role, stances=_stances(data), round_no=1)
    except (LLMError, ValueError) as exc:
        # 表决环节失败不拖垮整场讨论：账本留空，其余阶段照常走完。
        # 让整个流程因为"多了一步"而更容易失败，是改造最容易犯的错。
        ledger_error = _string(exc, 200)
        ledger = []

    # 结算由确定性代码做，不看模型怎么说自己收敛了——propose 与 decide 分离。
    voters = list(role_names)
    if ledger:
        settle_result = decision_ledger.settle(ledger, rule=decision_ledger.DEFAULT_RULE, voters=voters)
    else:
        settle_result = {"agreed": [], "deferred": [], "open": [], "rule": decision_ledger.DEFAULT_RULE}

    # —— R1a4 多轮交锋：只吵还没定的点，改立场必须指明被哪条论据说服 ——
    # 一轮表态只能暴露分歧，不能消解分歧：没人知道别人为什么反对。
    # 交锋补上"为什么"，重新表态检验"论据是否真的改变了主意"。
    debate_rounds: List[Dict[str, Any]] = []
    if ledger:
        for round_no in range(1, decision_ledger.MAX_DEBATE_ROUNDS + 1):
            plan = decision_ledger.round_plan(ledger, voters, round_no=round_no)
            if plan["stop"]:
                debate_rounds.append({"round": round_no, "skipped": plan["reason"]})
                break
            contested = [p for p in ledger if str(p.get("index")) in plan["points"]]
            try:
                t0 = _time.time()
                data = client.chat_json(
                    EXCHANGE_SYSTEM,
                    json.dumps({
                        "idea": idea,
                        "round": round_no,
                        "points": [_point_for_debate(p, voters) for p in contested],
                    }, ensure_ascii=False),
                )
                call_log.append({"stage": f"exchange{round_no}", "role": "Moderator", "model": llm_cfg.model,
                                 "ms": int((_time.time() - t0) * 1000)})
                added = 0
                for row in _exchanges(data, role_names):
                    if decision_ledger.add_exchange(
                        ledger, point_index=row["index"], speaker=row["speaker"],
                        kind=row["kind"], content=row["content"], target=row["target"],
                        round_no=round_no,
                    ):
                        added += 1
                if added == 0:
                    # 交锋没产出新论据：再来一轮只是复述，直接停。
                    debate_rounds.append({"round": round_no, "skipped": "交锋没有产出新论据，不再空转"})
                    break

                for role in role_names:
                    t0 = _time.time()
                    data = client_for(role).chat_json(
                        RESTANCE_SYSTEM + f"\n\n你的角色是「{role}」：{stances.get(role, '')}",
                        json.dumps({
                            "idea": idea,
                            "round": round_no,
                            "your_role": role,
                            "points": [_point_for_debate(p, voters) for p in contested],
                        }, ensure_ascii=False),
                    )
                    call_log.append({"stage": f"restance{round_no}", "role": role,
                                     "model": model_map.get(role) or llm_cfg.model,
                                     "ms": int((_time.time() - t0) * 1000)})
                    decision_ledger.apply_stances(
                        ledger, voter=role, stances=_restances(data), round_no=round_no + 1)

                settle_result = decision_ledger.settle(
                    ledger, rule=decision_ledger.DEFAULT_RULE, voters=voters,
                    exchanges=decision_ledger.exchange_counts(ledger),
                )
                debate_rounds.append({
                    "round": round_no,
                    "exchanges": added,
                    "agreed": list(settle_result["agreed"]),
                    "deferred": list(settle_result["deferred"]),
                    "open": list(settle_result["open"]),
                    "changed": [
                        {"voter": c["voter"], "index": c["index"], "because": c.get("because", "")}
                        for c in decision_ledger.stance_changes(ledger)
                        if c.get("round") == round_no + 1
                    ],
                })
            except (LLMError, ValueError) as exc:
                # 同表决环节：多一步不该让整场讨论更容易失败。
                ledger_error = ledger_error or _string(exc, 200)
                debate_rounds.append({"round": round_no, "error": _string(exc, 160)})
                break

    # 收敛结论按账本的最终状态重算：多轮之后 settle 的增量结果已经不完整了。
    # 先做一次终局结算，把"问过了仍是全员缺信息"的点转成待定——否则它们会永远
    # 停在未了结，报告里看着像"还有分歧"，其实是"还缺资料"。
    if ledger:
        decision_ledger.settle(
            ledger, rule=decision_ledger.DEFAULT_RULE, voters=voters,
            exchanges=decision_ledger.exchange_counts(ledger),
        )
        settle_result = {
            "agreed": [str(p.get("index")) for p in ledger if p.get("status") == decision_ledger.STATUS_AGREED],
            "deferred": [str(p.get("index")) for p in ledger if p.get("status") == decision_ledger.STATUS_DEFERRED],
            "open": [str(p.get("index")) for p in ledger if p.get("status") == decision_ledger.STATUS_OPEN],
            "rule": decision_ledger.DEFAULT_RULE,
        }
    ledger_report = decision_ledger.build_ledger(ledger, rule=decision_ledger.DEFAULT_RULE, voters=voters)
    ledger_report["rounds"] = debate_rounds
    # 吵完之后还挂着未了结的点：不许静默收尾，交给人工三选一。
    # 这一步只是"提问"，不改状态——真正的落盘要等外部选定并调用 apply_escalation。
    # allow_continue=False：这条路径一次跑完，没有轮次游标可放宽，
    # 摆一个「再吵一轮」的按钮只会变成点了没反应。
    rounds_used = sum(1 for item in debate_rounds if "exchanges" in item)
    escalation = decision_ledger.escalation(
        ledger_report, rounds_used=rounds_used, allow_continue=False,
    )

    # —— R1b 互评：每角色看到别人的观点后独立表态 ——
    critiques: List[Dict[str, Any]] = []
    for role in role_names:
        peers = {r: {"points": views[r]["points"], "direction": views[r]["direction"]}
                 for r in role_names if r != role}
        t0 = _time.time()
        data = client_for(role).chat_json(
            CRITIQUE_SYSTEM + f"\n\n你的角色是「{role}」。",
            json.dumps({"idea": idea, "peers": peers}, ensure_ascii=False),
        )
        call_log.append({"stage": "critique", "role": role,
                         "model": model_map.get(role) or llm_cfg.model,
                         "ms": int((_time.time() - t0) * 1000)})
        critiques.extend(_critiques(data, role, role_names))
    if len(critiques) < 2:
        raise LLMError("互评有效记录过少，讨论没有真实交锋")

    # —— R2 主持人：带完整辩论稿生成规格 ——
    discussion = [
        {"role": role, "points": views[role]["points"], "direction": views[role]["direction"]}
        for role in role_names
    ]
    user_payload: Dict[str, Any] = {
        "idea": idea,
        "details": details,
        "debate": {"views": discussion, "critiques": critiques},
    }
    # 把账本交给主持人：已了结的点按结论写，待定的点如实写分歧，不要替用户决定。
    # 不塞全量表态（那是给前端看的证据），只给状态和结论，避免提示词膨胀。
    if ledger_report.get("points"):
        user_payload["decision_points"] = [
            {
                "index": row["index"],
                "title": row["title"],
                "status": row["status_label"],
                "表态": "、".join(f"{k}{v}" for k, v in (row["tally"] or {}).items()) or "无人表态",
                "异议": next((s["reason"] for s in row["stances"]
                              if s["level"] in (decision_ledger.LEVEL_OPPOSE, decision_ledger.LEVEL_NEED_INFO)
                              and s["reason"]), ""),
            }
            for row in ledger_report["points"]
        ]
    if proposal:
        user_payload["selected_proposal"] = proposal
    def _parse_moderator(data: Dict[str, Any]) -> Dict[str, Any]:
        product = _string(data.get("product"), 40) or _guess_product(idea)
        goal = _string(data.get("goal"), 1000) or idea
        modules = _modules(data.get("modules"))
        for module in modules:
            module["name"] = MODULE_NOISE_RE.sub("", module["name"]).strip() or "功能模块"
        modules = _clean_modules(modules)
        total = sum(len(m["requirements"]) for m in modules)
        if len(modules) < 3 or total < 8:
            raise LLMError(f"模型只给出 {len(modules)} 个模块、{total} 条需求，覆盖不足，已退回模板")
        generic = sum(1 for m in modules for r in m["requirements"] if any(p in r["text"] for p in GENERIC_PHRASES))
        if generic > max(1, total // 3):
            raise LLMError(f"{generic}/{total} 条需求是通用空话，没有针对这个想法，已退回模板")
        return {
            "product": product, "goal": goal, "modules": modules, "total": total,
            "purpose": _string(data.get("purpose"), 600),
            "scope": _string(data.get("scope"), 800),
            "terms": _strings(data.get("terms"), 8, 200),
            "users": _strings(data.get("users"), 5, 40),
            "scenarios": _strings(data.get("scenarios"), 6, 200),
            "assumptions": _strings(data.get("assumptions"), 6, 200),
            "non_functional": _strings(data.get("non_functional"), 6, 200),
            "interface": _strings(data.get("interface"), 6, 200),
            "data": _strings(data.get("data"), 6, 200),
            "constraints": _strings(data.get("constraints"), 6, 200),
            "other": _strings(data.get("other"), 6, 200),
            "acceptance": _strings(data.get("acceptance"), 8, 200),
            "questions": _strings(data.get("questions"), 6, 300),
            "platforms": _strings(data.get("platforms"), 4, 30),
            "proposals": _proposals(data.get("proposals")),
            "open_questions": _strings(data.get("open_questions"), 4, 200),
            "raw": data,
        }

    def _template_gaps(fields: Dict[str, Any]) -> List[str]:
        """模型输出里仍是空白的模板章节：一次补全重试的确定性依据。"""
        checks = (
            ("1.1 目的", bool(fields["purpose"])),
            ("1.2 范围", bool(fields["scope"])),
            ("1.3 术语与缩写", bool(fields["terms"])),
            ("2.2 目标用户与场景", bool(fields["users"] or fields["scenarios"])),
            ("2.3 假设与依赖", bool(fields["assumptions"])),
            ("4 非功能需求", bool(fields["non_functional"])),
            ("5 接口需求", bool(fields["interface"])),
            ("6 数据需求", bool(fields["data"])),
            ("7.1 约束", bool(fields["constraints"])),
            ("8 验收标准", bool(fields["acceptance"])),
        )
        return [label for label, filled in checks if not filled]

    feedback = ""
    best: Optional[Dict[str, Any]] = None
    for attempt in range(2):
        payload = dict(user_payload)
        if feedback:
            payload["completeness_feedback"] = feedback
        t0 = _time.time()
        try:
            data = client.chat_json(DRAFT_SYSTEM, json.dumps(payload, ensure_ascii=False))
        except Exception:
            # 补全重试失败不该丢掉已经拿到的首版草稿。
            if attempt == 0:
                raise
            break
        call_log.append({"stage": "moderate" if attempt == 0 else "moderate_fill", "role": "Moderator",
                         "model": llm_cfg.model, "ms": int((_time.time() - t0) * 1000)})
        if isinstance(data, dict) and isinstance(data.get("spec"), dict):
            data = data["spec"]
        if not isinstance(data, dict):
            if attempt == 0:
                raise LLMError("模型返回的不是规格对象")
            break
        try:
            parsed_fields = _parse_moderator(data)
        except LLMError:
            if attempt == 0:
                raise
            break
        gaps = _template_gaps(parsed_fields)
        parsed_fields["gaps"] = gaps
        if best is None or len(gaps) < len(best["gaps"]):
            best = parsed_fields
        if not gaps:
            break
        # 一次补全重试：只要求补齐空白章节，其余内容按上一次结果保持完整。
        feedback = (
            "上一次输出的需求规格里，以下章节没有给出实质内容：" + "、".join(gaps)
            + "。请补齐这些章节后重新输出完整 JSON：每一章都要有具体内容；"
              "按工程基线默认定下的口径标注「默认约定，待确认」并写进 questions；"
              "确实不涉及的章节写明「本期不涉及：理由」。"
        )
    if best is None:
        raise LLMError("模型没有返回可用的规格草稿")
    fields = best
    product = fields["product"]
    goal = fields["goal"]
    modules = fields["modules"]
    total = fields["total"]
    non_functional = fields["non_functional"]
    constraints = fields["constraints"]
    acceptance = fields["acceptance"]
    questions = fields["questions"]
    users = fields["users"]
    platforms = fields["platforms"]

    if not acceptance:
        acceptance = ["按模块逐条走查，每条 P0 需求都能在界面上被验证", "换一个完全不相关领域的产品规格，本流程仍可直接运行"]
    if not questions:
        questions = ["请检查模块划分是否覆盖了你想做的事情；没有的请补，多余的请删。"]

    # 讨论记录来自真实的多角色独立调用，而不是主持人一次扮演；direction 一并带给前端
    proposals = fields["proposals"]
    evaluations = _evaluations(fields["raw"].get("evaluations"), {p["name"] for p in proposals}, role_names)
    open_questions = fields["open_questions"]

    notes = {"other": "本期不涉及：讨论未提出其他补充需求。"} if not fields["other"] else None
    markdown = _to_markdown(
        product, goal, modules, non_functional, constraints, acceptance,
        purpose=fields["purpose"], scope=fields["scope"], terms=fields["terms"],
        users=users, scenarios=fields["scenarios"], assumptions=fields["assumptions"],
        interface=fields["interface"], data=fields["data"], other=fields["other"],
        questions=questions, section_notes=notes,
    )
    # 生成端与解析端对账：下游按 markdown 重新切需求，条数和优先级必须对得上
    audit = verify_roundtrip(markdown, len(modules), total)
    warning = ""
    if audit["gaps"]:
        warning = "草稿自检未完全对齐：" + "；".join(audit["gaps"])
    if fields["gaps"]:
        warning = (warning + "；" if warning else "") + "模型补全后仍有空白章节：" + "、".join(fields["gaps"])
    return {
        "ok": True,
        "mode": "模型生成（多体讨论）",
        "source": "llm",
        "warning": warning,
        "draft_markdown": markdown,
        "questions": questions,
        "choice_questions": _llm_choice_questions(users, platforms),
        "has_requirements": True,
        "stats": {"modules": len(modules), "requirements": total},
        "parse_audit": audit,
        "discussion": discussion,
        "critiques": critiques,
        "debate_meta": {
            "flow": _flow_text(call_log),
            "independent_calls": len(call_log),
            "calls": call_log,
        },
        "decision_points": ledger_report,
        "decision_points_md": decision_ledger.render_markdown(
            ledger_report, product, options=escalation.get("options") or None,
        ),
        "decision_settle": settle_result,
        "debate_rounds": debate_rounds,
        "escalation": escalation,
        "ledger_error": ledger_error,
        "ledger_warning": ledger_warning,
        "proposals": proposals,
        "evaluations": evaluations,
        "open_questions": open_questions,
        "selected_proposal": proposal or (proposals[0]["name"] if proposals else ""),
        "notice": _ledger_notice(ledger_report, ledger_error, len(call_log), len(proposals)),
    }


def _ledger_notice(report: Dict[str, Any], error: str, calls: int, proposals: int) -> str:
    """把"讨论完没完"写成一句人话，而不是只报调用次数。

    统计分开报：已了结写进规格，待定进"待确认问题"，未了结要人来定。
    只报一个百分比会把这三件处理方式完全不同的事糊成一个数字。
    """
    stats = report.get("stats") or {}
    if error:
        return f"已完成多体讨论（{calls} 次独立调用，{proposals} 个方案），但决策点表决未完成：{error}"
    if not stats.get("points"):
        return f"已完成多体讨论（{calls} 次独立调用，{proposals} 个方案），本轮没有产生可表决的决策点。"
    notice = (
        f"已完成多体讨论（{calls} 次独立调用，{proposals} 个方案）。"
        f"共 {stats['points']} 个决策点：已了结 {stats['agreed']} 个、"
        f"待定 {stats['deferred']} 个（信息缺口，进待确认问题）、未了结 {stats['open']} 个（需你拍板）。"
    )
    if stats.get("open"):
        # 把"需要你做什么"写进同一句话里，否则这句提示会被读成"已结束"。
        notice += "未了结的点请你三选一：带着分歧整合 / 追加一轮讨论 / 授权主持人裁决。"
    return notice


def _stance_map(roles: Optional[Sequence[str]] = None) -> Dict[str, str]:
    """参会角色的立场表：内置查目录，自定义角色的立场由职责现拼。

    自定义角色不在 ROLE_STANCES 里。若这里直接 `.get(role, "")` 兜底，
    用户写的那句职责就永远进不了提示词——会上多了一个只有名字的哑巴，
    页面上还看不出来（他照样发言，只是说的话跟没设置角色一个样）。
    """
    mapping = dict(ROLE_STANCES)
    for item in roles or []:
        if isinstance(item, dict):
            name = str(item.get("name") or "").strip()
            if name and name not in mapping:
                mapping[name] = role_catalog.stance_for(name, str(item.get("duty") or ""))
    return mapping


def _model_map(roles: Optional[Sequence[str]] = None) -> Dict[str, str]:
    """参会角色 → 各自指定的模型。空值不进来，表示跟随全局默认。"""
    mapping: Dict[str, str] = {}
    for item in roles or []:
        if isinstance(item, dict):
            name = str(item.get("name") or "").strip()
            model = role_catalog.clean_model(item.get("model"))
            if name and model:
                mapping[name] = model
    return mapping


def _client_factory(llm_cfg: LLMConfig, models: Dict[str, str]):
    """按角色取 client：没配模型的角色共用同一个，配了的单独构造。

    同一场内不同角色走不同模型，是「挑刺那位用推理模型、其余用快模型」这种
    分工的前提。失败时不回退到默认模型——静默换模型会让用户以为配的那个生效了，
    而实际跑的是另一个，复盘时对不上账。
    """
    shared = DeepSeekClient(llm_cfg)
    cache: Dict[str, DeepSeekClient] = {}

    def get(role: str) -> DeepSeekClient:
        model = models.get(role)
        if not model or model == llm_cfg.model:
            return shared
        if model not in cache:
            cache[model] = DeepSeekClient(LLMConfig(
                api_key=llm_cfg.api_key, base_url=llm_cfg.base_url, model=model,
                timeout=llm_cfg.timeout, enabled=llm_cfg.enabled,
            ))
        return cache[model]

    return get


def _role_names(roles: Optional[Sequence[str]]) -> List[str]:
    """解析参会角色名：None 或空 → 默认四角色（历史口径）。"""
    return role_catalog.resolve(roles)


def _discussion(value: Any, roles: Optional[Sequence[str]] = None) -> List[Dict[str, Any]]:
    """校验多体讨论观点清单：角色必须在参会名单里，观点/依据/风险齐全。"""
    allowed = _role_names(roles)
    if not isinstance(value, list):
        return []
    out: List[Dict[str, Any]] = []
    for item in value[:role_catalog.MAX_ROLES]:
        if not isinstance(item, dict):
            continue
        role = _string(item.get("role"), 20)
        if role not in allowed:
            continue
        points: List[Dict[str, Any]] = []
        raw = item.get("points")
        if isinstance(raw, list):
            for p in raw[:4]:
                if not isinstance(p, dict):
                    continue
                content = _string(p.get("content"), 300)
                if not content:
                    continue
                points.append({
                    "content": content,
                    "basis": _string(p.get("basis"), 300),
                    "risk": _risk(p.get("risk")),
                })
        if points:
            out.append({"role": role, "points": points})
    # 保证角色顺序与参会名单一致（不按模型返回顺序，否则同一份数据的区块顺序每次都变）
    order = {r: i for i, r in enumerate(allowed)}
    out.sort(key=lambda x: order.get(x["role"], 99))
    return out


def _view(value: Any) -> Dict[str, Any]:
    """校验单个角色的独立发言：观点/依据齐全，风险过四要素归一。"""
    if not isinstance(value, dict):
        return {"points": [], "direction": ""}
    points: List[Dict[str, Any]] = []
    raw = value.get("points")
    if isinstance(raw, list):
        for p in raw[:4]:
            if not isinstance(p, dict):
                continue
            content = _string(p.get("content"), 300)
            if not content:
                continue
            points.append({
                "content": content,
                "basis": _string(p.get("basis"), 300),
                "risk": _risk(p.get("risk")),
            })
    return {"points": points, "direction": _string(value.get("direction"), 200)}


def _critiques(value: Any, self_role: str, roles: Optional[Sequence[str]] = None) -> List[Dict[str, Any]]:
    """校验互评记录：目标必须是别人、立场三选一、评语非空。"""
    allowed = set(_role_names(roles))
    if not isinstance(value, dict):
        return []
    out: List[Dict[str, Any]] = []
    raw = value.get("critiques")
    if not isinstance(raw, list):
        return out
    for item in raw[:6]:
        if not isinstance(item, dict):
            continue
        target = _string(item.get("target_role"), 20)
        stance = _string(item.get("stance"), 10)
        content = _string(item.get("content"), 400)
        if target not in allowed or target == self_role:
            continue
        if stance not in STANCES or not content:
            continue
        out.append({
            "role": self_role,
            "target_role": target,
            "stance": stance,
            "content": content,
            "risk": _risk(item.get("risk")),
        })
    return out


def _risk(value: Any) -> Dict[str, Any]:
    """风险归一到四要素：内容、严重程度、触发条件、是否需要人裁决。

    模型可能只给一句字符串（旧格式），此时按缺省补全，不丢信息也不编造级别。
    """
    empty = {"content": "", "severity": "", "trigger": "", "need_human": False}
    if isinstance(value, str):
        text = value.strip()[:300]
        return {**empty, "content": text} if text else empty
    if not isinstance(value, dict):
        return empty
    severity = value.get("severity")
    return {
        "content": _string(value.get("content"), 300),
        "severity": severity if severity in RISK_LEVELS else "",
        "trigger": _string(value.get("trigger"), 200),
        "need_human": bool(value.get("need_human")),
    }


def _proposals(value: Any) -> List[Dict[str, Any]]:
    """校验建设方案草案：2–3 个，能力/边界/风险齐全，名称不重复。"""
    if not isinstance(value, list):
        return []
    out: List[Dict[str, Any]] = []
    seen: set = set()
    for item in value[:4]:
        if not isinstance(item, dict):
            continue
        name = _string(item.get("name"), 60)
        if not name or name in seen:
            continue
        seen.add(name)
        proposal = {
            "name": name,
            "goal": _string(item.get("goal"), 300),
            "capabilities": _strings(item.get("capabilities"), 6, 150),
            "boundary": _strings(item.get("boundary"), 6, 150),
            "risks": _strings(item.get("risks"), 6, 150),
            "conditions": _string(item.get("conditions"), 300),
        }
        if proposal["capabilities"]:
            out.append(proposal)
    return out


def _evaluations(value: Any, proposal_names: set, roles: Optional[Sequence[str]] = None) -> List[Dict[str, Any]]:
    """校验评价记录：角色合法、指向已存在的方案、结论只支持/质疑。"""
    allowed = set(_role_names(roles))
    if not isinstance(value, list):
        return []
    out: List[Dict[str, Any]] = []
    for item in value[:8]:
        if not isinstance(item, dict):
            continue
        role = _string(item.get("role"), 20)
        proposal = _string(item.get("proposal"), 60)
        verdict = _string(item.get("verdict"), 10)
        comment = _string(item.get("comment"), 400)
        if role not in allowed or proposal not in proposal_names or verdict not in EVAL_VERDICTS or not comment:
            continue
        out.append({
            "role": role,
            "proposal": proposal,
            "verdict": verdict,
            "comment": comment,
            "risk": _risk(item.get("risk")),
        })
    return out


def _template_points_for(role: str, idea: str, features: List[str], label: str) -> List[Dict[str, Any]]:
    """目录里没有专门离线模板的角色：用「角色关注点 + 原文能力项」拼两条带依据的观点。

    离线模式本来就不替用户编功能，这里说的是「以这个视角看，最该先确认什么」，
    每条都写明依据来自原文哪一段，并标出是否需要用户拍板。
    """
    entry = next((r for r in role_catalog.ROLE_CATALOG if r["name"] == role), None)
    focus = (entry or {}).get("desc") or role
    first = features[0] if features else "核心流程"
    second = features[1] if len(features) > 1 else first
    return [
        {"content": f"从{role}的角度看，这类任务最该先确认的是{focus}；当前想法只说了要做什么，没说做到什么程度算完成。",
         "basis": "想法原文 + 该角色关注点",
         "risk": {"content": f"{focus}尚未定义，验收时容易各说各话", "severity": "中",
                  "trigger": f"「{first}」进入设计评审", "need_human": True}},
        {"content": f"若首版只做「{first}」和「{second}」，{role}能下的判断仍然有限，需要用户补一句判断标准。",
         "basis": "想法原文抽出的能力项",
         "risk": {"content": "", "severity": "", "trigger": "", "need_human": False}},
    ]


def discussion_template(idea: str, roles: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    """离线兜底：按行业画像生成各角色观点 + 两个方案 + 评价记录。

    观点全部围绕想法原文与画像内容展开，并在 mode 里明确标注是模板，
    不冒充模型讨论。结构与模型路径完全一致，前端无需区分。
    参会角色按项目选择走；目录里没有专门模板的角色，用「角色关注点 + 原文能力项」
    拼一条带依据的观点，而不是留空——留空会让选过新角色的项目在离线模式下变成空会场。
    """
    role_names = _role_names(roles)
    profile = classify_idea(idea)
    label = profile["label"]
    users = "、".join(profile["users"][:2])
    features = profile["features"]
    product = _guess_product(idea)
    builtin = [
        {"role": "商业分析", "points": [
            {"content": f"想法面向{users}，核心诉求来自原文：「{idea[:40]}」。", "basis": "想法原文的目标用户与场景描述",
             "risk": {"content": "付费意愿与使用频率尚未验证", "severity": "中", "trigger": "首版上线后 4 周内无复访", "need_human": True}},
            {"content": f"若首版聚焦「{features[0]}」即可跑通主流程，价值假设可以先小范围验证。", "basis": f"{label}画像的核心能力项",
             "risk": {"content": "范围过大时验证周期拉长", "severity": "低", "trigger": "同时铺开 3 个以上方向", "need_human": False}},
        ]},
        {"role": "用户体验", "points": [
            {"content": f"主流程应控制在三步以内：找到入口 → 完成「{features[0][:12]}」→ 拿到结果。", "basis": f"围绕{users}的任务路径推导",
             "risk": {"content": "步骤多于三步会显著流失", "severity": "中", "trigger": "主流程需要新增一个确认页", "need_human": False}},
            {"content": "首次使用不应强制注册；先体验价值再要求身份。", "basis": "通用体验原则，是否适用需用户确认",
             "risk": {"content": "业务若必须实名，体验方案要重做", "severity": "中", "trigger": "涉及支付或个人信息采集", "need_human": True}},
        ]},
        {"role": "技术挑刺", "points": [
            {"content": f"「{features[-1][:14]}」涉及的状态与并发是首版最大的技术风险点。", "basis": f"{label}画像末项能力的数据一致性要求",
             "risk": {"content": "未定义异常分支会导致返工", "severity": "高", "trigger": "两人以上同时对同一记录操作", "need_human": False}},
            {"content": "想法未提及数据安全与隐私边界，需要补充。", "basis": "原文中无相关描述",
             "risk": {"content": "涉及个人信息时存在合规风险", "severity": "高", "trigger": "采集手机号、位置或身份证信息", "need_human": True}},
        ]},
        {"role": "架构与方案", "points": [
            {"content": f"建议按业务对象拆模块：{('、'.join(features[:3]))}各自成模块，边界清晰。", "basis": "从想法原文抽出的业务对象",
             "risk": {"content": "模块间依赖需要在方案里明确", "severity": "低", "trigger": "同一实体被两个模块同时维护", "need_human": False}},
            {"content": "首版架构应预留扩展点，避免范围确认后推翻结构。", "basis": f"{label}场景常见演进路径",
             "risk": {"content": "过度预留会增加首版复杂度", "severity": "低", "trigger": "为未确认功能提前建表建服务", "need_human": False}},
        ]},
    ]
    # 按项目选定的角色重排：模板里有的直接用，没有的按「角色关注点 + 原文能力项」补一条。
    # 顺序严格跟 role_names 走——同一个项目两次讨论，区块顺序不该变。
    builtin_by_role = {block["role"]: block["points"] for block in builtin}
    discussion = [
        {"role": role, "points": builtin_by_role.get(role) or _template_points_for(role, idea, features, label)}
        for role in role_names
    ]

    proposals = [
        {"name": "方案 A · 最小闭环", "goal": f"用最少功能跑通{product}的主流程，先让{users}用起来。",
         "capabilities": features[:3], "boundary": ["不含支付等重流程", "不含多端同步"], "risks": ["功能少可能无法验证完整价值"], "conditions": "适合快速验证想法是否成立"},
        {"name": "方案 B · 首版完整", "goal": f"覆盖{label}画像的主要能力，一次性交付可用版本。",
         "capabilities": features[:5], "boundary": ["不含运营后台的复杂配置"], "risks": ["范围大、周期长", "未验证的功能可能做错方向"], "conditions": "适合对需求把握较大时"},
    ]
    # 评价记录同样只留参会角色；目录里没有专门模板的角色补一条「最小闭环」表态，
    # 否则第二轮收敛会看到一个没表过态的人，缺票判定永远差一票。
    builtin_evals = [
        {"role": "商业分析", "proposal": "方案 A · 最小闭环", "verdict": "支持", "comment": "先验证核心价值再扩范围，投入风险最小。",
         "risk": {"content": "", "severity": "", "trigger": "", "need_human": False}},
        {"role": "用户体验", "proposal": "方案 A · 最小闭环", "verdict": "支持", "comment": "主流程短，首版体验更容易打磨。",
         "risk": {"content": "", "severity": "", "trigger": "", "need_human": False}},
        {"role": "技术挑刺", "proposal": "方案 B · 首版完整", "verdict": "质疑", "comment": "未验证前铺开全部能力，返工概率高；与方案 A 的渐进路线存在分歧。",
         "risk": {"content": "周期与质量风险", "severity": "高", "trigger": "首版同时交付 5 个以上能力", "need_human": True}},
        {"role": "架构与方案", "proposal": "方案 B · 首版完整", "verdict": "支持", "comment": "模块一次划分到位，后期不需要结构性返工。",
         "risk": {"content": "", "severity": "", "trigger": "", "need_human": False}},
    ]
    by_role_evals = {ev["role"]: ev for ev in builtin_evals}
    evaluations = []
    for role in role_names:
        ev = by_role_evals.get(role)
        if ev is None:
            entry = next((r for r in role_catalog.ROLE_CATALOG if r["name"] == role), {})
            ev = {"role": role, "proposal": "方案 A · 最小闭环", "verdict": "支持",
                  "comment": f"{entry.get('desc', role)}在这版范围里还能验证；范围再大一档就无法判断。",
                  "risk": {"content": "", "severity": "", "trigger": "", "need_human": False}}
        evaluations.append(ev)
    # 补一条质疑：全票支持等于没有讨论，收敛环节会输出「一致认为」，属于假共识。
    if all(ev["verdict"] == "支持" for ev in evaluations) and len(evaluations) >= 2:
        evaluations[-1] = {
            **evaluations[-1], "verdict": "质疑", "proposal": "方案 B · 首版完整",
            "comment": f"{evaluations[-1]['role']}认为一次铺开全部能力，没验证过的部分会一起返工。",
            "risk": {"content": "范围过大导致返工", "severity": "高",
                     "trigger": f"首版同时交付 {max(3, len(features))} 个以上能力", "need_human": True},
        }
    # 离线互评：按评价结论推导（质疑→反驳、支持→支持），指向下一位角色的首条观点
    roles_order = [r["role"] for r in discussion]
    verdict_by_role = {ev["role"]: ev for ev in evaluations}
    critiques = []
    for i, role in enumerate(roles_order):
        target = roles_order[(i + 1) % len(roles_order)]
        tpts = (points_by_role := {r["role"]: r["points"] for r in discussion}).get(target) or []
        ev = verdict_by_role.get(role)
        stance = "反驳" if ev and ev.get("verdict") == "质疑" else "支持"
        critiques.append({
            "role": role,
            "target_role": target,
            "stance": stance,
            "content": f"回应{target}的「{tpts[0]['content'][:22]}…」：{stance}。"
                       + (f"理由：{ev.get('comment', '')}" if ev and ev.get("comment") else "按模板推导（离线模式，非模型互评）"),
            "risk": (ev or {}).get("risk") or {"content": "", "severity": "", "trigger": "", "need_human": False},
        })
    return {
        "discussion": discussion,
        "critiques": critiques,
        "debate_meta": {
            "flow": "R1a 独立发言 → R1b 互评 → R2 收敛（离线模板推导，非模型调用）",
            "independent_calls": 0,
            "calls": [],
            "mode": "rule-template",
        },
        "proposals": proposals,
        "evaluations": evaluations,
        "open_questions": [f"首版选方案 A 还是方案 B？（模板建议，请用户拍板）", "数据安全与隐私边界需要补充确认。"],
        # 离线模板不做表决：字段给空账本而不是不给，前端两条路径才不用分叉判断。
        "decision_points": decision_ledger.build_ledger([], voters=list(role_names)),
        "decision_points_md": "",
        "decision_settle": {"agreed": [], "deferred": [], "open": [], "rule": decision_ledger.DEFAULT_RULE},
        "debate_rounds": [],
        "escalation": {"needed": False, "question": "", "points": [], "options": [],
                       "default": "", "rounds_used": 0, "reason": "离线模板不做决策点表决"},
        "ledger_error": "离线模板不做决策点表决（未调用模型）",
        "ledger_warning": "",
    }


CONVERGE_SYSTEM = """你是多智能体讨论的主持人（chat manager）。第一轮里各位参会角色（__ROLES__）已各自给出观点、建设方案与评价。现在组织第二轮讨论并收敛到共识性决策，只输出 JSON。

字段：
rebuttals：数组，4–6 条第二轮回应，每项 {"role": 回应角色（参会角色之一）, "target_role": 被回应角色（参会角色之一，不能是自己）, "stance": "支持|反驳|补充", "content": 回应内容, "risk": {"content": 风险或待确认项, "severity": "高|中|低", "trigger": 触发条件, "need_human": true|false}}。
consensus：对象，{"agreed": [达成共识的结论 2–4 条], "diverged": [仍未达成一致的分歧 1–3 项，每项 {"topic": 分歧点, "sides": [{"role": 角色, "view": 立场一句话}], "resolution": 收敛方式：表决结果或"需用户拍板"}], "suggestion": {"proposal": 推荐方案名（必须来自 proposals）, "reason": 推荐理由一句话}}。

硬性要求：
1. 每条回应必须点名回应谁、针对什么观点，content 里要复述对方观点的关键词再表态；不许自说自话。
2. 反驳必须给理由和替代建议，不是单纯否定。
3. agreed 的每条共识必须能追溯到第一轮观点或评价；diverged 不能为空数组时硬凑——确实全体一致就给 0 条。
4. suggestion.proposal 必须严格使用 proposals 里出现的方案名；推荐理由要引用评价记录里的支持/质疑事实。"""


def _agenda_points(value: Any, roles: Optional[Sequence[str]] = None) -> List[Dict[str, Any]]:
    """校验主持人给出的决策点清单：标题非空、提出者在册、候选项至少两个。

    候选项不足两个的点直接丢掉——只有一个做法的不是决策点，是结论，
    留在账本里会让"全票通过"变成刷分。
    """
    raw = value.get("points") if isinstance(value, dict) else value
    if not isinstance(raw, list):
        return []
    out: List[Dict[str, Any]] = []
    for item in raw[:8]:
        if not isinstance(item, dict):
            continue
        title = _string(item.get("title") or item.get("question"), 60)
        if not title:
            continue
        options = [s for s in (_string(o, 40) for o in (item.get("options") or []) if isinstance(item.get("options"), list)) if s]
        if len(options) < 2:
            continue
        raised_by = _string(item.get("raised_by"), 20)
        out.append({
            "title": title,
            "question": _string(item.get("question") or title, 200),
            "options": options[:4],
            "raised_by": raised_by if raised_by in set(_role_names(roles)) else "",
        })
    return out


def _stances(value: Any) -> List[Dict[str, Any]]:
    """逐点表态校验（实现见 discussion.stances，两条讨论路径共用一份）。"""
    return decision_ledger.stances(value)


def _flow_text(call_log: List[Dict[str, Any]]) -> str:
    """按实际调用记录拼流程描述。

    写死字符串的问题是：跑没跑交锋都长一样，前端那条"流程"就成了装饰。
    这里按 stage 前缀数出来，几轮交锋、几次重新表态都如实反映。
    """
    stages = [str(row.get("stage") or "") for row in call_log]
    parts = [
        f"R1a 独立发言×{sum(1 for s in stages if s == 'propose')}",
        f"议程×{sum(1 for s in stages if s == 'agenda')}",
        f"逐点表决×{sum(1 for s in stages if s == 'stance')}",
    ]
    exchanges = sum(1 for s in stages if s.startswith("exchange"))
    restances = sum(1 for s in stages if s.startswith("restance"))
    if exchanges:
        parts.append(f"交锋×{exchanges}")
    if restances:
        parts.append(f"重新表态×{restances}")
    parts.append(f"R1b 互评×{sum(1 for s in stages if s == 'critique')}")
    parts.append("R2 主持人收敛")
    return " → ".join(parts)


def _point_for_debate(point: Dict[str, Any], voters: List[str]) -> Dict[str, Any]:
    """交锋用的决策点视图（实现见 discussion.point_for_debate）。"""
    return decision_ledger.point_for_debate(point, voters)


def _exchanges(value: Any, roles: Optional[Sequence[str]] = None) -> List[Dict[str, Any]]:
    """交锋校验：发言者限定为本项目的参会角色。"""
    return decision_ledger.exchanges(value, _role_names(roles))


def _restances(value: Any) -> List[Dict[str, Any]]:
    """重新表态校验：多取一个 because（让他改主意的那条交锋编号）。"""
    return decision_ledger.restances(value)


def _rebuttals(value: Any, roles: Optional[Sequence[str]] = None) -> List[Dict[str, Any]]:
    """校验第二轮回应：角色合法、不能自己回应自己、立场三选一。"""
    allowed = set(_role_names(roles))
    if not isinstance(value, list):
        return []
    out: List[Dict[str, Any]] = []
    for item in value[:8]:
        if not isinstance(item, dict):
            continue
        role = _string(item.get("role"), 20)
        target = _string(item.get("target_role"), 20)
        stance = _string(item.get("stance"), 10)
        content = _string(item.get("content"), 400)
        if role not in allowed or target not in allowed or role == target:
            continue
        if stance not in STANCES or not content:
            continue
        out.append({
            "role": role,
            "target_role": target,
            "stance": stance,
            "content": content,
            "risk": _risk(item.get("risk")),
        })
    return out


def _consensus(value: Any, proposal_names: set, roles: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    """校验共识决策：共识点、分歧（含各方立场与收敛方式）、推荐方案。"""
    allowed = set(_role_names(roles))
    if not isinstance(value, dict):
        return {}
    agreed = _strings(value.get("agreed"), 5, 200)
    diverged: List[Dict[str, Any]] = []
    raw = value.get("diverged")
    if isinstance(raw, list):
        for item in raw[:4]:
            if not isinstance(item, dict):
                continue
            topic = _string(item.get("topic"), 200)
            if not topic:
                continue
            sides: List[Dict[str, Any]] = []
            raw_sides = item.get("sides")
            if isinstance(raw_sides, list):
                for s in raw_sides[:4]:
                    if not isinstance(s, dict):
                        continue
                    role = _string(s.get("role"), 20)
                    view = _string(s.get("view"), 200)
                    if role in allowed and view:
                        sides.append({"role": role, "view": view})
            diverged.append({
                "topic": topic,
                "sides": sides,
                "resolution": _string(item.get("resolution"), 200),
            })
    suggestion_raw = value.get("suggestion")
    suggestion = {}
    if isinstance(suggestion_raw, dict):
        proposal = _string(suggestion_raw.get("proposal"), 60)
        if proposal in proposal_names:
            suggestion = {"proposal": proposal, "reason": _string(suggestion_raw.get("reason"), 300)}
    return {**{"agreed": agreed, "diverged": diverged, "suggestion": suggestion},
            **_convergence_state(agreed, diverged, suggestion)}


def _convergence_state(agreed: List[str], diverged: List[Dict[str, Any]], suggestion: Dict[str, Any]) -> Dict[str, Any]:
    """把「收敛」从一句结论变成一个可判定的状态。

    原先只有 `converge_mode: "模型收敛"`，无论有几条分歧都算收敛完成，
    分歧被记录下来却不影响任何流程。这里给出三条确定性判据：
      - converged：必须有推荐方案，且每条分歧都写了处理方式（resolution）；
      - unresolved：抛出了分歧但一个字都没说怎么处理的条数——这些是真悬空的；
      - need_human：处理方式是「用户拍板」的条数——收敛了，但需要人决定。
    """
    unresolved = [d for d in diverged if not (d.get("resolution") or "").strip()]
    need_human = [
        d for d in diverged
        if (d.get("resolution") or "").strip() and ("用户" in d["resolution"] or "人工" in d["resolution"])
    ]
    return {
        "converged": bool(suggestion) and not unresolved,
        "unresolved": len(unresolved),
        "need_human": len(need_human),
        "agreed_count": len(agreed),
        "diverged_count": len(diverged),
    }


def converge_discussion_llm(
    idea: str,
    discussion: List[Dict[str, Any]],
    proposals: List[Dict[str, Any]],
    evaluations: List[Dict[str, Any]],
    open_questions: List[str],
    llm_cfg: Optional[LLMConfig],
    roles: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """模型路径：组织第二轮回应并收敛到共识性决策。失败抛 LLMError 由上层降级。"""
    if llm_cfg is None or not llm_cfg.available:
        raise LLMError("未配置模型，无法组织第二轮讨论")
    role_names = _role_names(roles)
    client = DeepSeekClient(llm_cfg)
    payload = {
        "idea": idea,
        "round1": {
            "discussion": discussion,
            "proposals": proposals,
            "evaluations": evaluations,
            "open_questions": open_questions,
        },
    }
    # 提示词里点名参会角色：不许写成固定四个，否则选了 6 个人的项目，
    # 主持人会忽略两个没被提到的角色，收敛结论变成「部分人一致」。
    system = CONVERGE_SYSTEM.replace("__ROLES__", "、".join(role_names))
    data = client.chat_json(system, json.dumps(payload, ensure_ascii=False))
    if not isinstance(data, dict):
        raise LLMError("模型返回的不是收敛结果对象")
    rebuttals = _rebuttals(data.get("rebuttals"), role_names)
    consensus = _consensus(data.get("consensus"), {p["name"] for p in proposals}, role_names)
    if not rebuttals or not consensus.get("suggestion"):
        raise LLMError("收敛结果缺少回应或推荐方案，已退回规则收敛")
    return {"rebuttals": rebuttals, "consensus": consensus, "converge_mode": "模型收敛"}


def convergence_template(draft: Dict[str, Any]) -> Dict[str, Any]:
    """规则兜底：从第一轮评价记录直接收敛（投票 + 分歧归纳），不调用模型。

    结构与模型路径一致；数据全部来自 draft 里已有的讨论与评价，不编造事实。
    """
    proposals = draft.get("proposals") or []
    evaluations = draft.get("evaluations") or []
    discussion = draft.get("discussion") or []
    points_by_role = {r.get("role"): (r.get("points") or []) for r in discussion}

    rebuttals: List[Dict[str, Any]] = []
    roles_in_round = [r.get("role", "") for r in discussion if r.get("role")]
    verdict_by_role: Dict[str, Dict[str, Any]] = {}
    for ev in evaluations:
        verdict_by_role.setdefault(ev.get("role", ""), ev)
    n = len(roles_in_round)
    for i, role in enumerate(roles_in_round):
        target = roles_in_round[(i + 1) % n] if n else ""
        tpts = points_by_role.get(target) or []
        if not role or not target or role == target or not tpts:
            continue
        ev = verdict_by_role.get(role)
        stance = "补充"
        if ev and ev.get("verdict") == "支持":
            stance = "支持"
        elif ev and ev.get("verdict") == "质疑":
            stance = "反驳"
        tail = f"理由：{ev.get('comment', '')}" if ev and ev.get("comment") else "按第一轮评价记录归纳（模板收敛，供参考）"
        rebuttals.append({
            "role": role,
            "target_role": target,
            "stance": stance,
            "content": f"回应{target}提出的「{tpts[0]['content'][:24]}…」：{stance}。{tail}",
            "risk": (ev or {}).get("risk") or {"content": "", "severity": "", "trigger": "", "need_human": False},
        })
    rebuttals = rebuttals[:6]

    tally: Dict[str, int] = {}
    objection: Dict[str, str] = {}
    for ev in evaluations:
        name = ev.get("proposal", "")
        if not name:
            continue
        if ev.get("verdict") == "支持":
            tally[name] = tally.get(name, 0) + 1
        else:
            tally[name] = tally.get(name, 0)
            objection[name] = ev.get("comment", "")
    # 共识必须由票数算出来，不能写死：原先这两句是常量，与讨论内容无关，
    # 无论实际吵成什么样都输出「四角色一致认为…」，属于假共识。
    # 分母用有效评价总数，而不是「支持票之和」——否则质疑票越多分母越小，
    # 过半越容易成立，等于把反对票算成了利好。
    total_votes = sum(1 for ev in evaluations if ev.get("proposal"))
    majority = total_votes / 2 if total_votes else 0
    agreed = [f"方案「{name}」获得 {votes}/{total_votes} 票支持，过半"
              for name, votes in sorted(tally.items(), key=lambda kv: -kv[1])
              if votes > majority]
    best = max(proposals, key=lambda p: tally.get(p["name"], 0)) if proposals else None
    top = tally.get(best["name"], 0) if best else 0
    tied = [n for n, v in tally.items() if best and v == top and n != best["name"]]
    if best:
        reason = f"第一轮评价中获得 {top} 票支持，为各方案中最多"
        if tied:
            reason += f"；与「{tied[0]}」并列，规则收敛无法进一步区分，需用户拍板"
        if top * 2 <= total_votes:
            reason += f"；{top} 票未过 {total_votes} 票的半数，仅为相对多数"
        suggestion = {"proposal": best["name"], "reason": reason}
    else:
        suggestion = {}
    diverged: List[Dict[str, Any]] = []
    for name, comment in objection.items():
        diverged.append({
            "topic": f"「{name}」的价值与时序",
            "sides": [{"role": "技术挑刺", "view": comment[:120]}],
            "resolution": "建议用户在确认规格时拍板（模板收敛，非模型表决）",
        })
    consensus = {"agreed": agreed, "diverged": diverged, "suggestion": suggestion,
                 **_convergence_state(agreed, diverged, suggestion)}
    return {"rebuttals": rebuttals, "consensus": consensus, "converge_mode": "规则收敛"}


def _clean_modules(modules: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """去掉空模块、同模块内重复需求，并统一优先级写法。"""
    out: List[Dict[str, Any]] = []
    for module in modules:
        seen = set()
        reqs = []
        for r in module["requirements"]:
            text = re.sub(r"^\s*[\[（(]\s*P[0-2]\s*[\]）)]\s*", "", r["text"]).strip()
            text = re.sub(r"^P[0-2]\s*[:：]\s*", "", text).strip()
            if not text or text in seen:
                continue
            seen.add(text)
            reqs.append({"text": text, "priority": r["priority"], "quote": r.get("quote") or ""})
        if reqs:
            out.append({"name": module["name"], "requirements": reqs})
    return out


def _llm_choice_questions(users: List[str], platforms: List[str]) -> List[Dict[str, Any]]:
    """模型路径下只问"你确认哪些"，不再让用户从行业话术里挑功能。"""
    questions: List[Dict[str, Any]] = []
    if users:
        questions.append({"key": "users", "title": "主要使用者是这些吗？（单选，可跳过）", "type": "single", "options": users[:5]})
    questions.append({
        "key": "platform",
        "title": "先做在哪种平台？（单选，可跳过）",
        "type": "single",
        "options": platforms[:4] + ["暂不确定"] if platforms else ["微信小程序", "手机 App", "Web 网站", "暂不确定"],
    })
    questions.append({
        "key": "scope",
        "title": "第一版范围偏向哪种？（可多选，可跳过）",
        "type": "multiple",
        "options": ["只做最核心的一条主线流程", "先给一个小范围真实用户试用", "包含通知/消息提醒", "暂不确定"],
    })
    return questions


def choice_questions(idea: str) -> List[Dict[str, Any]]:
    """Offer topic-aware selectable clarifications; suggestions are never assumptions."""
    profile = classify_idea(idea)
    return [
        {"key": "users", "title": f"{profile['label']}：主要给谁使用？（单选）", "type": "single", "options": profile["users"]},
        {"key": "features", "title": "第一版要包含哪些功能？（可多选）", "type": "multiple", "options": profile["features"]},
        {"key": "platform", "title": "准备先做在哪种平台？（单选）", "type": "single", "options": profile["platforms"]},
        {"key": "scope", "title": "第一版范围偏向哪种？（可多选）", "type": "multiple", "options": profile["scopes"]},
    ]


def apply_choice_selections(
    idea: str,
    base_markdown: str,
    selections: Dict[str, Any],
    questions: Optional[List[Dict[str, Any]]] = None,
) -> str:
    """Merge only options explicitly chosen by the user into the draft.

    questions 由前端回传：模型路径的候选项是动态生成的，不能再用行业关键词模板去校验。
    """
    schema = questions if questions else choice_questions(idea)
    allowed = {q["key"]: set(q.get("options") or []) for q in schema if isinstance(q, dict) and q.get("key")}
    users = _selected(selections.get("users"), allowed.get("users", set()))
    platform = _selected(selections.get("platform"), allowed.get("platform", set()))
    features = _selected_list(selections.get("features"), allowed.get("features", set()))
    scope = _selected_list(selections.get("scope"), allowed.get("scope", set()))

    markdown = base_markdown.strip() or _to_markdown(_guess_product(idea), idea, [], [], [], [])
    if users:
        markdown = _append_to_section(markdown, ("产品目标", "任务目标", "项目目标"), f"目标用户：{users}")
    constraints = ([f"首期平台：{platform}"] if platform and platform != "暂不确定" else [])
    constraints.extend(f"范围选择：{item}" for item in scope if item != "暂不确定")
    for constraint in constraints:
        markdown = _append_to_section(markdown, ("约束", "其他需求"), f"- {constraint}")
    if features:
        # 去掉模板/旧草稿里的「待补充功能」占位块，再把勾选的功能作为新模块追加到功能需求章
        markdown = re.sub(
            r"### (?:\d+\.\d+\s+)?待补充功能\s*\n\s*(?:（请在这里填写模块名称和明确的功能需求；当前草稿不会替你编造功能）|（暂未填写功能需求）)\s*",
            "", markdown)
        # 勾选的选项就是用户的原话：这句话是他亲手选的，逐字可核。
        module = "\n### 用户选择的第一版功能\n" + "\n".join(
            f"- [P1] {feature}｜原话：{feature}" for feature in features
        )
        markdown = _append_to_section(markdown, ("功能需求", "功能模块"), module)
    return markdown.strip() + "\n"


def _selected(value: Any, options: set) -> str:
    return value if isinstance(value, str) and value in options else ""


def _selected_list(value: Any, options: set) -> List[str]:
    if not isinstance(value, list):
        return []
    return list(dict.fromkeys(item for item in value if isinstance(item, str) and item in options))


def _append_to_section(markdown: str, title, content: str) -> str:
    """往指定章节末尾追加内容；章节不存在就在文末新建。

    title 允许传候选列表：章节名改过一个字（「项目目标」→「任务目标」→「产品目标」），
    只认新名字会让老存档的规格被追加出第二个目标章节——同一份文档两个目标，
    比没有目标更难解释。编号标题（「### 2.1 产品目标」「### 7.1 约束」）也认：
    按标题核心名匹配，追加位置在下一个同级或更浅标题之前。
    """
    import doc_templates

    titles = (title,) if isinstance(title, str) else tuple(title)
    lines = markdown.splitlines()
    start, level = -1, 0
    # 候选标题按优先级找：("约束", "其他需求") 里「7.1 约束」优先于「7 其他需求」，
    # 否则答复会被追加到整个「其他需求」章末尾（落进 7.2 其他），解析成 other 而不是约束。
    for name in titles:
        for i, line in enumerate(lines):
            m = re.match(r"^(#{2,6})\s+(.+?)\s*$", line)
            if not m:
                continue
            if doc_templates.strip_numbering(m.group(2)) == name:
                start, level = i, len(m.group(1))
                break
        if start >= 0:
            break
    if start < 0:
        lines.extend(["", "## " + titles[0]])
        start, level = len(lines) - 1, 2
    end = len(lines)
    for i in range(start + 1, len(lines)):
        m = re.match(r"^(#{1,6})\s+", lines[i])
        if m and len(m.group(1)) <= level:
            end = i
            break
    lines[end:end] = [content]
    return "\n".join(lines)


def append_user_answer(markdown: str, index: str, title: str, answer: str) -> str:
    """把用户对待定决策点的答复写进规格的「约束」。

    为什么不新开一个「用户补充说明」章节：`spec_parser` 只认既有章节名，
    新章节等于写进一份没人读的附录——答复进了文档，却进不了需求。
    答复本身就是用户亲口定的一条边界，归到「约束」既读得到，
    也保住了"这是用户说的、不是模型推断的"这个区别。
    """
    base = markdown.strip() or _to_markdown("待命名产品", "", [], [], [], [])
    line = f"- 用户答复（{index} {title}）：{answer}"
    return _append_to_section(base, ("约束", "其他需求"), line).strip() + "\n"


def _fallback(idea: str, details: str) -> Dict[str, Any]:
    # Offline mode preserves only what the user actually wrote; it does not invent features.
    # 用户按「目标：/功能：/验收：」这类带前缀的行写过的东西要落进模板对应章节，
    # 否则离线草稿只剩「待补充功能」，解析出 0 条需求，连确定性审查都过不去。
    goal = idea if not details else f"{idea}\n用户补充：{details}"
    fields = dict(re.findall(
        r"(目标用户|目的|目标|范围|术语|用户|场景|假设|功能|非功能|接口|数据|约束|其他|验收|问题)"
        r"[:：][ \t]*([^\n]+)", goal))

    def parts(key: str) -> List[str]:
        return [part.strip() for part in re.split("[；;]", fields.get(key, "")) if part.strip()]

    features = parts("功能")
    modules: List[Dict[str, Any]] = []
    if features:
        modules = [{"name": "首版功能", "requirements": [
            {"text": text, "priority": "P1", "quote": ""} for text in features]}]
    return {
        "product": _guess_product(idea),
        "goal": fields.get("目标", "").strip() or goal,
        "modules": modules,
        "non_functional": parts("非功能"),
        "constraints": parts("约束"),
        "acceptance": parts("验收"),
        "questions": parts("问题"),
        "purpose": fields.get("目的", "").strip(),
        "scope": fields.get("范围", "").strip(),
        "terms": parts("术语"),
        "users": parts("目标用户") or parts("用户"),
        "scenarios": parts("场景"),
        "assumptions": parts("假设"),
        "interface": parts("接口"),
        "data": parts("数据"),
        "other": parts("其他"),
    }


def _guess_product(idea: str) -> str:
    # 冒号/破折号之后通常是需求罗列，产品名只取前面的部分。
    # 量词必须带上单字「个/款/套」：口语里「我想做个记账小工具」远比「做一个」常见，
    # 漏了它就只吃掉「做」，产品名变成「个记账小工具」。
    match = re.search(r"(?:想做|要做|做|开发|建设|创建)\s*(?:一个|一款|一套|一项|个|款|套|项)?\s*([^，。；,;\n：:]{2,32})", idea)
    guess = match.group(1).strip() if match else idea.strip()
    guess = re.split(r"[：:，。；,;\n]", guess)[0].strip()
    return guess[:40] or "待命名产品"


def _string(value: Any, limit: int) -> str:
    return value.strip()[:limit] if isinstance(value, str) else ""


def _strings(value: Any, count: int, limit: int) -> List[str]:
    if not isinstance(value, list):
        return []
    return [s for item in value[:count] if (s := _string(item, limit))]


def _modules(value: Any) -> List[Dict[str, Any]]:
    if not isinstance(value, list):
        return []
    result = []
    for index, item in enumerate(value[:12], start=1):
        if not isinstance(item, dict):
            continue
        name = _string(item.get("name"), 80) or f"功能模块{index}"
        requirements = []
        raw_reqs = item.get("requirements")
        if isinstance(raw_reqs, list):
            for req in raw_reqs[:30]:
                quote = ""
                if isinstance(req, str):
                    text, priority = _string(req, 300), "P1"
                elif isinstance(req, dict):
                    text = _string(req.get("text"), 300)
                    priority = req.get("priority") if req.get("priority") in ("P0", "P1", "P2") else "P1"
                    quote = _string(req.get("quote"), 200)
                else:
                    continue
                if text:
                    requirements.append({"text": text, "priority": priority, "quote": quote})
        if requirements:
            result.append({"name": name, "requirements": requirements})
    return result


def _dedupe(items: List[str]) -> List[str]:
    seen = set()
    out = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _oneline(value: Any, limit: int = 300) -> str:
    """把文本压成单行。

    Markdown 里一个换行就是一个新条目或新标题：需求文本中的 `\n` 会让
    后续半句变成独立需求，且丢掉 `[P0]` 前缀被降级为 P1；模块名里的
    `\n` 会额外造出一个垃圾模块。序列化前必须先压平。
    """
    text = re.sub(r"[ \t]*[\r\n]+[ \t]*", " ", str(value or ""))
    text = re.sub(r"[ \t]{2,}", " ", text).strip()
    return text[:limit]


def _req_line(req: Dict[str, Any]) -> str:
    """一条需求的单行写法：正文 +（可选）用户原话。

    原话不是装饰：追溯门禁会拿它去用户原话里逐字核对，核不上就判定引文造假。
    所以这里只负责如实写出模型给的那句话，不做任何补写。
    「｜原话：」是解析器的出处标注语法，正文里不能混进去。
    """
    rid = str(req.get("req_id") or "").strip()
    prefix = f"{rid} " if rid else ""
    line = f"- [{req.get('priority') or 'P1'}] {prefix}{_oneline(req['text'], 300)}"
    quote = str(req.get("quote") or "").strip()
    if quote:
        line += f"｜原话：{_oneline(quote, 200)}"
    return line


def _to_markdown(product: str, goal: str, modules: List[Dict[str, Any]], non_functional: List[str],
                 constraints: List[str], acceptance: List[str],
                 purpose: str = "", scope: str = "", terms: Optional[List[str]] = None,
                 users: Optional[List[str]] = None, scenarios: Optional[List[str]] = None,
                 assumptions: Optional[List[str]] = None,
                 interface: Optional[List[str]] = None, data: Optional[List[str]] = None,
                 other: Optional[List[str]] = None, questions: Optional[List[str]] = None,
                 section_notes: Optional[Dict[str, str]] = None) -> str:
    """按《需求规格说明书》模板（doc_templates.REQ_CHAPTERS）输出草稿。

    9 章逐章落位：引言/总体描述/功能/非功能/接口/数据/其他/验收/附录。
    调用方给了实质内容就按章渲染；确实没给（例如只有功能需求的最简调用）才写占位语，
    占位语在解析时会被跳过，不会变成假需求。范围声明类说明（section_notes）以
    「本期不涉及：…」写在对应章节里，不算需求条目。
    """
    seq = 0

    def next_id() -> str:
        nonlocal seq
        seq += 1
        return f"R-{seq:03d}"

    notes = section_notes or {}
    cited: List[tuple] = []

    def note(key: str) -> str:
        return _oneline(notes.get(key), 300)

    def bullet_block(items, limit: int = 300) -> str:
        values = [_oneline(item, limit) for item in (items or []) if str(item or "").strip()]
        if not values:
            return "（待补充）"
        return "\n".join(f"- {value}" for value in values)

    def req_block(title: str, kind: str, items, priority: str = "P1") -> None:
        lines.extend(["", title, ""])
        values = [_oneline(item, 300) for item in (items or []) if str(item or "").strip()]
        if values:
            for value in values:
                rid = next_id()
                cited.append((rid, ""))
                lines.append(_req_line({"req_id": rid, "priority": priority, "text": value, "kind": kind}))
        elif note(kind):
            lines.append(f"- {note(kind)}")
        else:
            lines.append("（待补充）")

    lines = [f"# 需求规格说明书 · {_oneline(product, 60)}", ""]
    lines += ["## 1 引言", "",
              "### 1.1 目的", _oneline(purpose, 600) or "（待补充）", "",
              "### 1.2 范围", _oneline(scope, 800) or "（待补充）", "",
              "### 1.3 术语与缩写", bullet_block(terms), ""]

    user_lines: List[str] = []
    user_names = [_oneline(u, 60) for u in (users or []) if str(u or "").strip()]
    if user_names:
        user_lines.append("目标用户：" + "、".join(user_names))
    scene_values = [_oneline(s, 200) for s in (scenarios or []) if str(s or "").strip()]
    if scene_values:
        user_lines.append("典型场景：")
        user_lines.extend(f"- {scene}" for scene in scene_values)
    lines += ["## 2 总体描述", "",
              "### 2.1 产品目标", _oneline(goal, 1000) or "（请补充项目目标）", "",
              "### 2.2 目标用户与场景", "\n".join(user_lines) or "（待补充）", "",
              "### 2.3 假设与依赖", bullet_block(assumptions), "",
              "## 3 功能需求"]

    if modules:
        for index, module in enumerate(modules, start=1):
            lines.extend(["", f"### 3.{index} {_oneline(module['name'], 80)}"])
            for req in module["requirements"]:
                rid = req.get("req_id") or next_id()
                cited.append((rid, str(req.get("quote") or "").strip()))
                lines.append(_req_line({**req, "req_id": rid}))
    else:
        lines.extend(["", "### 3.1 待补充功能", "",
                      "（请在这里填写模块名称和明确的功能需求；当前草稿不会替你编造功能）"])

    req_block("## 4 非功能需求", "non_functional", non_functional)
    req_block("## 5 接口需求", "interface", interface)
    req_block("## 6 数据需求", "data", data)

    lines.extend(["", "## 7 其他需求", "", "### 7.1 约束", ""])
    constraint_values = [_oneline(c, 200) for c in (constraints or []) if str(c or "").strip()]
    if constraint_values:
        lines.extend(f"- {value}" for value in constraint_values)
    elif note("constraints"):
        lines.append(f"- {note('constraints')}")
    else:
        lines.append("（待补充）")
    lines.extend(["", "### 7.2 其他", ""])
    other_values = [_oneline(o, 300) for o in (other or []) if str(o or "").strip()]
    if other_values:
        for value in other_values:
            rid = next_id()
            cited.append((rid, ""))
            lines.append(_req_line({"req_id": rid, "priority": "P2", "text": value, "kind": "other"}))
    elif note("other"):
        lines.append(f"- {note('other')}")
    else:
        lines.append("（待补充）")

    lines.extend(["", "## 8 验收标准", ""])
    acceptance_values = [_oneline(a, 200) for a in (acceptance or []) if str(a or "").strip()]
    lines.extend(f"- {value}" for value in acceptance_values)
    if not acceptance_values:
        lines.append("（待补充）")

    lines.extend(["", "## 9 附录", "", "### 9.1 待确认问题", ""])
    question_values = [_oneline(q, 300) for q in (questions or []) if str(q or "").strip()]
    lines.extend(f"- {q}" for q in question_values)
    if not question_values:
        lines.append("没有待确认项。")
    lines.extend(["", "### 9.2 需求来源与原话", ""])
    for rid, quote in cited:
        lines.append(f"- {rid}：{quote if quote else '（无原话）'}")
    return "\n".join(lines).strip() + "\n"
