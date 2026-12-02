from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

import pytest
from test_pytest_adapter import (
    PYTEST_ONLY,
    run_cli,
    stage_mutation_fixture,
    write_repo_config,
)
from test_pytest_adapter_seams import GIT_ENV

from guardrails.host.process import run_bytes

pytestmark = pytest.mark.seam


class MutationTests(unittest.TestCase):
    repo: Path
    report: str
    meta: Path

    @classmethod
    def setUpClass(cls) -> None:
        scratch = tempfile.TemporaryDirectory()
        cls.addClassCleanup(scratch.cleanup)
        cls.repo = Path(scratch.name).resolve() / "repo"
        cls.repo.mkdir()
        cls.report = str(Path(scratch.name).resolve() / "out/m.json")
        write_repo_config(cls.repo, PYTEST_ONLY)
        cls.meta = stage_mutation_fixture(cls.repo)
        core = cls.repo / "src/ledger/core.py"
        text = core.read_text()
        core.write_text(text.replace("value > high", "high < value"))
        cls.commit("src")
        core.write_text(text)
        cls.commit("src")

    @classmethod
    def commit(cls, path: str) -> None:
        environment = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        environment.update(GIT_ENV)
        for args in (["add", path], ["commit", "-q", "-m", "fixture"]):
            run_bytes(
                ["git", "-C", str(cls.repo), *args],
                check=True,
                env={**environment, "GIT_CONFIG_GLOBAL": os.devnull},
                timeout=60,
            )

    def test_surviving_mutant_in_changed_code_fails_the_check(self) -> None:
        run_cli(
            "adapter",
            "--repo",
            str(self.repo),
            "pytest",
            "mutation-report",
            "--out",
            self.report,
        )
        code, out = run_cli(
            "mutation-check",
            "--repo",
            str(self.repo),
            "--report",
            self.report,
            "--base",
            "HEAD~1",
        )
        assert code == 1
        findings, guidance = out.split("remediation TEST.mutation-sensitivity: ")
        assert findings.count("TEST.mutation-sensitivity") == 2
        assert guidance.startswith("root cause: ")
        assert "x_clamp__mutmut_1 survived in changed code" in out
        assert "x_total" not in out

    def test_killed_mutants_of_changed_code_pass_the_check(self) -> None:
        meta = self.repo / "mutants/src/ledger/core.py.meta"
        original = meta.read_bytes()
        self.addCleanup(meta.write_bytes, original)
        data = json.loads(original)
        data["exit_code_by_key"] = dict.fromkeys(data["exit_code_by_key"], 1)
        meta.write_text(json.dumps(data))
        run_cli(
            "adapter",
            "--repo",
            str(self.repo),
            "pytest",
            "mutation-report",
            "--out",
            self.report,
        )
        code, out = run_cli(
            "mutation-check",
            "--repo",
            str(self.repo),
            "--report",
            self.report,
            "--base",
            "HEAD~1",
        )
        assert (code, out.strip()) == (0, "mutation-check: ok")


if __name__ == "__main__":
    unittest.main()
