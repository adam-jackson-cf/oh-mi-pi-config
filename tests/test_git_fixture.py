"""Isolated repositories for tests that cross the Git boundary."""

from __future__ import annotations

import os
import tempfile
import unittest
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from unittest.mock import patch

from test_agentrails_fixture import config, write_config

from guardrails.host.process import run_text

GIT_ENV = {
    "GIT_AUTHOR_NAME": "Fixture",
    "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
    "GIT_COMMITTER_NAME": "Fixture",
    "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
}


def isolate_git(test: unittest.TestCase) -> None:
    environment = {
        key: value for key, value in os.environ.items() if not key.startswith("GIT_")
    }
    test.enterContext(patch.dict(os.environ, {**environment, **GIT_ENV}, clear=True))


class FixtureRepo:
    """A throwaway git repository whose commits are made from file dictionaries."""

    def __init__(self, test: unittest.TestCase) -> None:
        isolate_git(test)
        scratch = tempfile.TemporaryDirectory(prefix="omp-test-git-")
        test.addCleanup(scratch.cleanup)
        self.path = Path(scratch.name).resolve() / "repo"
        self.path.mkdir()
        self.git("init", "-q", "-b", "main")

    def git(self, *args: str) -> str:
        return run_text(
            ["git", "-C", str(self.path), *args], check=True, timeout=60
        ).stdout.strip()

    def commit(
        self, files: Mapping[str, str | None], repo_config: dict[str, Any] | None = None
    ) -> str:
        """Commit ``files``; ``repo_config`` sections go to the git-excluded repo config."""
        if repo_config is not None:
            write_config(self.path, config(**repo_config))
        for name, text in files.items():
            target = self.path / name
            if text is None:
                target.unlink()
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "fixture")
        return self.git("rev-parse", "HEAD")
