from __future__ import annotations

import contextlib
import copy
import io
import json
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path
from typing import Any

import pytest
from test_agentrails_fixture import fixture, write_config
from test_cli import CONTRACT_SUBCOMMANDS, ROOT

from guardrails.commands import cli
from guardrails.context.config import adapter_declarations, validator
from guardrails.host.process import run_text

pytestmark = pytest.mark.seam


ENGINE = ROOT / "agent/extensions/agent-rails/engine"


class CliCase(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory(prefix="omp-cli-")
        self.addCleanup(scratch.cleanup)
        self.repo = Path(scratch.name).resolve() / "repo"
        self.repo.mkdir()

    def run_cli(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def write_config(self, config: dict[str, Any]) -> None:
        if not (self.repo / ".git").exists():
            run_text(["git", "init", "-q", str(self.repo)], check=True, timeout=60)
        write_config(self.repo, config)

    def located(self, *args: str) -> tuple[str, ...]:
        return (*args[:1], "--repo", str(self.repo), *args[1:])


class CliTests(CliCase):
    def test_subcommand_help_needs_no_config_or_pytest_extra(self) -> None:
        probe = """
import contextlib
import io
import json
import sys

sys.modules["pytest"] = None
sys.modules["ast_grep_py"] = None
from guardrails.commands import cli

results = {}
for args in json.loads(sys.argv[1]):
    with contextlib.redirect_stdout(io.StringIO()) as out:
        try:
            code = cli.main(args)
        except SystemExit as exit:
            code = exit.code
    results[args[0]] = [code, out.getvalue()]
print(json.dumps(results))
"""
        commands = [
            self.located(name, "--help")
            for name in sorted(CONTRACT_SUBCOMMANDS - {"adapter", "shadow-review"})
        ]
        commands.append(("shadow-review", "--help"))
        result = run_text(
            [sys.executable, "-c", probe, json.dumps(commands)],
            cwd=ENGINE,
            check=True,
            timeout=60,
        )
        outputs = json.loads(result.stdout)
        assert set(outputs) == {args[0] for args in commands}
        for name, (code, out) in outputs.items():
            with self.subTest(subcommand=name):
                assert code == 0
                assert name in out
                assert "does not exist" not in out
        shadow = outputs["shadow-review"][1]
        assert all(
            word in shadow
            for word in ("export", "import", "report", "inspector", "--machine")
        )

    def test_checker_modules_are_imported_only_when_their_subcommand_runs(self) -> None:
        probe = (
            "import sys; from guardrails.commands import cli; "
            "listed = {m for item in cli.SUBCOMMANDS.values() for m in item.modules}; "
            "print(sorted(listed & set(sys.modules) - {'guardrails.context.config.section_schema'}))"
        )
        result = run_text(
            [sys.executable, "-c", probe], cwd=ENGINE, check=True, timeout=60
        )
        assert result.stdout.strip() == "[]"


class ConfigCliTests(CliCase):
    def test_a_missing_or_invalid_config_refuses_every_checker(self) -> None:
        code, out, err = self.run_cli(*self.located("naming"))
        assert (code, out) == (2, "")
        assert err.startswith("config outside: ") or err.startswith("config missing: ")
        broken = fixture()
        broken["tests"]["adapters"][0]["name"] = "TBD"
        self.write_config(broken)
        code, out, err = self.run_cli(*self.located("naming"))
        assert (code, out) == (2, "")
        assert err.startswith("config invalid: tests.adapters[0].name: ")

    def test_gates_rules_switch_off_single_code_check_rules(self) -> None:
        config = fixture()
        self.write_config(config)
        (self.repo / "src/ledger").mkdir(parents=True)
        (self.repo / "src/ledger/TBD_misc.py").write_text("x = 1\n")
        code, out, _ = self.run_cli(*self.located("naming"), "--all")
        assert code == 1
        reported = {
            line.split(": ")[1]
            for line in out.splitlines()
            if not line.startswith("remediation ") and line.count(": ") >= 2
        }
        assert reported <= validator.code_check_rules(), reported
        off = copy.deepcopy(config)
        off["gates"]["rules"] = dict.fromkeys(sorted(reported), False)
        self.write_config(off)
        assert self.run_cli(*self.located("naming"), "--all")[:2] == (
            0,
            "naming: ok\n",
        )

    def test_unknown_subcommand_and_missing_adapter_are_usage_errors(self) -> None:
        assert self.run_cli("lint-everything")[0] == 2
        config = fixture()
        self.write_config(config)
        with unittest.mock.patch.object(
            adapter_declarations,
            "names",
            return_value=["framework_without_adapter"],
        ):
            code, _, err = self.run_cli(
                *self.located("adapter"), "framework_without_adapter", "lint"
            )
        assert code == 2
        assert "cannot import guardrails.commands.adapters" in err

    def test_adapter_takes_a_declared_adapter_name_first(self) -> None:
        self.write_config(fixture())
        for argv in ([], ["vitest", "lint"], ["lint"]):
            with self.subTest(argv=argv):
                code, out, _ = self.run_cli(*self.located("adapter"), *argv)
                assert code == 1
                assert (
                    "adapter takes one of the config's tests.adapters ['pytest']" in out
                )


PACK_FILES: dict[str, dict[str, str]] = {
    "python": {"src/shop/cart.py": "VALUE = 1\n"},
    "typescript": {"web/cart.ts": "export const total = 1;\n"},
    "javascript": {"web/cart.mjs": "export const total = 1;\n"},
    "go": {"svc/cart.go": "package svc\n"},
    "shell script": {"bin/deploy": "#!/usr/bin/env bash\necho deploy\n"},
    "shell source": {"scripts/run.sh": "echo run\n"},
}
PYTHON_STEP_RULES = ("FANOUT.", "PYQ", "PYS")


class CheckPackTests(CliCase):
    def repository(self, name: str, files: dict[str, str]) -> Path:
        self.repo = self.repo.parent / name.replace(" ", "-")
        run_text(["git", "init", "-q", str(self.repo)], check=True, timeout=60)
        for path, text in files.items():
            target = self.repo / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
        run_text(["git", "-C", str(self.repo), "add", "-A"], check=True, timeout=60)
        return self.repo

    def check_rules(self) -> set[str]:
        _, out, _ = self.run_cli(*self.located("check"))
        return {
            line.split(": ")[1]
            for line in out.splitlines()
            if not line.startswith("remediation ") and line.count(": ") >= 2
        }

    def test_default_steps_judge_only_the_language_packs_the_repository_has(
        self,
    ) -> None:
        for name, files in PACK_FILES.items():
            with self.subTest(pack=name):
                self.repository(name, files)
                self.write_config(fixture())
                python_rules = {
                    rule
                    for rule in self.check_rules()
                    if rule.startswith(PYTHON_STEP_RULES)
                }
                assert ("FANOUT.general" in python_rules) == (name == "python")
                assert python_rules == set() or name == "python"

    def test_python_outside_the_owned_code_brings_no_python_steps(self) -> None:
        files = {
            **PACK_FILES["typescript"],
            "node_modules/lib/setup.py": "VALUE = 1\n",
            "third_party/vendored.py": "VALUE = 1\n",
        }
        self.repository("excluded", files)
        values = fixture()
        values["checkers"] = {"check": {"exclude": ["third_party/**"]}}
        self.write_config(values)
        assert not any(
            rule.startswith(PYTHON_STEP_RULES) for rule in self.check_rules()
        )

    def test_a_script_s_pack_comes_from_its_staged_shebang(self) -> None:
        values = fixture()
        values["checkers"] = {"check": {"run": ["python-subprocess-timeouts"]}}
        for staged, working, have in (
            ("#!/usr/bin/env bash\necho deploy\n", "deploy notes\n", "['shell']"),
            (
                "deploy notes\n",
                "#!/usr/bin/env bash\necho deploy\n",
                "no language pack",
            ),
        ):
            with self.subTest(staged=staged):
                self.repository("script", {"bin/deploy": staged})
                (self.repo / "bin/deploy").write_text(working)
                self.write_config(values)
                _, out, _ = self.run_cli(*self.located("config-check"))
                assert json.loads(out)["problems"] == [
                    "checkers.check.run: names steps ['python-subprocess-timeouts'] "
                    f"for language packs this repository lacks (it has {have}); "
                    "remove them"
                ]

    def test_config_check_refuses_a_run_step_or_repo_rule_for_a_missing_pack(
        self,
    ) -> None:
        values = fixture()
        values["checkers"] = {
            "check": {
                "run": ["python-fanout", "surface-lint"],
                "repo": {"python": {"PYS250": ["gate/python_quality/scalability.py"]}},
            }
        }
        for name, problems in (
            (
                "typescript",
                [
                    "checkers.check.run: names steps ['python-fanout'] for language "
                    "packs this repository lacks (it has ['typescript']); remove them",
                    "checkers.check.repo: names language packs ['python'] this "
                    "repository lacks (it has ['typescript']); remove them",
                ],
            ),
            ("python", []),
        ):
            with self.subTest(pack=name):
                self.repository(name, PACK_FILES[name])
                self.write_config(values)
                code, out, _ = self.run_cli(*self.located("config-check"))
                assert json.loads(out)["problems"] == problems
                assert code == (1 if problems else 0)


if __name__ == "__main__":
    unittest.main()
