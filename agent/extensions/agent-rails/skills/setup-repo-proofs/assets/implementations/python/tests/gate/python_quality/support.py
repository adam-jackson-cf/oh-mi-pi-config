from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from collections.abc import Callable, Sequence
from pathlib import Path

FIXTURES = Path(__file__).resolve().parent / "fixtures"
GUARDRAIL_RULES = Path(__file__).resolve().parents[5] / "guardrail-rules.json"


def catalogue_contract(rule_id: str) -> dict[str, object]:
    rules = json.loads(GUARDRAIL_RULES.read_text(encoding="utf-8"))["rules"]
    return next(rule["contract"] for rule in rules if rule["id"] == rule_id)


def git_repository_from_fixture(
    test_case: unittest.TestCase, control: str, scenario: str, proofs: str = ""
) -> Path:
    workspace = tempfile.TemporaryDirectory()
    test_case.addCleanup(workspace.cleanup)
    repo_root = Path(workspace.name).resolve() / "repo"
    shutil.copytree(
        FIXTURES / control / scenario,
        repo_root,
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    if proofs:
        write_proofs(repo_root, proofs)
    git(repo_root, "init", "--quiet")
    track_all(repo_root)
    return repo_root


def git(repo_root: Path, *arguments: str) -> None:
    subprocess.run(
        ["git", "-c", "init.defaultBranch=main", "-C", str(repo_root), *arguments],
        capture_output=True,
        env={key: value for key, value in os.environ.items() if not key.startswith("GIT_")},
        check=True,
        timeout=60,
    )


def track_all(repo_root: Path) -> None:
    git(repo_root, "add", "--all", "--force", ".")


def write_proofs(repo_root: Path, text: str) -> None:
    (repo_root / "proofs.toml").write_text(text, encoding="utf-8")


def python_quality(*lines: str, **subtables: Sequence[str]) -> str:
    sections = ["[python_quality]", *lines]
    for name, body in subtables.items():
        sections.extend(["", f"[python_quality.{name}]", *body])
    return "\n".join(sections) + "\n"


def run_cli(main: Callable[[Sequence[str]], int], argv: Sequence[str]) -> tuple[int, str, str]:
    stdout = io.StringIO()
    stderr = io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        exit_code = main(list(argv))
    return exit_code, stdout.getvalue(), stderr.getvalue()
