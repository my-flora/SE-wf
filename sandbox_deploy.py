"""交付物沙盒部署：按启动清单/源码推导真正拉起进程，分配端口，再用同源网关代理。

为什么需要它：交付卡片此前只有「下载 zip」。交付物往往不是一张静态页，
而是多个后端服务 + 静态前端（每个页面用相对路径 ``/api/...`` 调服务），
让用户解压、读 README、起 5 个进程、再自己配反代，等于把审查通过的成果又退回手工验证。

这里做三件事：
1. 读工作区的启动清单 ``workflow-serve.json``；没有就按源码自动推导
   （扫描带 ``__main__`` 的 ``ThreadingHTTPServer`` 模块、路由字面量/注释、``index.html``）。
2. 把已交付工作区复制进临时沙盒目录（不污染项目工作区），给每个服务分配空闲端口、
   注入 ``HOST``/``PORT`` 环境变量并拉起真实子进程，等待端口就绪。
3. 在 127.0.0.1 的随机端口上起一个同源网关：``/<app>/`` 托管静态前端，
   ``/api/...`` 按识别到的路由转发给对应服务。静态页与 API 同源，
   前端代码里写死的相对路径 ``fetch("/api/...")`` 无需改动即可工作。

安全边界：服务命令沿用 product_checks 的可执行白名单与参数校验（不接受 shell 表达式）；
网关只监听回环地址；静态文件读取拒绝 ``..`` 与越界路径；所有部署都在临时副本里，
停止时连同进程、网关和副本一起回收。
"""
from __future__ import annotations

import atexit
import html
import http.client
import json
import mimetypes
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

import local_workspace
import product_checks
from config import KILL_WAIT_TIMEOUT

MANIFEST = "workflow-serve.json"
START_TIMEOUT = 20.0
PROXY_TIMEOUT = 120.0
READY_INTERVAL = 0.15
LOG_TAIL_CHARS = 900
MAX_SERVICES = 12
MAX_APPS = 20
MAX_ROUTES = 200
MAX_BODY_BYTES = 128 * 1024 * 1024
SERVICE_ID_RE = re.compile(r"[a-zA-Z0-9_-]{1,40}")
PORT_ENV_RE = re.compile(r"[A-Z_][A-Z0-9_]{0,40}")
PLACEHOLDER_RE = re.compile(r"\{[^/{}]*\}")
RESERVED_IDS = {"api", "__sandbox", "sandbox"}
HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade",
    # Content-Length 由网关按真实字节数重算；Host 改为上游地址
    "content-length", "host",
}
MIME_OVERRIDE = {
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".wasm": "application/wasm",
    ".md": "text/plain; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".map": "application/json; charset=utf-8",
}
SERVICE_STEM_ALIASES = {"api", "app", "main", "server", "wsgi", "asgi", "entry"}


class DeployError(ValueError):
    """部署配置或启动过程失败；消息直接展示给用户。"""


# --------------------------------------------------------------------------- 路由与清单

def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _unique_id(candidate: str, used: set[str], prefix: str = "svc") -> str:
    base = re.sub(r"[^a-zA-Z0-9_-]+", "-", candidate or "").strip("-").lower() or prefix
    base = base[:40] or prefix
    if base in RESERVED_IDS:
        base = prefix + "-" + base
    name, index = base, 2
    while name in used:
        name = f"{base}-{index}"
        index += 1
    used.add(name)
    return name


class _Service:
    def __init__(self, entry: dict):
        self.id: str = entry["id"]
        self.argv: list[str] = entry["resolved_argv"]
        self.entry: str = " ".join(entry["argv"])
        self.routes: list[str] = entry["routes"]
        self.port_env: str = entry.get("port_env") or "PORT"
        self.env: dict = entry.get("env") or {}
        self.port = 0
        self.proc: subprocess.Popen | None = None
        self.log_path: Path | None = None
        self.log_stream = None
        self.error = ""

    def state(self) -> str:
        if self.proc is None:
            return "starting"
        if self.error:
            return "failed"
        code = self.proc.poll()
        return "running" if code is None else f"exited({code})"


class _Route:
    def __init__(self, service: _Service, pattern: str):
        segments = pattern.strip("/").split("/")
        parts, literal_segments, literal_chars = [], 0, 0
        for seg in segments:
            if PLACEHOLDER_RE.fullmatch(seg):
                parts.append(r"[^/]+")
            else:
                parts.append(re.escape(seg))
                literal_segments += 1
                literal_chars += len(seg)
        self.service = service
        self.pattern = pattern
        self.regex = re.compile("^/" + "/".join(parts) + "$")
        # 多个服务都能匹配时，优先更"具体"的那条：字面段更多、字面字符更多、段数更多
        self.score = (literal_segments, literal_chars, len(segments))
        self.shape = "/" + "/".join("{}" if PLACEHOLDER_RE.fullmatch(s) else s for s in segments)


def _canonical_route(pattern: str) -> str | None:
    """把一条路由规范成 /api/a/{x}/b 形式；不合法返回 None。"""
    if not isinstance(pattern, str):
        return None
    p = pattern.strip()
    if not p.startswith("/") or len(p) > 300 or any(ch.isspace() for ch in p):
        return None
    if "?" in p or "#" in p or "//" in p:
        return None
    p = re.sub(r"\{[^/{}]*\}", "{}", p).rstrip("/")
    if not p or not p.startswith("/api"):
        return None
    return p


def _regex_literal_to_route(text: str) -> str | None:
    """把 re.compile(r"^/api/courses/(?P<course_id>[^/]+)/materials$") 的字面量转成路由。"""
    p = text.strip()
    if p.startswith("^"):
        p = p[1:]
    if p.endswith("$"):
        p = p[:-1]
    p = re.sub(r"\(\?P<[^>]+>\[\^/\]\+\)", "{}", p)
    p = p.replace("[^/]+", "{}")
    if not p.startswith("/api/"):
        return None
    # 仍含正则元字符说明不是纯路径模式，跳过，避免误把复杂表达式当路由
    if re.search(r"[()\[\]\\+*?|^$]", p):
        return None
    return _canonical_route(p)


def _routes_from_source(source: str) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()

    def add(pattern: str | None) -> None:
        canonical = _canonical_route(pattern) if pattern else None
        if canonical and canonical not in seen:
            seen.add(canonical)
            found.append(canonical)

    # 1) 正则常量：^/api/...
    for match in re.finditer(r"""(['"])(\^/api/[^'"]+)\1""", source):
        add(_regex_literal_to_route(match.group(2)))
    # 2) 文档字符串 / 注释里的成行路由：- GET /api/... 或 # /api/...
    for line in source.splitlines():
        match = re.match(
            r"""^\s*(?:[-*]\s*(?:GET|POST|PUT|DELETE|PATCH)\s+|#+\s*)(/api/[^\s'"`?#]+)""",
            line,
        )
        if match:
            add(match.group(1))
    # 3) 代码里的路径字符串字面量："/api/..."
    for match in re.finditer(r"""(['"])(/api/[A-Za-z0-9_\-/{}.]+)\1""", source):
        add(match.group(2))
    return sorted(found, key=lambda p: (-len(p), p))


def _source_services(root: Path, files: list[tuple[str, Path]]) -> list[dict]:
    services: list[dict] = []
    used: set[str] = set()
    for name, path in files:
        if not name.endswith(".py"):
            continue
        parts = name[:-3].split("/")
        base = parts[-1]
        if base.startswith("test_") or base == "__init__" or "tests" in parts[:-1]:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if "HTTPServer" not in text or not re.search(r"__name__\s*==\s*['\"]__main__['\"]", text):
            continue
        routes = _routes_from_source(text)
        if all(part.isidentifier() for part in parts):
            entry = ".".join(parts)
            argv = ["python", "-m", entry]
        else:
            entry = name
            argv = ["python", name]
        candidate = parts[-2] if base in SERVICE_STEM_ALIASES and len(parts) >= 2 else base
        services.append({"id": _unique_id(candidate, used), "argv": argv, "routes": routes})
    services.sort(key=lambda item: item["id"])
    return services


def _discover_apps(root: Path, files: list[tuple[str, Path]]) -> list[dict]:
    apps: list[dict] = []
    used: set[str] = set()
    for name, path in files:
        if name.rsplit("/", 1)[-1] != "index.html":
            continue
        folder = name.rsplit("/", 1)[0] if "/" in name else ""
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        title_match = re.search(r"<title[^>]*>(.*?)</title>", text, re.S | re.I)
        title = html.unescape(re.sub(r"\s+", " ", title_match.group(1)).strip()) if title_match else ""
        if not title:
            title = folder or "首页"
        base = folder.split("/")[-1] if folder else "app"
        apps.append({"id": _unique_id(base, used, prefix="app"), "title": title[:60], "root": folder})
    apps.sort(key=lambda item: item["id"])
    return apps


def derive_manifest(root: Path) -> tuple[dict, list[str]]:
    """没有 workflow-serve.json 时按工作区源码推导启动清单。"""
    root = Path(root)
    files = list(local_workspace.tracked_files(root))
    services = _source_services(root, files)
    apps = _discover_apps(root, files)
    if not services and not apps:
        raise DeployError(
            f"工作区里既没有可启动的 HTTP 服务，也没有 index.html 页面；"
            f"请在工作区根目录添加 {MANIFEST} 说明启动方式（services: [{{id, argv, routes}}]；apps: [{{id, root}}]）"
        )
    warnings = []
    for svc in services:
        if not svc["routes"]:
            warnings.append(
                f"服务 {svc['id']}（{svc['argv'][-1]}）未识别到 /api 路由，网关不会向它转发请求；"
                f"可在 {MANIFEST} 里为它显式写明 routes"
            )
    return {"services": services, "apps": apps}, warnings


FILE_BROWSER_DIR = "_file-browser"
MAX_INLINE_FILE_BYTES = 96 * 1024
MAX_INLINE_TOTAL_BYTES = 3 * 1024 * 1024
PREVIEW_SUFFIXES = {
    ".java", ".kt", ".js", ".mjs", ".ts", ".json", ".html", ".htm", ".css", ".md", ".txt",
    ".xml", ".yml", ".yaml", ".py", ".wxml", ".wxss", ".sql", ".sh", ".bat", ".cmd",
    ".properties", ".gradle", ".ini", ".conf", ".env", ".vue", ".go", ".cs", ".php", ".rb",
}

FILE_BROWSER_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>交付物清单</title>
<style>
*{box-sizing:border-box}
body{margin:0;height:100vh;display:flex;font:14px/1.6 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif;color:#1f2328;background:#fff}
aside{width:330px;flex:none;border-right:1px solid #e5e7eb;display:flex;flex-direction:column;background:#fafafa}
aside h1{margin:0;padding:14px 16px 6px;font-size:15px}
aside p{margin:0;padding:0 16px 12px;color:#6b7280;font-size:12px;border-bottom:1px solid #e5e7eb}
ul{list-style:none;margin:0;padding:6px 0;overflow:auto;flex:1}
li{padding:6px 16px;cursor:pointer;font-family:ui-monospace,Consolas,monospace;font-size:12.5px;word-break:break-all;color:#24292f}
li:hover{background:#eef2f7}
li.on{background:#e3edff;color:#0b57d0}
li .size{color:#9ca3af;margin-left:6px}
main{flex:1;display:flex;flex-direction:column;min-width:0}
#meta{padding:12px 18px;border-bottom:1px solid #e5e7eb;font-family:ui-monospace,Consolas,monospace;font-size:12.5px;color:#4b5563;white-space:nowrap;overflow:auto}
pre{margin:0;padding:16px 18px;overflow:auto;flex:1;font:12.5px/1.65 ui-monospace,Consolas,monospace;white-space:pre-wrap;word-break:break-word}
.empty{color:#9ca3af;padding:40px 18px}
</style></head>
<body>
<aside><h1>交付物清单</h1><p>这个工作区没有可直接运行的前端入口（例如后端服务 + 小程序页面）。下面列出全部交付文件，点一条看内容；小程序页面要用微信开发者工具打开 <code>miniprogram/</code> 目录才能预览。</p><ul id="list"></ul></aside>
<main><div id="meta">未选择文件</div><pre id="content" class="empty">左侧点一条文件查看内容</pre></main>
<script id="payload" type="application/json">__DATA__</script>
<script>
(function(){
  var data = JSON.parse(document.getElementById('payload').textContent);
  var list = document.getElementById('list');
  var meta = document.getElementById('meta');
  var body = document.getElementById('content');
  function kb(n){ return n < 1024 ? n + ' B' : (n/1024).toFixed(1) + ' KB'; }
  data.files.forEach(function(file, index){
    var li = document.createElement('li');
    li.textContent = file.name;
    var span = document.createElement('span');
    span.className = 'size';
    span.textContent = kb(file.size);
    li.appendChild(span);
    li.onclick = function(){
      Array.prototype.forEach.call(list.children, function(node){ node.classList.remove('on'); });
      li.classList.add('on');
      meta.textContent = file.name + ' · ' + kb(file.size) + (file.text === null ? ' · 二进制或超大，未内联' : '');
      body.classList.remove('empty');
      body.textContent = file.text === null
        ? '这个文件没有内联预览（非文本，或超过单文件 96 KB / 总量 3 MB 的上限）。\\n完整内容在工作区的同名路径下。'
        : file.text;
      body.scrollTop = 0;
    };
    if (index === 0) { setTimeout(function(){ li.click(); }, 0); }
    list.appendChild(li);
  });
})();
</script>
</body></html>
"""


def _write_file_browser(workspace: Path) -> dict:
    """没有可运行入口时，生成一份能点开的交付物清单页。

    现场踩过：交付的是 Java 后端 + 微信小程序页面，既没有 index.html 也没有
    workflow-serve.json，「打开交付应用」就永远只报一句"既没有可启动的 HTTP 服务"——
    等于到交付这一步还是打不开。这里退一步：至少让全部交付物能点开看。
    """
    files = []
    total = 0
    for name, path in local_workspace.tracked_files(workspace):
        try:
            size = os.stat(local_workspace.io_path(path)).st_size
        except OSError:
            continue
        item = {"name": name, "size": size, "text": None}
        leaf = name.rsplit("/", 1)[-1]
        suffix = ("." + leaf.rsplit(".", 1)[-1].lower()) if "." in leaf else ""
        if (suffix in PREVIEW_SUFFIXES and size <= MAX_INLINE_FILE_BYTES
                and total + size <= MAX_INLINE_TOTAL_BYTES):
            try:
                with open(local_workspace.io_path(path), encoding="utf-8", errors="replace") as stream:
                    item["text"] = stream.read()
                total += size
            except OSError:
                item["text"] = None
        files.append(item)
    files.sort(key=lambda entry: entry["name"])
    payload = json.dumps({"files": files}, ensure_ascii=False).replace("</", "<\\/")
    folder = Path(workspace) / FILE_BROWSER_DIR
    os.makedirs(local_workspace.io_path(folder), exist_ok=True)
    local_workspace.write_text(folder / "index.html", FILE_BROWSER_HTML.replace("__DATA__", payload), newline="")
    return {"id": "files", "title": "交付物清单（没有可直接运行的入口）", "root": FILE_BROWSER_DIR}


def _resolve_argv(command) -> list[str]:
    """沿用 product_checks 的可执行白名单与参数校验；python 额外补 -X utf8。

    为什么补：product_checks._argv 会给 python 加 -E（忽略 PYTHON* 环境变量），
    这会连 PYTHONIOENCODING 一起忽略，子进程 stderr 退回系统编码（Windows 上是 GBK），
    服务启动失败时日志里的中文错误就会变成乱码，用户看不懂。
    """
    resolved = list(product_checks._argv(command))
    if resolved and Path(resolved[0]) == Path(sys.executable) and "-E" in resolved[:4]:
        resolved = resolved[:2] + ["-X", "utf8"] + resolved[2:]
    return resolved


def _validate_routes(value, service_id: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_ROUTES:
        raise DeployError(f"服务 {service_id} 的 routes 须为不超过 {MAX_ROUTES} 条的路径数组")
    routes, seen = [], set()
    for item in value:
        canonical = _canonical_route(item)
        if not canonical:
            raise DeployError(f"服务 {service_id} 的路由不合法：{item!r}（须形如 /api/xxx 或 /api/xxx/{{id}}）")
        if canonical not in seen:
            seen.add(canonical)
            routes.append(canonical)
    return routes


def _validate_manifest(root: Path, data) -> dict:
    root = Path(root)
    if not isinstance(data, dict):
        raise DeployError(f"{MANIFEST} 顶层须为 JSON 对象")
    raw_services = data.get("services")
    if not isinstance(raw_services, list) or not 1 <= len(raw_services) <= MAX_SERVICES:
        raise DeployError(f"{MANIFEST} 应包含 1–{MAX_SERVICES} 个 services")
    services, used = [], set()
    for entry in raw_services:
        if not isinstance(entry, dict):
            raise DeployError("services 的每一项须为对象")
        sid = entry.get("id")
        if not isinstance(sid, str) or not SERVICE_ID_RE.fullmatch(sid) or sid in used:
            raise DeployError("服务 ID 须唯一，使用字母、数字、下划线或短横线（不超过 40 字符）")
        used.add(sid)
        try:
            resolved = _resolve_argv(entry.get("argv"))
        except ValueError as exc:
            raise DeployError(f"服务 {sid}：{exc}") from exc
        routes = _validate_routes(entry.get("routes"), sid)
        port_env = entry.get("port_env") or "PORT"
        if not isinstance(port_env, str) or not PORT_ENV_RE.fullmatch(port_env):
            raise DeployError(f"服务 {sid} 的 port_env 须为大写环境变量名，例如 PORT")
        env = entry.get("env") or {}
        if not isinstance(env, dict) or any(
            not isinstance(k, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k)
            or not isinstance(v, str) or len(v) > 500 for k, v in env.items()
        ):
            raise DeployError(f"服务 {sid} 的 env 须为 字符串→字符串 的对象")
        services.append({
            "id": sid, "argv": [str(a) for a in entry["argv"]], "resolved_argv": resolved,
            "routes": routes, "port_env": port_env, "env": env,
        })

    raw_apps = data.get("apps") or []
    if not isinstance(raw_apps, list) or len(raw_apps) > MAX_APPS:
        raise DeployError(f"apps 须为不超过 {MAX_APPS} 项的对象数组")
    apps, app_ids = [], set()
    for entry in raw_apps:
        if not isinstance(entry, dict):
            raise DeployError("apps 的每一项须为对象")
        aid = entry.get("id")
        if not isinstance(aid, str) or not SERVICE_ID_RE.fullmatch(aid) or aid in app_ids or aid.lower() in RESERVED_IDS:
            raise DeployError("应用 ID 须唯一（字母、数字、下划线或短横线），且不能占用 api 等保留字")
        app_ids.add(aid)
        app_root = entry.get("root") or ""
        if not isinstance(app_root, str):
            raise DeployError(f"应用 {aid} 的 root 须为相对目录")
        if app_root in (".", "./"):
            app_root = ""
        if app_root:
            try:
                target = local_workspace.file_path(root, app_root.strip("/"))
            except ValueError as exc:
                raise DeployError(f"应用 {aid} 的目录不合法：{app_root}") from exc
        else:
            target = root
        if not target.is_dir():
            raise DeployError(f"应用 {aid} 的目录不存在：{app_root or '工作区根目录'}")
        if not (target / "index.html").is_file():
            raise DeployError(f"应用 {aid} 的目录下缺少 index.html：{app_root or '工作区根目录'}")
        title = entry.get("title")
        if not isinstance(title, str) or not title.strip():
            try:
                text = (target / "index.html").read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = ""
            m = re.search(r"<title[^>]*>(.*?)</title>", text, re.S | re.I)
            title = html.unescape(re.sub(r"\s+", " ", m.group(1)).strip()) if m else ""
        apps.append({"id": aid, "title": (title or aid)[:60], "root": app_root})
    return {"services": services, "apps": apps}


def load_manifest(root: Path) -> tuple[dict, list[str], str]:
    """返回 (清单, 提醒列表, 来源)。优先 workflow-serve.json，其次自动推导。"""
    path = Path(root) / MANIFEST
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise DeployError(f"{MANIFEST} 不是合法 JSON：{exc}") from exc
        manifest = _validate_manifest(root, data)
        return manifest, [], MANIFEST
    derived, warnings = derive_manifest(root)
    try:
        manifest = _validate_manifest(root, derived)
    except DeployError as exc:
        raise DeployError(f"自动推导启动清单失败：{exc}；可改用 {MANIFEST} 显式声明") from exc
    return manifest, warnings, "源码自动推导"


# --------------------------------------------------------------------------- 沙盒进程与网关

def _tail(path: Path | None, limit: int = LOG_TAIL_CHARS) -> str:
    if path is None:
        return ""
    try:
        text = path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""
    return text[-limit:] if len(text) > limit else text


def _base_env() -> dict:
    keys = ("PATH", "SystemRoot", "WINDIR", "PATHEXT", "USERPROFILE", "HOME",
            "APPDATA", "LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "COMSPEC")
    env = {key: os.environ[key] for key in keys if key in os.environ}
    env.update(PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
    return env


def _content_type(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in MIME_OVERRIDE:
        return MIME_OVERRIDE[suffix]
    return mimetypes.guess_type(str(path))[0] or "application/octet-stream"


def _terminate(proc: subprocess.Popen | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    if os.name == "nt":
        killer = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"
        try:
            subprocess.run([str(killer), "/PID", str(proc.pid), "/T", "/F"],
                           timeout=KILL_WAIT_TIMEOUT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            proc.kill()
    else:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except (OSError, ProcessLookupError):
            try:
                proc.terminate()
            except OSError:
                pass
    try:
        proc.wait(timeout=KILL_WAIT_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired):
        try:
            proc.kill()
        except OSError:
            pass


def _landing_page(sandbox: "Sandbox") -> str:
    cards = []
    for app in sandbox.apps:
        href = "/" + app["id"] + "/"
        where = app["root"] or "工作区根目录"
        cards.append(
            f'<a class="app" href="{html.escape(href)}"><b>{html.escape(app["title"])}</b>'
            f'<span>{html.escape(href)} · {html.escape(where)}</span></a>'
        )
    if not cards:
        cards.append('<p class="hint">这份交付物没有页面入口，只有 API 服务。可通过 <code>/api/...</code> 调用。</p>')
    rows = "".join(
        "<tr><td>{}</td><td><code>{}</code></td><td>{}</td><td>{}</td></tr>".format(
            html.escape(svc.id), html.escape(svc.entry), len(svc.routes),
            html.escape(svc.state()), 
        )
        for svc in sandbox.services
    )
    warnings = "".join(f"<p class=\"warn\">{html.escape(w)}</p>" for w in sandbox.warnings)
    failures = "".join(
        '<div class="warn"><b>服务 {} 未就绪（{}）</b><pre>{}</pre></div>'.format(
            html.escape(svc.id), html.escape(svc.state()),
            html.escape((svc.error or _tail(svc.log_path, 500))[:1200]),
        )
        for svc in sandbox.services if svc.state() != "running"
    )
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>交付应用 · 沙盒预览</title>
<style>
  :root {{ color-scheme: light dark; }}
  body {{ margin: 0; font: 14px/1.6 system-ui, -apple-system, "Segoe UI", "Microsoft YaHei", sans-serif; background: #f5f6fb; color: #1f2430; }}
  main {{ max-width: 860px; margin: 0 auto; padding: 32px 20px 48px; }}
  h1 {{ font-size: 20px; margin: 0 0 6px; }}
  h2 {{ font-size: 14px; margin: 28px 0 10px; color: #4b5563; }}
  .note {{ margin: 0 0 18px; color: #5b6474; }}
  .warn {{ margin: 8px 0; padding: 8px 12px; border-radius: 8px; background: #fff7e6; color: #8a5a00; }}
  .warn pre {{ margin: 6px 0 0; white-space: pre-wrap; word-break: break-all; font-size: 12px; }}
  .apps {{ display: grid; gap: 12px; }}
  .app {{ display: block; padding: 16px 18px; border-radius: 12px; background: #fff; border: 1px solid #dfe3ee; text-decoration: none; color: inherit; }}
  .app:hover {{ border-color: #8ea2ff; box-shadow: 0 4px 16px rgba(76,99,208,.12); }}
  .app b {{ display: block; font-size: 16px; margin-bottom: 2px; }}
  .app span {{ color: #6b7385; font-size: 12px; }}
  table {{ width: 100%; border-collapse: collapse; background: #fff; border: 1px solid #dfe3ee; border-radius: 10px; overflow: hidden; }}
  th, td {{ text-align: left; padding: 8px 10px; border-bottom: 1px solid #eef1f7; font-size: 12px; }}
  th {{ color: #6b7385; font-weight: 600; }}
  tr:last-child td {{ border-bottom: 0; }}
  code {{ font-family: ui-monospace, Consolas, monospace; font-size: 12px; }}
  @media (prefers-color-scheme: dark) {{
    body {{ background: #14161c; color: #e6e9f2; }}
    .app, table {{ background: #1d212b; border-color: #2d3340; }}
    .note, .app span, th, h2 {{ color: #9aa3b5; }}
    th, td {{ border-color: #2a303c; }}
  }}
</style>
</head>
<body>
<main>
  <h1>交付应用 · 沙盒预览</h1>
  <p class="note">运行在临时副本里，数据不会写回项目工作区。关闭后在交付卡片上点「停止预览」即可回收进程。</p>
  <p class="note">启动清单来源：{html.escape(sandbox.manifest_source)}</p>
  {warnings}
  <section>
    <h2>页面入口</h2>
    <div class="apps">{''.join(cards)}</div>
  </section>
  <section>
    <h2>后端服务</h2>
    <table>
      <thead><tr><th>服务</th><th>启动命令</th><th>路由数</th><th>状态</th></tr></thead>
      <tbody>{rows}</tbody>
    </table>
    {failures}
  </section>
</main>
</body>
</html>"""


class _GatewayHandler(BaseHTTPRequestHandler):
    server_version = "SESandboxGateway/1.0"
    protocol_version = "HTTP/1.1"
    sandbox: "Sandbox" = None  # 由 _start_gateway 在子类上赋值

    def log_message(self, fmt, *args):  # 静音访问日志，避免刷屏
        return

    # ---- 基础响应 ----
    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _json(self, data, code: int = 200) -> None:
        self._send(code, json.dumps(data, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _html(self, text: str, code: int = 200) -> None:
        self._send(code, text.encode("utf-8"), "text/html; charset=utf-8")

    # ---- 入口 ----
    def do_GET(self):
        self._handle()

    def do_POST(self):
        self._handle()

    def do_PUT(self):
        self._handle()

    def do_DELETE(self):
        self._handle()

    def do_PATCH(self):
        self._handle()

    def _handle(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path or "/"
        sb = self.sandbox
        if path in ("/", "/index.html"):
            return self._html(_landing_page(sb))
        if path == "/__sandbox/health":
            return self._json({"ok": True, "status": sb.health(),
                               "services": {s.id: s.state() for s in sb.services}})
        for app in sb.apps:
            prefix = "/" + app["id"] + "/"
            if path == "/" + app["id"]:
                target = prefix + (("?" + parsed.query) if parsed.query else "")
                return self._send(301, b"", "text/plain; charset=utf-8", {"Location": target})
            if path.startswith(prefix):
                return self._serve_static(app, path[len(prefix):])
        if path == "/api" or path.startswith("/api/"):
            route = sb.match(path)
            if route is None:
                return self._json({
                    "error": {
                        "code": "NOT_FOUND",
                        "message": "沙盒网关没有匹配的 API 路由：" + path,
                        "routes": [r.pattern for r in sb.routes][:60],
                    }
                }, 404)
            return self._proxy(route)
        return self._json({"error": {"code": "NOT_FOUND", "message": "未找到：" + path}}, 404)

    # ---- 静态前端 ----
    def _serve_static(self, app: dict, rel: str) -> None:
        rel = unquote(rel)
        if "\x00" in rel or "\\" in rel:
            return self._json({"error": {"code": "BAD_PATH", "message": "路径不合法"}}, 400)
        segments = [part for part in rel.split("/") if part not in ("", ".")]
        if any(part == ".." for part in segments):
            return self._json({"error": {"code": "BAD_PATH", "message": "路径越界"}}, 400)
        base = self.sandbox.app_base(app)
        if not rel or rel.endswith("/"):
            segments.append("index.html")
        if not segments:
            segments = ["index.html"]
        target = base.joinpath(*segments).resolve()
        if not local_workspace.within(target, base.resolve()) or not target.is_file():
            # 无扩展名的页面路径回退到单页应用入口（前端路由常用 history 模式）
            fallback = (base / "index.html").resolve()
            if segments and "." not in segments[-1] and fallback.is_file():
                target = fallback
            else:
                return self._json({"error": {"code": "NOT_FOUND",
                                             "message": f"未找到静态文件：/{app['id']}/{rel}"}}, 404)
        try:
            data = target.read_bytes()
        except OSError as exc:
            return self._json({"error": {"code": "READ_FAILED", "message": str(exc)}}, 500)
        self._send(200, data, _content_type(target))

    # ---- 同源 API 代理 ----
    def _proxy(self, route: _Route) -> None:
        svc = route.service
        if svc.state() != "running":
            return self._json({
                "error": {"code": "SERVICE_DOWN", "message": f"服务 {svc.id} 未在运行（{svc.state()}）",
                          "detail": svc.error or _tail(svc.log_path, 500)}
            }, 502)
        length = int(self.headers.get("Content-Length") or 0)
        if length < 0:
            return self._json({"error": {"code": "BAD_REQUEST", "message": "Content-Length 无效"}}, 400)
        if length > MAX_BODY_BYTES:
            return self._json({"error": {"code": "TOO_LARGE", "message": "请求体过大"}}, 413)
        body = self.rfile.read(length) if length else None
        headers = {key: value for key, value in self.headers.items() if key.lower() not in HOP_BY_HOP}
        headers["Host"] = f"127.0.0.1:{svc.port}"
        # 让上游看到真实来源路径（上游日志/重定向可能用到）；同源场景下本就是网关地址
        headers.setdefault("X-Forwarded-Host", self.headers.get("Host", ""))
        conn = http.client.HTTPConnection("127.0.0.1", svc.port, timeout=PROXY_TIMEOUT)
        try:
            conn.request(self.command, self.path, body=body, headers=headers)
            resp = conn.getresponse()
            data = resp.read()
        except (OSError, http.client.HTTPException) as exc:
            return self._json({
                "error": {"code": "BAD_GATEWAY", "message": f"转发到服务 {svc.id} 失败：{exc}",
                          "log_tail": _tail(svc.log_path, 500)}
            }, 502)
        finally:
            conn.close()
        self.send_response(resp.status)
        for key, value in resp.getheaders():
            lower = key.lower()
            if lower in HOP_BY_HOP or lower in {"server", "date"}:
                continue
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass


class Sandbox:
    """一次部署对应的沙盒：临时副本 + 服务进程 + 网关。"""

    def __init__(self, sid: str, base: Path, manifest: dict, source: str, warnings: list[str]):
        self.sid = sid
        self.base = base
        self.dir = base / "workspace"
        self.log_dir = base / "logs"
        self.manifest = manifest
        self.manifest_source = source
        self.warnings = warnings
        self.services = [_Service(entry) for entry in manifest["services"]]
        self.routes: list[_Route] = []
        for svc in self.services:
            for pattern in svc.routes:
                self.routes.append(_Route(svc, pattern))
        # 稳定排序：分高的在前；同分保持清单里的先后顺序
        self.routes.sort(key=lambda route: route.score, reverse=True)
        self.apps = manifest["apps"]
        self.gateway = None
        self.gateway_thread: threading.Thread | None = None
        self.gateway_port = 0
        self._closed = False

    # ---- 匹配与视图 ----
    def match(self, path: str) -> _Route | None:
        for route in self.routes:
            if route.regex.match(path):
                return route
        return None

    def app_base(self, app: dict) -> Path:
        return self.dir / app["root"] if app["root"] else self.dir

    def health(self) -> str:
        return "running" if all(svc.state() == "running" for svc in self.services) else "degraded"

    def view(self) -> dict:
        url = f"http://127.0.0.1:{self.gateway_port}/"
        services = []
        for svc in self.services:
            state = svc.state()
            item = {"id": svc.id, "entry": svc.entry, "port": svc.port,
                    "status": state, "routes": len(svc.routes)}
            if state != "running":
                item["error"] = svc.error or _tail(svc.log_path, 300)
            services.append(item)
        apps = [{"id": app["id"], "title": app["title"], "root": app["root"],
                 "path": "/" + app["id"] + "/", "url": f"{url}{app['id']}/"} for app in self.apps]
        return {
            "ok": True,
            "status": self.health() if self.gateway is not None else "stopped",
            "url": url,
            "sandbox": True,
            "manifest_source": self.manifest_source,
            "warnings": self.warnings,
            "services": services,
            "apps": apps,
        }

    # ---- 关闭：先停服务，再停网关，最后删副本 ----
    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for svc in self.services:
            _terminate(svc.proc)
            if svc.log_stream is not None:
                try:
                    svc.log_stream.close()
                except OSError:
                    pass
                svc.log_stream = None
        if self.gateway is not None:
            try:
                self.gateway.shutdown()
            except Exception:  # noqa: BLE001
                pass
            try:
                self.gateway.server_close()
            except Exception:  # noqa: BLE001
                pass
            self.gateway = None
        if self.gateway_thread is not None:
            self.gateway_thread.join(timeout=3)
            self.gateway_thread = None
        shutil.rmtree(self.base, ignore_errors=True)


def _copy_workspace(workspace: Path, target: Path) -> int:
    count = 0
    for name, source in local_workspace.tracked_files(workspace):
        dest = local_workspace.file_path(target, name)
        # 深度很深的产物（Maven 包路径）超过 Windows 260 字符上限，普通路径复制会报
        # "系统找不到指定的文件"，一路冒到接口层就被说成"会话记录不在了"。
        os.makedirs(local_workspace.io_path(dest.parent), exist_ok=True)
        shutil.copyfile(local_workspace.io_path(source), local_workspace.io_path(dest))
        count += 1
    return count


def _wait_ready(proc: subprocess.Popen, port: int, timeout: float) -> tuple[bool, str]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        code = proc.poll()
        if code is not None:
            return False, f"进程启动后立即退出（退出码 {code}）"
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.4):
                return True, ""
        except OSError:
            time.sleep(READY_INTERVAL)
    return False, f"在 {int(timeout)} 秒内没有监听端口 {port}"


def _start_services(sandbox: Sandbox) -> None:
    base_env = _base_env()
    options = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
               else {"start_new_session": True})
    failures: list[str] = []
    for svc in sandbox.services:
        port = _free_port()
        env = dict(base_env)
        env.update(svc.env)
        env["HOST"] = "127.0.0.1"
        env["PORT"] = str(port)
        env[svc.port_env] = str(port)
        log_path = sandbox.log_dir / f"{svc.id}.log"
        svc.port = port
        svc.log_path = log_path
        stream = open(log_path, "wb")
        try:
            svc.proc = subprocess.Popen(
                svc.argv, cwd=str(sandbox.dir), env=env, stdin=subprocess.DEVNULL,
                stdout=stream, stderr=subprocess.STDOUT, **options,
            )
        except OSError as exc:
            stream.close()
            svc.error = f"无法启动：{exc}"
            failures.append(f"{svc.id}（{svc.entry}）：{svc.error}")
            continue
        svc.log_stream = stream
        ready, detail = _wait_ready(svc.proc, port, START_TIMEOUT)
        if not ready:
            tail = _tail(log_path)
            svc.error = detail + (f"\n{tail}" if tail else "")
            failures.append(f"{svc.id}（{svc.entry}）：{svc.error}")
            _terminate(svc.proc)
    if failures and len(failures) == len(sandbox.services):
        raise DeployError("所有服务都启动失败：\n" + "\n\n".join(failures))
    # 部分服务失败不阻塞整体预览：交付物本身可能带已知问题交付，
    # 如实标出未就绪的服务，让用户能看到哪些页面/接口不可用，而不是整个沙盒打不开。


def _start_gateway(sandbox: Sandbox) -> None:
    class Handler(_GatewayHandler):
        pass

    Handler.sandbox = sandbox
    try:
        gateway = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    except OSError as exc:
        raise DeployError(f"沙盒网关启动失败：{exc}") from exc
    gateway.daemon_threads = True
    thread = threading.Thread(target=gateway.serve_forever, name=f"sandbox-gw-{sandbox.sid[:8]}", daemon=True)
    thread.start()
    sandbox.gateway = gateway
    sandbox.gateway_thread = thread
    sandbox.gateway_port = int(gateway.server_address[1])


# --------------------------------------------------------------------------- 对外入口

_LOCK = threading.RLock()
_SANDBOXES: dict[str, Sandbox] = {}


def deploy(sid: str, workspace) -> dict:
    """启动（或复用）某个交付会话的沙盒。workspace 是已交付工作区目录。"""
    workspace = Path(workspace)
    if not workspace.is_dir():
        raise DeployError("交付物工作区不存在，无法启动沙盒预览")
    with _LOCK:
        existing = _SANDBOXES.get(sid)
        if existing is not None:
            view = existing.view()
            if view["status"] in {"running", "degraded"}:
                return view
            _SANDBOXES.pop(sid, None)
            existing.close()
        base = Path(tempfile.mkdtemp(prefix=f"se-sandbox-{re.sub(r'[^0-9a-f]', '', sid)[:8]}-"))
        sandbox = None
        try:
            staged = base / "workspace"
            staged.mkdir(parents=True, exist_ok=True)
            (base / "logs").mkdir(parents=True, exist_ok=True)
            if _copy_workspace(workspace, staged) == 0:
                raise DeployError("交付物工作区为空，无法启动沙盒预览")
            try:
                manifest, warnings, source = load_manifest(staged)
            except DeployError as exc:
                # 没有入口不算失败：先试把小程序渲染成能点的离线预览，
                # 不行再退到文件清单——总比一句"打不开"强。
                if "既没有可启动的 HTTP 服务" not in str(exc):
                    raise
                preview_app = None
                try:
                    import mini_preview

                    preview_app = mini_preview.build(staged, staged)
                except Exception:  # noqa: BLE001 - 预览生成失败只降级，不阻断
                    preview_app = None
                if preview_app is not None:
                    manifest = {"services": [], "apps": [preview_app]}
                    warnings = [
                        "这次打开的是小程序离线预览：页面脚本在浏览器里真跑（点按钮、输入、"
                        "跳页都走页面自己的代码），但没有后端时接口按页面自身的失败分支显示。"
                        "要继续用真实的接口与数据库，得把后端服务跑起来并在工作区写一份 "
                        + MANIFEST + "。"
                    ]
                    source = "小程序离线预览"
                else:
                    manifest = {"services": [], "apps": [_write_file_browser(staged)]}
                    warnings = [
                        "工作区里没有可直接运行的入口（没有 "
                        + MANIFEST + "，也没有 index.html），这次打开的是交付物清单："
                        "可以逐个查看交付出来的文件；要让页面真正跑起来，得在工作区加一份启动清单。"
                    ]
                    source = "交付物清单"
            sandbox = Sandbox(sid, base, manifest, source, warnings)
            _start_services(sandbox)
            _start_gateway(sandbox)
            _SANDBOXES[sid] = sandbox
            return sandbox.view()
        except Exception:
            if sandbox is not None:
                sandbox.close()
            else:
                shutil.rmtree(base, ignore_errors=True)
            raise


def stop(sid: str) -> dict:
    with _LOCK:
        sandbox = _SANDBOXES.pop(sid, None)
        if sandbox is not None:
            sandbox.close()
        return {"ok": True, "status": "stopped"}


def status(sid: str) -> dict:
    with _LOCK:
        sandbox = _SANDBOXES.get(sid)
        if sandbox is None:
            return {"ok": True, "status": "stopped", "services": [], "apps": []}
        return sandbox.view()


def shutdown_all() -> None:
    with _LOCK:
        for sid in list(_SANDBOXES):
            _SANDBOXES.pop(sid).close()


atexit.register(shutdown_all)
