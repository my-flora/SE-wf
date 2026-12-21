"""Snapshot and publish a project directory selected by the local user."""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from config import UI_DIALOG_TIMEOUT

SPEC_PATH = "docs/design-spec.md"
DELIVERY_SPEC_PATH = "docs/delivery-spec.md"
MAX_FILES = 3000
MAX_BYTES = 100 * 1024 * 1024
IGNORED_DIRS = {"node_modules", "__pycache__", "venv", "dist", "build", "coverage"}
PRIVATE_SUFFIXES = (".pem", ".key", ".pfx", ".p12")
WINDOWS_DEVICES = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}
# 允许出现在工作区里的公开点文件（项目配置模板，不含真实密钥）。
# 本地成品脚手架会生成 .gitignore（以及可选的 .env.example），它们必须能随产品
# 一起写回用户目录；其余以点开头的文件/目录仍视为隐藏，避免把 .env、.git 之类带出去。
PUBLIC_DOTFILES = {".env.example", ".env.sample", ".env.template", ".gitignore",
                   ".gitattributes", ".editorconfig", ".dockerignore"}
# 允许作为「目录段」出现的点目录。CI 流水线就写在 .github/workflows/ 下，
# 任务契约里写 deliverable 时也是这么写的；不放行的话，合法的 CI 配置会被
# 当成隐藏路径一律拒绝，任务反复失败还只回一句「工作区文件路径无效」。
# 只放行目录段，点文件仍按 PUBLIC_DOTFILES 白名单，.git / .env 照旧拒绝。
PUBLIC_DOT_DIRS = {".github"}


def _is_public_dotfile(name):
    return name.lower() in PUBLIC_DOTFILES


# Windows 单条路径上限 260 字符，超过之后 open / os.replace 一律报
# "系统找不到指定的文件/路径"（Errno 2、WinError 3）——看上去像文件不存在，
# 其实是长度越界。Maven 那种深层包路径（…/src/main/java/com/campus/canteen/
# merchant/menu/MerchantMenuController.java）叠上会话工作区前缀就正好越界，
# 于是同一个文件每轮都"读不到/写不进"，人只能反复点继续。
# 加 \\?\ 前缀后 Windows 走长路径 API，长度不再受限。
LONG_PATH_THRESHOLD = 240


def io_path(path):
    """给超长路径加上 Windows 长路径前缀；其余原样返回。"""
    text = os.fspath(path)
    if os.name != "nt" or text.startswith("\\\\?\\"):
        return text
    absolute = os.path.abspath(text)
    return "\\\\?\\" + absolute if len(absolute) >= LONG_PATH_THRESHOLD else absolute


def read_text(path):
    with open(io_path(path), encoding="utf-8") as stream:
        return stream.read()


def write_text(path, text, newline=None):
    with open(io_path(path), "w", encoding="utf-8", newline=newline) as stream:
        stream.write(text)


def replace(source, target):
    os.replace(io_path(source), io_path(target))


def is_file(path):
    return os.path.isfile(io_path(path))



def _is_public_dotpart(part, is_last):
    """点开头的路径段是否允许：目录段看 PUBLIC_DOT_DIRS，文件段看 PUBLIC_DOTFILES。"""
    if not part.startswith("."):
        return True
    return _is_public_dotfile(part) if is_last else part.lower() in PUBLIC_DOT_DIRS


def _initial_directory(value):
    """只接受确实存在的目录，避免把奇怪输入带进系统弹窗。"""
    if not isinstance(value, str) or not value.strip():
        return ""
    try:
        path = Path(value.strip()).expanduser()
        return str(path.resolve()) if path.is_dir() else ""
    except (OSError, ValueError):
        return ""


def common_directories():
    """给前端「常用目录」按钮用：优先给真实存在的桌面/文档/下载/用户目录。"""
    home = Path.home()
    groups = [
        ("桌面", [home / "Desktop", home / "桌面"]),
        ("文档", [home / "Documents", home / "文档"]),
        ("下载", [home / "Downloads", home / "下载"]),
        ("用户目录", [home]),
        ("当前项目", [Path.cwd()]),
    ]
    result, seen = [], set()
    for label, candidates in groups:
        for candidate in candidates:
            try:
                if candidate.is_dir():
                    path = str(candidate.resolve())
                    if path not in seen:
                        seen.add(path)
                        result.append({"label": label, "path": path})
                    break
            except OSError:
                continue
    return result


def choose_directory(initial_dir=None):
    initial = _initial_directory(initial_dir)
    if os.name == "nt":
        powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        initial_line = "$dialog.SelectedPath = '" + initial.replace("'", "''") + "'" if initial else ""
        script = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Windows.Forms
$dialog = New-Object System.Windows.Forms.FolderBrowserDialog
try {
    __INITIAL_LINE__
    $dialog.ShowNewFolderButton = $true
    if ($dialog.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) {
        [Console]::WriteLine($dialog.SelectedPath)
    }
} finally {
    $dialog.Dispose()
}
""".replace("__INITIAL_LINE__", initial_line)
        command = [str(powershell), "-NoLogo", "-NoProfile", "-NonInteractive", "-STA", "-Command", script]
    else:
        initial_arg = ", initialdir=" + repr(initial) if initial else ""
        script = f"""
from tkinter import Tk, filedialog
root = Tk()
root.withdraw()
root.attributes("-topmost", True)
try:
    print(filedialog.askdirectory(parent=root, title="Choose local project folder", mustexist=True{initial_arg}))
finally:
    root.destroy()
"""
        command = [sys.executable, "-I", "-X", "utf8", "-c", script]
    try:
        result = subprocess.run(command, capture_output=True, encoding="utf-8", errors="replace", timeout=UI_DIALOG_TIMEOUT,
                                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    except subprocess.TimeoutExpired as exc:
        raise ValueError("选择文件夹超时，可直接填写路径") from exc
    except OSError as exc:
        raise ValueError("系统文件夹选择器不可用，可直接填写路径") from exc
    if result.returncode:
        raise ValueError("系统文件夹选择器不可用，可直接填写路径")
    return result.stdout.strip()


def directory(value, create=False):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("请输入本地工作区的绝对路径")
    path = Path(value.strip())
    if not path.is_absolute() or path == Path(path.anchor):
        raise ValueError("请选择一个本地项目文件夹")
    path = path.resolve()
    if create and not path.exists():
        path.mkdir()
    if not path.is_dir():
        # 带上具体路径：这个任务绑的文件夹被删或被移走时，人得知道是哪一个，
        # 否则只能看到一句「工作区不存在」，不知道去重建还是换一个。
        raise ValueError("工作区不存在或不是文件夹：%s" % path)
    return path


def within(path, root):
    """path 是否就是 root 或位于 root 之下。

    不用 Path.is_relative_to：产品门槛是 Python 3.10 及以上，本可以调，但这里
    手写反而更稳——relative_to 从 3.6 起就有，Windows 上同样按大小写不敏感比较，
    语义等价，且异常边界一眼能看清（is_relative_to 在不同版本对非法路径的处理
    有过变化）。历史上还有过「服务被 3.8 解释器启动」的踩坑记录，见
    tests/test_local_workspace.py 的模块说明。
    """
    try:
        Path(path).relative_to(Path(root))
    except ValueError:
        return False
    return True


def file_path(root, name):
    # 报错必须带上是哪个路径：原先只回一句「工作区文件路径无效」，
    # 执行失败记录里 path 也是空的，人和模型都不知道是哪个文件被挡了，
    # 只能反复重试同一件事（T-17 就这么连挂 3 轮）。
    if not isinstance(name, str) or "\\" in name:
        raise ValueError(f"工作区文件路径无效：{name}")
    parts = name.split("/")
    if any(not part or not _is_public_dotpart(part, index == len(parts) - 1)
           or part.endswith((" ", "."))
           or part.lower().split(".")[0] in WINDOWS_DEVICES
           or any(c in part for c in ':*?"<>|\x00')
           for index, part in enumerate(parts)) or parts[-1].lower().endswith(PRIVATE_SUFFIXES):
        raise ValueError(f"工作区文件路径无效：{name}")
    path = root
    for part in parts:
        path /= part
        if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
            raise ValueError(f"工作区路径经过链接：{name}")
    if not within(path.resolve(), root.resolve()):
        raise ValueError("路径超出工作区")
    return path


def tracked_files(root):
    for parent, dirs, files in os.walk(root):
        base = Path(parent)
        dirs[:] = sorted(d for d in dirs
                         if (not d.startswith(".") or d.lower() in PUBLIC_DOT_DIRS)
                         and d.lower() not in IGNORED_DIRS
                         and not (base / d).is_symlink()
                         and not getattr(base / d, "is_junction", lambda: False)())
        for name in sorted(files):
            if (name.startswith(".") and not _is_public_dotfile(name)) or name.lower().endswith(PRIVATE_SUFFIXES):
                continue
            path = base / name
            relative = path.relative_to(root).as_posix()
            try:
                # 深度很深的工作区文件（Maven 包路径）超 260 字符，普通 is_file() 会当成不存在，
                # 于是这些产物永远进不了登记表，后面就被判成"少了个文件"。
                if is_file(file_path(root, relative)):
                    yield relative, path
            except ValueError:
                continue


def digest(path):
    full = io_path(path)
    if not os.path.exists(full):
        return None
    if not os.path.isfile(full):
        raise ValueError(f"文件位置已被目录占用：{path.name}")
    h = hashlib.sha256()
    with open(full, "rb") as stream:
        for block in iter(lambda: stream.read(65536), b""):
            h.update(block)
    return h.hexdigest()


def snapshot(root, staged):
    baseline, text_files = {}, {}
    size = 0
    for name, source in tracked_files(root):
        size += source.stat().st_size
        if len(baseline) >= MAX_FILES or size > MAX_BYTES:
            raise ValueError("工作区超过 3000 个文件或 100 MB，请选用更小的项目目录")
        target = file_path(staged, name)
        os.makedirs(io_path(target.parent), exist_ok=True)
        shutil.copyfile(io_path(source), io_path(target))
        baseline[name] = digest(target)
        if os.path.getsize(io_path(target)) <= 1_000_000:
            try:
                if "\0" not in read_text(target):
                    text_files[name] = []
            except UnicodeDecodeError:
                pass
    return baseline, text_files


class PublishConflict(ValueError):
    def __init__(self, names):
        self.names = sorted(names)
        super().__init__("工作区文件已变更：" + "、".join(self.names))


def publish(root, staged, baseline, names):
    """Check the entire change set before writing, then replace each file atomically."""
    operations, conflicts = [], []
    for name in sorted(set(names)):
        try:
            target = file_path(root, name)
            current = digest(target)
        except ValueError:
            conflicts.append(name)
            continue
        source = file_path(staged, name)
        staged_hash = digest(source)
        if staged_hash is None:
            raise ValueError(f"缺少已审查的暂存文件：{name}")
        if current == staged_hash:
            continue
        if current != baseline.get(name):
            conflicts.append(name)
            continue
        operations.append((name, source, target, current))
    if conflicts:
        raise PublishConflict(conflicts)
    if not operations:
        return

    completed = []
    with tempfile.TemporaryDirectory(prefix=".se-workflow-", dir=root) as scratch:
        scratch = Path(scratch)
        try:
            for index, (name, source, target, expected) in enumerate(operations):
                if digest(file_path(root, name)) != expected:
                    raise PublishConflict([name])
                backup = scratch / f"{index}.backup"
                if expected is not None:
                    shutil.copy2(io_path(target), io_path(backup))
                replacement = scratch / f"{index}.new"
                shutil.copyfile(io_path(source), io_path(replacement))
                if expected is not None:
                    shutil.copymode(io_path(target), io_path(replacement))
                os.makedirs(io_path(target.parent), exist_ok=True)
                replace(replacement, target)
                completed.append((target, backup, expected, digest(source)))
        except (OSError, ValueError):
            for target, backup, expected, written in reversed(completed):
                if digest(target) == written:
                    if expected is None:
                        os.unlink(io_path(target))
                    else:
                        replace(backup, target)
            raise
