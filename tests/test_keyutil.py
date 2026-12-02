"""Tests for the shared _keyutil module (P2-01 deduplication)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from runspecimen._keyutil import keys_dir, _validate_keys_dir_security
from runspecimen.errors import SigningError


class TestKeyutilSharedModule(unittest.TestCase):
    """Tests for the shared key utility functions.

    This module was created to deduplicate keys_dir() and
    _validate_keys_dir_security() across signing.py and pubkey.py (P2-01).
    """

    def test_keys_dir_returns_correct_path(self):
        """keys_dir should return .runspecimen/keys under the workspace."""
        with tempfile.TemporaryDirectory() as ws:
            workspace = Path(ws)
            expected = workspace / ".runspecimen" / "keys"
            self.assertEqual(keys_dir(workspace), expected)

    def test_validate_keys_dir_security_accepts_normal_dirs(self):
        """Normal directories should pass security validation.

        Compare via filesystem identity / resolved paths so macOS TMPDIR
        aliases (/var vs /private/var) do not fail Path equality after the
        production helper resolves the workspace.
        """
        with tempfile.TemporaryDirectory() as ws:
            workspace = Path(ws)
            expected = workspace / ".runspecimen" / "keys"
            expected.mkdir(parents=True)
            result = _validate_keys_dir_security(workspace)
            self.assertTrue(
                result.samefile(expected),
                f"{result!s} is not the same directory as {expected!s}",
            )
            self.assertEqual(result, expected.resolve())

    def test_validate_keys_dir_security_rejects_symlinked_control_plane(self):
        """Symlinked .runspecimen should be rejected."""
        with tempfile.TemporaryDirectory() as ws:
            workspace = Path(ws)
            outside = Path(tempfile.mkdtemp())
            try:
                (workspace / ".runspecimen").symlink_to(outside)
                with self.assertRaises(SigningError) as ctx:
                    _validate_keys_dir_security(workspace)
                self.assertIn("symlink", str(ctx.exception).lower())
            finally:
                import shutil
                shutil.rmtree(outside)

    def test_validate_keys_dir_security_rejects_symlinked_keys_dir(self):
        """Symlinked keys directory should be rejected."""
        with tempfile.TemporaryDirectory() as ws:
            workspace = Path(ws)
            outside = Path(tempfile.mkdtemp())
            try:
                (workspace / ".runspecimen").mkdir()
                (workspace / ".runspecimen" / "keys").symlink_to(outside)
                with self.assertRaises(SigningError) as ctx:
                    _validate_keys_dir_security(workspace)
                self.assertIn("symlink", str(ctx.exception).lower())
            finally:
                import shutil
                shutil.rmtree(outside)

    def test_signing_imports_from_keyutil(self):
        """signing.py should import from _keyutil, not define its own."""
        from runspecimen import signing
        from runspecimen import _keyutil

        # Verify that signing.keys_dir is the same function as _keyutil.keys_dir
        self.assertIs(signing.keys_dir, _keyutil.keys_dir)
        self.assertIs(signing._validate_keys_dir_security, _keyutil._validate_keys_dir_security)

    def test_pubkey_imports_from_keyutil(self):
        """pubkey.py should import from _keyutil, not define its own."""
        from runspecimen import pubkey
        from runspecimen import _keyutil

        # Verify that pubkey.keys_dir is the same function as _keyutil.keys_dir
        self.assertIs(pubkey.keys_dir, _keyutil.keys_dir)
        self.assertIs(pubkey._validate_keys_dir_security, _keyutil._validate_keys_dir_security)


if __name__ == "__main__":
    unittest.main()
