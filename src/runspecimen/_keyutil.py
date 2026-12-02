"""Shared key utility functions for signing and pubkey modules.

This internal module provides common key directory handling used by both
the HMAC signing module (stdlib-only) and the Ed25519 pubkey module
(optional PyNaCl dependency). By centralizing these functions, we avoid
code duplication and ensure consistent security checks across both paths.
"""

from __future__ import annotations

from pathlib import Path

from runspecimen.errors import SigningError


def keys_dir(workspace: Path) -> Path:
    """Return the keys directory for a workspace."""
    return workspace / ".runspecimen" / "keys"


def _validate_keys_dir_security(workspace: Path) -> Path:
    """Validate the keys directory is secure (not symlinked).

    SECURITY: Symlinked control-plane directories are ALWAYS rejected,
    even when the target is inside the workspace. Symlinks create unexpected
    aliasing and TOCTOU hazards in security-critical paths.

    Returns the resolved keys directory path.
    Raises SigningError if security checks fail.
    """
    workspace = workspace.resolve()
    control_plane = workspace / ".runspecimen"
    kdir = control_plane / "keys"

    # SECURITY: Reject ANY symlinked .runspecimen directory
    if control_plane.exists() and control_plane.is_symlink():
        resolved = control_plane.resolve()
        raise SigningError(
            f".runspecimen must not be a symlink: {control_plane} -> {resolved}"
        )

    # SECURITY: Reject ANY symlinked keys directory
    if kdir.exists() and kdir.is_symlink():
        resolved = kdir.resolve()
        raise SigningError(
            f"keys directory must not be a symlink: {kdir} -> {resolved}"
        )

    return kdir
