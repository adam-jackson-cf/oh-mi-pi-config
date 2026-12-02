from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

import pytest
from test_agentrails_fixture import config, write_config
from test_git_fixture import isolate_git

from guardrails.host.process import run_text

pytestmark = pytest.mark.seam


class RenameResidueCommandTests(unittest.TestCase):
    def setUp(self) -> None:
        isolate_git(self)
        scratch = tempfile.TemporaryDirectory(prefix="omp-rename-residue-")
        self.addCleanup(scratch.cleanup)
        self.repo = Path(scratch.name) / "repo"
        self.repo.mkdir()
        self.repo_config: dict[str, Any] = {}
        self.git("init", "-q")
        self.write_repo_config()
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")

    def git(self, *args: str) -> str:
        return run_text(
            ["git", "-C", str(self.repo), *args], check=True, timeout=10
        ).stdout.strip()

    def write_repo_config(self) -> None:
        write_config(self.repo, config(**self.repo_config))

    def write(self, path: str, text: str) -> None:
        target = self.repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    def commit(self, subject: str) -> str:
        self.git("add", ".")
        self.git("commit", "-qm", subject, "--allow-empty")
        return self.git("rev-parse", "HEAD")

    def move(self, old: str, new: str) -> None:
        target = self.repo / new
        target.parent.mkdir(parents=True, exist_ok=True)
        (self.repo / old).rename(target)

    def command(
        self, base: str, head: str = "HEAD"
    ) -> subprocess.CompletedProcess[str]:
        return run_text(
            [
                sys.executable,
                "-I",
                "-m",
                "guardrails.commands.cli",
                "rename-residue",
                "--repo",
                str(self.repo),
                "--base",
                base,
                "--head",
                head,
            ],
            check=False,
            timeout=20,
        )

    def assert_clean(self, result: subprocess.CompletedProcess[str]) -> None:
        assert result.returncode == 0, result.stdout + result.stderr
        assert "RENAME.residue:" not in result.stdout

    def test_head_snapshot_ignores_dirty_worktree(self) -> None:
        self.write(
            "grading/oracle.py", "def run_oracle():\n    return 'renamed module'\n"
        )
        base = self.commit("Existing module")
        self.move("grading/oracle.py", "grading/verifier.py")
        head = self.commit("Rename one module")
        self.write("grading/verifier.py", "invalid uncommitted Python !!!")
        result = self.command(base, head)
        assert result.returncode == 1, result.stdout + result.stderr
        assert "defines `run_oracle`" in result.stdout
        assert "cannot parse" not in result.stdout

    def test_documented_non_owned_paths_are_excluded(self) -> None:
        self.repo_config = {"checkers": {"check": {"exclude": ["verifier/vendor"]}}}
        self.write_repo_config()
        self.write("oracle/api.py", "def run():\n    return 'owned API'\n")
        self.write("oracle/vendor/plugin.py", "class OraclePlugin:\n    pass\n")
        base = self.commit("Owned API and vendor plugin")
        self.move("oracle/api.py", "verifier/api.py")
        self.move("oracle/vendor/plugin.py", "verifier/vendor/plugin.py")
        self.commit("Move owner including unowned vendor")
        self.assert_clean(self.command(base))

    def test_pinned_rename_detection_overrides_disabled_repo_setting(self) -> None:
        self.write(
            "oracle/api.py", "def run_oracle():\n    return 'unique oracle source'\n"
        )
        base = self.commit("Existing owner")
        self.move("oracle/api.py", "verifier/api.py")
        self.commit("Rename owner")
        self.git("config", "diff.renames", "false")
        self.git("config", "diff.renameLimit", "1")
        result = self.command(base)
        assert result.returncode == 1, result.stdout + result.stderr
        assert "defines `run_oracle`" in result.stdout
