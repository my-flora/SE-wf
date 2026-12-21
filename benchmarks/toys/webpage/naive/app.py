"""webpage 笨实现：路由、状态码、自增 id、页面渲染全都齐了，只错在一处——写丢了。

POST 里 `items = list(ITEMS)` 拿的是副本，`append` 打在副本上，进程里那份没动。
单看响应（201、id、title）完全正确，页面和接口也都正常，只是"点一下没有反应"。
这是 Web 项目最典型的一种翻车：每条链路单独看都对，串起来数据没落地。
"""
import json
import sys
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

JSON_TYPE = "application/json; charset=utf-8"
HTML_TYPE = "text/html; charset=utf-8"

ITEMS = [
    {"id": 1, "title": "买牛奶", "done": False},
    {"id": 2, "title": "写周报", "done": True},
    {"id": 3, "title": "交作业", "done": False},
]


def page():
    rows = "".join(
        '<li class="{0}">{1}{2}</li>'.format(
            "done" if item["done"] else "open",
            escape(item["title"]),
            " ✓" if item["done"] else "",
        )
        for item in ITEMS
    )
    return (
        '<!doctype html>\n<html lang="zh-CN"><head><meta charset="utf-8">'
        "<title>待办清单</title></head>\n"
        "<body><h1>待办清单</h1><ul>{0}</ul></body></html>".format(rows)
    )


class Handler(BaseHTTPRequestHandler):
    server_version = "webpage/1.0"

    def log_message(self, *args):
        return

    def _send(self, status, body, content_type):
        raw = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/":
            self._send(200, page(), HTML_TYPE)
        elif path == "/api/items":
            self._send(200, json.dumps(ITEMS, ensure_ascii=False), JSON_TYPE)
        else:
            self._send(404, "not found", "text/plain; charset=utf-8")

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        if path != "/api/items":
            self._send(404, "not found", "text/plain; charset=utf-8")
            return
        length = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            self._send(400, '{"error": "bad json"}', JSON_TYPE)
            return
        title = payload.get("title") if isinstance(payload, dict) else None
        if not isinstance(title, str) or not title.strip():
            self._send(400, '{"error": "title required"}', JSON_TYPE)
            return
        items = list(ITEMS)
        item = {"id": len(items) + 1, "title": title.strip(), "done": False}
        items.append(item)
        self._send(201, json.dumps(item, ensure_ascii=False), JSON_TYPE)


def main(argv):
    if len(argv) != 1:
        print("用法：python app.py <端口>")
        return 2
    try:
        port = int(argv[0])
    except ValueError:
        return 2
    ThreadingHTTPServer.daemon_threads = True
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print("listening on 127.0.0.1:%d" % port, flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
