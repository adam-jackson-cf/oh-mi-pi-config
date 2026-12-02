import contextlib
import io
import json
import os
import re
import runpy
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from test_agentrails_fixture import config, write_config
from test_decision_store import (
    no_unclosed_connections as no_unclosed_connections,
)
from test_rails_kernel import rails_kernel

from guardrails.host.process import run_text

# A sqlite3 connection left open fails the test where it is freed, and the guard fixture finds the rest.
pytestmark = [
    pytest.mark.seam,
    pytest.mark.filterwarnings("error::ResourceWarning"),
    pytest.mark.filterwarnings("error::pytest.PytestUnraisableExceptionWarning"),
]


@pytest.fixture(autouse=True)
def isolated_decision_store(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every test writes the decision store under a temporary agent dir, never the real one."""
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path_factory.mktemp("agent")))


ORIGIN = "https://github.com/Example-Owner/Example-Repo.git"


RED_AT_BASE = "from pathlib import Path\nassert Path('value').read_text() == 'fixed', 'expected fixed'\n"


MAP_PATH = "docs/features"


MAPPED = [
    "proof.py",
    "-proof",
    "second.py",
    "later.py",
    "journey.py",
    *(f"proof{n}.py" for n in range(17)),
]


def git(repo: Path, *args: str) -> str:
    return run_text(
        ["git", "-C", str(repo), *args], timeout=60, check=True
    ).stdout.strip()


class RunCheckTests(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.tmp = Path(scratch.name)

    def test_run_check_strips_harness_variables_from_repo_commands(self) -> None:
        probe = [
            sys.executable,
            "-c",
            "import os; print(repr(os.environ.get('AGENT')), "
            "repr(os.environ.get('UV_PROJECT_ENVIRONMENT')), os.environ.get('KEEP'))",
        ]
        with patch.dict(
            os.environ,
            {
                "AGENT": "1",
                "UV_PROJECT_ENVIRONMENT": "/harness/.venv-engine",
                "KEEP": "kept",
            },
        ):
            ok, out = rails_kernel.run_check(probe, self.tmp)
            assert os.environ["AGENT"] == "1", (
                "the harness's own environment is unchanged"
            )
        assert ok
        assert out.strip() == "None None kept"

    def test_run_check_preserves_process_diagnostics(self) -> None:
        for code in (0, 1):
            with self.subTest(code=code):
                cmd = [
                    sys.executable,
                    "-c",
                    f"import sys; print('data'); print('status', file=sys.stderr); sys.exit({code})",
                ]
                ok, output = rails_kernel.run_check(cmd, self.tmp)
                assert ok == (code == 0)
                assert output == "data\nstatus\n"


DECIDE = (
    Path(__file__).resolve().parents[1] / "agent/extensions/agent-rails/lib/decide.py"
)


class JudgmentConfigTests(unittest.TestCase):
    """The repo config a cwd resolves to (judgment_config) and the rail entry, lib/decide.py,
    which runs the registry bridge under it."""

    def setUp(self) -> None:
        environment = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith("GIT_") and k != "TYPESAFE_BASE_URL"
        }
        environment.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        env = patch.dict(os.environ, environment, clear=True)
        env.start()
        self.addCleanup(env.stop)
        scratch = tempfile.TemporaryDirectory(prefix="omp-judgment-config-")
        self.addCleanup(scratch.cleanup)
        self.tmp = Path(scratch.name).resolve()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        git(self.repo, "config", "user.email", "judgment@example.test")
        git(self.repo, "config", "user.name", "Judgment Test")
        git(self.repo, "remote", "add", "origin", ORIGIN)
        git(self.repo, "commit", "--allow-empty", "-qm", "base")
        self.main = runpy.run_path(str(DECIDE))["main"]

    def bridge(self, cwd: Path, *argv: str) -> tuple[int, Any]:
        out = io.StringIO()
        with contextlib.chdir(cwd), patch("sys.stdout", out):
            code = self.main(list(argv))
        return code, json.loads(out.getvalue())

    def store(self, sql: str) -> list[dict[str, Any]]:
        path = Path(os.environ["PI_CODING_AGENT_DIR"]) / "agent-rails/agent-rails.db"
        with closing(sqlite3.connect(path)) as connection:
            connection.row_factory = sqlite3.Row
            return [dict(row) for row in connection.execute(sql)]

    def test_rail_entry_runs_the_registry_of_the_shipped_judgments(self) -> None:
        for name, question in (
            ("extension-impact", "impact"),
            ("in-scope", "ask_first"),
            ("implementation-integrity", "weakens_verification"),
            ("completion-evidence", "evidence_gap"),
        ):
            with self.subTest(name=name):
                code, asked = self.bridge(self.tmp, "questions", name)
                assert code == 0
                assert asked["model"] == "typesafe/jev-1.14.0"
                assert list(asked["questions"]) == [question]
                thresholds = json.loads(
                    (
                        DECIDE.parents[1] / "judgments" / name / "thresholds.json"
                    ).read_text()
                )
                assert thresholds["wired"] is True
                wiring = thresholds.get("wiring") or thresholds["framing"]["wiring"]
                assert "enforced from the start" in wiring
                assert "not wired" not in json.dumps(thresholds)

    def test_an_unconfigured_cwd_uses_global_modes(self) -> None:
        bare = self.tmp / "bare.git"
        git(self.tmp, "init", "-q", "--bare", str(bare))
        for cwd in (self.tmp, self.repo, bare):
            with self.subTest(cwd=cwd.name):
                assert rails_kernel.judgment_config(cwd) is None
                code, asked = self.bridge(cwd, "questions", "implementation-integrity")
                assert (code, list(asked["questions"])) == (0, ["weakens_verification"])

    def test_a_worktree_cwd_resolves_the_main_checkout_overrides(self) -> None:
        overrides = {
            "implementation-integrity/weakens_verification": {"enabled": False},
            "completion-evidence/evidence_gap": {"enabled": True, "mode": "shadow"},
        }
        write_config(self.repo, config(judgments=overrides))
        linked = self.tmp / "linked"
        git(self.repo, "worktree", "add", "-qb", "linked", str(linked))
        self.addCleanup(git, self.repo, "worktree", "remove", "--force", str(linked))
        resolved = rails_kernel.judgment_config(linked)
        assert resolved is not None
        assert resolved["judgments"] == overrides
        assert self.bridge(linked, "questions", "implementation-integrity") == (
            0,
            {"judgment": "implementation-integrity", "off": True},
        )
        request = self.tmp / "request.json"
        request.write_text(
            json.dumps({
                "state": {"work_request": {"title": "x"}},
                "answers": {"evidence_gap": {"type": "bool", "bool": 0.95}},
                "model": rails_kernel.load_judgment("completion-evidence").model,
                "context": {"trigger": "pr", "repo": "example-owner/example-repo"},
            })
        )
        code, record = self.bridge(
            linked, "record", "completion-evidence", str(request)
        )
        assert code == 0, record
        assert (record["outcomes"], record["modes"]) == (
            {"evidence_gap": "yes"},
            {"evidence_gap": "shadow"},
        )
        assert [
            row["mode"]
            for row in self.store(
                "SELECT mode FROM decisions WHERE judgment = 'completion-evidence'"
            )
        ] == ["shadow"]
        assert [
            row["mode"]
            for row in self.store(
                "SELECT mode FROM questions WHERE judgment = 'completion-evidence'"
            )
        ] == ["enforced"], "the questions table keeps the global mode"

    def test_an_invalid_config_refuses_instead_of_falling_back(self) -> None:
        path = write_config(self.repo, config())
        path.write_text("{")
        with pytest.raises(
            rails_kernel.RailsKernelError,
            match=re.escape("(.agentrails/config.json invalid)"),
        ):
            rails_kernel.judgment_config(self.repo)
        code, refused = self.bridge(self.repo, "questions", "in-scope")
        assert code == 1
        assert "is not onboarded" in refused["error"]


if __name__ == "__main__":
    unittest.main()
