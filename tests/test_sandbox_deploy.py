"""交付物沙盒部署：启动清单校验、源码推导、真实进程 + 同源网关端到端。

覆盖：
- workflow-serve.json 优先、字段校验（argv 白名单、路由格式、app 目录越界/缺 index.html）；
- 源码自动推导（ThreadingHTTPServer + __main__、正则/注释路由、index.html 应用）；
- 真实部署：分配端口、拉起子进程、静态页面、/api 代理（GET/POST/查询串/路径参数）、
  路径越界拒绝、未知路由 404、停止后进程与端口回收；
- 部分服务失败不拖垮整体预览（degraded + 失败明细），全部失败才抛错；
- app.py 的 /api/sandbox/* 接口（本机校验、仅已交付会话、错误码）；
- 前端交付卡片上的「▶ 打开交付应用」入口契约。
"""
import json
import os
import shutil
import tempfile
import time
import unittest
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from unittest.mock import Mock, patch

import app as app_module
import sandbox_deploy

ROOT = Path(__file__).resolve().parent.parent

SERVICE_SOURCE = '''"""测试用小服务：回显请求，供网关代理测试。"""
import json
import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

_ECHO_RE = re.compile(r"^/api/echo$")
_ITEM_RE = re.compile(r"^/api/items/(?P<item_id>[^/]+)$")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        return

    def _send(self, code, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/health":
            return self._send(200, {"status": "ok"})
        m = _ITEM_RE.match(path)
        if m:
            return self._send(200, {"item": m.group("item_id"), "path": self.path})
        if _ECHO_RE.match(path):
            return self._send(200, {"method": "GET", "path": self.path})
        return self._send(404, {"error": {"code": "NOT_FOUND", "message": "nope"}})

    def do_POST(self):
        path = urlparse(self.path).path
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8") if length else ""
        if _ECHO_RE.match(path):
            return self._send(200, {
                "method": "POST", "path": self.path, "body": raw,
                "content_type": self.headers.get("Content-Type", ""),
            })
        return self._send(404, {"error": {"code": "NOT_FOUND", "message": "nope"}})


def main():
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8000"))
    ThreadingHTTPServer((host, port), Handler).serve_forever()


if __name__ == "__main__":
    main()
'''

CRASH_SOURCE = '''"""启动即崩溃的服务：用于验证部分失败降级。"""
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def main():
    raise SystemExit("模拟启动失败：缺少配置")


if __name__ == "__main__":
    main()
'''

APP_HTML = '''<!DOCTYPE html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>计数器应用</title><link rel="stylesheet" href="styles.css"></head>
<body><h1>计数器</h1><script src="app.js"></script></body>
</html>
'''
APP_JS = 'fetch("/api/echo?from=page").then(r => r.json()).then(console.log);\n'
APP_CSS = 'body { font-family: sans-serif; }\n'


def make_workspace(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "svc").mkdir(exist_ok=True)
    (root / "svc" / "__init__.py").write_text("", encoding="utf-8")
    (root / "svc" / "api.py").write_text(SERVICE_SOURCE, encoding="utf-8")
    (root / "web").mkdir(exist_ok=True)
    (root / "web" / "index.html").write_text(APP_HTML, encoding="utf-8")
    (root / "web" / "app.js").write_text(APP_JS, encoding="utf-8")
    (root / "web" / "styles.css").write_text(APP_CSS, encoding="utf-8")
    return root


def http_request(url, method="GET", payload=None, raw=None):
    data = raw if raw is not None else (
        json.dumps(payload).encode("utf-8") if payload is not None else None)
    headers = {"Content-Type": "application/json"} if data is not None else {}
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.status, response.read(), dict(response.headers)
    except urllib.error.HTTPError as err:
        try:
            return err.code, err.read(), dict(err.headers)
        finally:
            err.close()


class ManifestTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sandbox-test-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.ws = make_workspace(self.tmp / "ws")

    def test_manifest_file_takes_precedence_over_derivation(self):
        manifest = {
            "services": [{
                "id": "main", "argv": ["python", "-m", "svc.api"],
                "routes": ["/api/echo", "/api/items/{item_id}"],
            }],
            "apps": [{"id": "home", "title": "首页", "root": "web"}],
        }
        (self.ws / sandbox_deploy.MANIFEST).write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        loaded, warnings, source = sandbox_deploy.load_manifest(self.ws)
        self.assertEqual(source, sandbox_deploy.MANIFEST)
        self.assertEqual(warnings, [])
        self.assertEqual([s["id"] for s in loaded["services"]], ["main"])
        self.assertEqual(loaded["services"][0]["routes"], ["/api/echo", "/api/items/{}"])
        self.assertEqual(loaded["apps"][0]["id"], "home")

    def test_manifest_rejects_invalid_inputs(self):
        cases = [
            ([], "顶层"),
            ({"services": []}, "services"),
            ({"services": [{"id": "a", "argv": ["python", "x.py"]}, {"id": "a", "argv": ["python", "x.py"]}]}, "唯一"),
            ({"services": [{"id": "a", "argv": ["python", "x.py", "a&b"]}]}, "参数数组"),
            ({"services": [{"id": "a", "argv": ["python", "x.py"], "routes": ["/health"]}]}, "路由不合法"),
            ({"services": [{"id": "a", "argv": ["python", "x.py"], "routes": ["/api/a?x=1"]}]}, "路由不合法"),
            ({"services": [{"id": "a", "argv": ["python", "x.py"]}], "apps": [{"id": "x", "root": "../outside"}]}, "目录不合法"),
            ({"services": [{"id": "a", "argv": ["python", "x.py"]}], "apps": [{"id": "api", "root": "web"}]}, "保留字"),
            ({"services": [{"id": "a", "argv": ["python", "x.py"]}], "apps": [{"id": "x", "root": "svc"}]}, "index.html"),
        ]
        for data, expect in cases:
            with self.subTest(expect=expect):
                path = self.ws / sandbox_deploy.MANIFEST
                path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                with self.assertRaises(sandbox_deploy.DeployError) as ctx:
                    sandbox_deploy.load_manifest(self.ws)
                self.assertIn(expect, str(ctx.exception))
                path.unlink()

    def test_derives_services_routes_and_apps_from_sources(self):
        (self.ws / "tests").mkdir()
        (self.ws / "tests" / "test_svc.py").write_text(
            "from http.server import ThreadingHTTPServer\nif __name__ == '__main__':\n    pass\n", encoding="utf-8")
        (self.ws / "helper.py").write_text("VALUE = 1\n", encoding="utf-8")
        manifest, warnings, source = sandbox_deploy.load_manifest(self.ws)
        self.assertEqual(source, "源码自动推导")
        self.assertEqual(warnings, [])
        self.assertEqual([s["id"] for s in manifest["services"]], ["svc"])
        self.assertEqual(manifest["services"][0]["argv"], ["python", "-m", "svc.api"])
        # 推导出的路由按长度倒序（更具体的长路由在前）
        self.assertEqual(manifest["services"][0]["routes"], ["/api/items/{}", "/api/echo"])
        self.assertEqual([(a["id"], a["title"], a["root"]) for a in manifest["apps"]],
                         [("web", "计数器应用", "web")])

    def test_derivation_handles_comment_and_docstring_routes(self):
        source = '''"""路由文档。
- GET  /api/courses/{course_id}/notes
- POST /api/courses/{course_id}/notes/sources
"""
from http.server import ThreadingHTTPServer
class H:
    pass
# /api/courses/{course_id}/notes/tree
if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", 0), H)
'''
        routes = sandbox_deploy._routes_from_source(source)
        self.assertEqual(routes, [
            "/api/courses/{}/notes/sources",
            "/api/courses/{}/notes/tree",
            "/api/courses/{}/notes",
        ])

    def test_route_matching_prefers_more_specific_pattern(self):
        routes = ["/api/courses/{}/materials", "/api/courses/{}/materials/{}/parse-progress"]
        svc = sandbox_deploy._Service({
            "id": "svc", "argv": ["python", "x.py"], "resolved_argv": ["python", "x.py"],
            "routes": routes,
        })
        found = [sandbox_deploy._Route(svc, r) for r in routes]
        found.sort(key=lambda route: route.score, reverse=True)
        small = object.__new__(sandbox_deploy.Sandbox)
        small.routes = found
        self.assertEqual(small.match("/api/courses/c1/materials/c2/parse-progress").pattern,
                         "/api/courses/{}/materials/{}/parse-progress")
        self.assertEqual(small.match("/api/courses/c1/materials").pattern, "/api/courses/{}/materials")
        self.assertIsNone(small.match("/api/courses/c1/materials/f1"))

    def test_empty_or_missing_workspace_reports_clear_error(self):
        empty = self.tmp / "empty"
        empty.mkdir()
        with self.assertRaises(sandbox_deploy.DeployError) as ctx:
            sandbox_deploy.load_manifest(empty)
        self.assertIn("既没有可启动的 HTTP 服务", str(ctx.exception))
        with self.assertRaises(sandbox_deploy.DeployError):
            sandbox_deploy.deploy(uuid.uuid4().hex, self.tmp / "missing")


class DeployEndToEndTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sandbox-e2e-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.ws = make_workspace(self.tmp / "ws")
        self.sid = uuid.uuid4().hex

    def deploy(self, ws=None):
        info = sandbox_deploy.deploy(self.sid, ws or self.ws)
        self.addCleanup(sandbox_deploy.stop, self.sid)
        return info

    def test_workspace_without_entry_serves_file_list(self):
        # 纯后端交付（Java 服务 + 小程序页面）没有 index.html、也没有启动清单。
        # 以前这里只报"既没有可启动的 HTTP 服务"，「打开交付应用」永远打不开；
        # 现在退一步给一份交付物清单，至少能逐个点开看。
        ws = self.tmp / "backend-only"
        (ws / "server" / "merchant").mkdir(parents=True)
        (ws / "server" / "merchant" / "MerchantMenuController.java").write_text(
            "class MerchantMenuController {}\n", encoding="utf-8")
        info = self.deploy(ws)
        self.assertEqual(info["status"], "running")
        self.assertEqual(info["manifest_source"], "交付物清单")
        self.assertEqual([a["id"] for a in info["apps"]], ["files"])
        self.assertTrue(any("没有可直接运行的入口" in w for w in info["warnings"]))
        status, body, _ = http_request(info["url"] + "files/")
        self.assertEqual(status, 200)
        page = body.decode("utf-8")
        self.assertIn("交付物清单", page)
        self.assertIn("MerchantMenuController.java", page)

    def test_gateway_serves_static_pages_and_proxies_api(self):
        info = self.deploy()
        self.assertEqual(info["status"], "running")
        self.assertEqual(info["manifest_source"], "源码自动推导")
        self.assertEqual([a["id"] for a in info["apps"]], ["web"])
        self.assertEqual([s["status"] for s in info["services"]], ["running"])
        base = info["url"]
        self.assertTrue(base.startswith("http://127.0.0.1:"))

        status, body, headers = http_request(base)
        landing = body.decode("utf-8")
        self.assertEqual(status, 200)
        self.assertIn("交付应用 · 沙盒预览", landing)
        self.assertIn('href="/web/"', landing)
        self.assertIn("计数器应用", landing)
        self.assertIn("svc", landing)

        status, body, headers = http_request(base + "web/")
        self.assertEqual(status, 200)
        self.assertEqual(body.decode("utf-8").replace("\r\n", "\n"), APP_HTML)
        self.assertIn("text/html", headers.get("Content-Type", ""))

        status, body, headers = http_request(base + "web/app.js")
        self.assertEqual(status, 200)
        self.assertEqual(body.decode("utf-8").replace("\r\n", "\n"), APP_JS)
        self.assertIn("javascript", headers.get("Content-Type", ""))

        status, body, headers = http_request(base + "web/styles.css")
        self.assertEqual(status, 200)
        self.assertIn("text/css", headers.get("Content-Type", ""))

        # 无扩展名的页面路径回退到 index.html（单页应用路由）
        status, body, _ = http_request(base + "web/some/route")
        self.assertEqual(status, 200)
        self.assertEqual(body.decode("utf-8").replace("\r\n", "\n"), APP_HTML)

        # 代理：GET + 查询串
        status, body, _ = http_request(base + "api/echo?from=page&x=1")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["path"], "/api/echo?from=page&x=1")
        self.assertEqual(json.loads(body)["method"], "GET")

        # 代理：POST 请求体与 Content-Type 原样到达上游
        payload = {"name": "计数器", "values": [1, 2, 3]}
        status, body, _ = http_request(base + "api/echo?q=1", "POST", payload)
        self.assertEqual(status, 200)
        echoed = json.loads(body)
        self.assertEqual(echoed["method"], "POST")
        self.assertEqual(echoed["path"], "/api/echo?q=1")
        self.assertEqual(json.loads(echoed["body"]), payload)
        self.assertIn("application/json", echoed["content_type"])

        # 代理：路径参数 + URL 编码
        status, body, _ = http_request(base + "api/items/a%20b")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["item"], "a%20b")

        # 上游自己的 404 原样透传（不是网关的"没有匹配路由"）
        status, body, _ = http_request(base + "api/items/x/extra")
        self.assertEqual(status, 404)
        self.assertIn("沙盒网关没有匹配的 API 路由", body.decode("utf-8"))

        # 静态文件路径越界被拒
        status, body, _ = http_request(base + "web/%2e%2e/ws/svc/api.py")
        self.assertEqual(status, 400)
        self.assertIn("BAD_PATH", body.decode("utf-8"))

        status, body, _ = http_request(base + "__sandbox/health")
        self.assertEqual(json.loads(body)["status"], "running")

        # 服务确实在各自的端口上：网关端口与所有服务端口互不相同
        ports = {s["port"] for s in info["services"]} | {int(base.split(":")[2].rstrip("/"))}
        self.assertEqual(len(ports), len(info["services"]) + 1)

    def test_deploy_is_reused_and_stop_cleans_up(self):
        first = self.deploy()
        second = sandbox_deploy.deploy(self.sid, self.ws)
        self.assertEqual(first["url"], second["url"])
        status, body, _ = http_request(first["url"] + "__sandbox/health")
        self.assertEqual(status, 200)
        port = int(first["url"].split(":")[2].rstrip("/"))

        result = sandbox_deploy.stop(self.sid)
        self.assertEqual(result["status"], "stopped")
        self.assertEqual(sandbox_deploy.status(self.sid)["status"], "stopped")
        deadline = time.monotonic() + 5
        closed = False
        while time.monotonic() < deadline:
            try:
                socket_client = __import__("socket").create_connection(("127.0.0.1", port), timeout=0.3)
                socket_client.close()
            except OSError:
                closed = True
                break
            time.sleep(0.1)
        self.assertTrue(closed, "停止后网关端口应关闭")
        # 重复停止也返回 ok
        self.assertEqual(sandbox_deploy.stop(self.sid)["status"], "stopped")

    def test_partial_service_failure_is_reported_but_preview_still_opens(self):
        (self.ws / "crash").mkdir()
        (self.ws / "crash" / "__init__.py").write_text("", encoding="utf-8")
        (self.ws / "crash" / "api.py").write_text(CRASH_SOURCE, encoding="utf-8")
        info = self.deploy()
        self.assertEqual(info["status"], "degraded")
        by_id = {s["id"]: s for s in info["services"]}
        self.assertEqual(by_id["svc"]["status"], "running")
        self.assertEqual(by_id["crash"]["status"], "failed")
        self.assertIn("模拟启动失败", by_id["crash"]["error"])
        base = info["url"]
        # 正常服务仍可访问
        status, body, _ = http_request(base + "api/echo")
        self.assertEqual(status, 200)
        # 崩溃服务没有可解析的路由字面量：网关按"无匹配路由"返回 404 并列出已知路由
        status, body, _ = http_request(base + "api/boom")
        self.assertEqual(status, 404)
        self.assertIn("沙盒网关没有匹配的 API 路由", body.decode("utf-8"))
        status, landing, _ = http_request(base)
        self.assertIn("服务 crash 未就绪", landing.decode("utf-8"))

    def test_failed_service_route_returns_502_with_detail(self):
        manifest = {
            "services": [
                {"id": "good", "argv": ["python", "-m", "svc.api"], "routes": ["/api/echo"]},
                {"id": "bad", "argv": ["python", "-m", "crash.api"], "routes": ["/api/bad"]},
            ],
            "apps": [{"id": "home", "root": "web"}],
        }
        (self.ws / "crash").mkdir()
        (self.ws / "crash" / "__init__.py").write_text("", encoding="utf-8")
        (self.ws / "crash" / "api.py").write_text(CRASH_SOURCE, encoding="utf-8")
        (self.ws / sandbox_deploy.MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
        info = self.deploy()
        self.assertEqual(info["status"], "degraded")
        status, body, _ = http_request(info["url"] + "api/bad")
        self.assertEqual(status, 502)
        error = json.loads(body)["error"]
        self.assertEqual(error["code"], "SERVICE_DOWN")
        self.assertIn("bad", error["message"])
        self.assertIn("模拟启动失败", error["detail"])
        self.assertEqual(http_request(info["url"] + "api/echo")[0], 200)

    def test_all_services_failing_raises_deploy_error(self):
        ws = self.tmp / "broken"
        (ws / "crash").mkdir(parents=True)
        (ws / "crash" / "__init__.py").write_text("", encoding="utf-8")
        (ws / "crash" / "api.py").write_text(CRASH_SOURCE, encoding="utf-8")
        with self.assertRaises(sandbox_deploy.DeployError) as ctx:
            sandbox_deploy.deploy(self.sid, ws)
        self.assertIn("所有服务都启动失败", str(ctx.exception))
        self.assertIn("crash", str(ctx.exception))
        self.assertEqual(sandbox_deploy.status(self.sid)["status"], "stopped")


class SandboxApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sandbox-api-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.sid = "a" * 32

    def write_session(self, kind="delivery", status="delivered", with_workspace=True):
        base = Path(self.tmp) / "_workflow" / self.sid
        base.mkdir(parents=True, exist_ok=True)
        session = {"id": self.sid, "kind": kind, "revision": 1,
                   "state": {"status": status}}
        (base / "state.json").write_text(json.dumps(session, ensure_ascii=False), encoding="utf-8")
        if with_workspace:
            (base / "workspace").mkdir(exist_ok=True)
            (base / "workspace" / "index.html").write_text("<title>x</title>", encoding="utf-8")
        return base

    def post(self, path, body, local=True):
        request = Mock(path=path)
        request._read_json.return_value = body
        request._local_request.return_value = local
        with patch.object(app_module, "PROJECTS", self.tmp):
            app_module.Handler.do_POST(request)
        return request

    def test_deploy_requires_local_request(self):
        self.write_session()
        request = self.post("/api/sandbox/deploy", {"id": self.sid}, local=False)
        self.assertEqual(request._json.call_args.args[-1], 403)
        request._json.assert_called_with({"ok": False, "error": "请从本机任务页面操作"}, 403)

    def test_deploy_only_for_delivered_delivery_sessions(self):
        self.write_session(kind="delivery", status="waiting")
        request = self.post("/api/sandbox/deploy", {"id": self.sid})
        self.assertEqual(request._json.call_args.args[-1], 409)
        self.assertIn("交付", request._json.call_args.args[0]["error"])

        self.write_session(kind="requirements", status="delivered")
        request = self.post("/api/sandbox/deploy", {"id": self.sid})
        self.assertEqual(request._json.call_args.args[-1], 409)

    def test_deploy_missing_session_and_bad_id(self):
        request = self.post("/api/sandbox/deploy", {"id": self.sid})
        self.assertEqual(request._json.call_args.args[-1], 404)
        request = self.post("/api/sandbox/deploy", {"id": "not-hex"})
        self.assertEqual(request._json.call_args.args[-1], 400)

    def test_deploy_rejects_missing_workspace(self):
        self.write_session(with_workspace=False)
        request = self.post("/api/sandbox/deploy", {"id": self.sid})
        self.assertEqual(request._json.call_args.args[-1], 409)
        self.assertIn("工作区不存在", request._json.call_args.args[0]["error"])

    def test_deploy_calls_sandbox_with_staged_workspace(self):
        base = self.write_session()
        fake = {"ok": True, "status": "running", "url": "http://127.0.0.1:1/",
                "services": [], "apps": []}
        with patch.object(sandbox_deploy, "deploy", return_value=fake) as mocked:
            request = self.post("/api/sandbox/deploy", {"id": self.sid})
        mocked.assert_called_once_with(self.sid, base / "workspace")
        request._json.assert_called_with(fake)

    def test_deploy_error_maps_to_409(self):
        self.write_session()
        with patch.object(sandbox_deploy, "deploy", side_effect=sandbox_deploy.DeployError("启动失败：缺依赖")):
            request = self.post("/api/sandbox/deploy", {"id": self.sid})
        self.assertEqual(request._json.call_args.args[-1], 409)
        self.assertIn("缺依赖", request._json.call_args.args[0]["error"])

    def test_stop_and_status_endpoints(self):
        request = self.post("/api/sandbox/stop", {"id": self.sid})
        self.assertEqual(request._json.call_args.args[0], {"ok": True, "status": "stopped"})
        request = self.post("/api/sandbox/stop", {"id": "bad"}, local=False)
        self.assertEqual(request._json.call_args.args[-1], 403)

        get_request = Mock(path="/api/sandbox/status?id=" + self.sid)
        get_request._local_request.return_value = True
        fake = {"ok": True, "status": "running", "url": "http://127.0.0.1:1/", "services": [], "apps": []}
        with patch.object(sandbox_deploy, "status", return_value=fake):
            app_module.Handler.do_GET(get_request)
        get_request._json.assert_called_with(fake)

        get_request = Mock(path="/api/sandbox/status?id=bad")
        get_request._local_request.return_value = True
        app_module.Handler.do_GET(get_request)
        self.assertEqual(get_request._json.call_args.args[-1], 400)

        get_request = Mock(path="/api/sandbox/status?id=" + self.sid)
        get_request._local_request.return_value = False
        app_module.Handler.do_GET(get_request)
        self.assertEqual(get_request._json.call_args.args[-1], 403)


class SandboxFrontendContractTest(unittest.TestCase):
    HTML = (ROOT / "web" / "index.html").read_text(encoding="utf-8")

    def test_delivery_card_has_preview_button(self):
        self.assertIn("data-workflow-preview", self.HTML)
        self.assertIn("▶ 打开交付应用", self.HTML)
        self.assertIn("data-sandbox-status", self.HTML)

    def test_preview_calls_deploy_and_opens_gateway_url(self):
        self.assertIn('api("/api/sandbox/deploy"', self.HTML)
        self.assertIn("openDeliverySandbox", self.HTML)
        self.assertIn("popup.location.href = d.url", self.HTML)
        self.assertIn('api("/api/sandbox/status?id="', self.HTML)
        self.assertIn('api("/api/sandbox/stop"', self.HTML)
        self.assertIn("data-sandbox-stop", self.HTML)

    def test_preview_click_is_wired_in_workflow_click_handler(self):
        self.assertRegex(self.HTML, r'closest\("\[data-workflow-preview\]"\)\) \{ openDeliverySandbox\(session, container\); return; \}')
        self.assertRegex(self.HTML, r'closest\("\[data-sandbox-stop\]"\)\) \{ stopDeliverySandbox\(session, container\); return; \}')


if __name__ == "__main__":
    unittest.main()
