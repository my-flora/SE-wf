"""Local settings, data directory and product metadata.

The generated application is single-user and stores its database outside the
source directory so replacing or unzipping a new release cannot erase data.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _product() -> dict:
    try:
        data = json.loads((ROOT / "product.json").read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {}


_PRODUCT = _product()
PRODUCT_NAME = str(_PRODUCT.get("name") or "本地应用")
APP_SLUG = str(_PRODUCT.get("slug") or "local-app")
APP_VERSION = str(_PRODUCT.get("version") or "1.0.0")


def data_dir() -> Path:
    override = os.environ.get("APP_DATA_DIR", "").strip()
    if override:
        path = Path(override).expanduser()
    elif os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        path = Path(base) / "se-workflow-apps" / APP_SLUG
    else:
        base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
        path = Path(base) / "se-workflow-apps" / APP_SLUG
    path.mkdir(parents=True, exist_ok=True)
    return path


DATA_DIR = data_dir()
DATABASE_PATH = DATA_DIR / "app.db"
DATABASE_URL = "sqlite:///" + DATABASE_PATH.as_posix()
