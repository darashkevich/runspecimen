"""Platform capability gates for the phased Windows engine port.

Phase 1 makes import and pure-logic paths work on Windows. Process
supervision, AF_UNIX holder sockets, and POSIX mode/ACL checks remain
POSIX-only until later phases; call sites must raise at use time with a
clear message instead of failing at import.
"""

from __future__ import annotations

import sys

_WINDOWS = sys.platform == "win32"

WINDOWS_UNSUPPORTED_SUFFIX = "not yet supported on Windows"


def is_windows() -> bool:
    return _WINDOWS


def require_posix(feature: str) -> None:
    """Raise at use time when *feature* has no Windows implementation yet."""
    if _WINDOWS:
        raise RuntimeError(f"{feature} is {WINDOWS_UNSUPPORTED_SUFFIX}")
