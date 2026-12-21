"""Delivery profiles and the local-product compatibility rules.

The profile is deliberately separate from ``templates/``.  Templates describe
*how much of the workflow* a project needs; profiles describe *what kind of
artifact* must be delivered.  A local-web project still uses the normal
web-app template, but its final artifact has much stricter guarantees.
"""
from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, List, Optional

PROFILE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "profiles")
DEFAULT_PROFILE = "prototype"
LOCAL_WEB = "local-web"
_CACHE: Dict[str, Dict[str, Any]] = {}


def _clean_text(value: Any, limit: int = 500) -> str:
    return str(value or "").strip()[:limit]


def _load(path: str) -> Optional[Dict[str, Any]]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict) or not raw.get("key"):
        return None
    key = str(raw["key"])
    stack = raw.get("stack") if isinstance(raw.get("stack"), dict) else {}
    checks = [str(x) for x in (raw.get("required_checks") or []) if isinstance(x, str)]
    constraints = [str(x).strip() for x in (raw.get("constraints") or [])
                   if isinstance(x, str) and str(x).strip()]
    blocked = raw.get("blocked_features") if isinstance(raw.get("blocked_features"), dict) else {}
    clean_blocked = {
        str(category): [str(term).strip() for term in terms if str(term).strip()]
        for category, terms in blocked.items() if isinstance(terms, list)
    }
    return {
        "key": key,
        "name": _clean_text(raw.get("name") or key, 60),
        "description": _clean_text(raw.get("description"), 300),
        "version": int(raw.get("version") or 1),
        "stack": {str(k): _clean_text(v, 200) for k, v in stack.items()},
        "runtime": dict(raw.get("runtime") or {}),
        "workspace": dict(raw.get("workspace") or {}),
        "scaffold": _clean_text(raw.get("scaffold") or key, 60),
        "required_checks": checks,
        "constraints": constraints,
        "blocked_features": clean_blocked,
        "first_run": dict(raw.get("first_run") or {}),
        "package": dict(raw.get("package") or {}),
    }


def _all() -> Dict[str, Dict[str, Any]]:
    if _CACHE:
        return _CACHE
    if os.path.isdir(PROFILE_DIR):
        for name in sorted(os.listdir(PROFILE_DIR)):
            if not name.endswith(".json"):
                continue
            profile = _load(os.path.join(PROFILE_DIR, name))
            if profile:
                _CACHE[profile["key"]] = profile
    return _CACHE


def get_profile(key: Any) -> Optional[Dict[str, Any]]:
    k = str(key or "").strip()
    if not k:
        return None
    return _all().get(k)


def list_profiles() -> List[Dict[str, Any]]:
    profiles = [get_profile(LOCAL_WEB)]
    return [{
        "key": p["key"], "name": p["name"], "description": p["description"],
        "stack": p["stack"], "required_checks": p["required_checks"],
        "constraints": p["constraints"], "first_run": p["first_run"],
    } for p in profiles if p]


def normalize_profile_key(value: Any) -> str:
    """Return a valid profile key.  Missing/empty means the safe legacy mode."""
    key = str(value or "").strip()
    if not key:
        return DEFAULT_PROFILE
    if key == DEFAULT_PROFILE:
        return key
    if not get_profile(key):
        raise ValueError("未知的交付模式")
    return key


def is_local(profile: Any) -> bool:
    if isinstance(profile, str):
        return profile == LOCAL_WEB
    if isinstance(profile, dict):
        return profile.get("key") == LOCAL_WEB
    return False


def profile_snapshot(profile: Any) -> Dict[str, Any]:
    """Stable snapshot persisted with a project/session/run."""
    if not isinstance(profile, dict) or not profile.get("key"):
        return {"key": DEFAULT_PROFILE, "version": 0}
    return {
        "key": profile["key"],
        "version": profile.get("version", 1),
        "name": profile.get("name", ""),
        "stack": dict(profile.get("stack") or {}),
        "scaffold": profile.get("scaffold", ""),
        "required_checks": list(profile.get("required_checks") or []),
        "constraints": list(profile.get("constraints") or []),
        "first_run": dict(profile.get("first_run") or {}),
    }


def constraints_text(profile: Dict[str, Any]) -> str:
    lines = [f"- 本地成品模式：{item}" for item in profile.get("constraints") or []]
    return "\n".join(lines)


def profile_context(profile: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not isinstance(profile, dict) or profile.get("key") != LOCAL_WEB:
        return {}
    return {
        "release_profile": {
            "key": profile["key"],
            "name": profile.get("name", ""),
            "stack": dict(profile.get("stack") or {}),
            "constraints": list(profile.get("constraints") or []),
        }
    }


def _heading_section(draft: str):
    match = re.search(r"(?m)^(#{2,3})\s*约束(?:条件|要求)?\s*$", draft)
    if match:
        return match.end()
    return None


def apply_profile_constraints(markdown: str, profile: Dict[str, Any]) -> str:
    """Add the fixed delivery constraints to the spec before review.

    This is deterministic on purpose: a model that forgets the stack must not
    create a spec that silently disagrees with the scaffold.  Constraint lines
    are not functional requirements, so the user-quote gate is unaffected.
    """
    if not isinstance(profile, dict) or profile.get("key") != LOCAL_WEB:
        return markdown
    text = str(markdown or "")
    existing = "\n".join(line.strip() for line in text.splitlines())
    additions = []
    for item in profile.get("constraints") or []:
        line = f"- 本地成品模式：{item}".strip()
        if line not in existing:
            additions.append(line)
    if not additions:
        return text
    end = _heading_section(text)
    if end is not None:
        return text[:end] + "\n" + "\n".join(additions) + "\n" + text[end:].lstrip("\n")
    return text.rstrip() + "\n\n## 约束\n" + "\n".join(additions) + "\n"


def _term_pattern(term: str) -> re.Pattern:
    escaped = re.escape(term)
    if re.fullmatch(r"[A-Za-z][A-Za-z ]*", term):
        return re.compile(rf"(?<![A-Za-z]){escaped}(?![A-Za-z])", re.I)
    return re.compile(escaped, re.I)


_NEGATED_TAIL = re.compile(
    r"(?:不需要|无需|不用|免|不实现|不支持|不使用|不引用|不依赖|不加载|不接入|"
    r"不提供|不包含|不含|禁止|不得|避免|不允许|不要|没有|无|不请求|不调用|不访问|"
    r"不连接|不联网|不搜集|不收集)"
    r"\s*[^。；;，,！？!?]{0,80}$"
)
_AUTH_GATE_TAIL = re.compile(r"(?:不允许|禁止|不支持|不得|不能)[^。；;，,！？!?]{0,6}未$")


def _negated_at(text: str, start: int, category: str) -> bool:
    """Whether this occurrence is explicitly prohibited rather than requested.

    "不引用 CDN" must not be treated as a request to use a CDN.  Authentication
    gates such as "不允许未登录用户访问" are not exemptions: they require an
    account system, so they still count as an auth violation.
    """
    prefix = text[max(0, start - 160):start]
    cuts = [prefix.rfind(marker) + len(marker)
            for marker in ("不过", "但是", "然而", "但", "却")
            if prefix.rfind(marker) >= 0]
    if cuts:
        prefix = prefix[max(cuts):]
    if category == "authentication" and _AUTH_GATE_TAIL.search(prefix):
        return False
    return bool(_NEGATED_TAIL.search(prefix))


def spec_violations(spec_text: str, profile: Dict[str, Any]) -> List[Dict[str, str]]:
    """List requirements/acceptance statements outside the local profile.

    Constraints are not scanned (the generated profile constraints necessarily
    mention the forbidden services).  Explicit negations inside a functional
    requirement are ignored, so "不引用 CDN" is not mistaken for "use a CDN".
    """
    if not isinstance(profile, dict) or profile.get("key") != LOCAL_WEB:
        return []
    try:
        from spec_parser import parse_spec
        spec = parse_spec(spec_text)
    except Exception:  # noqa: BLE001 - a malformed spec is handled by the normal parser
        return []
    found: List[Dict[str, str]] = []
    seen = set()
    targets = [(str(getattr(m, "name", "") or ""), "") for m in (getattr(spec, "modules", []) or [])]
    targets += [(str(getattr(r, "text", "") or ""), str(getattr(r, "req_id", "") or ""))
                for r in (getattr(spec, "requirements", []) or [])
                if getattr(r, "kind", "") == "functional"]
    targets += [(str(text or ""), "") for text in (getattr(spec, "acceptance", []) or [])]
    for text, req_id in targets:
        if not text:
            continue
        for category, terms in (profile.get("blocked_features") or {}).items():
            for term in terms:
                if any(not _negated_at(text, match.start(), category)
                       for match in _term_pattern(term).finditer(text)):
                    key = (category, term, text)
                    if key in seen:
                        continue
                    seen.add(key)
                    found.append({
                        "req_id": req_id,
                        "text": text[:240],
                        "category": category,
                        "term": term,
                    })
    return found
