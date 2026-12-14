"""Verify README matches PRODUCT_PLAN language and links threat model."""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "README.md"
PRODUCT_PLAN = ROOT / "docs" / "PRODUCT_PLAN.md"
THREAT_MODEL = ROOT / "docs" / "THREAT_MODEL.md"


class ReadmeNarrativeTests(unittest.TestCase):
    """Verify README matches PRODUCT_PLAN language and is host-bound."""

    def test_readme_has_host_bound_tagline(self) -> None:
        text = README.read_text(encoding="utf-8")
        self.assertIn("This workspace", text)
        self.assertIn("This lease", text)
        self.assertIn("This certificate", text)

    def test_readme_matches_product_plan_promise(self) -> None:
        readme = README.read_text(encoding="utf-8").lower()
        plan = PRODUCT_PLAN.read_text(encoding="utf-8").lower()
        for phrase in [
            "human-approved",
            "bounded step",
            "approved provenance",
            "receipt",
            "checked independently",
        ]:
            self.assertIn(phrase, plan, f"PRODUCT_PLAN should contain: {phrase}")
            self.assertIn(phrase, readme, f"README should echo PRODUCT_PLAN phrase: {phrase}")

    def test_readme_links_threat_model_prominently(self) -> None:
        text = README.read_text(encoding="utf-8")
        lines = text.split("\n")
        threat_link_line = None
        for i, line in enumerate(lines):
            if "threat" in line.lower() and "model" in line.lower() and "docs/THREAT_MODEL.md" in line:
                threat_link_line = i
                break
        self.assertIsNotNone(threat_link_line, "README should link THREAT_MODEL.md")
        self.assertLess(threat_link_line, 20, "Threat model link should appear in first 20 lines")

    def test_readme_does_not_promise_scheduler_or_remote(self) -> None:
        text = README.read_text(encoding="utf-8").lower()
        for feature in ["job scheduler", "remote exec", "cron", "watchers", "fan-out", "parallel worker"]:
            if feature in text:
                idx = text.index(feature)
                context = text[max(0, idx - 80):min(len(text), idx + 80)]
                negated = "not" in context or "non-goal" in context or "explicitly postponed" in context or "no " in context
                self.assertTrue(
                    negated,
                    f"README mentions '{feature}' without clear negation. Context: ...{context}...",
                )

    def test_readme_states_not_os_sandbox_prominently(self) -> None:
        text = README.read_text(encoding="utf-8")
        lines = text.split("\n")
        not_sandbox_line = None
        for i, line in enumerate(lines):
            if "not" in line.lower() and "os sandbox" in line.lower():
                not_sandbox_line = i
                break
        self.assertIsNotNone(not_sandbox_line, "README should state it is not an OS sandbox")
        self.assertLess(not_sandbox_line, 20, "Not-an-OS-sandbox statement should appear early")

    def test_readme_does_not_overclaim_security(self) -> None:
        text = README.read_text(encoding="utf-8").lower()
        overclaims = [
            "absolute security",
            "fully secure",
            "completely safe",
            "impenetrable",
            "unbreakable",
            "proven safe",
        ]
        for claim in overclaims:
            self.assertNotIn(claim, text, f"README should not overclaim: {claim}")

    def test_showcase_section_is_host_bound(self) -> None:
        text = README.read_text(encoding="utf-8")
        self.assertIn("host-specific", text.lower())
        self.assertIn("this machine", text.lower())

    def test_readme_has_quickstart_reference(self) -> None:
        text = README.read_text(encoding="utf-8").lower()
        self.assertTrue(
            "quickstart" in text or "quick start" in text,
            "README should reference quick start path",
        )


class NonGoalsConsistencyTests(unittest.TestCase):
    """Verify README non-goals match PRODUCT_PLAN."""

    def test_non_goals_section_exists(self) -> None:
        text = README.read_text(encoding="utf-8")
        self.assertIn("## Non-goals", text)

    def test_non_goals_match_product_plan(self) -> None:
        readme = README.read_text(encoding="utf-8").lower()
        plan = PRODUCT_PLAN.read_text(encoding="utf-8").lower()
        postponed_in_plan = [
            "generic agent observability",
            "shell firewall",
            "job scheduler",
            "remote execution",
        ]
        for item in postponed_in_plan:
            if item in plan:
                self.assertTrue(
                    any(term in readme for term in item.split()),
                    f"README should mention postponed item: {item}",
                )


if __name__ == "__main__":
    unittest.main()
