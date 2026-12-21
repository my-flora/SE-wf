"""Local runnable Web product mode.

This package owns everything specific to the fixed "local-web" delivery
profile: profile data, the deterministic project scaffold, release gates and
release packaging.  The workflow engine itself continues to use only the
Python standard library.
"""
from .profiles import (
    DEFAULT_PROFILE,
    apply_profile_constraints,
    constraints_text,
    get_profile,
    list_profiles,
    normalize_profile_key,
    profile_context,
    profile_snapshot,
    spec_violations,
)

__all__ = [
    "DEFAULT_PROFILE",
    "apply_profile_constraints",
    "constraints_text",
    "get_profile",
    "list_profiles",
    "normalize_profile_key",
    "profile_context",
    "profile_snapshot",
    "spec_violations",
]
