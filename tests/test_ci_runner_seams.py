import json
import os
import sys
from pathlib import Path

import pytest

from guardrails.host.process import run_text

pytestmark = pytest.mark.seam

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/ci_runner.py"
REPO = "owner/repo"
SHA = "a" * 40


def test_configured_command_substitutes_placeholders_and_passes_exit_code(
    tmp_path: Path,
) -> None:
    record = tmp_path / "argv"
    command = [
        "/bin/sh",
        "-c",
        'printf "%s\\n" "$@" > "$0"; exit 7',
        str(record),
        "{repo}",
        "sha={sha}",
        "--timeout",
        "{timeout}",
        "--tail",
        "{tail}",
        "{other}",
    ]
    config = tmp_path / "ci-runners.json"
    config.write_text(
        json.dumps({
            "schemaVersion": 1,
            "runners": {
                "fake": {
                    "submit": None,
                    "wait": command,
                    "status": None,
                    "logs": None,
                    "timeout": 60,
                }
            },
        })
    )
    result = run_text(
        [
            sys.executable,
            str(SCRIPT),
            "wait",
            "fake",
            REPO,
            SHA,
            "--timeout",
            "90",
            "--tail",
            "15",
        ],
        env={**os.environ, "OMP_CI_RUNNERS": str(config)},
        timeout=30,
    )
    assert result.returncode == 7
    assert record.read_text().splitlines() == [
        REPO,
        "sha=" + SHA,
        "--timeout",
        "90",
        "--tail",
        "15",
        "{other}",
    ]


def test_gh_failure_is_error_without_echoing_output(tmp_path: Path) -> None:
    gh = tmp_path / "gh"
    gh.write_text("#!/bin/sh\necho private-stdout\necho private-stderr >&2\nexit 4\n")
    gh.chmod(0o755)
    config = tmp_path / "ci-runners.json"
    config.write_text(
        json.dumps({
            "schemaVersion": 1,
            "runners": {
                "github-actions": {
                    "submit": None,
                    "wait": None,
                    "status": None,
                    "logs": None,
                    "timeout": 60,
                }
            },
        })
    )
    result = run_text(
        [
            sys.executable,
            str(SCRIPT),
            "wait",
            "github-actions",
            REPO,
            SHA,
            "--context",
            "gate",
        ],
        env={
            **os.environ,
            "OMP_CI_RUNNERS": str(config),
            "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        },
        timeout=30,
    )
    assert result.returncode == 1
    assert "failed with exit code 4" in result.stderr
    assert "private-" not in result.stdout + result.stderr
