"""Tests for P2-05: CLI expansion output consistency.

Verifies that expansion commands use the same _emit infrastructure as
the main CLI (emit_result from present.py), supporting --pretty and --color.
"""

from __future__ import annotations

import argparse
import io
import sys
import unittest
from unittest.mock import patch

from runspecimen.cli_expansion import _emit, _want_pretty, _color_mode, _cli_context


class TestExpansionOutputHelpers(unittest.TestCase):
    """Tests for the CLI expansion output helper functions."""

    def test_want_pretty_default_false(self):
        """_want_pretty should default to False when not set."""
        args = argparse.Namespace()
        self.assertFalse(_want_pretty(args))

    def test_want_pretty_reads_flag(self):
        """_want_pretty should return the pretty flag value."""
        args = argparse.Namespace(pretty=True)
        self.assertTrue(_want_pretty(args))

        args = argparse.Namespace(pretty=False)
        self.assertFalse(_want_pretty(args))

    def test_color_mode_default_auto(self):
        """_color_mode should default to 'auto' when not set."""
        args = argparse.Namespace()
        self.assertEqual(_color_mode(args), "auto")

    def test_color_mode_reads_flag(self):
        """_color_mode should return the color flag value."""
        args = argparse.Namespace(color="always")
        self.assertEqual(_color_mode(args), "always")

        args = argparse.Namespace(color="never")
        self.assertEqual(_color_mode(args), "never")

    def test_color_mode_handles_none(self):
        """_color_mode should return 'auto' for None."""
        args = argparse.Namespace(color=None)
        self.assertEqual(_color_mode(args), "auto")

    def test_cli_context_includes_command(self):
        """_cli_context should include the command."""
        args = argparse.Namespace(command="decisions")
        ctx = _cli_context(args)
        self.assertEqual(ctx["command"], "decisions")

    def test_cli_context_includes_workspace(self):
        """_cli_context should include workspace when present."""
        args = argparse.Namespace(command="decisions", workspace="/tmp/test")
        ctx = _cli_context(args)
        self.assertEqual(ctx["workspace"], "/tmp/test")

    def test_cli_context_omits_missing_workspace(self):
        """_cli_context should omit workspace when not present."""
        args = argparse.Namespace(command="decisions")
        ctx = _cli_context(args)
        self.assertNotIn("workspace", ctx)


class TestExpansionEmit(unittest.TestCase):
    """Tests for the _emit function."""

    def test_emit_outputs_json_by_default(self):
        """_emit should output JSON by default (not pretty)."""
        args = argparse.Namespace(command="decisions")
        captured = io.StringIO()

        with patch("sys.stdout", captured):
            _emit({"ok": True, "data": "test"}, args, kind="decisions")

        output = captured.getvalue()
        # Should be JSON (contains curly braces)
        self.assertIn("{", output)
        self.assertIn("ok", output)

    def test_emit_respects_pretty_flag(self):
        """_emit should use pretty formatting when flag is set."""
        args = argparse.Namespace(command="decisions", pretty=True, color="never")
        captured = io.StringIO()

        with patch("sys.stdout", captured):
            _emit({"ok": True, "data": "test"}, args, kind="decisions")

        output = captured.getvalue()
        # Pretty output includes "Result" header from generic formatter
        self.assertIn("Result", output)

    def test_emit_uses_emit_result_from_present(self):
        """_emit should use the same emit_result function as the main CLI."""
        from runspecimen.present import emit_result as present_emit_result
        from runspecimen.cli_expansion import emit_result as expansion_emit_result

        # Verify they're the same function
        self.assertIs(expansion_emit_result, present_emit_result)


if __name__ == "__main__":
    unittest.main()

from tests.platform_markers import posix_only_module
posix_only_module('CLI lifecycle')
