"""chromedriver 解析器：本机 Chrome 是哪个版本，就去弄一个同主版本的驱动。

为什么需要它：卷子里的 step 代码写的是 `webdriver.Chrome()`，一句都不带驱动路径。
Selenium 4 本来有个 Manager 会自己下，但它在出网要过代理的机器上会挂死（实测 90 秒不返回），
所以适配器把 Manager 关了（`SE_OFFLINE`）。关掉之后，驱动版本必须由我们自己对上——
换台机器 Chrome 是 152、驱动还是 158，`webdriver.Chrome()` 直接报
"session not created: This version of ChromeDriver only supports Chrome version 158"。

四步，能省就省：

1. `CHROMEDRIVER_DIR` / PATH 上已有驱动，且主版本对得上 → 用它，不下载。
2. 缓存目录里已经下过这个版本 → 用它（不再联网）。
3. 镜像上有对应版本 → 下 11 MB 的 zip，解到缓存目录，把它塞进 PATH。
4. 都不行 → 返回 None 并说清卡在哪，绝不假装能跑。

下载源是 npmmirror 的 `chrome-for-testing` 镜像（覆盖 113 以上）；更老的版本走
老镜像 `binary/chromedriver`（覆盖到 114），两条都失败就交给人工装。
"""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

CACHE_ENV = "SE_DRIVER_CACHE"
LIST_URL = "https://registry.npmmirror.com/-/binary/chrome-for-testing/"
ZIP_URL = "https://registry.npmmirror.com/-/binary/chrome-for-testing/%s/%s/chromedriver-%s.zip"
OLD_LIST_URL = "https://registry.npmmirror.com/-/binary/chromedriver/"
OLD_ZIP_URL = "https://registry.npmmirror.com/-/binary/chromedriver/%s/chromedriver_%s.zip"

VERSION_RE = re.compile(r"(\d+\.\d+\.\d+\.\d+)")


def platform_slug():
    """这台机器该下哪个包：chrome-for-testing 的目录名与 zip 后缀。"""
    machine = (platform.machine() or "").lower()
    if sys.platform.startswith("win"):
        return "win64", "win64"
    if sys.platform == "darwin":
        return ("mac-arm64", "mac-arm64") if "arm" in machine else ("mac-x64", "mac-x64")
    return "linux64", "linux64"


def old_platform_slug():
    """老镜像（114 及以前）的目录名与 zip 后缀，和新的不一套。"""
    if sys.platform.startswith("win"):
        return "win32", "win32"
    if sys.platform == "darwin":
        return "mac64", "mac64"
    return "linux64", "linux64"


def parse_version(text):
    """从 `Google Chrome 158.0.8127.108` / `ChromeDriver 158.0.8127.91 (abc)` 里抠版本号。"""
    match = VERSION_RE.search(text or "")
    return match.group(1) if match else None


def major_of(version):
    try:
        return int(str(version).split(".")[0])
    except (TypeError, ValueError):
        return None


def chrome_version():
    """本机 Chrome 的版本。三条路，按可靠程度排：注册表 → 安装目录 → 命令行。"""
    if sys.platform.startswith("win"):
        try:
            import winreg

            for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                for path in (r"Software\Google\Chrome\BLBeacon", r"Software\WOW6432Node\Google\Chrome\BLBeacon"):
                    try:
                        with winreg.OpenKey(root, path) as key:
                            found = parse_version(winreg.QueryValueEx(key, "version")[0])
                            if found:
                                return found
                    except OSError:
                        continue
        except Exception:  # noqa: BLE001 —— 注册表读不到不是错，换下一条路
            pass

    for exe in _chrome_candidates():
        if exe.parent.name.count(".") == 3 and parse_version(exe.parent.name):
            return parse_version(exe.parent.name)
        try:
            out = subprocess.run([str(exe), "--version"], capture_output=True, timeout=20,
                                 encoding="utf-8", errors="replace").stdout
            found = parse_version(out)
            if found:
                return found
        except Exception:  # noqa: BLE001
            continue
    return None


def _chrome_candidates():
    names = ("chrome.exe", "Chrome", "google-chrome", "chromium", "chromium-browser")
    roots = [
        os.environ.get("PROGRAMFILES", r"C:\Program Files"),
        os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"),
        os.environ.get("LOCALAPPDATA", ""),
        "/Applications",
        "/usr/bin",
        "/usr/local/bin",
    ]
    found = []
    for root in roots:
        if not root:
            continue
        base = Path(root)
        if not base.is_dir():
            continue
        for name in names:
            direct = base / name
            if direct.is_file():
                found.append(direct)
            nested = list(base.glob("Google/Chrome/Application/*/" + name))
            nested += list(base.glob("Google/Chrome/Application/" + name))
            found.extend(sorted(nested, reverse=True))
    return found


def driver_version(exe):
    """跑一下 `chromedriver --version`。跑不起来（位数不对、文件坏了）就返回 None。"""
    try:
        out = subprocess.run([str(exe), "--version"], capture_output=True, timeout=20,
                             encoding="utf-8", errors="replace").stdout
    except Exception:  # noqa: BLE001
        return None
    return parse_version(out)


def cache_root():
    if os.environ.get(CACHE_ENV):
        return Path(os.environ[CACHE_ENV])
    if sys.platform.startswith("win"):
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "se-benchmark-drivers"
    return Path.home() / ".cache" / "se-benchmark-drivers"


def driver_name():
    return "chromedriver.exe" if sys.platform.startswith("win") else "chromedriver"


def list_versions(timeout=30):
    import urllib.request

    for url in (LIST_URL, OLD_LIST_URL):
        try:
            raw = urllib.request.urlopen(url, timeout=timeout).read()
            data = json.loads(raw.decode("utf-8"))
        except Exception:  # noqa: BLE001
            continue
        versions = []
        for item in data:
            name = str(item.get("name", "")).strip("/")
            if item.get("type") == "dir" and major_of(name):
                versions.append(name)
        if versions:
            return versions
    return []


def pick_version(versions, major, exact=None):
    """同主版本里挑一个：有精确版本就用精确的，否则取最大的。"""
    same = [v for v in versions if major_of(v) == major]
    if exact and exact in same:
        return exact
    if not same:
        return None
    return max(same, key=lambda v: [int(part) for part in v.split(".")])


def download(version, dest_dir, timeout=180):
    """下一个版本的驱动，解压到 dest_dir，返回可执行文件路径。

    两套地址都试：新的 `chrome-for-testing/<版本>/<平台>/chromedriver-<平台>.zip`，
    老的 `chromedriver/<版本>/chromedriver_<平台>.zip`。哪套先有就用哪套。
    """
    import urllib.request

    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    folder, slug = platform_slug()
    old_slug = old_platform_slug()[1]
    urls = [
        ZIP_URL % (version, folder, slug),
        OLD_ZIP_URL % (version, old_slug),
    ]

    errors = []
    for url in urls:
        try:
            raw = urllib.request.urlopen(url, timeout=timeout).read()
        except Exception as exc:  # noqa: BLE001
            errors.append("%s (%s)" % (url, exc))
            continue
        zip_path = dest_dir / ("chromedriver-%s.zip" % version)
        zip_path.write_bytes(raw)
        with zipfile.ZipFile(zip_path) as archive:
            archive.extractall(dest_dir)
        zip_path.unlink(missing_ok=True)
        found = sorted(dest_dir.rglob(driver_name()))
        if found:
            (dest_dir / "VERSION").write_text(version, encoding="utf-8")
            return found[0]
        errors.append("%s 解开后没有 %s" % (url, driver_name()))
    raise RuntimeError("下载失败：" + "；".join(errors))


def _prepend_path(directory):
    directory = str(directory)
    current = os.environ.get("PATH", "")
    if directory not in current.split(os.pathsep):
        os.environ["PATH"] = directory + os.pathsep + current


def _candidates(explicit_dir=None):
    seen = []
    if explicit_dir:
        seen.append(Path(explicit_dir) / driver_name())
    located = shutil.which("chromedriver")
    if located:
        seen.append(Path(located))
    root = cache_root()
    if root.is_dir():
        seen.extend(sorted(root.rglob(driver_name()), reverse=True))
    return [path for path in seen if path.is_file()]


def ensure_driver(explicit_dir=None, allow_download=True):
    """返回 (驱动路径, 说明)。拿不到就 (None, 为什么)。"""
    want = chrome_version()
    want_major = major_of(want)
    notes = []

    for path in _candidates(explicit_dir):
        have = driver_version(path)
        if want_major is None:
            _prepend_path(path.parent)
            return path, "本机 Chrome 版本没读出来，先用现成的 %s（%s）" % (path, have or "版本未知")
        if have and major_of(have) == want_major:
            _prepend_path(path.parent)
            return path, "现成的 chromedriver %s，与本机 Chrome %s 主版本一致" % (have, want)
        notes.append("%s 是 %s" % (path, have or "读不出版本"))

    if not allow_download:
        return None, "版本对不上且禁止下载（SE_DRIVER_OFFLINE=1）：%s" % "；".join(notes or ["没找到驱动"])

    versions = list_versions()
    if not versions:
        return None, "镜像目录取不到，无法自动下载：%s" % "；".join(notes or ["没找到驱动"])
    if want_major is None:
        return None, "本机 Chrome 版本没读出来，也没有现成驱动可用；请设 CHROMEDRIVER_DIR"

    target = pick_version(versions, want_major, exact=want)
    if not target:
        return None, "镜像里没有 Chrome %s 对应的驱动（列表覆盖 %s..%s）；请手动装或换 Chrome" % (
            want_major, versions[0], versions[-1])

    slot = cache_root() / target
    found = sorted(slot.rglob(driver_name())) if slot.is_dir() else []
    cached = found[0] if found else None
    if cached and major_of(driver_version(cached) or "") == want_major:
        _prepend_path(cached.parent)
        return cached, "缓存里的 chromedriver %s（对应 Chrome %s）" % (driver_version(cached), want)

    try:
        path = download(target, slot)
    except Exception as exc:  # noqa: BLE001
        return None, "下载 %s 失败：%s" % (target, exc)
    _prepend_path(path.parent)
    return path, "刚从镜像下载的 chromedriver %s（对应 Chrome %s）" % (target, want)
