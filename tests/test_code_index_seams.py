from __future__ import annotations

import argparse
import os
import subprocess
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
from test_code_index import RENAMED_COPY, SLUGIFY, UNRELATED, token_vectors
from test_git_fixture import FixtureRepo

from guardrails.commands.duplication import candidates as duplication
from guardrails.commands.structure_naming import home_folder_candidates as home
from guardrails.context.code_index import embedding, library, repo_index

pytestmark = pytest.mark.seam


class Workspace:
    """A Git repository with a private model and cache directory."""

    def __init__(self, test: unittest.TestCase, *, fake_model: bool = True) -> None:
        self.fixture = FixtureRepo(test)
        self.repo = self.fixture.path
        self.root = self.repo.parent
        test.enterContext(
            mock.patch.dict(
                os.environ, {"PI_CODING_AGENT_DIR": str(self.root / "agent")}
            )
        )
        if fake_model:
            test.enterContext(mock.patch.object(repo_index, "embed", token_vectors))

    def commit(self, files: dict[str, str]) -> str:
        return self.fixture.commit(files)


class DuplicationCandidateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.work = Workspace(self)
        self.base = self.work.commit({
            "lib/text.py": SLUGIFY,
            "lib/money.py": UNRELATED,
        })

    def run_range(self, head: str) -> dict[str, Any]:
        args = argparse.Namespace(event="range", base=self.base, head=head)
        with mock.patch.object(
            library, "pairs", return_value={"pairs": [], "uncovered": []}
        ):
            return duplication.candidates(self.work.repo, args)

    def test_a_committed_renamed_copy_is_proposed_against_the_existing_definition(
        self,
    ) -> None:
        head = self.work.commit({"lib/slug.py": RENAMED_COPY})
        found = self.run_range(head)
        assert found["targets"] == ["lib/slug.py::to_url_name"]
        pairs = [
            (p["target"], p["existing"], p["proposer"]["body_match"])
            for p in found["pairs"]
        ]
        assert pairs == [("lib/slug.py::to_url_name", "lib/text.py::slugify", True)]
        state = found["pairs"][0]["state"]["pair"]
        assert [state["first"]["name"], state["second"]["name"]] == [
            "to_url_name",
            "slugify",
        ]
        assert "lower().split()" in state["second"]["body"]

    def test_unrelated_work_and_a_definition_that_calls_the_existing_one_are_not_proposed(
        self,
    ) -> None:
        caller = 'def to_url_name(title):\n    """Delegate."""\n    value = slugify(title)\n    return value\n'
        head = self.work.commit({
            "lib/slug.py": caller,
            "lib/report.py": UNRELATED.replace("total_amount", "report_total") + "\n",
        })
        found = self.run_range(head)
        assert ("lib/slug.py::to_url_name", "lib/text.py::slugify") not in [
            (p["target"], p["existing"]) for p in found["pairs"]
        ]

    def test_an_edit_is_judged_on_its_proposed_content_before_it_lands(self) -> None:
        proposed = self.work.root / "proposed.py"
        proposed.write_text(RENAMED_COPY)
        args = argparse.Namespace(
            event="edit", path="lib/slug.py", content_file=str(proposed)
        )
        with mock.patch.object(
            library, "pairs", return_value={"pairs": [], "uncovered": []}
        ):
            found = duplication.candidates(self.work.repo, args)
        assert not (self.work.repo / "lib/slug.py").exists(), (
            "the check never writes the edit"
        )
        assert [p["existing"] for p in found["pairs"]] == ["lib/text.py::slugify"]

    def test_an_unchanged_definition_in_a_modified_file_is_not_a_target(self) -> None:
        head = self.work.commit({
            "lib/text.py": SLUGIFY
            + "\n"
            + UNRELATED.replace("total_amount", "word_total")
        })
        assert self.run_range(head)["targets"] == ["lib/text.py::word_total"]

    def test_excluded_paths_are_skipped_as_targets_and_index_neighbours(self) -> None:
        head = self.work.commit({
            "vendor/copy.py": RENAMED_COPY,
            "lib/other.py": RENAMED_COPY.replace("to_url_name", "slug_copy"),
        })
        args = argparse.Namespace(event="range", base=self.base, head=head)
        with mock.patch.object(
            library, "pairs", return_value={"pairs": [], "uncovered": []}
        ):
            found = duplication.candidates(self.work.repo, args, excluded=["vendor/**"])
        assert found["targets"] == ["lib/other.py::slug_copy"]
        assert all(not p["existing"].startswith("vendor/") for p in found["pairs"])
        proposed = self.work.root / "proposed_vendor.py"
        proposed.write_text(RENAMED_COPY)
        edit_args = argparse.Namespace(
            event="edit", path="vendor/copy.py", content_file=str(proposed)
        )
        with mock.patch.object(
            library, "pairs", return_value={"pairs": [], "uncovered": []}
        ):
            edit_found = duplication.candidates(
                self.work.repo, edit_args, excluded=["vendor/**"]
            )
        assert edit_found["targets"] == []
        assert edit_found["pairs"] == []


class HomeFolderCandidateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.work = Workspace(self)
        self.base = self.work.commit({
            "billing/invoice.py": 'def invoice_total(invoice):\n    """Invoice total."""\n    return sum(invoice.lines)\n',
            "billing/refund.py": 'def refund_invoice(invoice):\n    """Refund an invoice."""\n    invoice.refunded = True\n    return invoice\n',
            "shipping/parcel.py": 'def parcel_weight(parcel):\n    """Parcel weight."""\n    return sum(parcel.items)\n',
            "shipping/route.py": 'def route_parcel(parcel):\n    """Route a parcel."""\n    parcel.routed = True\n    return parcel\n',
        })

    def test_a_file_nearer_another_folder_is_proposed_with_both_folders_in_state(
        self,
    ) -> None:
        stray = 'def invoice_tax(invoice):\n    """Invoice tax for an invoice total."""\n    return invoice_total(invoice) * 0.2\n'
        head = self.work.commit({"shipping/tax.py": stray})
        found = home.candidates(self.work.repo, self.base, head, ("python",))
        assert [(item["path"], item["language"]) for item in found] == [
            ("shipping/tax.py", "python")
        ]
        folders = found[0]["state"]["folders"]
        assert [folders["current"]["path"], folders["alternative"]["path"]] == [
            "shipping",
            "billing",
        ]
        assert {m["file"] for m in folders["alternative"]["members"]} == {
            "invoice.py",
            "refund.py",
        }

    def test_excluded_paths_are_not_proposed_or_indexed(self) -> None:
        stray = 'def invoice_tax(invoice):\n    """Invoice tax for an invoice total."""\n    return invoice_total(invoice) * 0.2\n'
        head = self.work.commit({"shipping/tax.py": stray})
        assert (
            home.candidates(
                self.work.repo,
                self.base,
                head,
                ("python",),
                excluded=["shipping/tax.py"],
            )
            == []
        )


class FailClosedTests(unittest.TestCase):
    """Without the pinned model each index command reports its own rule, never an empty proposal."""

    def setUp(self) -> None:
        self.work = Workspace(self, fake_model=False)
        embedding.model.cache_clear()
        self.addCleanup(embedding.model.cache_clear)
        self.base = self.work.commit({"lib/text.py": SLUGIFY})
        self.head = self.work.commit({"lib/slug.py": RENAMED_COPY})

    def test_index_commands_report_the_missing_model(self) -> None:
        found = duplication.run(
            self.work.repo, {}, ["--base", self.base, "--head", self.head]
        )
        assert [f.rule_id for f in found] == ["DUPLICATION.candidates"]
        assert "install-model" in found[0].message

        found = home.run(
            self.work.repo,
            {},
            ["--base", self.base, "--head", self.head, "--languages", "python"],
        )
        assert [f.rule_id for f in found] == ["STRUCTURE.home-folder-candidates"]

        from guardrails.commands.code_index import command

        found = command.run(self.work.repo, {}, ["warm"])
        assert [f.rule_id for f in found] == ["DUPLICATION.code-index"]


class SetupScriptTests(unittest.TestCase):
    """Onboarding's entry point: usage is checked before anything installs."""

    script = (
        Path(__file__).resolve().parents[1]
        / "agent/extensions/agent-rails/setup/code-index.sh"
    )

    def run_script(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(self.script), *args],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )

    def test_help_prints_usage_and_an_unknown_argument_is_a_usage_error(self) -> None:
        shown = self.run_script("--help")
        assert shown.returncode == 0
        assert "--repo PATH" in shown.stdout
        refused = self.run_script("--bogus")
        assert refused.returncode == 2
        assert "unknown argument: --bogus" in refused.stderr
