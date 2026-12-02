"""guardrails CLI dispatch, its findings output and the rails-state scope filter."""

from __future__ import annotations

import contextlib
import io
import unittest
from pathlib import Path

import pytest

from guardrails.commands import cli
from guardrails.context.scope import Scope
from guardrails.foundation.findings import (
    Finding,
    exit_code,
    format_findings,
    remediations,
)
from guardrails.subcommand import dispatch

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parents[1]

CONTRACT_SUBCOMMANDS = {
    "check",
    "code-index",
    "duplication-candidates",
    "home-folder-candidates",
    "init",
    "path-check",
    "structure",
    "rename-residue",
    "responsibility-overlap",
    "prefix-folder",
    "name-pairs",
    "consumer-candidates",
    "kind-candidates",
    "naming",
    "python-quality",
    "python-fanout",
    "python-scalability",
    "python-subprocess-timeouts",
    "toolchain-parity",
    "report-check",
    "budget-check",
    "collection-check",
    "coverage-floor",
    "diff-check",
    "affected",
    "mutation-check",
    "guard-run",
    "surface-lint",
    "lever-selftest",
    "adapter",
    "shadow-review",
    "config-check",
}


class FindingsTests(unittest.TestCase):
    def test_findings_render_sorted_unique_lines_then_each_rules_remediation(
        self,
    ) -> None:
        later = Finding("TEST.no-test-hooks", "b.py", "two\n words", "fix b")
        earlier = Finding("TEST.no-evasion", "a.py", "one", "fix a")
        guidance = remediations()
        assert format_findings([later, earlier, later]).splitlines() == [
            "a.py: TEST.no-evasion: one; fix a",
            "b.py: TEST.no-test-hooks: two words; fix b",
            f"remediation TEST.no-evasion: {guidance['TEST.no-evasion'].render()}",
            f"remediation TEST.no-test-hooks: {guidance['TEST.no-test-hooks'].render()}",
        ]
        assert guidance["TEST.no-evasion"].render().startswith("root cause: ")
        assert (exit_code([]), exit_code([earlier])) == (0, 1)

    def test_a_finding_whose_rule_is_not_in_the_catalogue_cannot_render(
        self,
    ) -> None:
        with pytest.raises(KeyError):
            format_findings([Finding("A.rule", "a.py", "one", "fix a")])


class RailsStateTests(unittest.TestCase):
    def test_scopes_drop_rails_state_like_git(self) -> None:
        owned_paths = ["docs/run.md", "src/a.py", ".agentrails-extra/b"]
        paths = [".agentrails/config.json", *owned_paths]
        scope = Scope(paths, set(paths), paths)
        assert scope.paths == scope.inventory == owned_paths
        assert scope.existing_paths == set(owned_paths)


class CliTests(unittest.TestCase):
    def run_cli(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def test_every_contract_subcommand_is_listed(self) -> None:
        assert set(dispatch.SUBCOMMANDS) == CONTRACT_SUBCOMMANDS
        code, out, _ = self.run_cli("--help")
        assert code == 0
        for name in CONTRACT_SUBCOMMANDS:
            assert name in out

    def test_subcommand_help_lists_each_checker_module_s_catalogue_rules(self) -> None:
        code, out, _ = self.run_cli("diff-check", "--help")
        assert code == 0
        assert (
            "guardrails.commands.check.integrity:\n"
            "  CODE.no-comments: Block added comments of every supported syntax, "
            "including Python docstrings; preserve tool directives.\n"
        ) in out
        assert (
            "  TEST.duplicate-path: Reject new tests duplicating an existing call path "
            "and assertion."
        ) in out

    def test_config_check_help_lists_the_input_forms(self) -> None:
        with (
            pytest.raises(SystemExit) as caught,
            contextlib.redirect_stdout(io.StringIO()) as out,
        ):
            cli.main(["config-check", "--help"])
        assert caught.value.code == 0
        assert all(
            option in out.getvalue()
            for option in ("--repo", "--file", "--section", "--slug")
        )


if __name__ == "__main__":
    unittest.main()
