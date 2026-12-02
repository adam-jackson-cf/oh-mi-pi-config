"""Committed-tree and command boundaries shared by the structure candidate rules."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from test_agentrails_fixture import (
    config,
    exception as agentrails_exception,
    write_config,
)
from test_consumer_candidates import FIXTURE as CONSUMER
from test_git_fixture import FixtureRepo
from test_kind_candidates import FIXTURE as KIND
from test_name_pair_candidates import FIXTURE as NAME_PAIRS
from test_prefix_folder import FIXTURE as PREFIX
from test_responsibility_overlap import FIXTURE as OVERLAP, GO_COPY, SCRIPT_COPY

from guardrails.commands.structure_naming import (
    consumer_candidates,
    kind_candidates,
    prefix_folder,
    responsibility_overlap as overlap,
)
from guardrails.commands.structure_naming.name_pair import (
    candidates as name_pairs_command,
)
from guardrails.context import changes
from guardrails.host.process import run_text

pytestmark = pytest.mark.seam


class CandidateCommandTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = FixtureRepo(self)
        self.targets = {
            "pkg/dashboard.py": CONSUMER["tree"]["pkg/dashboard.py"],
            "app/models/invoice.py": KIND["tree"]["app/models/invoice.py"],
            "src/shop/api.py": NAME_PAIRS["tree"]["src/shop/api.py"],
        }
        files = {
            **CONSUMER["tree"],
            **KIND["tree"],
            "src/shop/store.py": NAME_PAIRS["tree"]["src/shop/store.py"],
            "web/tsconfig.json": '{"extends": "../configs/base.json"}',
            "configs/base.json": '{"compilerOptions": {"paths": {"@/*": ["web/*"]}}}',
            "web/a.ts": "export const a = 1;\n",
        }
        self.base = self.repo.commit(
            {path: text for path, text in files.items() if path not in self.targets}, {}
        )
        self.head = self.repo.commit(self.targets)

    def command(self, name: str) -> dict[str, Any]:
        result = run_text(
            [
                sys.executable,
                "-I",
                "-m",
                "guardrails.commands.cli",
                name,
                "--repo",
                str(self.repo.path),
                "--base",
                self.base,
                "--head",
                self.head,
                "--languages",
                "python",
            ],
            check=False,
            timeout=60,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        payload: dict[str, Any] = json.loads(result.stdout)
        return payload

    def test_cli_prints_proposals_touching_the_committed_change(self) -> None:
        (self.repo.path / "pkg/dashboard.py").write_text("VALUE = 0\n")
        for name, expected in (
            ("consumer-candidates", "pkg/dashboard.py"),
            ("kind-candidates", "app/models/invoice.py"),
        ):
            with self.subTest(command=name):
                assert [item["path"] for item in self.command(name)["candidates"]] == [
                    expected
                ]
        assert [pair["id"] for pair in self.command("name-pairs")["pairs"]] == [
            "src/shop/api.py::get_user<>src/shop/store.py::fetch_user"
        ]

    def test_name_pair_exception_drops_the_pair(self) -> None:
        exception = agentrails_exception(
            "structure-naming/same_thing",
            "src/shop/api.py",
            "get_user is the public name kept for API callers",
        )
        write_config(self.repo.path, config(exceptions=[exception]))
        assert self.command("name-pairs")["pairs"] == []

    def test_candidate_trees_follow_extends_and_exclude_paths(self) -> None:
        expected = '{"compilerOptions": {"paths": {"@/*": ["web/*"]}}}'
        for module, excluded in (
            (consumer_candidates, "pkg/entrypoints/*"),
            (kind_candidates, "app/billing/*"),
        ):
            with self.subTest(module=module.__name__):
                tree = module.head_tree(
                    self.repo.path, self.head, [excluded], ("python", "typescript")
                )
                assert tree["configs/base.json"] == expected
                assert not any(
                    path.startswith(excluded.removesuffix("*")) for path in tree
                )
                assert (
                    module.head_tree(self.repo.path, self.head, ["*"], ("python",))
                    == {}
                )
        pairs = name_pairs_command.head_tree(self.repo.path, self.head, ["src/shop/*"])
        assert pairs["configs/base.json"] == expected
        assert not any(path.startswith("src/shop/") for path in pairs)
        assert name_pairs_command.head_tree(self.repo.path, self.head, ["*"]) == {}
        tree = consumer_candidates.head_tree(self.repo.path, self.head, [], ("python",))
        assert tree["pkg/skill/SKILL.md"] == ""

    def test_candidate_commands_turn_unreadable_commits_into_findings(self) -> None:
        for module, rule in (
            (consumer_candidates, "STRUCT.consumer-candidates"),
            (kind_candidates, "STRUCT.kind-candidates"),
            (name_pairs_command, "STRUCT.name-pairs"),
            (prefix_folder, prefix_folder.RULE),
            (overlap, overlap.RULE),
        ):
            with self.subTest(module=module.__name__):
                args = ["--base", self.base, "--head", "missing"]
                if module not in (prefix_folder, overlap):
                    args += ["--languages", "python"]
                (finding,) = module.run(self.repo.path, {}, args)
                assert (finding.rule_id, finding.path) == (rule, ".")


class PrefixFolderSeams(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = FixtureRepo(self)

    def repository(self, case: dict[str, Any]) -> tuple[Path, str, str]:
        self.fixture.commit(PREFIX["base"])
        base = self.fixture.commit(case.get("base_extra", {}))
        return self.fixture.path, base, self.fixture.commit(case["head"])

    def test_the_finding_names_the_prefix_members_and_closest_pair(self) -> None:
        repo, base, head = self.repository(PREFIX["cases"][0])
        (finding,) = prefix_folder.run(repo, {}, ["--base", base, "--head", head])
        assert finding.path == "src/shop/grading/"
        assert "`coverage`" in finding.message
        assert "src/shop/grading/coverage_offline.py" in finding.message
        assert "src/shop/grading/coverage_store.py" in finding.message
        assert "import_edge 1" in finding.message
        assert "`coverage/` folder" in finding.fix

    def test_a_logged_run_writes_a_reviewable_flag_row_per_cluster(self) -> None:
        import contextlib
        import io
        import os
        import sqlite3

        from guardrails.commands import cli

        repo, base, head = self.repository(PREFIX["cases"][0])
        write_config(repo, config())
        agent = repo.parent / "agent"
        argv = ["prefix-folder", "--repo", str(repo)]
        argv += ["--log-decisions", "pr", "--base", base, "--head", head]
        with (
            patch.dict(os.environ, {"PI_CODING_AGENT_DIR": str(agent)}),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            assert cli.main(argv) == 1
        with contextlib.closing(
            sqlite3.connect(agent / "agent-rails/agent-rails.db")
        ) as db:
            rows = db.execute(
                "SELECT source, judgment, question, outcome, item, trigger FROM decisions"
            ).fetchall()
        assert rows == [
            (
                "check",
                "STRUCT.prefix-folder",
                "prefix-folder",
                "flag",
                "src/shop/grading/",
                "pr",
            )
        ]

    def test_a_moved_file_counts_as_added_and_a_modified_one_does_not(self) -> None:
        repo, _, base = self.repository(PREFIX["cases"][0])
        (repo / "src/shop/grading/scorer.py").rename(
            repo / "src/shop/grading/coverage_scorer.py"
        )
        head = self.fixture.commit({
            "src/shop/grading/coverage_store.py": "RECORD = 2\n"
        })
        assert changes.changed_paths(repo, base, head, "AR") == {
            "src/shop/grading/coverage_scorer.py"
        }

    def test_script_clusters_run_at_their_measured_cutoff(self) -> None:
        head_files = {
            "web/src/records/auditLog.ts": "// audit records\nexport const log = 1;\n",
            "web/src/records/audit-view.ts": "import { log } from './auditLog';\n",
            "web/src/records/other.go": "package audit\n",
        }
        repo, base, head = self.repository({"head": head_files})
        (found,) = prefix_folder.run(repo, {}, ["--base", base, "--head", head])
        assert (
            found.path,
            f"at or above {prefix_folder.contracts()['typescript']['cluster_score_cutoff']}"
            in found.message,
        ) == (
            "web/src/records/",
            True,
        )
        assert prefix_folder.cluster_candidates(repo, head, "typescript", {}) == [
            {
                "folder": "web/src/records",
                "prefix": "audit",
                "members": [
                    "web/src/records/audit-view.ts",
                    "web/src/records/auditLog.ts",
                ],
                "pairs": [
                    {
                        "pair": [
                            "web/src/records/audit-view.ts",
                            "web/src/records/auditLog.ts",
                        ],
                        "features": {
                            "import_edge": 1.0,
                            "shared_reader": 0.0,
                            "co_change": 1.0,
                            "prefix_is_domain_word": 1.0,
                        },
                    }
                ],
            }
        ]

    def test_script_candidates_read_aliases_inherited_through_extends(self) -> None:
        head_files = {
            "tsconfig.base.json": (
                '{"compilerOptions": {"paths": {"@rec/*": ["web/src/records/*"]}}}'
            ),
            "web/tsconfig.json": '{"extends": "../tsconfig.base.json"}',
            "web/src/records/auditLog.ts": "export const log = 1;\n",
            "web/src/records/audit-view.ts": "import { log } from '@rec/auditLog';\n",
        }
        repo, _, head = self.repository({"head": head_files})
        (candidate,) = prefix_folder.cluster_candidates(repo, head, "typescript", {})
        assert candidate["pairs"][0]["features"]["import_edge"] == 1.0


class ResponsibilityOverlapSeams(unittest.TestCase):
    def repository(self, case: dict[str, Any]) -> tuple[Path, str, str]:
        repo = FixtureRepo(self)
        base = repo.commit({**OVERLAP["base"], **case.get("base_extra", {})})
        return repo.path, base, repo.commit(case["head"])

    def test_the_finding_names_both_folders_and_the_closest_definitions(self) -> None:
        repo, base, head = self.repository(OVERLAP["cases"][0])
        (finding,) = overlap.run(repo, {}, ["--base", base, "--head", head])
        assert finding.render() == (
            "src/shipping/: STRUCT.overlapping-responsibilities: shares code with "
            "src/billing/: src/shipping/summary.py summarise_orders and "
            "src/billing/report.py summarise_orders have 3-gram similarity 1.000 at "
            f"or above {overlap.measured_cutoffs()['python']}; move the shared logic into one shared mechanism both "
            "units use, or record an owner-approved exceptions entry "
            "{rule, path, reason}"
        )

    def test_each_language_runs_at_its_own_cutoff_and_yields_candidates(
        self,
    ) -> None:
        files = {
            "src/billing/report.ts": SCRIPT_COPY,
            "src/shipping/summary.ts": SCRIPT_COPY,
            "src/billing/report.go": GO_COPY,
            "src/shipping/summary.go": GO_COPY,
        }
        repo, base, head = self.repository({"head": files})
        found = overlap.run(repo, {}, ["--base", base, "--head", head])
        assert sorted(
            ("report.ts" in item.message, "report.go" in item.message) for item in found
        ) == [(False, True), (True, False)]
        for language, suffix in (("typescript", "ts"), ("go", "go")):
            with self.subTest(language=language):
                pairs = overlap.overlap_candidates(repo, head, language, {})
                assert [
                    (pair.score, pair.first.file, pair.second.file)
                    for pair in pairs
                    if pair.score == 1.0
                ] == [
                    (
                        1.0,
                        f"src/billing/report.{suffix}",
                        f"src/shipping/summary.{suffix}",
                    )
                ]
                assert {pair.first.language for pair in pairs} == {language}
