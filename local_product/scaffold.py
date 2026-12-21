"""Deterministic project scaffold for the local Web product profile."""
from __future__ import annotations

import os
import json
import re
import shutil
from pathlib import Path
from typing import Any, Dict, List

import local_workspace

BS = Path(__file__).resolve().parent / "scaffolds" / "local-web"
TEXT_SUFFIXES = {".md", ".json", ".html", ".py", ".css", ".txt", ".in"}
SKIP_DIRS = {"__pycache__", ".pytest_cache", ".venv", "data", "logs"}
WINDOWS_SCRIPT_SUFFIXES = {".bat", ".cmd"}


def scaffold_files() -> List[str]:
    return sorted(path.relative_to(BS).as_posix() for path in BS.rglob("*")
                  if path.is_file() and not any(part in SKIP_DIRS for part in path.parts))


def _slug(value: str, fallback: str = "local-app") -> str:
    text = re.sub(r"[^a-zA-Z0-9]+", "-", str(value or "")).strip("-").lower()
    return (text[:40].strip("-") or fallback)


def app_slug(product: str, project_id: str = "") -> str:
    """Stable, filesystem-safe slug for the app's user-data directory."""
    stem = _slug(product)
    if project_id:
        suffix = re.sub(r"[^0-9a-fA-F]", "", str(project_id))[:8].lower()
        if suffix:
            return f"{stem}-{suffix}"[:52]
    return stem


def is_empty_directory(root: Path) -> bool:
    if not root.is_dir():
        return False
    return next(root.iterdir(), None) is None


def _replace_tokens(path: Path, values: Dict[str, str]) -> None:
    if path.suffix.lower() not in TEXT_SUFFIXES:
        return
    try:
        text = local_workspace.read_text(path)
    except (OSError, UnicodeDecodeError):
        return
    for token, value in values.items():
        text = text.replace(token, value)
    local_workspace.write_text(path, text, newline="")


def _write_windows_script(path: Path) -> None:
    """Browsers submit CRLF batch files more reliably to Windows cmd.exe.

    A .bat with bare LF can make a double-click exit before the multi-line
    blocks run.  The source tree may be checked out with LF on another OS, so
    the generated Windows artifact is normalized here instead of trusting the
    checkout.  Keep UTF-8 without BOM; chcp 65001 in the script handles output.
    """
    with open(local_workspace.io_path(path), encoding="utf-8-sig") as stream:
        text = stream.read()
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    local_workspace.write_text(path, text.replace("\n", "\r\n"), newline="")


def materialize(root: Path, product: str, *, project_id: str = "",
                profile: Dict[str, Any] | None = None) -> List[str]:
    """Copy the scaffold into an empty workspace and fill product metadata.

    The workspace must be empty.  The generated product is only allowed to
    start from an empty directory; refusing to merge into an existing project
    keeps file ownership, checks and data safety deterministic.
    """
    root = Path(root)
    if root.exists() and not is_empty_directory(root):
        raise ValueError("本地成品模式要求工作区为空目录，请选择或新建空文件夹")
    if not BS.is_dir():
        raise FileNotFoundError("缺少本地成品脚手架")
    root.mkdir(parents=True, exist_ok=True)
    if profile is not None:
        required = set((profile.get("required_checks") or []))
        if not {"setup", "build", "unit", "smoke", "browser"} <= required:
            raise ValueError("本地成品配置缺少必需检查项")
    name = str(product or "本地应用").strip()[:80] or "本地应用"
    values = {
        "__PRODUCT_NAME__": name,
        "__APP_SLUG__": app_slug(name, project_id),
        "__APP_VERSION__": "1.0.0",
    }
    copied: List[str] = []
    for source in sorted(BS.rglob("*")):
        relative = source.relative_to(BS)
        if any(part in SKIP_DIRS for part in relative.parts):
            continue
        target = root / relative
        if source.is_dir():
            os.makedirs(local_workspace.io_path(target), exist_ok=True)
            continue
        if target.exists():
            raise ValueError("工作区不是空目录：" + relative.as_posix())
        os.makedirs(local_workspace.io_path(target.parent), exist_ok=True)
        shutil.copyfile(local_workspace.io_path(source), local_workspace.io_path(target))
        if relative.as_posix() != "product.json":
            _replace_tokens(target, values)
        if target.suffix.lower() in WINDOWS_SCRIPT_SUFFIXES:
            _write_windows_script(target)
        copied.append(relative.as_posix())
    (root / "product.json").write_text(
        json.dumps({"name": name, "slug": values["__APP_SLUG__"], "version": "1.0.0"},
                   ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="",
    )
    return sorted(copied)
