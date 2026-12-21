"""webpage 的外部卷子：真起服务、真发 HTTP 请求。

为什么必须有这一条：前三个玩具都是 CLI，走的是 `python xxx.py <参数>` 再看退出码。
Web 项目走的是另一条路——起进程、等端口通、发请求、断言响应头和响应体。
E2EDev 那 46 个项目全是这种形态，这条路没被卷子踩过，等于没测。

服务在 setUpClass 里起一次，所有用例共用；每条用例自己造唯一标题，不依赖执行顺序。
"""
import json
import socket
import subprocess
import sys
import time
import unittest
import urllib.error
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "app.py"
START_TIMEOUT = 10.0

# 空 ProxyHandler：环境里若有 http_proxy，127.0.0.1 的请求会被代理走，这里必须绕开
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_BASE = {"url": ""}


def free_port():
    """让系统给一个当前空闲的端口，避免和别的服务撞车。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def call(path, method="GET", payload=None):
    """发一次请求，返回 (状态码, Content-Type, 原始体)。4xx/5xx 不抛异常。"""
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(_BASE["url"] + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
    try:
        with _OPENER.open(request, timeout=5) as response:
            return response.status, response.headers.get("Content-Type", ""), response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers.get("Content-Type", ""), exc.read()


def items():
    return json.loads(call("/api/items")[2].decode("utf-8"))


def page_text():
    return call("/")[2].decode("utf-8")


class WebpageAcceptanceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        port = free_port()
        _BASE["url"] = "http://127.0.0.1:%d" % port
        cls.log = ROOT / "server.log"
        cls.handle = cls.log.open("wb")
        cls.proc = subprocess.Popen(
            [sys.executable, "-X", "utf8", str(SCRIPT), str(port)],
            cwd=ROOT, stdin=subprocess.DEVNULL, stdout=cls.handle, stderr=subprocess.STDOUT)
        deadline = time.time() + START_TIMEOUT
        while time.time() < deadline:
            if cls.proc.poll() is not None:
                break
            try:
                call("/")
            except OSError:
                time.sleep(0.15)
                continue
            return
        cls.tearDownClass()
        raise AssertionError(
            "服务在 %.0f 秒内没起来（进程退出码 %r）：\n%s"
            % (START_TIMEOUT, cls.proc.poll(), cls._log_tail()))

    @classmethod
    def _log_tail(cls):
        try:
            return cls.log.read_text(encoding="utf-8", errors="replace")[-800:]
        except (OSError, ValueError):
            return "（没有读到日志）"

    @classmethod
    def tearDownClass(cls):
        proc = getattr(cls, "proc", None)
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        handle = getattr(cls, "handle", None)
        if handle is not None and not handle.closed:
            handle.close()

    def unique(self, prefix):
        return "%s-%s" % (prefix, uuid.uuid4().hex[:8])

    def test_01_index_serves_html(self):
        status, content_type, raw = call("/")
        self.assertEqual(status, 200)
        self.assertTrue(content_type.lower().startswith("text/html"), content_type)
        self.assertIn("charset=utf-8", content_type.lower())
        page = raw.decode("utf-8")
        self.assertIn("待办清单", page)
        for title in ("买牛奶", "写周报", "交作业"):
            self.assertIn(title, page)

    def test_02_api_lists_seed_items(self):
        status, content_type, raw = call("/api/items")
        self.assertEqual(status, 200)
        self.assertIn("application/json", content_type.lower())
        rows = json.loads(raw.decode("utf-8"))
        self.assertIsInstance(rows, list)
        self.assertGreaterEqual(len(rows), 3)
        self.assertEqual([row["id"] for row in rows[:3]], [1, 2, 3])
        self.assertEqual([row["title"] for row in rows[:3]], ["买牛奶", "写周报", "交作业"])
        self.assertEqual([row["done"] for row in rows[:3]], [False, True, False])

    def test_03_api_field_types(self):
        for row in items():
            self.assertIsInstance(row["id"], int, row)
            self.assertNotIsInstance(row["id"], bool, row)
            self.assertIsInstance(row["title"], str, row)
            self.assertIsInstance(row["done"], bool, row)

    def test_04_post_returns_created_object(self):
        title = self.unique("面试")
        status, content_type, raw = call("/api/items", "POST", {"title": title})
        self.assertEqual(status, 201)
        self.assertIn("application/json", content_type.lower())
        created = json.loads(raw.decode("utf-8"))
        self.assertEqual(created["title"], title)
        self.assertIs(created["done"], False)
        self.assertIsInstance(created["id"], int)
        self.assertGreaterEqual(created["id"], 4)

    def test_05_post_visible_in_api(self):
        title = self.unique("新增")
        self.assertEqual(call("/api/items", "POST", {"title": title})[0], 201)
        titles = [row["title"] for row in items()]
        self.assertIn(title, titles, "POST 返回成功，但接口列表里没有这条")

    def test_06_post_visible_in_page(self):
        title = self.unique("页面")
        self.assertEqual(call("/api/items", "POST", {"title": title})[0], 201)
        self.assertIn(title, page_text(), "POST 返回成功，但页面上看不到这条")

    def test_07_posted_ids_are_unique(self):
        for _ in range(2):
            call("/api/items", "POST", {"title": self.unique("唯一")})
        ids = [row["id"] for row in items()]
        self.assertEqual(len(ids), len(set(ids)), ids)

    def test_08_post_rejects_bad_title(self):
        self.assertEqual(call("/api/items", "POST", {"title": ""})[0], 400)
        self.assertEqual(call("/api/items", "POST", {})[0], 400)
        self.assertEqual(call("/api/items", "POST", {"title": 42})[0], 400)

    def test_09_unknown_path_is_404(self):
        self.assertEqual(call("/whatever")[0], 404)
        self.assertEqual(call("/api/whatever")[0], 404)


if __name__ == "__main__":
    unittest.main()
