"""Current-facing docs must name 0.2.0 and the signal advisory."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class Published020DocsTests(unittest.TestCase):
    def test_readme_install_pins_020(self) -> None:
        text = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("pip install runspecimen==0.2.0", text)
        self.assertIn("https://pypi.org/project/runspecimen/0.2.0/", text)
        self.assertIn("v0.2.0-rc.17", text)  # Previous release reference stays
        self.assertIn("https://github.com/darashkevich/runspecimen/releases/tag/v0.2.0", text)
        self.assertIn("tap and in-tree formula pin the published PyPI `0.2.0` sdist", text)
        self.assertNotIn("not published until the stable cut is released", text)

    def test_faq_names_advisory_and_residuals(self) -> None:
        text = (ROOT / "docs/FAQ.md").read_text(encoding="utf-8")
        self.assertIn("**0.2.0**", text)
        self.assertIn("plugin **0.2.0**", text)
        self.assertIn("Plugin version: `0.2.0`", text)
        self.assertIn("GHSA-8357-m9wf-gjh9", text)
        self.assertIn("pip install --upgrade runspecimen==0.2.0", text)
        self.assertIn("setsid()", text)
        self.assertIn("SIGKILL of both the supervisor and the bind watchdog", text)
        self.assertIn("unwritable state directory", text)
        self.assertIn('schema_version": 2', text)

    def test_candidate_manifest_020_preparation(self) -> None:
        text = (ROOT / "docs/CANDIDATE_MANIFEST.md").read_text(encoding="utf-8")
        self.assertIn("| Engine / package | prepared `0.2.0` |", text)
        self.assertIn("| Plugin | prepared `0.2.0` |", text)
        # Historical rc16 digests still present for reference
        self.assertIn("59044b56fbe3fa798a5ebb8ead3f0460141c96c98e8d0861aafd4a83ede8e9cc", text)
        self.assertIn("83625441d316816107087870525a88d20cd42b61c69e7e398ce95cdcc3fe31d4", text)
        self.assertIn("1d5961b9c70b18efacb7ebf6babcdb6a51825f2a786d559b8a980677cc67c2bd", text)

    def test_next_changes_names_020_preparation(self) -> None:
        text = (ROOT / "docs/NEXT_CHANGES.md").read_text(encoding="utf-8")
        self.assertIn("0.2.0", text)

    def test_changelog_and_security_record_the_cut(self) -> None:
        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        security = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
        self.assertIn("## 0.2.0 - 2026-12-07", changelog)
        self.assertIn("## 0.2.0rc17 - 2026-12-02", changelog)
        self.assertIn("classical-only verify of a hybrid", changelog.lower())
        self.assertIn("docs/ATTEST.md", changelog)
        self.assertIn("The DeepSeek Harness integration is not in the PyPI wheel.", changelog)
        self.assertIn("GHSA-8357-m9wf-gjh9", security)
        self.assertIn(">=0.2.0rc3,<0.2.0rc16", security)

    def test_release_checklist_020_preparation(self) -> None:
        text = (ROOT / "docs/RELEASE_CHECKLIST.md").read_text(encoding="utf-8")
        self.assertIn("Prepared engine identity is **`0.2.0`**", text)
        self.assertIn("This tree's engine is **`0.2.0`**", text)
        self.assertIn("published 2026-12-07", text)
        self.assertIn("post-publish", text)
        self.assertIn("checksum bump", text)
        self.assertNotIn("pending publish", text)

    def test_attest_doc_exists(self) -> None:
        text = (ROOT / "docs/ATTEST.md").read_text(encoding="utf-8")
        self.assertIn("runspecimen attest", text)
        self.assertIn("self-description", text)
        self.assertIn("audit-pack", text)
        self.assertIn("in-toto", text)

    def test_website_is_declared_out_of_repo(self) -> None:
        identity = (ROOT / "docs/RELEASE_IDENTITY.md").read_text(encoding="utf-8")
        submission = (ROOT / "docs/SUBMISSION.md").read_text(encoding="utf-8")
        self.assertIn("darashkevich/darashkevich.com", identity)
        self.assertIn("sites/runspecimen/", identity)
        self.assertIn("not this repo", identity)
        self.assertIn("sites/runspecimen/", submission)
        self.assertFalse((ROOT / "site").exists())
        self.assertFalse((ROOT / "website").exists())

    def test_human_acceptance_is_historical_published_rc15(self) -> None:
        text = (ROOT / "docs/HUMAN-ACCEPTANCE.md").read_text(encoding="utf-8")
        lead = "\n".join(text.splitlines()[:20])
        self.assertIn("# Human acceptance — historical 0.2.0rc15", lead)
        self.assertIn("This is a **historical** qafix32 sheet.", lead)
        self.assertIn("The current engine is", lead)
        self.assertIn("**`0.2.0`**", lead)
        self.assertIn("published rc15 bytes", lead)
        self.assertIn(
            "d9d0c9dfc978beb29ac34901d788e647812d3f663c703281da35d2172ac4f048",
            lead,
        )
        self.assertIn(
            "7abe59f54e974140e305f3b31f24767ca078eaafe0b606c26f606cb1ece9e63b",
            lead,
        )
        self.assertIn(
            "ea38d5bc345eb8b2993611b50cfc943b97d55138a83205241fad6dd4bb3e9dcb",
            lead,
        )
        self.assertNotIn("never published", text)
        self.assertNotIn("unpublished 0.2.0rc15", text)
        self.assertIn("They are\nnot unpublished.", lead)

    def test_homebrew_formula_pins_published_020_sdist(self) -> None:
        text = (ROOT / "packaging/homebrew/runspecimen.rb").read_text(encoding="utf-8")
        self.assertIn("runspecimen-0.2.0.tar.gz", text)
        self.assertIn("5d43b550a94cccb4b6d27e8551ceaad3adccf0a592c2f7ac34eeae9b30fafa15", text)
        self.assertIn('assert_match "0.2.0"', text)
        self.assertNotIn("rc17", text)

    def test_release_identity_records_020_checksums(self) -> None:
        text = (ROOT / "docs/RELEASE_IDENTITY.md").read_text(encoding="utf-8")
        for digest in (
            "d4a14e0e6e79430929818a02d6b0bcedb55a49318ddc24934f4fe1c10a7bb353",
            "5d43b550a94cccb4b6d27e8551ceaad3adccf0a592c2f7ac34eeae9b30fafa15",
            "9cef7d0c2de75d013d29c0a79babbd15b6543f69cb3c059bb08b8ba717233e10",
        ):
            self.assertIn(digest, text)

from tests.platform_markers import posix_only_module
posix_only_module('docs packaging')
