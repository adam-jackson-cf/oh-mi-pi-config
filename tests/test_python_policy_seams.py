from __future__ import annotations

import contextlib
import copy
import io
import unittest
from pathlib import Path
from typing import Any

import pytest
from test_agentrails_fixture import (
    config,
    write_config,
)
from test_git_fixture import FixtureRepo
from test_python_policy import DYNAMIC_IMPORT, FIXTURE, TIMEOUTS_REPO_CONFIG, rules_at

from guardrails.commands import cli
from guardrails.commands.check import whole_repo

pytestmark = pytest.mark.seam


class CommitScopeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = FixtureRepo(self)
        self.repo_config = copy.deepcopy(FIXTURE["config"])
        self.repo_config["checkers"]["check"] = {"run": ["python-quality"]}
        self.repo.commit(FIXTURE["files"])

    def write(self, path: str, source: str = "VALUE = 1\n") -> None:
        target = self.repo.path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source)

    def check(self, *argv: str) -> list[Any]:
        return whole_repo.run(self.repo.path, self.repo_config, list(argv))

    def test_commit_check_judges_staged_files_whole_and_all_reports_untouched_files(
        self,
    ) -> None:
        assert self.check() == []
        contract = (
            "from collections.abc import Callable\nfrom typing import Any\n\n"
            "def price(pricer: Callable[[int], int], raw: Any) -> int:\n"
            "    return pricer(raw)\n"
        )
        self.repo_config["checkers"]["python"]["contract_files"].append(
            "src/shop/receipt.py"
        )
        self.write("src/shop/contracts.py", contract)
        self.write("src/shop/receipt.py", contract)
        self.repo.commit({})
        self.write("src/shop/receipt.py", contract + "\nVALUE = 2\n")
        self.repo.git("add", "src/shop/receipt.py")
        staged = rules_at(self.check())
        assert ("PYQ230", "src/shop/receipt.py") in staged
        assert ("PYQ230", "src/shop/contracts.py") not in staged
        full = rules_at(self.check("--all"))
        assert {
            ("PYQ230", "src/shop/receipt.py"),
            ("PYQ230", "src/shop/contracts.py"),
        } <= full


UNBOUNDED = "import subprocess\nsubprocess.call(['x'])\n"


class CliTests(unittest.TestCase):
    def test_cli_dispatches_each_python_subcommand(self) -> None:
        repo = FixtureRepo(self)
        repo.commit(
            {
                **FIXTURE["files"],
                "src/shop/loader.py": DYNAMIC_IMPORT,
                "tests/unit/test_proc.py": UNBOUNDED,
            },
            FIXTURE["config"],
        )
        expected = {
            "python-quality": (1, "src/shop/loader.py: PYQ221:"),
            "python-scalability": (0, ""),
            "python-fanout": (0, ""),
            "python-subprocess-timeouts": (
                1,
                "tests/unit/test_proc.py: TEST.subprocess-timeouts: line 2:",
            ),
        }
        for name, (code, finding) in expected.items():
            with self.subTest(name), contextlib.redirect_stdout(io.StringIO()) as out:
                assert cli.main([name, "--repo", str(repo.path)]) == code
                if finding:
                    assert finding in out.getvalue()


class StandaloneExclusionTests(unittest.TestCase):
    def exit_codes(
        self, step: str, repo: Path, repo_config: dict[str, Any]
    ) -> list[int]:
        codes = []
        for exclude in ([], ["tests/**"]):
            excluded = {**repo_config, "checkers": {**repo_config.get("checkers", {})}}
            excluded["checkers"]["check"] = {"exclude": exclude}
            write_config(repo, config(**excluded))
            argv = [step, "--repo", str(repo)]
            with contextlib.redirect_stdout(io.StringIO()):
                codes.append(cli.main(argv))
        return codes

    def test_python_quality_drops_findings_under_the_record_exclusions(self) -> None:
        repo = FixtureRepo(self)
        repo.commit({**FIXTURE["files"], "tests/loader.py": DYNAMIC_IMPORT})
        assert self.exit_codes("python-quality", repo.path, FIXTURE["config"]) == [1, 0]

    def test_python_subprocess_timeouts_drops_findings_under_the_record_exclusions(
        self,
    ) -> None:
        repo = FixtureRepo(self)
        repo.commit({"tests/unit/test_proc.py": UNBOUNDED})
        assert self.exit_codes(
            "python-subprocess-timeouts", repo.path, TIMEOUTS_REPO_CONFIG
        ) == [
            1,
            0,
        ]
