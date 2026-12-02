from __future__ import annotations

import ast
import copy
import json
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from test_agentrails_fixture import (
    exception as agentrails_exception,
)

from guardrails.commands.python_policy import (
    fanout,
    quality,
    scalability,
    settings,
    subprocess_timeouts,
)
from guardrails.foundation.findings import Finding

pytestmark = pytest.mark.fast


ROOT = Path(__file__).resolve().parents[1]


FIXTURE = json.loads((ROOT / "tests/fixtures/python_policy/shop-repo.json").read_text())
DYNAMIC_IMPORT = (
    "import importlib\n\n\ndef load(name):\n    return importlib.import_module(name)\n"
)


CHECKERS: dict[str, Callable[[Path, dict[str, Any], list[str]], list[Finding]]] = {
    "quality": quality.run,
    "scalability": scalability.run,
    "fanout": fanout.run,
}


def merged_settings(base: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = {**merged[key], **value}
        else:
            merged[key] = value
    return merged


class ShopRepo:
    def __init__(
        self,
        test: unittest.TestCase,
        files: dict[str, Any] | None = None,
        settings: dict[str, Any] | None = None,
    ) -> None:
        directory = tempfile.TemporaryDirectory()
        test.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        for relpath, text in {**FIXTURE["files"], **(files or {})}.items():
            target = self.path / relpath
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        self.repo_config = copy.deepcopy(FIXTURE["config"])
        python = self.repo_config["checkers"]["python"]
        self.repo_config["checkers"]["python"] = merged_settings(python, settings or {})

    def run(self, checker: str, *argv: str) -> list[Finding]:
        return run_with_inventory(
            CHECKERS[checker], self.path, self.repo_config, list(argv)
        )


def run_with_inventory(
    checker: Callable[[Path, dict[str, Any], list[str]], list[Finding]],
    repo: Path,
    config: dict[str, Any],
    argv: list[str],
) -> list[Finding]:
    inventory = sorted(
        path.relative_to(repo).as_posix() for path in repo.rglob("*") if path.is_file()
    )
    with patch.object(settings, "repo_paths", return_value=inventory):
        return checker(repo, config, argv)


def rules_at(findings: list[Any]) -> set[tuple[str, str]]:
    return {(item.rule_id, item.path) for item in findings}


class ConfiguredCleanRepoTests(unittest.TestCase):
    def test_configured_repository_passes_every_python_policy_checker(self) -> None:
        repo = ShopRepo(self)
        for checker in CHECKERS:
            with self.subTest(checker=checker):
                assert repo.run(checker) == []

    def test_each_planted_violation_is_reported_at_its_path(self) -> None:
        for case in FIXTURE["violations"]:
            label = f"{case['rule']} {case['path']} {case['note']}".strip()
            with self.subTest(label):
                repo = ShopRepo(self, case["files"], case["settings"])
                findings = repo.run(case["checker"])
                assert (case["rule"], case["path"]) in rules_at(findings), findings
                for item in findings:
                    assert item.fix, item


class FailClosedDefaultTests(unittest.TestCase):
    def test_without_settings_quality_and_fanout_ask_for_their_roots(self) -> None:
        repo = ShopRepo(self)
        repo.repo_config = {
            "tests": {"public_entry_points": {"shop": ["shop.cli:main"]}}
        }
        (found,) = repo.run("quality")
        assert (found.rule_id, found.path) == (
            "PYQ299",
            ".agentrails/config.json#checkers",
        )
        assert "checkers.python.maintained_roots" in found.message
        assert sorted(rules_at(repo.run("fanout"))) == [
            ("FANOUT.general", ".agentrails/config.json#checkers")
        ]

    def test_process_scope_defaults_to_every_maintained_root(self) -> None:
        repo = ShopRepo(self)
        del repo.repo_config["checkers"]["python"]["subprocess_wrappers"]
        found = rules_at(repo.run("quality"))
        assert ("PYQ220", "src/shop/process.py") in found
        assert ("PYQ220", "scripts/build-catalogue.py") in found


class SettingsTests(unittest.TestCase):
    def test_guardrail_exception_with_reason_drops_the_finding(self) -> None:
        repo = ShopRepo(self, {"src/shop/loader.py": DYNAMIC_IMPORT})
        assert rules_at(repo.run("quality")) == {("PYQ221", "src/shop/loader.py")}
        repo.repo_config["exceptions"] = [
            agentrails_exception(
                "PYQ221",
                "src/shop/loader.py",
                "Owner-approved plugin loader",
            )
        ]
        assert repo.run("quality") == []

    def test_glob_roots_bring_matching_folders_into_scope(self) -> None:
        stage = "lab/stages/EU-West/pricing/tool/src/run_stage.py"
        assert ShopRepo(self, {stage: DYNAMIC_IMPORT}).run("quality") == []
        settings = {
            "maintained_roots": [
                "src/shop",
                "scripts",
                "tests",
                "lab/stages/*/*/tool/src",
            ]
        }
        found = ShopRepo(self, {stage: DYNAMIC_IMPORT}, settings).run("quality")
        assert rules_at(found) == {("PYQ221", stage)}

    def test_check_exclusions_and_tool_caches_are_not_maintained_source(self) -> None:
        files = {
            "third_party/upstream.py": "import os, sys\n",
            ".venv/lib/site.py": "X = 1\n",
        }
        repo = ShopRepo(self, files, {"fanout": {"architectural_max": 0}})
        repo.repo_config["checkers"]["check"] = {"exclude": ["third_party"]}
        for checker in CHECKERS:
            with self.subTest(checker=checker):
                assert not any(
                    item.path.startswith(("third_party/", ".venv/"))
                    for item in repo.run(checker)
                )

    def test_path_arguments_limit_the_scan(self) -> None:
        repo = ShopRepo(
            self,
            {"scripts/loader.py": DYNAMIC_IMPORT, "src/shop/loader.py": DYNAMIC_IMPORT},
        )
        assert {("PYQ221", "src/shop/loader.py")} == rules_at(
            repo.run("quality", "src/shop")
        )

    def test_contract_json_record_binding_must_match_exactly(self) -> None:
        source = "from typing import Any\n\n\ndef price(pricer: int, raw: dict[str, Any]) -> int:\n    return 1\n"
        repo = ShopRepo(self, {"src/shop/contracts.py": source})
        assert ("PYQ231", "src/shop/contracts.py") in rules_at(repo.run("quality"))

    def test_loop_depth_limit_and_scope_are_configurable(self) -> None:
        nested = {
            "src/shop/pairs.py": "def pairs(rows):\n    for a in rows:\n        for b in a:\n            yield b\n"
        }
        assert ShopRepo(self, nested).run("scalability") == []
        strict = ShopRepo(self, nested, {"max_loop_depth": 1})
        assert ("PYS250", "src/shop/pairs.py") in rules_at(strict.run("scalability"))
        unscoped = ShopRepo(
            self, nested, {"max_loop_depth": 1, "loop_roots": ["scripts"]}
        )
        assert unscoped.run("scalability") == []

    def test_function_bodies_reset_loop_depth(self) -> None:
        source = (
            "def outer(rows):\n    for row in rows:\n        for cell in row:\n"
            "            def inner(items):\n                for item in items:\n"
            "                    yield item\n            yield from inner(cell)\n"
        )
        assert ShopRepo(self, {"src/shop/walk.py": source}).run("scalability") == []

    def test_fanout_counts_first_party_modules_and_ignores_stdlib(self) -> None:
        source = "import os\nimport json\nfrom shop import orders, process\nfrom . import cli\n"
        repo = ShopRepo(
            self, {"src/shop/hub.py": source}, {"fanout": {"architectural_max": 2}}
        )
        findings = repo.run("fanout")
        assert {("FANOUT.general", "src/shop/hub.py")} == rules_at(findings)
        assert "shop.cli, shop.orders, shop.process" in findings[0].message

    def test_fanout_counts_literal_dynamic_imports(self) -> None:
        source = (
            "import importlib\n\nimportlib.import_module('shop.orders')\n"
            "__import__('shop.process')\nimportlib.import_module(name)\n"
        )
        repo = ShopRepo(
            self, {"src/shop/hub.py": source}, {"fanout": {"architectural_max": 1}}
        )
        (found,) = repo.run("fanout")
        assert "(shop.orders, shop.process)" in found.message

    def test_fanout_reports_a_relative_import_above_the_top_package(self) -> None:
        repo = ShopRepo(self, {"src/shop/hub.py": "from .. import orders\n"})
        (found,) = repo.run("fanout")
        assert found.path == "src/shop/hub.py"
        assert "line 1: attempted relative import beyond top-level package" in (
            found.message
        )

    def test_relative_imports_name_first_party_modules_not_the_stdlib(self) -> None:
        files = {
            "src/shop/subprocess.py": "def run(args):\n    return args\n",
            "src/shop/sync.py": (
                "from .subprocess import run\n\n\ndef sync():\n    return run(['x'])\n"
            ),
            "src/shop/direct.py": (
                "from subprocess import run\n\n\ndef go():\n"
                "    return run(['x'], check=False)\n"
            ),
        }
        repo = ShopRepo(self, files)
        quality_rules = rules_at(repo.run("quality"))
        assert ("PYQ220", "src/shop/direct.py") in quality_rules
        assert ("PYQ220", "src/shop/sync.py") not in quality_rules

    def test_a_byte_order_mark_does_not_make_source_unreadable(self) -> None:
        repo = ShopRepo(self, {"src/shop/marked.py": "\N{BYTE ORDER MARK}VALUE = 1\n"})
        for checker in CHECKERS:
            with self.subTest(checker=checker):
                assert all(
                    item.path != "src/shop/marked.py" for item in repo.run(checker)
                )

    def test_fanout_root_packages_are_required_whatever_the_entry_points_name(
        self,
    ) -> None:
        source = "import shop.orders\nimport shop.process\n"
        repo = ShopRepo(self, {"src/shop/hub.py": source})
        del repo.repo_config["checkers"]["python"]["fanout"]
        assert repo.repo_config["tests"]["public_entry_points"] == {
            "shop": ["shop.cli:main"]
        }
        assert rules_at(repo.run("fanout")) == {
            ("FANOUT.general", ".agentrails/config.json#checkers")
        }
        assert "fanout.root_packages" in repo.run("fanout")[0].message

    def test_fanout_reads_packages_at_the_repository_root_through_dot(self) -> None:
        files = {
            "market/__init__.py": "",
            "market/hub.py": "from market import stalls, tills\n",
            "market/stalls.py": "VALUE = 1\n",
            "market/tills.py": "VALUE = 1\n",
        }
        settings = {
            "source_roots": ["."],
            "fanout": {"root_packages": ["market"], "architectural_max": 1},
        }
        found = ShopRepo(self, files, settings).run("fanout", "market")
        assert rules_at(found) == {("FANOUT.general", "market/hub.py")}
        assert "(market.stalls, market.tills)" in found[0].message


TIMEOUTS_REPO_CONFIG = {"tests": {"layout": {"test_file_patterns": ["test_*.py"]}}}


class SubprocessTimeoutTests(unittest.TestCase):
    def repo(self, files: dict[str, str]) -> Path:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name)
        for relpath, text in files.items():
            target = path / relpath
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        return path

    def check(
        self, files: dict[str, str], repo_config: dict[str, Any] = TIMEOUTS_REPO_CONFIG
    ) -> list[Any]:
        return run_with_inventory(
            subprocess_timeouts.run, self.repo(files), repo_config, []
        )

    def test_bounded_process_calls_pass(self) -> None:
        bounded = (
            "import asyncio\nimport subprocess as sp\nfrom subprocess import Popen\n\n\n"
            "def test_sync():\n    sp.run(['true'], timeout=5, check=True)\n\n\n"
            "def test_popen():\n    with Popen(['cat']) as proc:\n        proc.communicate(b'', 5)\n\n\n"
            "async def test_async():\n"
            "    proc = await asyncio.create_subprocess_exec('true')\n"
            "    await asyncio.wait_for(proc.wait(), timeout=5)\n\n\n"
            "def test_unrelated(client):\n    client.run()\n    client.wait()\n"
        )
        assert self.check({"tests/unit/test_proc.py": bounded}) == []

    def test_unbounded_process_calls_are_reported_by_line(self) -> None:
        unbounded = (
            "import asyncio\nimport subprocess\n\n\n"
            "def test_sync():\n    subprocess.check_output(['true'])\n\n\n"
            "def test_zero():\n    subprocess.run(['true'], timeout=0)\n\n\n"
            "def test_popen():\n    proc = subprocess.Popen(['cat'])\n    proc.wait()\n\n\n"
            "async def test_async():\n"
            "    proc = await asyncio.create_subprocess_exec('true')\n    await proc.wait()\n"
        )
        findings = self.check({"tests/boundary/test_proc.py": unbounded})
        assert sorted(item.message.split(":", 1)[0] for item in findings) == [
            "line 10",
            "line 15",
            "line 20",
            "line 6",
        ]
        assert all(item.rule_id == "TEST.subprocess-timeouts" for item in findings)
        assert "positive timeout" in findings[0].fix

    def test_only_test_source_is_checked_and_conftest_and_helpers_count(self) -> None:
        call = "import subprocess\nsubprocess.run(['true'])\n"
        findings = self.check({
            "src/shop/process.py": call,
            "src/testimonials/process.py": call,
            "tests/conftest.py": call,
            "tests/unit/helper.py": call,
        })
        assert rules_at(findings) == {
            ("TEST.subprocess-timeouts", "tests/conftest.py"),
            ("TEST.subprocess-timeouts", "tests/unit/helper.py"),
        }

    def test_unparsable_test_file_is_reported(self) -> None:
        findings = self.check({"tests/unit/test_bad.py": "def test_x(:\n"})
        assert rules_at(findings) == {
            ("TEST.subprocess-timeouts", "tests/unit/test_bad.py")
        }


@pytest.mark.parametrize(
    ("lines", "attributes", "expected"),
    [
        (700, 12, set()),
        (701, 12, {"PYQ200"}),
        (700, 13, {"PYQ203"}),
    ],
)
def test_class_shape_limits(
    tmp_path: Path, lines: int, attributes: int, expected: set[str]
) -> None:
    body = [f"        self.field_{number} = None" for number in range(attributes)]
    source = ["class Ledger:", "    def __init__(self):", *body]
    source.extend([""] * (lines - len(source) - 1))
    source.append("    total = 0")
    path = "src/shop/ledger.py"
    target = tmp_path / path
    target.parent.mkdir(parents=True)
    target.write_text("\n".join(source) + "\n")
    findings = quality.code_findings(tmp_path, path, settings.load_settings({}))
    assert {item.rule_id for item in findings} == expected


@pytest.mark.parametrize("value", ["-1", "None", "True"])
def test_non_positive_or_non_numeric_timeouts_are_unbounded(value: str) -> None:
    source = f"import subprocess\nsubprocess.run(['true'], timeout={value})\n"
    assert subprocess_timeouts.unbounded_lines(ast.parse(source)) == [2]
