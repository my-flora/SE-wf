"""One-click local launcher.

Only uses the Python standard library so it can bootstrap the isolated
environment before FastAPI is installed.  The same path is used by the
release gate with ``--check``: create the venv, install the locked runtime,
apply the local schema, start the server and verify the health endpoint.
"""
from __future__ import annotations

import hashlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV = ROOT / ".venv"
MARKER = VENV / ".local-deps.sha256"
LOCK = ROOT / "requirements.lock"


def _product() -> dict:
    try:
        data = json.loads((ROOT / "product.json").read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {"name": "本地应用", "slug": "local-app", "version": "1.0.0"}


PRODUCT = _product()


def _venv_python() -> Path:
    if os.name == "nt":
        return VENV / "Scripts" / "python.exe"
    return VENV / "bin" / "python"


def _lock_digest() -> str:
    data = LOCK.read_bytes()
    extra = f"{sys.version_info.major}.{sys.version_info.minor}:{sys.platform}".encode()
    return hashlib.sha256(data + extra).hexdigest()


def ensure_environment() -> Path:
    if sys.version_info < (3, 10):
        raise RuntimeError("需要 Python 3.10 或更高版本")
    python = _venv_python()
    if not python.is_file():
        print("首次启动：正在创建独立虚拟环境 .venv ...", flush=True)
        subprocess.run([sys.executable, "-m", "venv", str(VENV)], check=True)
        python = _venv_python()
    if not python.is_file():
        raise RuntimeError("虚拟环境创建失败，未找到 " + str(python))
    digest = _lock_digest()
    if MARKER.is_file() and MARKER.read_text(encoding="utf-8").strip() == digest:
        return python
    print("正在安装锁定依赖（首次需要联网，请稍候）...", flush=True)
    command = [str(python), "-m", "pip", "install", "--disable-pip-version-check", "--no-input",
               "-r", str(LOCK)]
    try:
        subprocess.run(command, check=True)
    except Exception as exc:  # noqa: BLE001
        if MARKER.is_file():
            MARKER.unlink(missing_ok=True)
        raise RuntimeError("依赖安装失败。请检查网络连接后重试。原始错误：" + str(exc)) from exc
    MARKER.write_text(digest, encoding="utf-8")
    print("依赖安装完成。", flush=True)
    return python


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _wait(url: str, proc: subprocess.Popen, timeout: float = 60.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"应用提前退出，退出码 {proc.returncode}")
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                if response.status == 200:
                    return
        except Exception:  # noqa: BLE001
            pass
        time.sleep(.4)
    raise RuntimeError("服务启动超时，请查看命令行输出")


def _launch(python: Path, data_dir: str, port: int, check: bool, open_browser: bool) -> int:
    url = f"http://127.0.0.1:{port}"
    env = dict(os.environ)
    env.update(APP_DATA_DIR=data_dir, APP_PORT=str(port), PYTHONUTF8="1")
    proc = subprocess.Popen(
        [str(python), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", str(port), "--log-level", "warning"],
        cwd=str(ROOT), env=env,
    )
    try:
        _wait(url + "/health", proc)
        with urllib.request.urlopen(url + "/", timeout=10) as response:
            if response.status != 200:
                raise RuntimeError("首页启动检查失败")
        if check:
            print(f"check ok: {url} (data: {data_dir})", flush=True)
            return 0
        print("启动成功。", flush=True)
        print(f"地址：{url}", flush=True)
        print(f"数据目录：{data_dir}", flush=True)
        print("保持此窗口打开；关闭窗口或按 Ctrl+C 即停止应用。", flush=True)
        if open_browser:
            try:
                webbrowser.open(url)
            except Exception:  # noqa: BLE001
                print("未能自动打开浏览器，请手动访问上面的地址。", flush=True)
        proc.wait()
        return 0
    except KeyboardInterrupt:
        return 0
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()


def main() -> int:
    args = sys.argv[1:]
    check = "--check" in args
    no_browser = "--no-browser" in args
    port = _free_port()
    if "--port" in args:
        try:
            port = int(args[args.index("--port") + 1])
        except (ValueError, IndexError):
            raise SystemExit("--port 后面需要端口数字")
    try:
        python = ensure_environment()
        if check:
            with tempfile.TemporaryDirectory(prefix="local-app-check-") as data_dir:
                return _launch(python, data_dir, port, True, False)
        data_dir = _default_data_dir()
        if not data_dir:
            raise RuntimeError("数据目录不可用")
        return _launch(python, data_dir, port, False, not no_browser)
    except Exception as exc:  # noqa: BLE001
        print()
        print(f"[启动失败] {exc}")
        return 1


def _default_data_dir() -> str:
    override = os.environ.get("APP_DATA_DIR", "").strip()
    if override:
        return override
    slug = str(PRODUCT.get("slug") or "local-app")
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        path = Path(base) / "se-workflow-apps" / slug
    else:
        base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
        path = Path(base) / "se-workflow-apps" / slug
    path.mkdir(parents=True, exist_ok=True)
    return str(path)


if __name__ == "__main__":
    raise SystemExit(main())
