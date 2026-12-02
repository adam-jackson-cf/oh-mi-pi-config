from __future__ import annotations

import contextlib
import io
import unittest
from collections.abc import Mapping

import pytest
from test_agentrails_fixture import config, write_config
from test_diff_checks import BASE_REPO_CONFIG, FixtureRepo, rules

from guardrails.commands import cli
from guardrails.commands.check import integrity, whole_repo
from guardrails.foundation.findings import Finding
from guardrails.subcommand import dispatch

pytestmark = pytest.mark.seam


class IntegrityCase(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = FixtureRepo(self)
        self.base = self.repo.commit(
            {"src/existing.py": "# existing\nx = 1\n"}, BASE_REPO_CONFIG
        )

    def check(self, files: Mapping[str, str | None]) -> list[Finding]:
        self.repo.commit(files)
        return integrity.run(self.repo.path, BASE_REPO_CONFIG, ["--base", self.base])


class IntegrityGitTests(IntegrityCase):
    def test_moved_files_report_only_their_added_comment_lines(self) -> None:
        body = "".join(f"value_{index} = {index}\n" for index in range(8))
        self.base = self.repo.commit({"src/old.py": "# existing\n" + body})
        assert (
            self.check({"src/old.py": None, "src/moved.py": "# existing\n" + body})
            == []
        )
        self.base = self.repo.commit({
            "src/moved.py": None,
            "src/old.py": "# existing\n" + body,
        })
        findings = self.check({
            "src/old.py": None,
            "src/again.py": "# existing\n" + body + "extra = 1 # added\n",
        })
        assert [(item.path, item.message) for item in findings] == [
            ("src/again.py", "line 10: added comment")
        ]

    def test_staged_moves_keep_existing_comments_out_of_the_commit_check(self) -> None:
        self.repo.git("mv", "src/existing.py", "src/renamed.py")
        assert integrity.commit_findings(self.repo.path, BASE_REPO_CONFIG) == []

    def test_a_pack_s_own_code_checker_takes_its_rule_from_the_commit_check(
        self,
    ) -> None:
        sources = {
            "src/a.py": "from unittest import mock\ndef empty():\n    pass\n",
            "src/a.ts": "import sinon from 'sinon';\n",
        }
        self.repo.commit(sources)
        carried = {
            "check": {
                "repo": {
                    "python": {
                        "CODE.no-product-mocks": ["src/existing.py"],
                    }
                }
            }
        }
        repo_config = {
            **BASE_REPO_CONFIG,
            "checkers": {**BASE_REPO_CONFIG.get("checkers", {}), **carried},
        }
        found = dispatch.run_modules(
            ("guardrails.commands.check.integrity",),
            self.repo.path,
            repo_config,
            ["--base", self.base],
        )
        assert sorted((item.path, item.rule_id) for item in found) == [
            ("src/a.py", "CODE.no-placeholder-bodies"),
            ("src/a.ts", "CODE.no-product-mocks"),
        ]

    def test_commit_check_blocks_uncommitted_comments_even_when_other_checks_excluded(
        self,
    ) -> None:
        repo_config = {
            **BASE_REPO_CONFIG,
            "checkers": {
                **BASE_REPO_CONFIG.get("checkers", {}),
                "check": {"run": ["surface-lint"], "exclude": ["**"]},
            },
        }
        write_config(self.repo.path, config(**repo_config))
        (self.repo.path / "src/existing.py").write_text("# existing\nx = 1 # new\n")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            result = cli.main([
                "check",
                "--repo",
                str(self.repo.path),
            ])
        assert result == 1
        assert "CODE.no-comments" in output.getvalue()

    def test_staged_comments_cannot_hide_behind_clean_worktree_content(self) -> None:
        target = self.repo.path / "src/existing.py"
        target.write_text("# existing\nx = 1 # staged\n")
        self.repo.git("add", "src/existing.py")
        target.write_text("# existing\nx = 1\n")
        findings = integrity.commit_findings(self.repo.path, BASE_REPO_CONFIG)
        assert [item.rule_id for item in findings] == ["CODE.no-comments"]

    def test_new_untracked_files_are_checked_before_staging(self) -> None:
        target = self.repo.path / "src/new.py"
        target.write_text("value = 1 # new\n")
        assert [
            item.rule_id
            for item in integrity.commit_findings(self.repo.path, BASE_REPO_CONFIG)
        ] == ["CODE.no-comments"]

    def test_explicit_diff_command_blocks_integrity_failures(self) -> None:
        self.repo.commit({"src/app.py": "def run():\n    pass\n"})
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            result = cli.main([
                "diff-check",
                "--repo",
                str(self.repo.path),
                "--base",
                self.base,
            ])
        assert result == 1
        assert "CODE.no-placeholder-bodies" in output.getvalue()


class StagedDiffCheckTests(IntegrityCase):
    def stage(self, repo: FixtureRepo, files: Mapping[str, str]) -> None:
        for name, text in files.items():
            target = repo.path / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
        repo.git("add", "-A")

    def staged(self, repo: FixtureRepo) -> list[tuple[str, str]]:
        return rules(whole_repo.staged_diff_findings(repo.path, BASE_REPO_CONFIG))

    def test_staged_coverage_golden_growth_and_duplicate_failures_block(self) -> None:
        self.repo.commit({"tests/fixtures/golden/out.txt": "old\n"})
        self.stage(
            self.repo,
            {
                "tests/fixtures/golden/out.txt": "new\n",
                ".coveragerc": "[run]\nomit = src/*\n",
                "tests/unit/test_cart.py": "def test_case():\n    assert total() == 1\n"
                "def test_todo():\n    assert total() == 1\n",
            },
        )
        assert {rule for rule, _ in self.staged(self.repo)} == {
            "TEST.coverage-ratchet",
            "TEST.golden-change-record",
            "TEST.growth.justified",
            "TEST.duplicate-path",
        }

    def test_staged_identity_artefact_in_test_only_work_blocks(self) -> None:
        self.repo.commit({"migrations/001.sql": "CREATE TABLE a (id int);\n"})
        self.stage(
            self.repo,
            {
                "migrations/001.sql": "CREATE TABLE a (id bigint);\n",
                "tests/unit/test_schema.py": "def test_schema_keeps_ids():\n    assert ids()\n",
            },
        )
        assert self.staged(self.repo) == [
            ("TEST.identity-artefacts", "migrations/001.sql")
        ]

    def test_staged_content_is_judged_rather_than_the_worktree(self) -> None:
        self.repo.commit({"tests/fixtures/golden/out.txt": "old\n"})
        target = self.repo.path / "tests/fixtures/golden/out.txt"
        target.write_text("unstaged\n")
        assert self.staged(self.repo) == []
        self.stage(self.repo, {"tests/fixtures/golden/out.txt": "staged\n"})
        target.write_text("old\n")
        assert self.staged(self.repo) == [
            ("TEST.golden-change-record", "tests/fixtures/golden/out.txt")
        ]

    def test_commit_check_command_blocks_staged_diff_findings(self) -> None:
        repo_config = {
            **BASE_REPO_CONFIG,
            "checkers": {
                **BASE_REPO_CONFIG["checkers"],
                "check": {"run": ["surface-lint"], "exclude": ["**"]},
            },
        }
        self.repo.commit({"tests/fixtures/golden/out.txt": "old\n"}, repo_config)
        self.stage(self.repo, {"tests/fixtures/golden/out.txt": "new\n"})
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            result = cli.main([
                "check",
                "--repo",
                str(self.repo.path),
            ])
        assert result == 1
        assert "TEST.golden-change-record" in output.getvalue()


class InitialIntegrityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = FixtureRepo(self)

    def test_initial_commit_checks_added_lines_against_empty_tree(self) -> None:
        fresh = self.repo
        target = fresh.path / "initial.py"
        target.write_text("value = 1 # initial\n")
        findings = integrity.commit_findings(fresh.path, BASE_REPO_CONFIG)
        assert [item.rule_id for item in findings] == ["CODE.no-comments"]

    def test_initial_commit_judges_staged_tests_against_empty_tree(self) -> None:
        fresh = self.repo
        target = fresh.path / "tests/unit/test_first.py"
        target.parent.mkdir(parents=True)
        target.write_text("def test_case():\n    assert run()\n")
        fresh.git("add", "-A")
        assert rules(whole_repo.staged_diff_findings(fresh.path, BASE_REPO_CONFIG)) == [
            ("TEST.growth.justified", "tests/unit/test_first.py")
        ]
