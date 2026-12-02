"""SURFACE.feature-map, SURFACE.journeys and SURFACE.lever-isolation of the guardrails engine."""

from __future__ import annotations

import shlex
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

import pytest
from test_agentrails_fixture import approval

from guardrails.commands.surface import feature_map, journeys, lever_selftest

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parents[1]

ENGINE = ROOT / "agent/extensions/agent-rails/engine"

FAKE_LEVER = ROOT / "tests/fixtures/surface/fake-lever"

LEVER = "scripts/lever"

DOCTOR_MARKER = "LEVER-DOCTOR-FAILED"


def surface_repo_config(**overrides: str) -> dict[str, Any]:
    values = {
        "lever_command": LEVER,
        "doctor_marker": DOCTOR_MARKER,
        "feature_map_path": "docs/features",
        "journey_file_pattern": "tests/journeys/test_*_journey.py",
        "data_dir_arg": "--data-dir",
        "evidence_dir_arg": "--evidence-dir",
    }
    values.update(overrides)
    return {
        "tests": {
            "verification_surface": values,
            "layout": {"test_file_patterns": ["test_*.py"]},
        }
    }


class LeverSelftestCase(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory(prefix="omp-lever-")
        self.addCleanup(scratch.cleanup)
        self.repo = Path(scratch.name)

    def selftest(self, mode: str, **settings: object) -> list[Any]:
        lever = shlex.join([sys.executable, str(FAKE_LEVER), "--mode", mode])
        repo_config = surface_repo_config(lever_command=lever)
        repo_config["checkers"] = {
            "lever_selftest": {"doctor_args": ["doctor"], **settings}
        }
        return lever_selftest.run(self.repo, repo_config, [])

    def messages(self, findings: list[Any]) -> str:
        assert all(f.rule_id == "SURFACE.lever-isolation" for f in findings)
        return " | ".join(finding.message for finding in findings)


class LeverSelftestTests(LeverSelftestCase):
    def test_incomplete_surface_is_reported(self) -> None:
        repo_config = surface_repo_config(doctor_marker="")
        findings = lever_selftest.run(self.repo, repo_config, [])
        assert "needs lever_command, doctor_marker" in self.messages(findings)


JOURNEY = "tests/journeys/test_checkout_journey.py"


def feature_doc(
    title: str = "Checkout", driving: str = f"Driving it with `{LEVER}`"
) -> str:
    return (
        f"# {title}\n\n"
        "## Sub-features\n\nPaying by card ends with an order number on screen.\n\n"
        "## How to get to it (user POV)\n\nOpen the basket and press Pay.\n\n"
        f"## {driving}\n\nRun [the checkout journey](../../{JOURNEY}).\n\n"
        "## Gotchas\n\nSee [sub-features](#sub-features) and [cart](cart.md#gotchas).\n"
    )


class SurfaceRepoTestCase(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory(prefix="omp-surface-")
        self.addCleanup(scratch.cleanup)
        self.repo = Path(scratch.name)
        self.write("docs/features/checkout.md", feature_doc())
        self.write("docs/features/cart.md", feature_doc("Cart"))
        self.write(
            JOURNEY, "def test_checkout(lever):\n    lever.run('scripts/lever')\n"
        )
        self.write("scripts/lever", "#!/bin/sh\n")

    def write(self, name: str, text: str) -> None:
        target = self.repo / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")


class FeatureMapTests(SurfaceRepoTestCase):
    def check(self, repo_config: dict[str, Any] | None = None) -> list[Any]:
        return feature_map.run(self.repo, repo_config or surface_repo_config(), [])

    def test_complete_map_passes(self) -> None:
        assert feature_map.run(self.repo, surface_repo_config(), []) == []

    def test_wrong_or_missing_h2_is_reported(self) -> None:
        self.write(
            "docs/features/cart.md", feature_doc("Cart", "Driving it with something")
        )
        findings = self.check()
        assert [finding.path for finding in findings] == ["docs/features/cart.md"]
        assert "expected exactly" in findings[0].message

    def test_extra_h2_is_reported(self) -> None:
        self.write(
            "docs/features/cart.md", feature_doc("Cart") + "\n## Notes\n\nMore.\n"
        )
        assert len(self.check()) == 1

    def test_headings_inside_code_fences_do_not_count(self) -> None:
        self.write(
            "docs/features/cart.md",
            feature_doc("Cart").replace(
                "## Gotchas\n",
                "## Gotchas\n\n```md\n## Not a heading\n# Nor this\n```\n",
            ),
        )
        assert self.check() == []

    def test_empty_section_is_reported(self) -> None:
        self.write(
            "docs/features/cart.md",
            feature_doc("Cart").replace("Open the basket and press Pay.", ""),
        )
        findings = self.check()
        assert len(findings) == 1
        assert "is empty" in findings[0].message

    def test_duplicate_feature_and_missing_h1_are_reported(self) -> None:
        self.write("docs/features/cart.md", feature_doc("Checkout"))
        self.write(
            "docs/features/payments.md", feature_doc().replace("# Checkout\n", "")
        )
        messages = " | ".join(finding.message for finding in self.check())
        assert "also documented in docs/features/cart.md" in messages
        assert "has 0 H1 headings" in messages

    def test_broken_links_and_anchors_are_reported(self) -> None:
        self.write(
            "docs/features/cart.md",
            feature_doc("Cart").replace("cart.md#gotchas", "missing.md")
            + "\nSee [checkout](checkout.md#no-such-heading) and [web](https://example.com).\n",
        )
        messages = sorted(finding.message for finding in self.check())
        assert len(messages) == 2
        assert "'checkout.md#no-such-heading' names a missing heading" in messages[0]
        assert "'missing.md' does not resolve" in messages[1]

    def test_index_files_are_link_checked_but_not_feature_documents(self) -> None:
        self.write("docs/features/README.md", "# Features\n\n- [Cart](cart.md)\n")
        repo_config = surface_repo_config()
        repo_config["checkers"] = {"feature_map": {"index_files": ["README.md"]}}
        assert self.check(repo_config) == []
        self.write("docs/features/README.md", "# Features\n\n- [Gone](gone.md)\n")
        assert len(self.check(repo_config)) == 1

    def test_missing_map_is_reported_and_exemption_disables_the_rule(self) -> None:
        findings = self.check(surface_repo_config(feature_map_path="docs/nowhere"))
        assert [finding.rule_id for finding in findings] == ["SURFACE.feature-map"]
        exempt = {"tests": {"verification_surface": {"none": True}}}
        assert self.check(exempt) == []


class ExemptJourneyTests(SurfaceRepoTestCase):
    def test_exempt_surface_has_no_journey_rules(self) -> None:
        self.write(JOURNEY, "def test_checkout():\n    pass\n")
        exempt = {
            "tests": {"verification_surface": {"none": True}},
            "approvals": [
                approval("exemption", "verification_surface", "library (ADR-4)")
            ],
        }
        assert journeys.run(self.repo, exempt, []) == []


if __name__ == "__main__":
    unittest.main()
