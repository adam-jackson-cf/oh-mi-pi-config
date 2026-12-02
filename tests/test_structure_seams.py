from __future__ import annotations

import contextlib
import copy
import io
import itertools
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from test_agentrails_fixture import config, write_config
from test_git_fixture import FixtureRepo
from test_structure import CLEAN

from guardrails.commands import cli
from guardrails.commands.structure_naming import layout, path_check
from guardrails.foundation.findings import STRUCTURE_GUIDANCE, remediations

pytestmark = pytest.mark.seam


class CheckerCase(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = FixtureRepo(self)
        self.repo = self.fixture.path
        self.repo_config = copy.deepcopy(CLEAN["config"])
        self.fixture.commit(CLEAN["files"])

    def write(self, path: str, text: str = "") -> None:
        target = self.repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)


class CheckerCliTests(CheckerCase):
    def write_repo_config(self) -> None:
        write_config(self.repo, config(**self.repo_config))

    def test_rails_state_folders_are_never_scanned(self) -> None:
        self.write_repo_config()
        self.write(".agentrails/owner-state.md", "local owner state\n")
        for name in ("structure", "naming", "path-check"):
            with self.subTest(name=name):
                assert self.run_cli(name, "--all") == (0, f"{name}: ok\n")

    def test_cli_runs_the_checkers_against_the_repo_config(self) -> None:
        self.write_repo_config()
        for name in ("structure", "naming", "path-check"):
            with self.subTest(name=name):
                assert self.run_cli(name) == (0, f"{name}: ok\n")
        self.write("src/orders/engine/misc.py")
        code, out = self.run_cli("naming")
        assert code == 1
        assert "src/orders/engine/misc.py: NAME.conventions:" in out

    def run_cli(self, name: str, *paths: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main([
                name,
                "--repo",
                str(self.repo),
                *paths,
            ])
        return code, out.getvalue()

    def test_path_check_reports_one_actionable_line_per_named_path(self) -> None:
        self.write_repo_config()
        self.write("src/orders/engine/misc.py")
        assert self.run_cli("path-check", "src/orders/engine/runner.py")[0] == 0
        code, out = self.run_cli("path-check", "src/orders/engine/misc.py")
        assert code == 1
        *lines, guidance, link = out.splitlines()
        assert lines
        assert all(line.startswith("src/orders/engine/misc.py: ") for line in lines)
        assert guidance.startswith("remediation NAME.conventions: root cause: ")
        assert link == f"structure and naming guidance: {STRUCTURE_GUIDANCE}"

    def test_native_import_direction_checks_non_python_sources(self) -> None:
        source = "src/orders/engine/runner.ts"
        self.write(source, "export const ready = true;\n")
        scopes: tuple[dict[str, Any], ...] = (
            {"scan": ["src/**/*.ts"]},
            {"source_root": "src"},
        )
        for scope, exit_code in itertools.product(scopes, (1, 0)):
            self.repo_config["structure"]["import_direction"] = {
                **scope,
                "native": {
                    "command": [
                        sys.executable,
                        "-c",
                        f"raise SystemExit({exit_code})",
                    ],
                    "timeout_s": 5,
                    "cwd": ".",
                },
            }
            self.write_repo_config()
            for name in ("path-check", "structure"):
                with self.subTest(scope=scope, exit_code=exit_code, command=name):
                    code, out = self.run_cli(name, source)
                    assert code == exit_code
                    if exit_code:
                        assert f"{source}: STRUCT.dependency-direction:" in out
                    else:
                        assert out == f"{name}: ok\n"

    def test_native_import_direction_ignores_paths_outside_scan(self) -> None:
        self.repo_config["structure"]["import_direction"] = {
            "scan": ["src/**/*.ts"],
            "native": {
                "command": [sys.executable, "-c", "raise SystemExit(1)"],
                "timeout_s": 5,
            },
        }
        self.write_repo_config()
        for name in ("path-check", "structure"):
            with self.subTest(command=name):
                assert self.run_cli(name, "src/orders/engine/runner.py") == (
                    0,
                    f"{name}: ok\n",
                )

    def test_native_import_direction_checks_inventory_without_arguments(self) -> None:
        source = "src/orders/engine/runner.ts"
        self.write(source, "export const ready = true;\n")
        self.repo_config["structure"]["import_direction"] = {
            "scan": ["src/**/*.ts"],
            "native": {
                "command": [sys.executable, "-c", "raise SystemExit(1)"],
                "timeout_s": 5,
            },
        }
        self.write_repo_config()
        for name in ("path-check", "structure"):
            with self.subTest(command=name):
                code, out = self.run_cli(name)
                assert code == 1
                assert out.splitlines() == [
                    f"{source}: STRUCT.dependency-direction: repository import contracts failed; "
                    f"run {sys.executable} -c raise SystemExit(1) and remove forbidden edges",
                    "remediation STRUCT.dependency-direction: "
                    + remediations()["STRUCT.dependency-direction"].render(),
                    f"structure and naming guidance: {STRUCTURE_GUIDANCE}",
                ]

    def test_check_rejects_automatic_whole_repo_naming_and_structure(self) -> None:
        for step in ("structure", "naming", "path-check"):
            with self.subTest(step=step):
                self.repo_config["checkers"]["check"] = {"run": [step]}
                self.write_repo_config()
                code, out = self.run_cli("check")
                assert (code, out) == (2, ""), "config-check refuses the unknown step"

    def test_check_steps_come_from_a_fixed_list_and_record_findings_always_show(
        self,
    ) -> None:
        self.repo_config["checkers"]["check"] = {
            "run": ["diff-check"],
            "exclude": ["**"],
        }
        self.write_repo_config()
        assert self.run_cli("check") == (2, ""), "config-check refuses the unknown step"
        self.repo_config["checkers"]["check"] = {}
        self.write_repo_config()
        code, out = self.run_cli("check", "src")
        assert code == 1
        assert "check takes no paths and only --all" in out

    def test_check_runs_an_explicit_usable_step(self) -> None:
        self.repo_config["checkers"]["check"] = {
            "run": ["python-subprocess-timeouts"],
            "repo": {"python": {"PYS250": ["src/orders/cli/main.py"]}},
        }
        self.write_repo_config()
        assert self.run_cli("check") == (0, "check: ok\n")

    def test_a_rule_a_repo_control_carries_is_never_judged_on_its_pack_s_files(
        self,
    ) -> None:
        self.write("src/orders/contract/fetch.py", "import requests.adapters\n")
        self.write("scratch/notes.txt")
        self.write_repo_config()
        for name in ("structure", "path-check"):
            with self.subTest(name=name):
                _, out = self.run_cli(name, "--all")
                assert (
                    "src/orders/contract/fetch.py: STRUCT.dependency-direction" in out
                )
        self.write("src/orders/engine/clock.go", "package engine\n")
        self.fixture.commit({})
        carried = {"STRUCT.dependency-direction": ["pyproject.toml"]}
        for pack, judged in (("python", False), ("go", True)):
            self.repo_config["checkers"]["check"] = {"repo": {pack: carried}}
            self.write_repo_config()
            for name in ("structure", "path-check"):
                with self.subTest(name=name, pack=pack):
                    _, out = self.run_cli(name, "--all")
                    assert (
                        "src/orders/contract/fetch.py: STRUCT.dependency-direction"
                        in out
                    ) == judged
                    assert "scratch/: STRUCT.folder-placement" in out

    def test_check_refuses_repo_controls_it_cannot_trust(self) -> None:
        main = ["src/orders/cli/main.py"]
        cases = {
            "every rule of a run step carried": (
                {
                    "run": ["python-scalability"],
                    "repo": {"python": {"PYS000": main, "PYS250": main}},
                },
                "checkers.check.run lists ['python-scalability'], whose every rule "
                "the repository's controls carry",
            ),
            "missing control": (
                {"repo": {"python": {"PYS250": [*main, "checks/absent.py"]}}},
                "checkers.check.repo.python.PYS250 names checks/absent.py, which is "
                "not in the repository",
            ),
        }
        for name, (check, expected) in cases.items():
            with self.subTest(name=name):
                self.repo_config["checkers"]["check"] = check
                self.write_repo_config()
                code, out = self.run_cli("check")
                assert code == 1
                assert (
                    f".agentrails/config.json#checkers: CONFIG.complete: {expected}"
                    in out
                )

    def test_check_reports_python_settings_only_when_no_running_step_reads_them(
        self,
    ) -> None:
        main = ["src/orders/cli/main.py"]
        every = dict.fromkeys(
            ("FANOUT.general", "FANOUT.large-module", "PYS000", "PYS250")
            + ("PYQ200", "PYQ203", "PYQ220", "PYQ221", "PYQ230", "PYQ231", "PYQ299"),
            main,
        )
        self.repo_config["checkers"]["python"] = {"maintained_roots": ["src"]}
        partial = {rule: files for rule, files in every.items() if rule != "PYS250"}
        cases: list[tuple[dict[str, Any], bool]] = [
            ({"repo": {"python": every}}, True),
            ({"run": ["adapter lint"]}, True),
            ({"repo": {"python": partial}}, False),
            ({"run": ["python-subprocess-timeouts"], "repo": {"python": every}}, False),
        ]
        for check, unread in cases:
            with self.subTest(check=check):
                self.repo_config["checkers"]["check"] = check
                self.write_repo_config()
                _, out = self.run_cli("check")
                assert ("checkers.python is read by no step that runs here" in out) == (
                    unread
                )


def test_path_check_reports_a_directory_outside_git_as_a_gate_failure() -> None:
    with tempfile.TemporaryDirectory(prefix="omp-path-check-") as scratch:
        found = path_check.run(Path(scratch), {}, [])
    assert [(finding.rule_id, finding.path) for finding in found] == [
        ("GATE.path-check", ".")
    ]


class PackagePlacementSeams(CheckerCase):
    def findings(
        self, module: ModuleType, argv: list[str] | None = None
    ) -> set[tuple[str, str]]:
        return {
            (item.rule_id, item.path)
            for item in module.run(self.repo, self.repo_config, argv or [])
        }

    def package_placement(
        self, module: ModuleType, argv: list[str] | None = None
    ) -> set[tuple[str, str]]:
        rules = {"STRUCT.runtime-data-placement", "STRUCT.entry-point-placement"}
        return {item for item in self.findings(module, argv) if item[0] in rules}

    def test_package_placement_judges_only_added_paths(self) -> None:
        self.write("src/orders/engine/legacy.yaml")
        self.fixture.commit({})
        self.write("src/orders/engine/added.yaml")
        for module in (layout, path_check):
            assert self.package_placement(
                module, ["--event", "edit", "src/orders/engine"]
            ) == {("STRUCT.runtime-data-placement", "src/orders/engine/added.yaml")}
