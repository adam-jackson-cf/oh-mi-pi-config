"""TEST.user-data-guard and TEST.t1-isolation (network-none prefix) of guard-run."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path
from typing import Any

import pytest

from guardrails.checker.real_home import changed_entries, snapshot
from guardrails.commands.guard_run import command

pytestmark = pytest.mark.fast


def python(code: str) -> list[str]:
    return [sys.executable, "-c", code]


class GuardRunCase(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory(prefix="omp-environment-")
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name)
        self.repo = root / "repo"
        self.repo.mkdir()
        self.real_home = root / "real-home"
        (self.real_home / ".config/app").mkdir(parents=True)
        (self.real_home / ".config/app/settings.json").write_text(
            "{}", encoding="utf-8"
        )
        (self.real_home / ".cache").mkdir()
        patcher = unittest.mock.patch.dict(os.environ, {"HOME": str(self.real_home)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.repo_config = {"checkers": {"guard_run": {"watch": [".config/app"]}}}

    def guard(
        self, argv: list[str], repo_config: dict[str, Any] | None = None
    ) -> list[Any]:
        return command.run(
            self.repo, self.repo_config if repo_config is None else repo_config, argv
        )


class GuardRunTests(GuardRunCase):
    def test_missing_watch_list_is_a_finding(self) -> None:
        findings = self.guard(["--", *python("pass")], {})
        assert [finding.rule_id for finding in findings] == ["TEST.user-data-guard"]
        assert "watch" in findings[0].message

    def test_network_none_without_prefix_is_a_fast_tier_isolation_finding(self) -> None:
        findings = self.guard(["--network-none", "--", *python("pass")])
        assert [finding.rule_id for finding in findings] == ["TEST.t1-isolation"]


def test_watch_snapshot_reports_changes_inside_its_scope(tmp_path: Path) -> None:
    watched = [".config/app"]
    ignore = [".config/app/*.log"]
    app = tmp_path / ".config/app"
    app.mkdir(parents=True)
    settings = app / "settings.json"
    settings.write_text("{}")
    before = snapshot(tmp_path, watched, ignore)
    settings.write_text('{"changed": true}')
    (app / "new.db").touch()
    (app / "history.log").touch()
    (tmp_path / "unwatched.txt").touch()
    after = snapshot(tmp_path, watched, ignore)
    assert sorted(changed_entries(before, after)) == [
        "added .config/app/new.db",
        "modified .config/app/settings.json",
    ]


if __name__ == "__main__":
    unittest.main()
