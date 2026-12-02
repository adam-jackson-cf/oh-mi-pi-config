from __future__ import annotations

import contextlib
import io
import re
import unittest

import pytest
from test_test_evidence import (
    REVISION,
    RepoTestCase,
    repo_config,
)

from guardrails.commands.test_evidence import budgets
from guardrails.host.process import run_attached, run_text

pytestmark = pytest.mark.seam


class MachineProbeTests(unittest.TestCase):
    def test_the_local_probe_identifies_this_machine(self) -> None:
        machine = budgets.probe_machine("python 3.12.4")
        assert re.search(r"^m-[0-9a-f]{12}$", machine.id)
        assert machine.id == budgets.probe_machine("python 3.12.4").id


class BudgetCommandTests(RepoTestCase):
    def test_without_git_or_revision_the_report_cannot_be_fresh(self) -> None:
        report = self.copy_fixture("pytest-clean.xml")
        findings = budgets.run(self.repo, repo_config(), ["--junit", report])
        assert "cannot be determined" in findings[0].message

    def test_the_revision_defaults_to_the_repository_head(self) -> None:
        git = ["git", "-C", str(self.repo)]
        run_attached([*git, "init", "-q"], check=True, timeout=30)
        run_attached(
            [
                *git,
                "-c",
                "user.name=t",
                "-c",
                "user.email=t@example.invalid",
                "commit",
                "-q",
                "--allow-empty",
                "-m",
                "x",
            ],
            check=True,
            timeout=30,
        )
        head = run_text(
            [*git, "rev-parse", "HEAD"], check=True, timeout=30
        ).stdout.strip()
        report = self.copy_fixture("pytest-clean.xml", REVISION, head)
        with contextlib.redirect_stderr(io.StringIO()):
            assert budgets.run(self.repo, repo_config(), ["--junit", report]) == []


class CollectionCliTests(RepoTestCase):
    def setUp(self) -> None:
        super().setUp()
        run_attached(
            ["git", "-C", str(self.repo), "init", "-q"], check=True, timeout=30
        )
        for path in (
            "tests/unit/test_core.py",
            "tests/flow/test_journey.py",
            "tests/explore/test_agent.py",
            "tests/support/helpers.py",
        ):
            self.write(path, "")

    def lists(self, **tiers: str) -> list[str]:
        argv = []
        for tier, ids in tiers.items():
            self.write(f"lists/{tier}.txt", ids)
            argv.extend(["--tier", f"{tier}=lists/{tier}.txt"])
        return argv

    def clean(self) -> dict[str, str]:
        return {
            "t1": "# collected\ntests/unit/test_core.py::test_a\ntests/unit/test_core.py::test_b\n",
            "t2": "tests/flow/test_journey.py::test_checkout\n",
            "t3": "tests/explore/test_agent.py::test_explore\n",
        }

    def test_collection_check_runs_through_the_cli(self) -> None:
        self.write_repo_config(repo_config())
        code, out, _ = self.cli("collection-check", *self.lists(**self.clean()))
        assert (code, out.strip()) == (0, "collection-check: ok")
        self.write("tests/unit/test_orphan.py", "")
        code, out, _ = self.cli("collection-check", *self.lists(**self.clean()))
        assert code == 1
        assert "tests/unit/test_orphan.py: TEST.tier-selectors" in out


if __name__ == "__main__":
    unittest.main()
