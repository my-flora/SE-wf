"""Browser acceptance against the locally running app.

Only loopback traffic is allowed while the check runs.  A page that silently
depends on a CDN or a remote API fails this check rather than looking fine on
the developer's machine and breaking for an offline user.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

from smoke import free_port, wait_for

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory(prefix="local-app-browser-") as data_dir:
        env = dict(os.environ, APP_DATA_DIR=data_dir)
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
             "--port", str(port), "--log-level", "warning"],
            cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace",
        )
        try:
            wait_for(base + "/health")
            channels = [os.environ.get("WORKFLOW_BROWSER_CHANNEL", ""), "msedge", "chrome"]
            channels = [name for name in dict.fromkeys(channels) if name]
            external = []
            with sync_playwright() as playwright:
                browser = None
                last_error = None
                for channel in channels:
                    try:
                        browser = playwright.chromium.launch(channel=channel, headless=True)
                        break
                    except Exception as exc:  # noqa: BLE001
                        last_error = exc
                if browser is None:
                    try:
                        browser = playwright.chromium.launch(headless=True)
                    except Exception as exc:  # noqa: BLE001
                        raise RuntimeError(
                            "无法启动真实浏览器，请安装 Edge/Chrome 或 Playwright 浏览器："
                            + str(last_error or exc)
                        ) from exc
                try:
                    context = browser.new_context()
                    page = context.new_page()

                    def route_handler(route):
                        url = route.request.url
                        if url.startswith(base) or url.startswith("data:") or url.startswith("about:"):
                            route.continue_()
                        else:
                            external.append(url)
                            route.abort()

                    page.route("**/*", route_handler)
                    page.goto(base, wait_until="networkidle")
                    page.wait_for_selector('[data-testid="app-shell"]', timeout=15000)
                    page.wait_for_selector('[data-testid="app-title"]', timeout=15000)
                    if external:
                        raise RuntimeError("页面请求了外部网络资源：" + "、".join(sorted(set(external))[:5]))
                    context.close()
                finally:
                    browser.close()
            print("browser check ok")
            return 0
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
