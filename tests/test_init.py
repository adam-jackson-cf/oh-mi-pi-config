"""guardrails init: drafts the setup config sections outside the repo and writes nothing into it."""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
from test_agentrails_fixture import approval, config, fixture, write_config

from guardrails.commands import cli
from guardrails.commands.init import (
    lsp,
    sections_draft,
)
from guardrails.context.config.house_style import load_house_style
from guardrails.host.process import run_text

pytestmark = pytest.mark.seam

ROOT = Path(__file__).resolve().parents[1]
# Repositories stay unaware of the harness: its names may not appear in what init proposes or prints.
# The git-excluded .agentrails/ directory is the one allowed mention.
HARNESS_NAME = re.compile(r"agent-rails|(?<!\.)\bagentrails\b|harness", re.IGNORECASE)
OFFLINE = ("--offline",)


def clean_environment() -> dict[str, str]:
    return {
        key: value for key, value in os.environ.items() if not key.startswith("GIT_")
    }


def git(repo: Path, *args: str) -> str:
    result = run_text(
        ["git", "-C", str(repo), *args],
        check=False,
        env=clean_environment(),
        timeout=60,
    )
    return result.stdout.strip()


def snapshot(root: Path) -> dict[str, object]:
    """Every file's bytes and mode outside .git, plus the hook path setting."""
    files = {
        str(path.relative_to(root)): (path.read_bytes(), path.stat().st_mode)
        for path in sorted(root.rglob("*"))
        if path.is_file() and ".git" not in path.relative_to(root).parts[:1]
    }
    return {"files": files, "hooksPath": git(root, "config", "--get", "core.hooksPath")}


def proposed(output: str, name: str) -> str:
    """The text init printed for one proposed native config."""
    lines = output.splitlines()
    start = lines.index(f"--- begin {name}") + 1
    return "\n".join(lines[start : lines.index(f"--- end {name}", start)]) + "\n"


class InitCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="omp-init-")
        self.addCleanup(self.temporary.cleanup)
        self.repo = Path(self.temporary.name).resolve() / "repo"
        self.out = Path(self.temporary.name).resolve() / "drafts/sections.json"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        (self.repo / "pyproject.toml").write_text(
            '[project]\nname = "target"\nrequires-python = ">=3.11"\n'
        )
        (self.repo / "scripts").mkdir()
        (self.repo / "scripts/build.py").write_text("")
        self.tool_path = os.environ.get("PATH", "")
        git_only = self.repo.parent / "tools"
        git_only.mkdir()
        git_binary = shutil.which("git")
        assert git_binary is not None
        (git_only / "git").symlink_to(git_binary)
        self.use_path(git_only)

    def use_path(self, *directories: str | Path) -> None:
        search = os.pathsep.join(str(directory) for directory in directories)
        path = mock.patch.dict(os.environ, {"PATH": search})
        path.start()
        self.addCleanup(path.stop)

    def executable(self, name: str, body: str) -> Path:
        path = self.repo.parent / "bin" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(f"#!{sys.executable}\n{body}")
        path.chmod(0o755)
        return path

    def init(
        self, *args: str, offline: bool = True, allow_missing_lsp: bool = True
    ) -> tuple[int, str]:
        output = io.StringIO()
        location = ["--repo", str(self.repo), "--out", str(self.out)]
        with contextlib.redirect_stdout(output):
            code = cli.main([
                "init",
                *location,
                *(OFFLINE if offline else ()),
                *(("--allow-missing-lsp",) if allow_missing_lsp else ()),
                *args,
            ])
        return code, output.getvalue()

    def write(self, relative: str, text: str) -> Path:
        path = self.repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def draft(self) -> dict[str, Any]:
        drafted: dict[str, Any] = json.loads(self.out.read_text())
        return drafted

    def assert_second_run_changes_nothing(self, *args: str) -> None:
        before = snapshot(self.out.parent)
        code, output = self.init(*args)
        assert code == 0, output
        assert "no changes" in output
        assert snapshot(self.out.parent) == before


MAKEFILE = """.PHONY: gate-commit gate-ci
gate-commit:
\t@echo commit
gate-ci: lint
\t@echo ci
check-paths:
\t@echo paths
VAR := value
"""
WORKFLOW = """name: gate
on: [push]
jobs:
  gate:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        name: checkout
  docs:
    name: Build docs
    runs-on: ubuntu-latest
"""


class DraftSectionTests(InitCase):
    def test_drafts_the_setup_sections_outside_and_never_touches_the_repo(
        self,
    ) -> None:
        self.write("Makefile", MAKEFILE)
        self.write(".github/workflows/gate.yml", WORKFLOW)
        before = snapshot(self.repo)
        code, output = self.init()
        assert code == 0, output
        assert snapshot(self.repo) == before
        drafted = self.draft()
        assert tuple(drafted) == sections_draft.SETUP_SECTIONS
        assert drafted["commands"] == {
            "commit": ["make", "gate-commit"],
            "ci": ["make", "gate-ci"],
        }
        assert drafted["houseStyle"] == {"version": load_house_style()["version"]}
        assert drafted["tests"]["command_notes"]["lsp"] == [
            {
                "stack": "python",
                "server": "pyright-langserver",
                "install": lsp.servers()[0].install,
            }
        ]
        assert drafted["tests"]["tiers"]["t1"] == {
            "command": "<test-guidance tier map: command that runs every framework in the tier>"
        }
        assert drafted["tests"]["adapters"][0]["tiers"]["t1"]["selector"] == (
            "<test-guidance tier map: native selector>"
        )
        assert "fill: tests.tiers.t1.command: is missing" in output
        assert "init: drafting from the section template (config outside)" in output
        assert "discovered: make targets: check-paths, gate-ci, gate-commit" in output
        assert (
            "discovered: CI jobs: gate (.github/workflows/gate.yml), Build docs"
            in output
        )
        assert "required checks not read (--offline)" in output
        assert not HARNESS_NAME.search(output), output
        self.assert_second_run_changes_nothing()

    def test_the_repo_config_seeds_the_draft_and_its_values_are_kept(self) -> None:
        values = config(
            checkers={"naming": {"roots": ["src"]}},
            tests={"verification_surface": {"none": True}},
            approvals=[
                *fixture()["approvals"],
                approval("exemption", "verification_surface", "library (ADR-7)"),
            ],
        )
        write_config(self.repo, values)
        settings = self.repo.parent / "settings.json"
        settings.write_text(json.dumps({"naming": {"roots": ["lib"], "extra": 1}}))
        self.write("Makefile", MAKEFILE)
        code, output = self.init("--settings", str(settings))
        assert code == 0, output
        assert "init: drafting from the repo's .agentrails/config.json" in output
        drafted = self.draft()
        assert drafted["commands"] == {
            "commit": ["make", "gate-commit"],
            "ci": ["make", "gate-ci"],
        }
        assert drafted["tests"]["verification_surface"] == {"none": True}
        assert drafted["tests"]["adapters"] == values["tests"]["adapters"]
        assert drafted["checkers"]["naming"] == {"roots": ["src"], "extra": 1}
        assert sections_draft.section_problems(drafted) == []
        assert not [line for line in output.splitlines() if line.startswith("fill:")]

    def test_flags_supply_commands_and_empty_flags_are_refused(self) -> None:
        code, output = self.init(
            "--commit-command", "pre-commit run --all-files", "--ci-command", "just ci"
        )
        assert code == 0, output
        assert self.draft()["commands"] == {
            "commit": ["pre-commit", "run", "--all-files"],
            "ci": ["just", "ci"],
        }
        assert required_fields(output) == []
        for flags in (("--ci-command", " "), ("--commit-command", "")):
            code, output = self.init(*flags)
            assert code == 1
            assert "must not be empty" in output

    def test_an_unknown_flag_is_refused_without_writing_the_draft(self) -> None:
        code, output = self.init("--unknown-flag", "value")
        assert code == 1
        assert "invalid init arguments: " in output
        assert not self.out.exists()

    def test_a_draft_inside_the_repository_is_refused(self) -> None:
        self.out = self.repo / "drafts/sections.json"
        code, output = self.init()
        assert code == 1
        assert "is inside the repository" in output
        assert not self.out.exists()


class RepoControlTests(InitCase):
    def track_gate(self, home: str, names: tuple[str, ...]) -> None:
        for name in names:
            self.write(f"{home}/python_quality/{name}", "# Repository-owned checker.\n")
        self.write("src/target/__init__.py", "")
        git(self.repo, "add", "-A")

    def test_the_repository_s_own_pack_gate_takes_the_rules_its_files_carry(
        self,
    ) -> None:
        self.track_gate("checks/gate", ("code_rules.py", "fanout.py", "scalability.py"))
        code, output = self.init()
        assert code == 0, output
        home = "checks/gate/python_quality"
        quality = [f"{home}/code_rules.py"]
        assert self.draft()["checkers"]["check"]["repo"] == {
            "python": {
                "FANOUT.general": [f"{home}/fanout.py"],
                "FANOUT.large-module": [f"{home}/fanout.py"],
                **dict.fromkeys(
                    ("PYQ200", "PYQ203", "PYQ220", "PYQ221")
                    + ("PYQ230", "PYQ231", "PYQ299"),
                    quality,
                ),
                "PYS000": [f"{home}/scalability.py"],
                "PYS250": [f"{home}/scalability.py"],
            }
        }
        assert (
            f"init: checkers.check.repo.python.FANOUT.general: the repository's own "
            f"{home}/fanout.py carries this rule" in output
        )
        assert not HARNESS_NAME.search(output), output

    def test_a_step_the_config_already_runs_and_untracked_gates_stay(self) -> None:
        values = config(checkers={"check": {"run": ["python-fanout"]}})
        self.track_gate("gate", ("fanout.py", "scalability.py"))
        write_config(self.repo, values)
        self.write("gate/python_quality/code_rules.py", "VALUE = 1\n")
        code, output = self.init()
        assert code == 0, output
        scalability = ["gate/python_quality/scalability.py"]
        assert self.draft()["checkers"]["check"] == {
            "run": ["python-fanout"],
            "repo": {"python": {"PYS000": scalability, "PYS250": scalability}},
        }


class RequiredChecksTests(InitCase):
    """Required checks come from gh; any gh failure is reported, never guessed."""

    def fake_gh(self, script: str) -> None:
        executable = self.executable("gh", script)
        self.use_path(executable.parent, os.environ["PATH"])

    def test_rulesets_and_branch_protection_name_the_required_context(self) -> None:
        self.fake_gh(
            "import json, sys, os\n"
            "assert 'AGENT' not in os.environ\n"
            "args = sys.argv[1:]\n"
            "if args[:2] == ['repo', 'view']:\n"
            "    print(json.dumps({'nameWithOwner': 'o/n', 'defaultBranchRef': {'name': 'main'}}))\n"
            "elif args[1].endswith('rules/branches/main'):\n"
            "    print(json.dumps([{'type': 'required_status_checks', 'parameters': "
            "{'required_status_checks': [{'context': 'verify'}]}}]))\n"
            "else:\n"
            "    sys.stderr.write('HTTP 404'); sys.exit(1)\n"
        )
        with mock.patch.dict(os.environ, {"AGENT": "harness-agent"}):
            code, output = self.init(offline=False)
        assert code == 0, output
        assert "required checks on the default branch: verify" in output
        assert "ci" not in self.draft(), "the Q&A owns the ci section"

    def test_gh_failure_leaves_required_checks_unknown(self) -> None:
        self.fake_gh("import sys\nsys.stderr.write('not logged in'); sys.exit(4)\n")
        code, output = self.init(offline=False)
        assert code == 0, output
        assert "required checks unknown: gh repo view exited 4: not logged in" in output


def required_fields(output: str) -> list[str]:
    return [line for line in output.splitlines() if line.startswith("required:")]


class LanguageNativeConfigTests(InitCase):
    def test_proposes_typescript_go_and_shell_configs(self) -> None:
        self.write("package.json", "{}\n")
        self.write("go.mod", "module example.com/shop\n\ngo 1.24\n")
        self.write("scripts/release.sh", "#!/bin/sh\necho release\n")
        before = snapshot(self.repo)
        code, output = self.init()
        assert code == 0, output
        assert snapshot(self.repo) == before
        for name in (
            "tsconfig.json",
            ".oxlintrc.json",
            ".golangci.json",
            ".shellcheckrc",
            ".editorconfig",
        ):
            assert (
                f"native: proposed {name} (apply it to the repository as a fix)"
                in output
            )
        tsconfig = json.loads(proposed(output, "tsconfig.json"))
        assert tsconfig["compilerOptions"]["exactOptionalPropertyTypes"] is True
        golangci = json.loads(proposed(output, ".golangci.json"))
        assert golangci["formatters"]["settings"]["goimports"]["local-prefixes"] == [
            "example.com/shop"
        ]
        assert "enable=check-set-e-suppressed\n" in proposed(output, ".shellcheckrc")
        assert "[*.{sh,bash,bats}]\nindent_style = space\n" in proposed(
            output, ".editorconfig"
        )
        self.assert_second_run_changes_nothing()

    def test_proposed_oxlint_config_is_read_by_the_pinned_oxlint(self) -> None:
        self.write("package.json", "{}\n")
        code, output = self.init()
        assert code == 0, output
        oxlintrc = self.out.parent / "proposed.oxlintrc.json"
        oxlintrc.write_text(proposed(output, ".oxlintrc.json"))
        source = self.write(
            "wide.ts",
            "export function wide(a: number, b: number, c: number, d: number, e: number, f: number): number {\n  return a + b + c + d + e + f;\n}\n",
        )
        result = run_text(
            [
                str(ROOT / "node_modules/.bin/oxlint"),
                "-c",
                str(oxlintrc),
                str(source),
            ],
            env={**os.environ, "PATH": self.tool_path},
            timeout=60,
            check=False,
        )
        assert result.returncode == 1, result.stdout + result.stderr
        assert "eslint(max-params)" in result.stdout

    def test_a_shell_only_repo_by_suffix_or_shebang_gets_the_shell_configs(
        self,
    ) -> None:
        for path, text in (
            ("bin/run.zsh", "#!/bin/zsh\nprint ok\n"),
            (".githooks/pre-commit", "#!/usr/bin/env bash\nexec make check\n"),
        ):
            with self.subTest(path=path):
                script = self.write(path, text)
                git(self.repo, "add", path)
                code, output = self.init()
                git(self.repo, "rm", "-q", "--cached", path)
                script.unlink()
                assert code == 0, output
                for name in (".shellcheckrc", ".editorconfig"):
                    assert (
                        f"native: proposed {name} (apply it to the repository as a fix)"
                        in output
                    )


if __name__ == "__main__":
    unittest.main()
