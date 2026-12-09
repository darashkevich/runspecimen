"""Skip helpers for POSIX-only tests during the Windows engine port."""

from __future__ import annotations

import inspect
import sys
import unittest

POSIX_ONLY_REASON = "POSIX-only; not yet supported on Windows"

posix_only = unittest.skipIf(sys.platform == "win32", POSIX_ONLY_REASON)


def posix_only_reason(reason: str):
    """Skip on Windows with an explicit reason (per-test marker)."""
    return unittest.skipIf(sys.platform == "win32", reason)


def posix_only_module(reason: str = POSIX_ONLY_REASON) -> None:
    """Mark every TestCase in the calling module as skipped on Windows.

    Call once at module import time (after TestCase classes are defined)::

        from tests.platform_markers import posix_only_module
        posix_only_module("AF_UNIX holder")
    """
    if sys.platform != "win32":
        return
    frame = inspect.currentframe()
    if frame is None or frame.f_back is None:
        return
    module = inspect.getmodule(frame.f_back)
    if module is None:
        return
    for name, obj in list(vars(module).items()):
        if (
            isinstance(obj, type)
            and issubclass(obj, unittest.TestCase)
            and obj is not unittest.TestCase
        ):
            setattr(module, name, unittest.skip(reason)(obj))
