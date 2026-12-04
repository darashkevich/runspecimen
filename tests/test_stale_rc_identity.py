"""Fail closed when stale 0.2.0 RC identity strings drift outside the allowlist.

Stable cut trees must not leave live identity surfaces on ``0.2.0rc*`` /
``0.2.0-rc.*``. Historical changelog, advisory, Homebrew pin, and published
history docs may still name those cuts.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Matches python-style, plugin-style, and bare rc10–rc19 tokens.
STALE_RC_RE = re.compile(
    r"0\.2\.0(?:-rc\.|rc)\d+|(?<![A-Za-z0-9._-])rc1[0-9](?![A-Za-z0-9._-])"
)

# Path prefixes relative to repo root. Keep this explicit and reviewable.
ALLOWLIST_PREFIXES: tuple[str, ...] = (
    # Changelog + advisory / published identity history
    "CHANGELOG.md",
    "SECURITY.md",
    "docs/RELEASE_IDENTITY.md",
    "docs/HUMAN-ACCEPTANCE.md",
    "docs/ADR-005-evidence-expansion.md",
    "docs/ABOUT.md",
    "docs/FAQ.md",
    "docs/USER_GUIDE.md",
    "docs/THREAT_MODEL.md",
    "docs/SCHEMA_COMPATIBILITY.md",
    "docs/INTEGRATIONS.md",
    "docs/NEXT_CHANGES.md",
    "docs/NATIVE_FEATURE_COVERAGE.md",
    "docs/MARKET_AND_DISTRIBUTION.md",
    "docs/MACOS_APPSTORE_SUBMISSION.md",
    "docs/SUBMISSION.md",
    "docs/RELEASE_CHECKLIST.md",
    "docs/CANDIDATE_MANIFEST.md",
    "docs/BRANCH_HYGIENE.md",
    "docs/CHANNEL_MATRIX.md",
    "docs/CHATGPT_TANDEM.md",
    "docs/HUMAN_DEVICE_KIT.md",
    "docs/PRODUCT_PLAN.md",
    "docs/QAFIX30-DISPOSITION.md",
    "docs/QAFIX31-DISPOSITION.md",
    "docs/QAFIX32-DISPOSITION.md",
    "docs/QA_REMEDIATION_2026-10-18.md",
    "docs/QUALIFICATION_CHECKLIST.md",
    "docs/READINESS_LEDGER.md",
    "docs/RELEASE_CANDIDATE_REPORT.md",
    "docs/RELEASE_SCOPE_2026-09-27.md",
    "docs/SCOPE_MATRIX.md",
    "docs/ROADMAP_PHASED.md",
    "docs/architecture/",
    "docs/ux/",
    "docs/QA2_CI_CENSUS_2026-10-27.md",
    "README.md",
    # Homebrew formula still pins last published sdist until post-publish bump
    "packaging/homebrew/",
    # Frozen packs / ASC evidence / screenshot provenance
    "artifacts/",
    "apps/macos/asc-kit/evidence/",
    "apps/macos/asc-kit/screenshots/",
    "apps/macos/asc-kit/STATUS.md",
    "apps/macos/asc-kit/README.md",
    "apps/macos/APP_STORE.md",
    "apps/macos/RELEASE_CHECKLIST.md",
    "apps/macos/README.md",
    # Parser / gate fixtures that intentionally cite older RCs
    "apps/macos/Scripts/smoke_macos.sh",
    "apps/macos/Sources/RunSpecimenCore/CLIVersionGate.swift",
    "apps/macos/Tests/",
    # Tests that assert historical / advisory pins
    "tests/test_published_020_docs.py",
    "tests/test_candidate_engine_identity.py",
    "tests/test_macos_appstore_readiness.py",
    "tests/test_rc15_qafix_docs.py",
    "tests/test_qafix",
    "tests/test_verify_release_assets.py",
    "tests/test_release_archive_reproducibility.py",
    "tests/test_pretty_mode_evidence.py",
    "tests/test_production_boundary.py",
    "tests/test_phases.py",
    "tests/test_ed25519.py",
    "tests/test_attest.py",
    "tests/test_stale_rc_identity.py",
    # Scripts that document published RC ranges / prior pins
    "scripts/release_check.py",
    "scripts/verify_installed_wheel.py",
    ".github/workflows/publish-pypi.yml",
    # Third-party host version (DeepSeek Harness), not RunSpecimen identity
    "plugins/runspecimen/dsh/README.md",
)

SKIP_DIR_NAMES = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    "node_modules",
    ".tox",
    "dist",
    "build",
    ".eggs",
}

TEXT_SUFFIXES = {
    ".md",
    ".py",
    ".sh",
    ".swift",
    ".toml",
    ".yml",
    ".yaml",
    ".json",
    ".txt",
    ".kts",
    ".gradle",
    ".xml",
    ".plist",
    ".rb",
    ".rs",
    ".c",
    ".h",
    ".cpp",
    ".ts",
    ".js",
    ".css",
    ".html",
    ".svg",
    ".csv",
    ".ini",
    ".cfg",
    ".in",
    ".toml",
}


def _is_allowlisted(rel: str) -> bool:
    for prefix in ALLOWLIST_PREFIXES:
        if rel == prefix.rstrip("/") or rel.startswith(prefix):
            return True
    return False


def _iter_text_files(root: Path):
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if any(part in SKIP_DIR_NAMES for part in path.parts):
            continue
        if path.suffix.lower() not in TEXT_SUFFIXES and path.name not in {
            "Dockerfile",
            "Makefile",
            "Gemfile",
            "LICENSE",
        }:
            continue
        yield path


class StaleRcIdentityTests(unittest.TestCase):
    def test_no_stale_rc_identity_outside_allowlist(self) -> None:
        offenders: list[str] = []
        for path in _iter_text_files(ROOT):
            rel = path.relative_to(ROOT).as_posix()
            if _is_allowlisted(rel):
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            for match in STALE_RC_RE.finditer(text):
                line_no = text.count("\n", 0, match.start()) + 1
                offenders.append(f"{rel}:{line_no}: {match.group(0)}")
                if len(offenders) >= 40:
                    break
            if len(offenders) >= 40:
                break

        self.assertEqual(
            offenders,
            [],
            "stale 0.2.0 RC identity strings outside allowlist:\n"
            + "\n".join(offenders),
        )

    def test_allowlist_covers_homebrew_changelog_and_advisory_history(self) -> None:
        required = (
            "CHANGELOG.md",
            "SECURITY.md",
            "docs/RELEASE_IDENTITY.md",
            "packaging/homebrew/",
        )
        for prefix in required:
            self.assertTrue(
                any(
                    prefix == item or item.startswith(prefix)
                    for item in ALLOWLIST_PREFIXES
                ),
                f"allowlist missing required prefix {prefix!r}",
            )


if __name__ == "__main__":
    unittest.main()
