from __future__ import annotations

import ast
import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(
    0, str(Path(__file__).resolve().parents[1] / "agent/extensions/agent-rails/engine")
)

import pytest

from guardrails.commands.check import placeholder_bodies, product_mocks
from guardrails.commands.init import repo_controls
from guardrails.commands.structure_naming import naming
from guardrails.context.config import ownership
from guardrails.context.config.suite_files import is_test_source
from guardrails.foundation import conventions
from guardrails.foundation.findings import catalogue_rules
from guardrails.foundation.inventory import name_matches

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parents[1]
ENGINE_CODE = ROOT / "agent/extensions/agent-rails/engine/guardrails"
# One framework's adapter package (pytest, Vitest, Bun, Go) holds that framework's own
# file names; every other engine module reads language facts from engine/data.
ADAPTERS = ENGINE_CODE / "commands/adapters"
EXTENSION_FORM = re.compile(r"(\*\*/)?\*?(\.[A-Za-z0-9]+)+")


class LanguagePackTests(unittest.TestCase):
    def test_fixed_ecosystem_and_tool_names_need_no_record_setting(self) -> None:
        paths = (
            "init/__init__.py",
            "main/__main__.py",
            "conftest/conftest.py",
            "clock/clock.go",
            "clock/clock_test.go",
            "doc/doc.go",
            "main/main.go",
            "index/index.ts",
            "schema/schema.d.ts",
            ".devcontainer/devcontainer.json",
            "Dockerfile/Dockerfile",
            "Makefile/Makefile",
            "package/package.json",
            "pyproject/pyproject.toml",
            "go/go.mod",
            "AGENTS/AGENTS.md",
            "CLAUDE/CLAUDE.md",
        )
        with tempfile.TemporaryDirectory() as directory:
            for path in paths:
                with self.subTest(path=path):
                    assert naming.path_findings(Path(directory), path, {}) == []

    def test_extension_selects_python_without_record_ecosystems(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            found = naming.path_findings(Path(directory), "account/BadName.py", {})
        assert any("not snake_case" in item.message for item in found)

    def test_javascript_and_typescript_do_not_impose_personal_casing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            for path in (
                "UI/AccountView.tsx",
                "frontend/account-view.js",
                "frontend/account_view.mjs",
            ):
                with self.subTest(path=path):
                    assert naming.path_findings(Path(directory), path, {}) == []

    def test_ecosystem_discovery_and_placement_are_automatic(self) -> None:
        for path in (
            "account/test_balance.py",
            "account/balance_test.py",
            "account/balance_test.go",
            "account/balance.spec.ts",
            "account/balance.test.jsx",
            "account/__tests__/balance.ts",
        ):
            with self.subTest(path=path):
                assert any(
                    name_matches(path, pattern)
                    for pattern in conventions.test_patterns(path)
                )
                assert conventions.placement(path)["beside_code"]
        assert conventions.fixed_folder("account/check.ts", "__tests__")
        assert conventions.fixed_folder("clock/read.go", "testdata")

    def test_shell_tests_are_discovered_under_the_tests_root(self) -> None:
        for path in (
            "tests/release.bats",
            "tests/test_release.sh",
            "tests/release_test.sh",
        ):
            with self.subTest(path=path):
                assert any(
                    name_matches(path, pattern)
                    for pattern in conventions.test_patterns(path)
                )
                assert not conventions.placement(path)["beside_code"]
        assert "testdata" in conventions.placement("clock/read.go")["test_data_dirs"]

    def test_typescript_module_extensions_and_jest_folders_are_recognised(self) -> None:
        for path in ("account/__tests__/balance.mts", "account/__tests__/balance.cjs"):
            with self.subTest(path=path):
                assert any(
                    name_matches(path, pattern)
                    for pattern in conventions.test_patterns(path)
                )
        assert conventions.fixed_folder("account/check.ts", "__mocks__")
        assert conventions.fixed_folder("account/check.ts", "__fixtures__")

    def test_installed_dependency_names_are_not_judged(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            for path in ("node_modules/common/BadName.ts", "vendor/common/BadName.go"):
                assert naming.path_findings(Path(directory), path, {}) == []

    def test_nonfixed_file_stems_still_cannot_repeat_parent(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            for path in (
                "clock/clock_reader.go",
                "account/account-view.ts",
                "account/account.sh",
            ):
                found = naming.path_findings(Path(directory), path, {})
                assert any(item.check == "child-repeats-parent" for item in found), path

    def test_pre_event_inventory_judges_only_added_segments(self) -> None:
        baseline = {"common/BadFolder/common_parser.py"}
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            assert (
                naming.path_findings(
                    repo, next(iter(baseline)), {}, existing_paths=baseline
                )
                == []
            )
            assert (
                naming.path_findings(
                    repo, "common/BadFolder/reader.py", {}, existing_paths=baseline
                )
                == []
            )
            found = naming.path_findings(
                repo, "common/BadFolder/helpers/reader.py", {}, existing_paths=baseline
            )
            assert any("helpers" in item.message for item in found)
            repeated = naming.path_findings(
                repo,
                "common/BadFolder/bad_folder_reader.py",
                {},
                existing_paths=baseline,
            )
            assert any(item.check == "child-repeats-parent" for item in repeated)
            assert naming.path_findings(repo, next(iter(baseline)), {})

    def test_skill_folders_and_command_files_use_the_asset_id_casing(self) -> None:
        def asset_messages(repo: Path, path: str, existing: set[str]) -> list[str]:
            found = naming.path_findings(repo, path, {}, existing_paths=existing)
            return [
                item.message
                for item in found
                if item.message.startswith(("skill folder", "command or workflow"))
            ]

        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            for folder in ("skills/order_audit", "skills/order-audit", "Legacy_Skill"):
                (repo / folder).mkdir(parents=True)
                (repo / folder / "SKILL.md").write_text("# Skill\n", encoding="utf-8")
            (repo / "skills/notes_only").mkdir()
            assert asset_messages(repo, "skills/order_audit/SKILL.md", set()) == [
                "skill folder 'order_audit' is not kebab-case"
            ]
            assert asset_messages(
                repo, "skills/order_audit/references/run_it.md", set()
            )
            assert asset_messages(repo, "skills/order-audit/SKILL.md", set()) == []
            assert asset_messages(repo, "skills/notes_only/guide.md", set()) == []
            legacy = {"Legacy_Skill/SKILL.md"}
            assert asset_messages(repo, "Legacy_Skill/usage.md", legacy) == []
            for path in (
                ".claude/commands/run_checks.md",
                ".github/workflows/ci_gate.yml",
            ):
                with self.subTest(path=path):
                    assert asset_messages(repo, path, set()) == [
                        f"command or workflow file '{Path(path).name}' is not kebab-case"
                    ]
            for path in (
                ".claude/commands/run-checks.md",
                ".github/workflows/ci-gate.yml",
                "guardrails/commands/run_checks.py",
                ".claude/commands/README.md",
            ):
                with self.subTest(path=path):
                    assert asset_messages(repo, path, set()) == []

    def test_code_versions_fail_but_data_version_paths_remain_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            for suffix in ("py", "ts", "js", "go", "sh"):
                found = naming.path_findings(repo, f"account/v2.{suffix}", {})
                assert any("version segment" in item.message for item in found)
            assert naming.path_findings(repo, "account/v2/snapshot.json", {}) == []
            assert naming.path_findings(repo, "account/v2.json", {}) == []

    def test_every_fixed_name_cites_its_tool_source(self) -> None:
        for pack in conventions.packs():
            sources = pack["convention_sources"].get("fixed_files", {})
            for name in pack["fixed_files"]:
                with self.subTest(pack=pack["name"], name=name):
                    assert sources.get(name, "").startswith("https://")

    def test_lockfile_and_tool_config_names_are_fixed(self) -> None:
        paths = (
            "uv/uv.lock",
            "bun/bun.lock",
            "pnpm/pnpm-lock.yaml",
            "yarn/yarn.lock",
            "go/go.work",
            "go/go.work.sum",
            "requirements/requirements.txt",
            "ruff/ruff.toml",
            "mypy/mypy.ini",
            "golangci/.golangci.yml",
            "shellcheckrc/.shellcheckrc",
            "biome/biome.json",
            "eslint/eslint.config.mjs",
            "oxlint/oxlint.config.ts",
            "oxlintrc/.oxlintrc.json",
            "vitest/vitest.config.ts",
            "importlinter/.importlinter",
            "setup/setup.cfg",
            "pytest/pytest.ini",
            "eslintrc/.eslintrc.json",
            "nycrc/.nycrc",
            "jest/jest.config.js",
            "bun/bun.lockb",
            "lefthook/lefthook.yml",
            "precommit/.pre-commit-config.yaml",
        )
        with tempfile.TemporaryDirectory() as directory:
            for path in paths:
                with self.subTest(path=path):
                    assert conventions.fixed_file(path)
                    assert naming.path_findings(Path(directory), path, {}) == []

    def test_python_directory_casing_applies_only_to_packages(self) -> None:
        def directory_casing(repo: Path) -> list[str]:
            found = naming.path_findings(repo, "fixed-plan-effort/aggregate.py", {})
            return [item.message for item in found if "directory" in item.message]

        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            (repo / "fixed-plan-effort").mkdir()
            assert directory_casing(repo) == []
            (repo / "fixed-plan-effort" / "__init__.py").write_text(
                "", encoding="utf-8"
            )
            assert directory_casing(repo) == [
                "python directory 'fixed-plan-effort' is not snake_case"
            ]
        sources = conventions.load_pack("python")["convention_sources"]
        assert sources["package_marker"]["__init__.py"].startswith(
            "https://docs.python.org/3/reference/import.html"
        )
        assert sources["directory"]["snake_case"].startswith(
            "https://peps.python.org/pep-0008/"
        )

    def test_http_server_handler_methods_are_framework_symbols(self) -> None:
        source = (
            "from http.server import BaseHTTPRequestHandler\n\n\n"
            "class Handler(BaseHTTPRequestHandler):\n"
            "    def do_POST(self):\n        pass\n\n"
            "    def doPost(self):\n        pass\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            (repo / "handler.py").write_text(source, encoding="utf-8")
            found = naming.path_findings(repo, "handler.py", {})
        symbols = [item.message for item in found if "symbol" in item.message]
        assert symbols == ["line 8: symbol 'doPost' is not snake_case"]
        sources = conventions.load_pack("python")["convention_sources"][
            "framework_symbols"
        ]
        assert sources["^do_[A-Z]+$"].startswith(
            "https://docs.python.org/3/library/http.server.html"
        )

    def test_every_pack_cites_upstream_conventions(self) -> None:
        for pack in conventions.packs():
            assert pack["sources"]
            assert all(url.startswith("https://") for url in pack["sources"])
            assert "file" in pack
            assert "directory" in pack
            assert "placement" in pack

    def test_a_shebang_names_the_pack_of_an_extensionless_script(self) -> None:
        for interpreter in conventions.load_pack("shell")["shebang_interpreters"]:
            for line in (
                f"#!/bin/{interpreter}",
                f"#! /usr/local/bin/{interpreter} -e",
                f"#!/usr/bin/env {interpreter}",
                f"#!/usr/bin/env -S {interpreter} -eu",
            ):
                with self.subTest(line=line):
                    assert conventions.shebang_pack(line) == "shell"
        for line in (
            "#!/usr/bin/env python3",
            "#!/usr/bin/env node",
            "#!/bin/bashful",
            "# bash",
            "echo hi",
            "",
        ):
            with self.subTest(line=line):
                assert conventions.shebang_pack(line) is None


def code_rule_languages(rule_id: str) -> dict[str, dict[str, object]]:
    rule = next(rule for rule in catalogue_rules() if rule["id"] == rule_id)
    languages: dict[str, dict[str, object]] = rule["contract"]["languages"]
    return languages


class CodeIntegrityPackTests(unittest.TestCase):
    def test_every_pack_has_a_placeholder_checker_its_catalogue_entry_names(
        self,
    ) -> None:
        packs = set(conventions.language_packs())
        assert set(placeholder_bodies.CHECKS) == packs
        assert set(code_rule_languages("CODE.no-placeholder-bodies")) == packs
        for pack in sorted(packs):
            with self.subTest(pack=pack):
                vocabulary = conventions.placeholder_bodies(pack)
                assert isinstance(vocabulary["exempt_files"], list)
                assert vocabulary["exempt_paths"] == (
                    "test_files" if pack == "go" else "test_source"
                )

    def test_every_pack_has_a_mock_checker_or_a_not_applicable_reason(self) -> None:
        packs = set(conventions.language_packs())
        catalogue = code_rule_languages("CODE.no-product-mocks")
        assert set(catalogue) == packs
        for pack in sorted(packs):
            with self.subTest(pack=pack):
                vocabulary = conventions.product_mocks(pack)
                entry = catalogue[pack]
                assert entry["libraries"] == vocabulary["libraries"]
                assert entry.get("calls", []) == vocabulary["calls"]
                if "not_applicable" in vocabulary:
                    assert pack not in product_mocks.CHECKS
                    assert vocabulary["not_applicable"]["reason"]
                    assert entry["not_applicable"]
                    assert vocabulary["libraries"] == vocabulary["calls"] == []
                else:
                    assert pack in product_mocks.CHECKS
                    assert vocabulary["libraries"]
                    assert "not_applicable" not in entry


class RepoControlCoverageTests(unittest.TestCase):
    def test_every_ownable_rule_covers_every_language_pack_once(self) -> None:
        for rule in ownership.ownable_rules():
            for pack in conventions.language_packs():
                with self.subTest(rule=rule, pack=pack):
                    excluded = ownership.not_applicable(rule, pack)
                    carried = bool(ownership.pack_controls(rule, pack))
                    judged = pack in ownership.harness_packs(rule)
                    assert (excluded is None) == (carried or judged)
                    assert excluded is None or excluded["reason"].strip()

    def test_controls_name_known_kinds_and_catalogue_rows(self) -> None:
        rows = {rule["id"] for rule in catalogue_rules()}
        for rule, entry in ownership.controls_data()["controls"].items():
            assert rule in rows
            assert entry["source"]
            for pack in set(entry) - {"source"}:
                assert pack in conventions.language_packs()
                for control in entry[pack]:
                    with self.subTest(rule=rule, pack=pack, control=control):
                        assert control["kind"] in repo_controls.CONTROL_KINDS
                        assert control.get("catalogue", rule) in rows


class TestSourceTests(unittest.TestCase):
    def test_runner_patterns_support_files_and_holder_folders_are_test_source(
        self,
    ) -> None:
        for path in (
            "conftest.py",
            "src/a.test.mts",
            "src/a.spec.cts",
            "pkg/total_test.go",
            "account/__tests__/balance.ts",
            "tests/helpers.py",
            "src/shop/fixtures/data.py",
            "pkg/support/client.ts",
        ):
            with self.subTest(path=path):
                assert is_test_source(path, {})

    def test_names_that_only_start_like_tests_are_not_test_source(self) -> None:
        for path in (
            "src/testimonials/views.py",
            "src/testing.go",
            "pkg/fixture_loader.py",
            "src/spec/view.ts",
            "testament.py",
        ):
            with self.subTest(path=path):
                assert not is_test_source(path, {})

    def test_configured_holders_and_patterns_add_test_source_but_tiers_do_not(
        self,
    ) -> None:
        config = {
            "tests": {
                "adapters": [{"name": "vitest", "tiers": {"t1": {"location": "src"}}}],
                "layout": {
                    "test_file_patterns": ["check_*.py"],
                    "fixtures_dir": "e2e/data",
                },
            }
        }
        assert is_test_source("e2e/data/flow.py", config)
        assert is_test_source("src/check_total.py", config)
        assert is_test_source("src/golden/total.json", config)
        assert not is_test_source("src/total.ts", config)


class IgnoredFolderTests(unittest.TestCase):
    def test_installed_generated_and_tool_state_folders_are_ignored(self) -> None:
        for path in (
            "build/lib/x.py",
            "pkg/dist/x.py",
            ".venv/lib/site.py",
            "lib/site-packages/x.py",
            "web/coverage/x.test.ts",
            "web/node_modules/lib/index.js",
            "vendor/lib/lib.go",
            "src/__pycache__/x.pyc",
            ".mypy_cache/x.json",
        ):
            with self.subTest(path=path):
                assert conventions.ignored_path(path)
        assert not conventions.ignored_path("src/shop/cart.py")

    def test_testdata_is_ignored_for_go_only(self) -> None:
        assert conventions.ignored_path("pkg/testdata/y_test.go")
        assert not conventions.ignored_path("pkg/testdata/y.py")
        assert not conventions.ignored_path("pkg/testdata/case.json")


def extension_literals(source: Path, extensions: set[str]) -> list[tuple[int, str]]:
    return [
        (node.lineno, node.value)
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8")))
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and EXTENSION_FORM.fullmatch(node.value)
        and "." + node.value.rsplit(".", 1)[1] in extensions
    ]


class LanguageFactPolicyTests(unittest.TestCase):
    def test_engine_code_names_no_language_file_extension(self) -> None:
        extensions = {
            extension
            for pack in conventions.language_packs()
            for extension in conventions.load_pack(pack)["extensions"]
        }
        found = [
            f"{source.relative_to(ROOT)}:{line}: {value}"
            for source in sorted(ENGINE_CODE.rglob("*.py"))
            if not source.is_relative_to(ADAPTERS) and "fixtures" not in source.parts
            for line, value in extension_literals(source, extensions)
        ]
        assert found == []

    def test_the_policy_sees_extension_and_glob_literals(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "module.py"
            source.write_text(
                'A = {".py": 1}\nB = "**/*.go"\nC = "*.d.ts"\nD = "x.py"\n'
            )
            found = extension_literals(source, {".py", ".go", ".ts"})
        assert sorted(found) == [(1, ".py"), (2, "**/*.go"), (3, "*.d.ts")]


if __name__ == "__main__":
    unittest.main()
