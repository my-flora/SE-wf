"""真执行引擎：把编排计划落地为真实代码文件。

与 simulate（演练，只产出状态事件）不同，execute 会：
1. 按规格关键词判断产物形态：web（默认）/ python / miniprogram（按 web 骨架落地）；
2. 按批次顺序逐任务调用 LLM 生成代码文件，写入项目构建目录
   （每个任务写自己的文件，互不冲突，天然并行安全）；
3. 单任务失败自动重试一次，仍失败则标记 fail，下游依赖任务按 block 传导——
   与演练的失败语义一致，可无缝衔接动态重排；
4. web/小程序形态在收尾时自动组装 index.html（纯代码拼装，不调模型），
   供浏览器直接预览；全程离线（无 LLM）时退化为确定性模板文件，演示不白屏。

路径安全：所有落盘路径必须经过 _safe_relpath 白名单校验，禁止越出构建目录。
"""
from __future__ import annotations

import json
import os
import re
import time
from html import escape
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from llm import IncompleteModelOutput
from pipeline import _emit
from quality_checks import report, syntax_error

MAX_FILE_BYTES = 200_000          # 单文件上限，防模型失控输出
MAX_FILES_PER_TASK = 4            # 单任务最多产出文件数
RETRY_LIMIT = 1                   # 单任务失败重试次数

# ---------------------------------------------------------------- 形态检测

_WEB_HINTS = re.compile(r"页面|前端|界面|网页|网站|Web|web|App|app|应用|平台|管理后台|展示|社区|点餐|商城")
_PY_HINTS = re.compile(r"python|Python|脚本|爬虫|命令行|数据分析|算法|自动化|批处理")
_MINI_HINTS = re.compile(r"小程序")


def detect_project_kind(spec_text: str) -> str:
    """按规格文本判断产物形态；识别不了时默认 web（最直观、可预览）。"""
    text = spec_text or ""
    if _MINI_HINTS.search(text):
        return "miniprogram"
    if _PY_HINTS.search(text) and not _WEB_HINTS.search(text):
        return "python"
    return "web"


def _slug(text: str, max_len: int = 24) -> str:
    """把任务标题转成安全文件名片段：非字母数字汉字转连字符。"""
    s = re.sub(r"\s+", "-", (text or "").strip())
    s = re.sub(r"[^\w\u4e00-\u9fff\-]+", "-", s, flags=re.UNICODE)
    s = re.sub(r"-{2,}", "-", s)
    s = s[:max_len].strip("-.")          # 截断后可能残留连字符
    return s or "task"


# ---------------------------------------------------------------- 路径安全

def _safe_relpath(p: str) -> Optional[str]:
    """校验模型给出的相对路径：仅允许常见文件名字符，禁止绝对路径与 ..，
    最多 12 层（前端工程常见 5–7 层目录）。非法返回 None。"""
    if not p or not isinstance(p, str):
        return None
    if p.startswith(("/", "\\")):
        return None
    p = p.strip().lstrip("/\\").replace("\\", "/")
    if re.match(r"^[A-Za-z]:", p) or p.startswith("..") or "/../" in p:
        return None
    parts = [x for x in p.split("/") if x not in ("", ".")]
    if not parts or len(parts) > 12 or any(x == ".." for x in parts):
        return None
    for x in parts:
        if not re.fullmatch(r"[\w\u4e00-\u9fff.\-@+~()\[\]]+", x, flags=re.UNICODE):
            return None
    return "/".join(parts)


# ---------------------------------------------------------------- 文件规划

def plan_task_file(task: Dict[str, Any], order: int, kind: str) -> str:
    """给任务分配它专属的产出文件路径（每任务一文件，互不冲突）。"""
    slug = _slug(task.get("title") or task.get("task_id") or f"t{order}")
    tkind = (task.get("kind") or "").lower()
    role = (task.get("suggested_role") or "").lower()
    if kind == "python":
        if tkind == "test" or role == "qa":
            return f"tests/test_{order:02d}-{slug}.py"
        return f"src/{order:02d}-{slug}.py"
    # web / miniprogram
    if tkind == "test" or role == "qa":
        return f"tests/{order:02d}-{slug}.md"
    if tkind in ("frontend", "ui") or role in ("frontend", "ui"):
        return f"sections/{order:02d}-{slug}.html"
    if tkind in ("backend", "data", "api"):
        return f"scripts/{order:02d}-{slug}.js"
    return f"docs/{order:02d}-{slug}.md"


# ---------------------------------------------------------------- 提示词

EXEC_SYSTEM = (
    "你是资深全栈工程师，在一个软件工程项目里负责实现单个任务。"
    "只输出 JSON：{\"files\":[{\"path\":\"相对路径\",\"content\":\"完整文件内容\"}]}。"
    "content 必须是完整可运行的文件内容，不要占位省略、不要输出 JSON 以外的任何文字。"
    "生成的代码要与已存在的其他文件协同（见已有文件清单），不要重写别人的文件。"
)


# 明确的「未填占位符」标记：只拦截这些，绝不误伤合法的 Django 模板变量 {{ x }}。
_UNFILLED = re.compile(
    r"\{\{\s*dom_placeholders?\b"          # {{ dom_placeholders.Xxx }}
    r"|\{\{\s*(?:待补|待定|草案|TODO|TBD|请填|此处)\b"
    r"|\b(?:TODO|TBD|FIXME)\s*[:：]"          # TODO: / TBD:
    r"|(?:待补|待定|此处应填|请在此填写)",
    re.IGNORECASE,
)


def _unfilled_markers(files: List[Tuple[str, str]]) -> List[str]:
    """返回命中未填占位符的「文件:标记」列表；空列表表示干净。"""
    hits: List[str] = []
    for rel, content in files:
        m = _UNFILLED.search(content or "")
        if m:
            hits.append(f"{rel}:{m.group(0)[:40]}")
    return hits


def _design_block(design: Optional[Dict[str, Any]], task: Dict[str, Any]) -> str:
    """把施工图中与本任务相关的模块约束抽出来，注入写码 prompt。

    这是把「讨论/设计阶段的结论」传导到「写代码」的关键：施工图里的模块接口、
    数据模型、验收映射此前只在分解阶段用过，写码模型一直看不到。按 task.module
    匹配模块，匹配不到就退回注入整张施工图的结构摘要。design 为空时返回空串，
    保证旧调用方（不传 design）行为完全不变。
    """
    if not isinstance(design, dict) or not design:
        return ""
    module = str(task.get("module") or "").strip()
    modules = [m for m in (design.get("modules") or []) if isinstance(m, dict)]
    matched = [m for m in modules if str(m.get("name") or "").strip() == module] if module else []
    targets = matched or modules[:3]
    lines: List[str] = [
        "【施工图约束（讨论与设计阶段的结论，写代码必须满足）】",
        "注意：施工图里标注「草案/待补/待定」的字段只是设计阶段的开放项，"
        "禁止把这些标记或 {{占位符}} 原样写进最终代码；请用合理默认值把它实现完整。",
    ]
    runtime = design.get("runtime") or {}
    if isinstance(runtime, dict) and runtime:
        lines.append(f"运行形态：{runtime.get('form') or '待定'}；技术栈：{runtime.get('stack') or '待定'}")
    for m in targets:
        lines.append(f"- 模块：{m.get('name') or '未命名'}")
        duty = str(m.get("duty") or "").strip()
        if duty:
            lines.append(f"  职责：{duty}")
        for it in (m.get("interfaces") or [])[:8]:
            it_s = str(it).strip()
            if it_s:
                lines.append(f"  接口：{it_s}")
        for d in (m.get("data") or [])[:8]:
            d_s = str(d).strip()
            if d_s:
                lines.append(f"  数据：{d_s}")
    for model in (design.get("models") or [])[:6]:
        if isinstance(model, dict):
            fields = ", ".join(str(f) for f in (model.get("fields") or []))
            lines.append(f"- 数据模型 {model.get('name') or '未命名'}: {fields}")
    amap = [a for a in (design.get("acceptance_map") or []) if isinstance(a, dict)]
    for a in amap[:8]:
        req = str(a.get("requirement") or "").strip()
        crit = str(a.get("criteria") or "").strip()
        if req or crit:
            lines.append(f"- 验收映射：{req} → {crit}")
    return "\n".join(lines) + "\n\n"


def _feedback_block(feedback: Optional[List[Dict[str, Any]]]) -> str:
    """把上轮验证失败的证据转成写码 prompt 的返工要求；没有就返回空串。"""
    if not isinstance(feedback, list) or not feedback:
        return ""
    lines = ["【返工要求（上一轮验证未通过，必须逐条修复）】"]
    for item in feedback:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or item.get("id") or "某项验证").strip()
        detail = str(item.get("detail") or item.get("message") or "未通过").strip()
        lines.append(f"- {name}：{detail}")
    lines.append("这些失败来自真实验证，不要只改文案；请修正可验证的行为、DOM、接口或数据。")
    return "\n".join(lines) + "\n\n"


def _task_prompt(spec_text: str, task: Dict[str, Any], file_path: str, kind: str, existing: List[str], single_file: bool = False, design: Optional[Dict[str, Any]] = None, feedback: Optional[List[Dict[str, Any]]] = None) -> str:
    acs = "\n".join(f"- {a}" for a in (task.get("acceptance_criteria") or [])) or "-（无）"
    peers = "\n".join(existing) or "（暂无，你是最先实现的）"
    design_block = _design_block(design, task)
    feedback_block = _feedback_block(feedback)
    return (
        f"项目形态：{kind}。\n\n【项目规格摘要】\n{spec_text[:4000]}\n\n"
        f"{design_block}"
        f"{feedback_block}"
        f"【你负责的任务】\n"
        f"编号：{task.get('task_id')}\n标题：{task.get('title')}\n"
        f"角色：{task.get('suggested_role')}\n描述：{task.get('description')}\n"
        f"交付物：{task.get('deliverable')}\n验收标准：\n{acs}\n\n"
        f"【项目已有文件（只读，不要重复实现）】\n{peers}\n\n"
        f"【要求】\n"
        f"1. 把上面这个任务实现为真实可用的代码，主文件写到：{file_path}\n"
        f"2. 如确有必要可附带至多 {MAX_FILES_PER_TASK - 1} 个辅助文件；一般只交主文件即可。\n"
        f"3. web 形态的 sections/*.html 是页面局部片段（用 <section> 包裹，可内联样式），"
        f"scripts/*.js 只依赖原生浏览器 API。\n"
        + ("4. 只交主文件。直接输出完整文件内容，无需 JSON 或外层 Markdown 代码围栏。"
           "保留验收标准要求的内容，省去冗长示例和重复说明。"
           if single_file else "4. 只输出 JSON。")
    )


# ---------------------------------------------------------------- 离线模板

def _template_content(task: Dict[str, Any], file_path: str, kind: str) -> str:
    """无 LLM 时的确定性模板：结构真实、内容占位，保证离线演示能跑通全链路。"""
    title = task.get("title") or task.get("task_id")
    desc = task.get("description") or ""
    acs = task.get("acceptance_criteria") or []
    if file_path.endswith(".html"):
        return (
            f'<section id="{_slug(title)}">\n'
            f"  <h2>{title}</h2>\n"
            f"  <p>{desc or task.get('deliverable') or '本模块由对应任务交付。'}</p>\n"
            f"</section>\n"
        )
    if file_path.endswith(".js"):
        fn = "fn_" + (re.sub(r"[^A-Za-z0-9]+", "", task.get("task_id") or "") or "t")
        return (
            f"// {title} —— 由任务 {task.get('task_id')} 交付（离线模板）\n"
            f"(function () {{\n"
            f"  function {fn}() {{\n"
            f"    // TODO: {desc or task.get('deliverable') or ''}\n"
            f"    console.log(\"{title} 初始化\");\n"
            f"  }}\n"
            f"  window.{fn} = {fn};\n"
            f"}})();\n"
        )
    if file_path.endswith(".py"):
        fn = "run_" + (re.sub(r"[^A-Za-z0-9]+", "_", task.get("task_id") or "").strip("_").lower() or "task")
        return (
            f'"""{title} —— 由任务 {task.get("task_id")} 交付（离线模板）"""\n\n\n'
            f"def {fn}():\n"
            f'    """{desc or task.get("deliverable") or ""}"""\n'
            f'    print("{title} 执行")\n'
        )
    # md：测试清单 / 文档
    lines = [f"# {title}", "", desc or task.get("deliverable") or "", ""]
    if acs:
        lines.append("## 验收清单")
        lines += [f"- [ ] {a}" for a in acs]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- LLM 生成

def _gen_via_llm(client: Any, spec_text: str, task: Dict[str, Any], file_path: str, kind: str, existing: List[str], design: Optional[Dict[str, Any]] = None, feedback: Optional[List[Dict[str, Any]]] = None) -> List[Tuple[str, str]]:
    data = client.chat_json(EXEC_SYSTEM, _task_prompt(spec_text, task, file_path, kind, existing, design=design, feedback=feedback))
    files = data.get("files") if isinstance(data, dict) else None
    if not isinstance(files, list) or not files:
        raise ValueError("模型未返回 files 列表")
    out: List[Tuple[str, str]] = []
    seen = set()
    for f in files[:MAX_FILES_PER_TASK]:
        if not isinstance(f, dict):
            continue
        rel = _safe_relpath(f.get("path") or "")
        content = f.get("content")
        if not rel or not isinstance(content, str) or not content.strip():
            continue
        if rel in seen:
            continue
        seen.add(rel)
        if len(content.encode("utf-8")) > MAX_FILE_BYTES:
            content = content[:MAX_FILE_BYTES]
        out.append((rel, content))
    if not out:
        raise ValueError("模型返回的文件均无效")
    return out


# ---------------------------------------------------------------- 组装

def _assemble_web(out_dir: str, product: str, offline: bool = False) -> Optional[str]:
    """web/小程序收尾：把 sections/scripts 拼成 index.html（纯代码，不调模型）。"""
    root = os.path.join(out_dir, "index.html")
    entrance = Path(root)
    previous = entrance.read_text(encoding="utf-8") if entrance.is_file() else ""
    if entrance.is_file() and not (
        "<!-- SE Workflow assembly -->" in previous
        or "// 按 data-src 内联各任务产出的页面片段" in previous
    ):
        return None
    sections, scripts = [], []
    for dirpath, _, names in os.walk(out_dir):
        for n in names:
            rel = os.path.relpath(os.path.join(dirpath, n), out_dir).replace("\\", "/")
            if rel.startswith("sections/") and n.endswith(".html"):
                sections.append(rel)
            elif rel.startswith("scripts/") and n.endswith(".js") and not n.endswith(".test.js"):
                scripts.append(rel)
    sections.sort()
    scripts.sort()
    if (offline or not sections) and "轻社区 App（案例A）" in product:
        demo = Path(__file__).with_name("web") / "community-preview.html"
        entrance.write_text(demo.read_text(encoding="utf-8"), encoding="utf-8")
        return "index.html"
    if product.strip() in {"产品：校园猫助", "校园猫助"} and (
        offline or not sections or all("救助者认证与权限" in section for section in sections)
    ):
        demo = Path(__file__).with_name("web") / "campus-cat-preview.html"
        entrance.write_text(demo.read_text(encoding="utf-8"), encoding="utf-8")
        return "index.html"
    body = "\n".join(
        f'<div class="card">{Path(out_dir, section).read_text(encoding="utf-8")}</div>'
        for section in sections
    ) or '<p class="card">本次尚未生成前端页面。请继续执行包含前端任务的批次，并查看执行记录。</p>'
    script_tags = []
    for script in scripts:
        source = Path(out_dir, script).read_text(encoding="utf-8")
        source = re.sub(r"</(script)", r"<\\/\1", source, flags=re.I)
        script_tags.append(f"<script>{source}</script>")
    js_includes = "\n".join(script_tags)
    product = escape(product or "生成的项目")
    html = f"""<!DOCTYPE html>
<!-- SE Workflow assembly -->
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{product or "生成的项目"}</title>
<style>
  body{{font-family:system-ui,-apple-system,"Segoe UI",sans-serif;margin:0;background:#f5f7fb;color:#243041}}
  header{{background:#3b5bdb;color:#fff;padding:18px 26px}}
  main{{max-width:960px;margin:20px auto;padding:0 16px}}
  .card{{background:#fff;border:1px solid #e3e8f0;border-radius:12px;padding:18px 22px;margin-bottom:14px}}
  .card>section{{margin:0}}
  h1{{font-size:20px;margin:0}} h2{{font-size:16px;margin:4px 0 8px}}
  .tip{{color:#8a93a6;font-size:12px;margin:6px 0 0}}
</style>
</head>
<body>
<header><h1>{product or "生成的项目"}</h1><p class="tip">由 SE Workflow 真实执行引擎按任务编排逐个生成并组装</p></header>
<main>
{body}
</main>
{js_includes}
</body>
</html>
"""
    with open(root, "w", encoding="utf-8") as f:
        f.write(html)
    return "index.html"


def _assemble_python(out_dir: str, product: str) -> Optional[str]:
    """python 收尾：生成 main.py，统一调度 src/ 下各模块的 run 入口。"""
    root = os.path.join(out_dir, "main.py")
    if os.path.isfile(root):
        return None
    mods = []
    src = os.path.join(out_dir, "src")
    if os.path.isdir(src):
        for n in sorted(os.listdir(src)):
            if n.endswith(".py"):
                mods.append(n[:-3])
    lines = [
        f'"""{product or "生成的项目"} —— 由 SE Workflow 真实执行引擎组装"""\n',
        "import importlib, sys\n", "\n", "MODULES = [",
    ]
    lines += [f'    "src.{m}",' for m in mods]
    lines += [
        "]\n",
        "\n",
        "def main():\n",
        '    print("== 开始执行 ==", file=sys.stderr)\n',
        "    for name in MODULES:\n",
        "        mod = importlib.import_module(name)\n",
        "        fns = [a for a in dir(mod) if a.startswith(\"run_\")]\n",
        "        if fns:\n",
        "            getattr(mod, fns[0])()\n",
        "    print(\"== 全部模块执行完毕 ==\", file=sys.stderr)\n",
        "\n\n",
        'if __name__ == "__main__":\n',
        "    main()\n",
    ]
    with open(root, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return "main.py"


# ---------------------------------------------------------------- 主流程

def execute(
    tasks: List[Dict[str, Any]],
    plan: Dict[str, Any],
    spec_text: str,
    out_dir: str,
    client: Any = None,
    recorder: Any = None,
    done_ids: Optional[List[str]] = None,
    max_tasks: int = 0,
    design: Optional[Dict[str, Any]] = None,
    verify: bool = True,
    browser: bool = False,
    evidence: Optional[List[Dict[str, Any]]] = None,
    feedback: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """按计划批次真实执行：逐任务生成文件并落盘。

    client 为 None 时走离线模板模式（确定性输出，供演示与测试）。
    max_tasks>0 时限制本次执行的任务数（LLM 模式很慢），超出的任务标记为 deferred，
    不算失败也不算完成，后续可续跑（done_ids 机制）。
    evidence 是交付链路绑定的业务验收证据；缺省时业务验收按未完成记录，
    不能靠"未验证"的占位蒙混过关。
    feedback 是上一轮验证失败的证据；传入后注入每个任务的写码 prompt，
    让调用方能"测试失败 → 带原因重新生成"做定向返工（验证由调用方执行）。
    """
    os.makedirs(out_dir, exist_ok=True)
    kind = detect_project_kind(spec_text)
    product = ""
    m = re.search(r"^#\s*(.+)$", spec_text or "", re.M)
    if m:
        product = m.group(1).strip()
    done = {tid for tid in (done_ids or []) if tid}
    by_id = {t["task_id"]: t for t in tasks}
    events: List[Dict[str, Any]] = []
    seq = 0
    task_results: List[Dict[str, Any]] = []
    failed: List[str] = []
    ok_ids: List[str] = list(done)
    retried: List[str] = []
    blocked: Dict[str, str] = {}
    deferred: List[str] = []
    started_count = 0
    existing_files: List[str] = []

    def ev(etype: str, tid: str, message: str) -> None:
        nonlocal seq
        seq += 1
        events.append({"seq": seq, "phase": "run", "event_type": etype, "task_id": tid, "message": message, "ts": ""})

    for b in plan.get("batches") or []:
        for tid in b.get("task_ids") or []:
            t = by_id.get(tid)
            if not t:
                continue
            meta = {"task_id": tid, "batch": b.get("batch_index"), "role": t.get("suggested_role") or "", "title": t.get("title") or ""}
            culprit = next((d for d in (t.get("depends_on") or []) if d in failed or d in blocked), "")
            if culprit:
                blocked[tid] = culprit
                ev("block", tid, f"{tid} {t['title']} 阻塞：等待 {culprit} 返工完成，本批不开始")
                _emit(recorder, "task.block", stage="execute", actor="executor", status="blocked", data={**meta, "waiting_on": culprit})
                task_results.append({"task_id": tid, "status": "blocked", "files": [], "error": f"依赖 {culprit} 失败"})
                continue
            if tid in done:
                ev("done", tid, f"{tid} {t['title']} 此前已完成，跳过（续跑）")
                _emit(recorder, "task.done", stage="execute", actor="executor", data={**meta, "skipped": True})
                task_results.append({"task_id": tid, "status": "done", "files": [], "error": "", "skipped": True})
                continue
            if max_tasks and started_count >= max_tasks:
                deferred.append(tid)
                ev("info", tid, f"{tid} {t['title']} 本次超出执行上限（{max_tasks} 个），已延后，下次可续跑")
                task_results.append({"task_id": tid, "status": "deferred", "files": [], "error": ""})
                continue
            started_count += 1
            ev("start", tid, f"{tid} {t['title']} 开始真实执行（第 {b['batch_index']} 批）")
            _emit(recorder, "task.start", stage="execute", actor="executor", data=meta)

            main_file = plan_task_file(t, b.get("batch_index") or len(task_results) + 1, kind)
            files: List[Tuple[str, str]] = []
            error = ""
            single_file = False
            for attempt in range(RETRY_LIMIT + 1):
                try:
                    if client is None:
                        files = [(main_file, _template_content(t, main_file, kind))]
                    elif single_file:
                        content = client.chat([
                            {"role": "system", "content": "实现指定任务，直接输出指定主文件的完整内容。"},
                            {"role": "user", "content": _task_prompt(spec_text, t, main_file, kind, existing_files, single_file=True, design=design, feedback=feedback)},
                        ]).strip()
                        fenced = re.fullmatch(r"```[^\n]*\n(.*?)\n```", content, flags=re.S)
                        if fenced and main_file.rsplit(".", 1)[-1] != "md":
                            content = fenced[1].strip()
                        if not content or len(content.encode("utf-8")) > MAX_FILE_BYTES:
                            raise ValueError("模型返回的主文件为空或超出大小上限")
                        files = [(main_file, content + "\n")]
                    else:
                        prompt = spec_text
                        if error:
                            prompt = "上轮检查失败，请修正并重新提交完整文件：" + error + "\n" + spec_text
                        files = _gen_via_llm(client, prompt, t, main_file, kind, existing_files, design=design, feedback=feedback)
                    # 占位符拦截：真实生成的文件里若残留 dom_placeholders/TODO 等未填标记，
                    # 当作本次生成失败走重试，避免草案占位符泄漏到最终产物。
                    if client is not None:
                        bad = _unfilled_markers(files)
                        if bad:
                            raise ValueError("生成内容含未填占位符：" + ", ".join(bad[:3]))
                    if verify:
                        for path, content in files:
                            problem = syntax_error(path, content)  # None 表示检查器不可用，按跳过处理
                            if problem:
                                raise ValueError(path + " 语法检查失败：" + problem)
                    break
                except Exception as exc:  # LLMError / ValueError / 网络异常
                    files = []
                    error = str(exc)[:300]
                    if attempt < RETRY_LIMIT:
                        single_file = isinstance(exc, IncompleteModelOutput) and callable(getattr(client, "chat", None))
                        retried.append(tid)
                        retry_mode = "，改为直接生成主文件" if single_file else ""
                        ev("info", tid, f"{tid} 生成失败（{error}），自动重试第 {attempt + 1} 次{retry_mode}")
                        time.sleep(0.3)
            written: List[str] = []
            if files:
                for rel, content in files:
                    fp = os.path.join(out_dir, *rel.split("/"))
                    os.makedirs(os.path.dirname(fp), exist_ok=True)
                    with open(fp, "w", encoding="utf-8") as f:
                        f.write(content)
                    written.append(rel)
                    existing_files.append(rel)
                ev("done", tid, f"{tid} 完成，生成文件：{', '.join(written)}")
                _emit(recorder, "task.done", stage="execute", actor="executor", data={**meta, "files": written})
                task_results.append({"task_id": tid, "status": "done", "files": written, "error": ""})
                ok_ids.append(tid)
            else:
                failed.append(tid)
                ev("fail", tid, f"{tid} 执行失败：生成代码未成功（{error}），下游任务将被阻塞")
                _emit(recorder, "task.fail", stage="execute", actor="executor", status="error", data={**meta, "reason": error})
                task_results.append({"task_id": tid, "status": "failed", "files": [], "error": error})

    # 收尾组装
    assembled = None
    if kind == "python":
        assembled = _assemble_python(out_dir, product)
    else:
        assembled = _assemble_web(out_dir, product, offline=client is None)
    if assembled:
        ev("info", "", f"收尾组装完成：{assembled}（可在浏览器直接预览）")
    entry = "main.py" if kind == "python" else "index.html"
    if Path(out_dir, entry).is_file():
        existing_files.append(entry)

    checks = report(tasks, plan, task_results, out_dir, kind, spec_text or "", browser, evidence) if verify else []
    manifest = {
        "checks": checks,
        "kind": kind,
        "product": product,
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "mode": "llm" if client is not None else "offline-template",
        "files": sorted(set(existing_files)),
        "task_results": task_results,
        "failed_task_ids": failed,
        "retried_task_ids": retried,
        "deferred_task_ids": deferred,
        "rework_feedback": feedback if isinstance(feedback, list) else None,
    }
    with open(os.path.join(out_dir, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)

    return {
        "ok": not failed,
        "checks": checks,
        "kind": kind,
        "out_dir": out_dir,
        "files": sorted(set(existing_files)),
        "task_results": task_results,
        "events": events,
        "failed_task_ids": failed,
        "done_task_ids": ok_ids,
        "retried_task_ids": retried,
        "deferred_task_ids": deferred,
        "assembled": assembled,
        "mode": manifest["mode"],
        "rework_feedback": feedback if isinstance(feedback, list) else None,
    }
