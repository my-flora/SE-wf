"""Local release gate, packaging and clean-package verification."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from product_checks import command_environment

IGNORED_DIRS = {
    ".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache",
    ".mypy_cache", ".ruff_cache", "data", "logs", "build", "dist", "coverage",
    "test-results", "playwright-report",
}
IGNORED_FILES = {".DS_Store", "Thumbs.db"}
IGNORED_SUFFIXES = (".pyc", ".pyo", ".db", ".sqlite", ".sqlite3", ".log", ".pem", ".key", ".pfx", ".p12")
ALLOWED_DOTFILES = {".gitignore", ".env.example"}
REQUIRED_FILES = (
    "start.bat", "launcher.py", "requirements.lock", "requirements-dev.lock",
    "workflow-checks.json", "app/main.py", "README.md", "product.json", "docs/design-spec.md",
)
PROTECTED_FILES = ("start.bat", "launcher.py", "requirements.lock", "requirements-dev.lock")


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def protected_hashes(workspace: Path) -> Dict[str, str]:
    return {name: _digest(Path(workspace) / name) for name in PROTECTED_FILES
            if (Path(workspace) / name).is_file()}


def protected_issues(workspace: Path, expected: Dict[str, str]) -> List[str]:
    issues = []
    for name, value in (expected or {}).items():
        path = Path(workspace) / name
        if not path.is_file():
            issues.append("平台托管文件被删除：" + name)
        elif _digest(path) != value:
            issues.append("平台托管文件被改写：" + name)
    return issues


def platform_check_signatures(workspace: Path) -> Dict[str, Dict[str, Any]]:
    path = Path(workspace) / "workflow-checks.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    commands = data.get("commands") if isinstance(data, dict) else None
    result: Dict[str, Dict[str, Any]] = {}
    for entry in commands or []:
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
            continue
        result[entry["id"]] = {"kind": entry.get("kind"), "argv": entry.get("argv")}
    return result


def platform_check_issues(workspace: Path, expected: Dict[str, Dict[str, Any]]) -> List[str]:
    """Required platform checks may be extended, but never removed or weakened."""
    current = platform_check_signatures(workspace)
    issues = []
    for name, contract in (expected or {}).items():
        actual = current.get(name)
        if actual is None:
            issues.append("平台必需检查被删除：" + name)
        elif actual.get("kind") != contract.get("kind") or actual.get("argv") != contract.get("argv"):
            issues.append("平台必需检查被改写：" + name)
    return issues


def _allowed_file(root: Path, path: Path) -> bool:
    rel = path.relative_to(root)
    if any(part.startswith(".") for part in rel.parts[:-1]):
        return False
    name = path.name
    if name.startswith(".") and name not in ALLOWED_DOTFILES:
        return False
    if name in IGNORED_FILES or name.lower().endswith(IGNORED_SUFFIXES):
        return False
    if name == ".env" or (name.startswith(".env.") and name != ".env.example"):
        return False
    return path.is_file()


def release_files(root: Path) -> List[Path]:
    root = Path(root)
    found: List[Path] = []
    for parent, dirs, files in os.walk(root):
        base = Path(parent)
        dirs[:] = sorted(
            d for d in dirs
            if d not in IGNORED_DIRS
            and not (base / d).is_symlink()
            and not getattr(base / d, "is_junction", lambda: False)()
        )
        for name in sorted(files):
            path = base / name
            if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
                continue
            if _allowed_file(root, path):
                found.append(path)
    return found


def package_issues(workspace: Path) -> List[str]:
    workspace = Path(workspace)
    issues = []
    for name in REQUIRED_FILES:
        if not (workspace / name).is_file():
            issues.append("缺少发布必需文件：" + name)
    if not list((workspace / "app").glob("templates/*.html")):
        issues.append("缺少 app/templates 页面模板")
    if not list((workspace / "app" / "static").glob("*")):
        issues.append("缺少 app/static 本地静态资源")
    return issues


def _check_summary(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    history = state.get("history") or []
    evidence = (history[-1].get("evidence") if history else []) or []
    out = []
    for item in evidence:
        if item.get("kind") == "project_command":
            out.append({
                "id": item.get("command_id", ""),
                "kind": item.get("command_kind", ""),
                "ok": bool(item.get("ok")),
            })
    return out


def _criteria_summary(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [{
        "id": item.get("id", ""),
        "text": item.get("text", ""),
        "task_id": item.get("task_id", ""),
        "verified": bool(item.get("verified")),
    } for item in (state.get("criteria") or [])]


def build_package(workspace: Path, out_path: Path, *, product: str, version: str,
                  state: Dict[str, Any], profile: Dict[str, Any]) -> Dict[str, Any]:
    """Build a release ZIP from reviewed workspace files.

    Neither the workspace's virtual environment nor user data is ever copied.
    The platform writes its own manifest into the archive; a generated task
    cannot silently omit the verification record by editing the source tree.
    """
    workspace, out_path = Path(workspace), Path(out_path)
    problems = package_issues(workspace)
    if problems:
        raise ValueError("；".join(problems))
    files = release_files(workspace)
    if not files:
        raise ValueError("没有可打包的文件")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    records = [{
        "path": path.relative_to(workspace).as_posix(),
        "size": path.stat().st_size,
        "sha256": _digest(path),
    } for path in files]
    manifest = {
        "format": 1,
        "product": product,
        "version": version,
        "profile": {
            "key": profile.get("key", ""),
            "version": profile.get("version", 1),
            "stack": dict(profile.get("stack") or {}),
        },
        "python": profile.get("first_run", {}).get("python", ">=3.10"),
        "entrypoint": "start.bat",
        "launcher": "launcher.py",
        "first_run": dict(profile.get("first_run") or {}),
        "data_policy": "数据位于当前用户的数据目录，不随发布包分发",
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "files": records,
        "checks": _check_summary(state),
        "criteria": _criteria_summary(state),
    }
    if out_path.exists():
        out_path.unlink()
    try:
        with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zipped:
            for path in files:
                zipped.write(path, path.relative_to(workspace).as_posix())
            zipped.writestr("release-manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
            zipped.writestr(
                ".se-workflow/verification.json",
                json.dumps({
                    "spec_version": state.get("spec_version", ""),
                    "criteria": state.get("criteria", []),
                    "checks": state.get("checks", {}),
                    "history": state.get("history", []),
                }, ensure_ascii=False, indent=2),
            )
    except Exception:
        out_path.unlink(missing_ok=True)
        raise
    return {
        "path": str(out_path),
        "filename": out_path.name,
        "sha256": _digest(out_path),
        "size": out_path.stat().st_size,
        "files": [item["path"] for item in records],
    }


def _safe_extract(archive: Path, destination: Path) -> None:
    destination = destination.resolve()
    with zipfile.ZipFile(archive) as zipped:
        for info in zipped.infolist():
            name = info.filename.replace("\\", "/")
            if name.endswith("/"):
                continue
            target = (destination / name).resolve()
            if target != destination and destination not in target.parents:
                raise ValueError("发布包包含越界路径：" + name)
            target.parent.mkdir(parents=True, exist_ok=True)
            with zipped.open(info) as source, target.open("wb") as sink:
                shutil.copyfileobj(source, sink)


def verify_package(archive: Path, timeout: int = 1200) -> Dict[str, Any]:
    """Run the packaged first-start path in a disposable directory.

    This creates the venv, installs the locked runtime and starts the app.
    It needs network once, exactly like a user's first start.  Browser checks
    are already part of the content review; this verifies the distributable.
    """
    archive = Path(archive)
    try:
        with tempfile.TemporaryDirectory(prefix="local-release-check-") as temp:
            root = Path(temp) / "app"
            root.mkdir()
            _safe_extract(archive, root)
            env = command_environment(Path(temp))
            env["PYTHONUTF8"] = "1"
            proc = subprocess.run(
                [sys.executable, "launcher.py", "--check"],
                cwd=str(root), env=env, capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=timeout,
            )
            output = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
            return {"ok": proc.returncode == 0, "detail": output[-6000:],
                    "returncode": proc.returncode}
    except (OSError, ValueError, subprocess.TimeoutExpired, zipfile.BadZipFile) as exc:
        return {"ok": False, "detail": str(exc), "returncode": -1}


def gate_issues(state: Dict[str, Any]) -> List[str]:
    """Deterministic conditions that must hold before a local release exists."""
    reasons: List[str] = []
    if state.get("status") != "delivered":
        reasons.append("工作流尚未通过独立审查")
    if not state.get("signoff"):
        reasons.append("尚未人工签收")
    if not state.get("allow_tests"):
        reasons.append("未授权执行项目命令，无法确认成品验收")
    if state.get("known_issues"):
        reasons.append("带已知问题交付不能被当作本地成品")
    tasks = {str(item.get("task_id")) for item in (state.get("tasks") or []) if item.get("task_id")}
    done = {str(item) for item in (state.get("done") or [])}
    missing = sorted(tasks - done)
    if missing:
        reasons.append("仍有任务未完成：" + "、".join(missing[:8]))
    history = state.get("history") or []
    if not history:
        reasons.append("缺少独立审查记录")
        return reasons
    final = history[-1]
    if final.get("issues"):
        reasons.append("最后一轮独立审查仍有问题")
    evidence = final.get("evidence") or []
    commands = [item for item in evidence if item.get("kind") == "project_command"]
    required = state.get("required_check_kinds") or [
        "setup", "build", "unit", "smoke", "browser",
    ]
    for kind in required:
        passed = [item for item in commands if item.get("command_kind") == kind and item.get("ok")]
        if not passed:
            reasons.append("缺少通过的检查：" + kind)
    failed = [item for item in commands if not item.get("ok")]
    if failed:
        reasons.append("存在未通过的项目检查：" + "、".join(
            str(item.get("command_id") or "?") for item in failed[:6]))
    unverified = [item.get("id") for item in (state.get("criteria") or [])
                  if not item.get("verified")]
    if unverified:
        reasons.append("仍有验收条件没有证据：" + "、".join(str(x) for x in unverified[:8]))
    return reasons


def release_name(product: str, version: str = "1.0.0") -> str:
    slug = "".join(ch if (ch.isalnum() or ch in "-_") else "-" for ch in str(product or "local-app")).strip("-")
    return (slug or "local-app") + "-" + str(version or "1.0.0") + ".zip"
