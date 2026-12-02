from __future__ import annotations

import unittest
from typing import Any

import pytest
from test_verification_surface import (
    JOURNEY,
    LeverSelftestCase,
    SurfaceRepoTestCase,
    feature_doc,
    surface_repo_config,
)

from guardrails.commands.surface import journeys
from guardrails.host.process import run_attached

pytestmark = pytest.mark.seam


class JourneyTests(SurfaceRepoTestCase):
    def setUp(self) -> None:
        super().setUp()
        run_attached(["git", "init", "-q", str(self.repo)], check=True, timeout=60)

    def check(self, repo_config: dict[str, Any] | None = None) -> list[Any]:
        return journeys.run(self.repo, repo_config or surface_repo_config(), [])

    def test_mapped_journey_calling_the_lever_passes(self) -> None:
        assert journeys.run(self.repo, surface_repo_config(), []) == []

    def test_journey_not_calling_the_lever_is_reported(self) -> None:
        self.write(JOURNEY, "def test_checkout(client):\n    client.post('/pay')\n")
        findings = self.check()
        assert [finding.path for finding in findings] == [JOURNEY]
        assert "does not call the lever" in findings[0].message

    def test_configured_lever_reference_replaces_the_defaults(self) -> None:
        self.write(JOURNEY, "def test_checkout(drive):\n    run_lever('checkout')\n")
        repo_config = surface_repo_config()
        repo_config["checkers"] = {"journeys": {"lever_references": ["run_lever("]}}
        assert self.check(repo_config) == []

    def test_unmapped_journey_is_reported(self) -> None:
        second = "tests/journeys/test_refund_journey.py"
        self.write(second, "def test_refund():\n    run('scripts/lever')\n")
        findings = self.check()
        assert [finding.path for finding in findings] == [second]
        assert "not linked" in findings[0].message

    def test_misnamed_test_in_journey_directory_is_reported(self) -> None:
        self.write("tests/journeys/test_refund.py", "def test_refund():\n    pass\n")
        self.write("tests/journeys/conftest_data.json", "{}")
        findings = self.check()
        assert [finding.path for finding in findings] == [
            "tests/journeys/test_refund.py"
        ]
        assert "does not match" in findings[0].message


class LeverSelftestTests(LeverSelftestCase):
    def test_well_behaved_lever_passes(self) -> None:
        assert self.selftest("good") == []

    def test_doctor_failure_without_marker_is_reported(self) -> None:
        assert "did not print the doctor marker" in self.messages(
            self.selftest("no-marker")
        )

    def test_doctor_passing_in_a_broken_environment_is_reported(self) -> None:
        findings = self.selftest("blind")
        assert "doctor passed in a broken environment" in self.messages(findings)

    def test_child_left_in_the_process_group_is_reported(self) -> None:
        messages = self.messages(self.selftest("leak", settle_s=0.05))
        assert "healthy run left processes behind" in messages
        assert "broken-environment run left processes behind" in messages

    def test_child_escaping_into_a_new_session_is_reported(self) -> None:
        messages = self.messages(self.selftest("escape", settle_s=0.05))
        assert "left processes behind: pid" in messages

    def test_missing_evidence_directory_is_reported(self) -> None:
        findings = self.selftest("no-evidence")
        assert "did not leave the evidence directory" in self.messages(findings)

    def test_failure_env_replaces_the_unusable_data_directory(self) -> None:
        findings = self.selftest(
            "good", failure_env={"OMP_FAKE_DEPENDENCY": "unreachable"}
        )
        assert "doctor passed in a broken environment" in self.messages(findings)


class CommitDiffScopeTests(SurfaceRepoTestCase):
    """A cross-file finding outside the diff is reported only when the change introduced it."""

    def setUp(self) -> None:
        super().setUp()
        run_attached(["git", "init", "-q", str(self.repo)], check=True, timeout=60)

    def git(self, *args: str) -> None:
        run_attached(
            [
                "git",
                "-C",
                str(self.repo),
                "-c",
                "user.name=t",
                "-c",
                "user.email=t@example.invalid",
                *args,
            ],
            check=True,
            timeout=60,
        )

    def check(self, *argv: str) -> set[tuple[str, str]]:
        from guardrails.commands.check import whole_repo

        repo_config = {
            **surface_repo_config(),
            "checkers": {"check": {"run": ["surface-lint"]}},
        }
        found = whole_repo.run(self.repo, repo_config, list(argv))
        return {
            (f.rule_id, f.path) for f in found if f.rule_id == "SURFACE.feature-map"
        }

    def test_a_link_the_change_breaks_is_reported_on_the_untouched_map_and_old_breaks_are_not(
        self,
    ) -> None:
        self.write(
            "docs/features/legacy.md",
            feature_doc("Legacy").replace("cart.md", "gone.md"),
        )
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "base")
        self.git("rm", "-q", "docs/features/cart.md")
        staged = self.check()
        assert ("SURFACE.feature-map", "docs/features/checkout.md") in staged
        assert ("SURFACE.feature-map", "docs/features/legacy.md") not in staged
        assert ("SURFACE.feature-map", "docs/features/legacy.md") in self.check("--all")


if __name__ == "__main__":
    unittest.main()
