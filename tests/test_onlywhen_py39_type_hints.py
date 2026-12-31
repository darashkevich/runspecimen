"""Regression: OnlyWhen annotations must resolve under typing.get_type_hints on 3.9.

PEP 604 ``X | Y`` unions break ``typing.get_type_hints`` on CPython 3.9 even when
modules use ``from __future__ import annotations``. Keep ``Optional`` / ``Union``
(or other 3.9-evaluable forms) on public and private callables / classes in every
``onlywhen_*.py`` module so runtime hint consumers stay fail-closed-safe.
"""

from __future__ import annotations

import importlib
import inspect
import pkgutil
import sys
import typing
import unittest

from tests.helpers import SRC

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import runspecimen  # noqa: E402

_EXPECTED_ONLYWHEN_MODULES = frozenset(
    {
        "runspecimen.onlywhen_csv",
        "runspecimen.onlywhen_policy",
        "runspecimen.onlywhen_schemas",
        "runspecimen.onlywhen_snapshots",
    }
)


def _discover_onlywhen_modules() -> list[object]:
    """Import every ``runspecimen.onlywhen_*`` module (future modules auto-covered)."""
    modules: list[object] = []
    for modinfo in pkgutil.iter_modules(runspecimen.__path__, runspecimen.__name__ + "."):
        short = modinfo.name.rsplit(".", 1)[-1]
        if short.startswith("onlywhen_"):
            modules.append(importlib.import_module(modinfo.name))
    return sorted(modules, key=lambda m: m.__name__)


def _class_methods(cls: type, module_name: str) -> list[tuple[str, object]]:
    members: list[tuple[str, object]] = []
    for name, raw in vars(cls).items():
        if isinstance(raw, (staticmethod, classmethod)):
            fn = raw.__func__
        elif inspect.isfunction(raw):
            fn = raw
        else:
            continue
        if getattr(fn, "__module__", None) == module_name:
            members.append((f"{cls.__name__}.{name}", fn))
    return members


def _module_hint_targets(module: object) -> list[tuple[str, object]]:
    """Classes, their methods, and module-level functions defined in ``module``."""
    members: list[tuple[str, object]] = []
    module_name = module.__name__
    for name, obj in inspect.getmembers(module):
        if getattr(obj, "__module__", None) != module_name:
            continue
        if inspect.isclass(obj):
            members.append((name, obj))
            members.extend(_class_methods(obj, module_name))
        elif inspect.isfunction(obj):
            members.append((name, obj))
    return members


class OnlyWhenPy39TypeHintsTests(unittest.TestCase):
    def test_get_type_hints_resolves_all_onlywhen_members(self) -> None:
        modules = _discover_onlywhen_modules()
        discovered = {m.__name__ for m in modules}
        self.assertTrue(
            _EXPECTED_ONLYWHEN_MODULES.issubset(discovered),
            "expected OnlyWhen modules missing from discovery: "
            f"{sorted(_EXPECTED_ONLYWHEN_MODULES - discovered)}; "
            f"discovered={sorted(discovered)}",
        )

        failures: list[str] = []
        for module in modules:
            for name, obj in _module_hint_targets(module):
                try:
                    typing.get_type_hints(obj)
                except Exception as exc:  # noqa: BLE001 — collect all failures
                    failures.append(
                        f"{module.__name__}.{name}: {type(exc).__name__}: {exc}"
                    )
        self.assertEqual(
            failures,
            [],
            "typing.get_type_hints must succeed for every class/method/function in "
            "all runspecimen.onlywhen_* modules (PEP 604 unions break on "
            f"Python 3.9; running under {sys.version.split()[0]})",
        )


if __name__ == "__main__":
    unittest.main()
