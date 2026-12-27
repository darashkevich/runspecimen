"""Regression: OnlyWhen annotations must resolve under typing.get_type_hints on 3.9.

PEP 604 ``X | Y`` unions break ``typing.get_type_hints`` on CPython 3.9 even when
modules use ``from __future__ import annotations``. Keep ``Optional`` / ``Union``
(or other 3.9-evaluable forms) on public and private callables / classes in the
snapshot and policy modules so runtime hint consumers stay fail-closed-safe.
"""

from __future__ import annotations

import inspect
import sys
import typing
import unittest

from tests.helpers import SRC

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import runspecimen.onlywhen_policy as onlywhen_policy  # noqa: E402
import runspecimen.onlywhen_snapshots as onlywhen_snapshots  # noqa: E402


def _module_classes_and_functions(module: object) -> list[tuple[str, object]]:
    members: list[tuple[str, object]] = []
    for name, obj in inspect.getmembers(module):
        if inspect.isclass(obj) and getattr(obj, "__module__", None) == module.__name__:
            members.append((name, obj))
        elif inspect.isfunction(obj) and getattr(obj, "__module__", None) == module.__name__:
            members.append((name, obj))
    return members


class OnlyWhenPy39TypeHintsTests(unittest.TestCase):
    def test_get_type_hints_resolves_snapshots_and_policy_members(self) -> None:
        failures: list[str] = []
        for module in (onlywhen_snapshots, onlywhen_policy):
            for name, obj in _module_classes_and_functions(module):
                try:
                    typing.get_type_hints(obj)
                except Exception as exc:  # noqa: BLE001 — collect all failures
                    failures.append(f"{module.__name__}.{name}: {type(exc).__name__}: {exc}")
        self.assertEqual(
            failures,
            [],
            "typing.get_type_hints must succeed for every class/function in "
            "onlywhen_snapshots and onlywhen_policy (PEP 604 unions break on "
            f"Python 3.9; running under {sys.version.split()[0]})",
        )


if __name__ == "__main__":
    unittest.main()
