from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

sys.path.insert(
    0, str(Path(__file__).resolve().parents[1] / "agent/extensions/agent-rails/engine")
)

import pytest
from test_code_index import RENAMED_COPY, SLUGIFY, UNRELATED, token_vectors

from guardrails.commands.duplication import candidates as duplication
from guardrails.commands.structure_naming import home_folder_candidates as home
from guardrails.context.code_index import embedding, library, repo_index

pytestmark = pytest.mark.seam


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    ).stdout.strip()


class Workspace:
    """A git repository and a private agent dir, with the model replaced by token vectors."""

    def __init__(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.email", "test@example.invalid")
        git(self.repo, "config", "user.name", "test")
        self.patches: list[Any] = [
            mock.patch.dict(
                os.environ, {"PI_CODING_AGENT_DIR": str(self.root / "agent")}
            ),
            mock.patch.object(repo_index, "embed", token_vectors),
        ]
        for patch in self.patches:
            patch.start()

    def write(self, files: dict[str, str]) -> None:
        for path, text in files.items():
            target = self.repo / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)

    def commit(self, files: dict[str, str], message: str = "change") -> str:
        self.write(files)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", message)
        return git(self.repo, "rev-parse", "HEAD")

    def close(self) -> None:
        for patch in reversed(self.patches):
            patch.stop()
        self.tmp.cleanup()


class DuplicationCandidateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.work = Workspace()
        self.base = self.work.commit(
            {"lib/text.py": SLUGIFY, "lib/money.py": UNRELATED}, "base"
        )

    def tearDown(self) -> None:
        self.work.close()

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
        self.work = Workspace()
        self.base = self.work.commit(
            {
                "billing/invoice.py": 'def invoice_total(invoice):\n    """Invoice total."""\n    return sum(invoice.lines)\n',
                "billing/refund.py": 'def refund_invoice(invoice):\n    """Refund an invoice."""\n    invoice.refunded = True\n    return invoice\n',
                "shipping/parcel.py": 'def parcel_weight(parcel):\n    """Parcel weight."""\n    return sum(parcel.items)\n',
                "shipping/route.py": 'def route_parcel(parcel):\n    """Route a parcel."""\n    parcel.routed = True\n    return parcel\n',
            },
            "base",
        )

    def tearDown(self) -> None:
        self.work.close()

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

    def test_a_file_that_fits_its_own_folder_is_not_proposed(self) -> None:
        fitting = 'def parcel_label(parcel):\n    """Label a parcel for its route."""\n    return route_parcel(parcel)\n'
        head = self.work.commit({"shipping/label.py": fitting})
        assert home.candidates(self.work.repo, self.base, head, ("python",)) == []

    def test_a_folder_mixing_languages_scores_each_file_against_its_own_family(
        self,
    ) -> None:
        self.work.commit({
            "shipping/ship.sh": 'ship_parcel() {\n  echo "route parcel"\n  echo done\n}\n'
        })
        stray = 'def invoice_tax(invoice):\n    """Invoice tax for an invoice total."""\n    return invoice_total(invoice) * 0.2\n'
        head = self.work.commit({"shipping/tax.py": stray})
        found = home.candidates(self.work.repo, self.base, head, ("python",))
        assert [item["path"] for item in found] == ["shipping/tax.py"]

    def test_a_folder_description_is_its_prose_never_its_code(self) -> None:
        head = self.work.commit({
            "billing/__init__.py": "from __future__ import annotations\nimport json\n",
            "shipping/__init__.py": '"""Route and weigh parcels."""\nimport json\n',
            "shipping/doc.go": "// Unused: a README or docstring wins first.\npackage shipping\n",
        })
        assert home._description(self.work.repo, head, "billing") == ""
        assert (
            home._description(self.work.repo, head, "shipping")
            == "Route and weigh parcels."
        )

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
        self.work = Workspace()
        self.work.patches[1].stop()
        self.work.patches = self.work.patches[:1]
        embedding.model.cache_clear()
        self.base = self.work.commit({"lib/text.py": SLUGIFY}, "base")
        self.head = self.work.commit({"lib/slug.py": RENAMED_COPY})

    def tearDown(self) -> None:
        embedding.model.cache_clear()
        self.work.close()

    def test_duplication_candidates_report_the_missing_model(self) -> None:
        found = duplication.run(
            self.work.repo, {}, ["--base", self.base, "--head", self.head]
        )
        assert [f.rule_id for f in found] == ["DUPLICATION.candidates"]
        assert "install-model" in found[0].message

    def test_home_folder_candidates_report_the_missing_model(self) -> None:
        found = home.run(
            self.work.repo,
            {},
            ["--base", self.base, "--head", self.head, "--languages", "python"],
        )
        assert [f.rule_id for f in found] == ["STRUCTURE.home-folder-candidates"]

    def test_code_index_warm_reports_the_missing_model(self) -> None:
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
