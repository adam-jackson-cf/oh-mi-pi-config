"""guardrails init: drafts the setup config sections outside the repo and writes nothing into it."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
from test_agentrails_fixture import config, fixture_inventory

from guardrails.commands.init import (
    command,
    commands_draft,
    discovery,
    lsp,
    native_languages,
    native_python,
    native_tools,
    repo_controls,
    sections_draft,
)
from guardrails.commands.python_policy import fanout
from guardrails.context.config import ownership, packs, validator

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "agent/extensions/agent-rails/engine"

CATALOGUE = ENGINE / "data/guardrail-rules.json"
# Repositories stay unaware of the harness: its names may not appear in what init proposes or prints.
# The git-excluded .agentrails/ directory is the one allowed mention.
HARNESS_NAME = re.compile(r"agent-rails|(?<!\.)\bagentrails\b|harness", re.IGNORECASE)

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

PROJECT = '[project]\nname = "shop"\nrequires-python = ">=3.11"\n'

CLI = "def main() -> int:\n    return 0\n"

SHELL_EDITORCONFIG = "root = true\n\n[*]\nindent_style = space\n\n[*.{sh,bash,bats}]\nindent_size = 2\n\n[*.sh]\nswitch_case_indent = true\n"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / "pyproject.toml").write_text(PROJECT)
    return tmp_path


def write(repo: Path, relative: str, text: str) -> Path:
    path = repo / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def test_discovery_drafts_pre_commit_and_reports_missing_ci(repo: Path) -> None:
    write(
        repo,
        ".pre-commit-config.yaml",
        "repos:\n  - repo: local\n    hooks:\n      - id: ruff\n",
    )
    found = discovery.discover(repo, offline=True)
    assert found.pre_commit_hooks == ["ruff"]
    drafted, notes = commands_draft.planned_commands({}, found, None, None)
    assert drafted == {"commit": ["pre-commit", "run", "--all-files"]}
    assert any(line.startswith("confirm: no commands.ci found") for line in notes)


def test_discovery_reports_missing_commit_and_parses_workflow_jobs(repo: Path) -> None:
    write(repo, ".github/workflows/gate.yml", WORKFLOW)
    found = discovery.discover(repo, offline=True)
    assert [(job.name, job.workflow) for job in found.ci_jobs] == [
        ("gate", ".github/workflows/gate.yml"),
        ("Build docs", ".github/workflows/gate.yml"),
    ]
    drafted, notes = commands_draft.planned_commands({}, found, None, None)
    assert drafted == {}
    assert any(line.startswith("required: no commands.commit found") for line in notes)


def catalogue_values() -> dict[str, dict[str, Any]]:
    rules = json.loads(CATALOGUE.read_text())["rules"]
    native = ("RUFF.", "MYPY.")
    return {
        rule["id"]: rule["contract"] for rule in rules if rule["id"].startswith(native)
    }


LANGUAGE_PREFIXES = ("TSC.", "OXLINT.", "GOLANGCI.", "SHELLCHECK.", "SHFMT.")


def language_contracts() -> dict[str, dict[str, Any]]:
    rules = json.loads(CATALOGUE.read_text())["rules"]
    return {
        rule["id"]: rule["contract"]
        for rule in rules
        if rule["id"].startswith(LANGUAGE_PREFIXES)
    }


def test_the_template_is_engine_data_holding_the_setup_sections() -> None:
    assert tuple(sections_draft.template()) == sections_draft.SETUP_SECTIONS
    assert (ENGINE / "data/config-template.json").is_file()
    assert not list((ENGINE / "guardrails/commands/init").glob("*.md"))


def test_data_mirrors_the_catalogue_contracts() -> None:
    data = native_tools.load_data()
    ruff, contracts = data["ruff"], catalogue_values()
    # A rule may carry a selector, a value or both (a limit and the rule code enforcing it).
    selected = {item["selector"] for item in contracts.values() if "selector" in item}
    assert set(ruff["lint"]["select"]) == selected
    assert ruff["lint"]["ignore"] == contracts["RUFF.IGNORES"]["ignore"]
    assert ruff["lint.per-file-ignores"] == contracts["RUFF.IGNORES"]["per_file"]
    tables = {
        "ROOT": ruff["root"],
        "FORMAT": ruff["format"],
        "ISORT": ruff["lint.isort"],
        "LIMIT": ruff["lint.pylint"],
    }
    for rule_id, contract in contracts.items():
        if "value" not in contract:
            continue
        family, _, name = rule_id.partition(".")[2].partition(".")
        if rule_id.startswith("MYPY."):
            key = rule_id.removeprefix("MYPY.").removeprefix("SETTING.")
            assert str(data["mypy"][key]) == str(contract["value"]), rule_id
        elif family == "SETTING":
            where = ruff["lint.mccabe"] if name.startswith("mccabe.") else ruff["root"]
            assert where[name.removeprefix("mccabe.")] == contract["value"], rule_id
        else:
            assert tables[family][name] == contract["value"], rule_id


def test_an_unreadable_pyproject_is_reported_not_read_as_empty(repo: Path) -> None:
    write(repo, "pyproject.toml", "[project\nrequires-python = '>=3.11'\n")
    planned, report = native_python.planned_configs(repo, {})
    assert planned == {}
    assert report[0].startswith("native: cannot read pyproject.toml (pyproject.toml:")


def test_proposed_configs_never_name_the_harness() -> None:
    # Repositories stay unaware of omp: applying a proposal unchanged adds no harness mention.
    data = native_tools.load_data()
    rendered = {
        "ruff.toml": native_python.render_ruff(data, (3, 11), ["target"]),
        "mypy.ini": native_python.render_mypy(data, (3, 11), ["target"], ["src"]),
        ".importlinter": native_python.render_importlinter("target", ["core", "cli"]),
    }
    for name, text in rendered.items():
        assert not re.search(r"\bomp|guardrails", text.lower()), name
        assert not HARNESS_NAME.search(text), name


def test_language_data_mirrors_the_catalogue_contracts() -> None:
    data, contracts = native_tools.load_data(), language_contracts()
    tsc, oxlint, golangci = (
        data["tsc"]["compilerOptions"],
        data["oxlint"],
        data["golangci"],
    )
    families: dict[str, dict[str, Any]] = {family: {} for family in LANGUAGE_PREFIXES}
    for rule_id, contract in contracts.items():
        family = next(
            prefix for prefix in LANGUAGE_PREFIXES if rule_id.startswith(prefix)
        )
        families[family][rule_id.removeprefix(family)] = contract
    tsc_rows = {
        key: row["value"] for key, row in families["TSC."].items() if "value" in row
    }
    assert tsc_rows == tsc
    ox = families["OXLINT."]
    assert ox["plugins"]["value"] == oxlint["plugins"]
    assert {
        key.removeprefix("CATEGORY."): row["value"]
        for key, row in ox.items()
        if key.startswith("CATEGORY.")
    } == oxlint["categories"]
    assert {
        row["rule"]: row["value"] for row in ox.values() if "rule" in row
    } == oxlint["rules"]
    for rule in oxlint["rules"]:
        assert rule.split("/")[0] in oxlint["plugins"], rule
    go = families["GOLANGCI."]
    assert go["version"]["value"] == golangci["version"]
    assert go["run.tests"]["value"] == golangci["run"]["tests"]
    assert go["linters.default"]["value"] == golangci["linters"]["default"]
    enabled = {key.removeprefix("ENABLE.") for key in go if key.startswith("ENABLE.")}
    assert enabled == set(golangci["linters"]["enable"])
    formatters = {
        key.removeprefix("FORMAT.") for key in go if key.startswith("FORMAT.")
    }
    assert formatters == set(golangci["formatters"]["enable"])
    settings = golangci["linters"]["settings"]
    for key, row in go.items():
        if key.startswith("LIMIT.") and row["linter"] != "revive":
            assert settings[row["linter"]][row["setting"]] == row["value"], key
        if key.startswith(("LIMIT.", "RULE.")):
            assert row["linter"] in enabled, key
    revive = {item["name"]: item["arguments"] for item in settings["revive"]["rules"]}
    assert revive["argument-limit"] == [go["LIMIT.revive.argument-limit"]["value"]]
    assert go["RULE.forbidigo.exec-command"]["value"] == settings["forbidigo"]["forbid"]
    assert go["RULE.nolintlint"]["value"] == settings["nolintlint"]
    assert {
        key: row["value"]
        for key, row in families["SHELLCHECK."].items()
        if "value" in row
    } == data["shellcheck"]
    shfmt = families["SHFMT."]
    assert {key: row["value"] for key, row in shfmt.items()} == data["shfmt"][
        "settings"
    ]
    assert {row["section"] for row in shfmt.values()} == {data["shfmt"]["section"]}


def test_limits_mirror_the_python_thresholds() -> None:
    rules = {
        rule["id"]: rule["contract"]
        for rule in json.loads(CATALOGUE.read_text())["rules"]
    }
    for rule_id in (
        "OXLINT.LIMIT.complexity",
        "OXLINT.LIMIT.max-params",
        "OXLINT.LIMIT.max-statements",
        "OXLINT.LIMIT.max-dependencies",
        "GOLANGCI.LIMIT.gocyclo.min-complexity",
        "GOLANGCI.LIMIT.funlen.statements",
        "GOLANGCI.LIMIT.revive.argument-limit",
    ):
        contract = rules[rule_id]
        limit = (
            contract["value"][1]["max"]
            if rule_id.startswith("OXLINT.")
            else contract["value"]
        )
        mirrored = rules[contract["mirrors"]]
        expected = mirrored.get("value", mirrored.get("max_non_stdlib_dependencies"))
        assert limit == expected


def test_language_proposals_never_name_the_harness() -> None:
    data = native_tools.load_data()
    for text in (
        native_languages.render_tsconfig(data),
        native_languages.render_oxlint(data),
        native_languages.render_golangci(data, "example.com/shop"),
        native_languages.render_shellcheck(data),
        native_languages.render_editorconfig(data),
    ):
        assert not re.search(r"\bomp|guardrails", text.lower())
        assert not HARNESS_NAME.search(text)


def test_proposes_ruff_and_mypy_from_the_repo_and_data(repo: Path) -> None:
    write(repo, "src/target/__init__.py", "")
    planned, _ = native_python.planned_configs(repo, {})
    assert not (repo / "ruff.toml").exists()
    ruff = tomllib.loads(planned["ruff.toml"])
    assert ruff["target-version"] == "py311"
    assert ruff["lint"]["isort"]["known-first-party"] == ["target"]
    assert ruff["lint"]["pylint"]["max-args"] == 5
    mypy = planned["mypy.ini"]
    assert "python_version = 3.11" in mypy
    assert "packages = target" in mypy
    assert "mypy_path = src" in mypy
    assert "strict = True" in mypy
    assert "follow_imports = normal" in mypy
    assert "skip" not in mypy


def test_keeps_existing_tool_configuration(repo: Path) -> None:
    write(repo, "src/target/__init__.py", "")
    write(
        repo,
        "pyproject.toml",
        '[project]\nname = "target"\nrequires-python = ">=3.12"\n\n'
        "[tool.ruff]\nline-length = 100\n",
    )
    write(repo, "setup.cfg", "[mypy]\nstrict = True\n")
    planned, notes = native_python.planned_configs(repo, {})
    output = "\n".join(notes)
    assert planned == {}
    assert (
        "kept the existing ruff configuration in pyproject.toml [tool.ruff]" in output
    )
    assert "kept the existing mypy configuration in setup.cfg [mypy]" in output


def test_values_init_cannot_derive_leave_configs_unproposed(repo: Path) -> None:
    write(repo, "pyproject.toml", '[project]\nname = "target"\n')
    planned, notes = native_python.planned_configs(repo, {})
    output = "\n".join(notes)
    assert "ruff.toml" not in planned
    assert "ruff not proposed; set project.requires-python first" in output


def test_import_contract_follows_the_config_structure_tiers(repo: Path) -> None:
    assert ".importlinter" not in native_python.planned_configs(repo, {})[0]
    values = config(
        structure={
            "tiers": ["core", "cli"],
            "import_direction": {"package": "target", "source_root": "src"},
        }
    )
    planned, _ = native_python.planned_configs(repo, values)
    contract = planned[".importlinter"]
    assert "root_package = target" in contract
    assert "layers =\n    cli\n    core\n" in contract


def test_existing_tsconfig_and_editorconfig_report_each_missing_rule(
    repo: Path,
) -> None:
    write(
        repo,
        "tsconfig.base.json",
        '{"compilerOptions": {"strict": true, "noUnusedLocals": true}}',
    )
    write(
        repo,
        "tsconfig.json",
        '// project config\n{\n  "extends": "./tsconfig.base.json",\n'
        '  "compilerOptions": {"noUncheckedIndexedAccess": true, /* kept */ "noUnusedLocals": false,},\n}\n',
    )
    write(repo, "scripts/release.sh", "#!/bin/sh\n")
    write(repo, ".editorconfig", SHELL_EDITORCONFIG)
    planned, output = language_plans(repo)
    assert "tsconfig.json" not in planned
    assert ".editorconfig" not in planned
    assert "lacks TSC.strict " not in output
    assert "lacks TSC.noUncheckedIndexedAccess " not in output
    assert (
        "native: tsconfig.json lacks TSC.noUnusedLocals (compilerOptions.noUnusedLocals: true)"
        in output
    )
    assert "native: tsconfig.json lacks TSC.exactOptionalPropertyTypes" in output
    assert "lacks SHFMT.indent_style" not in output
    assert "lacks SHFMT.indent_size" not in output
    assert (
        "native: .editorconfig lacks SHFMT.binary_next_line (binary_next_line = true for shell files)"
        in output
    )
    assert "native: .editorconfig lacks SHFMT.switch_case_indent" in output, (
        ".bash files lack it"
    )


def test_unreadable_tsconfig_base_is_reported_not_passed(repo: Path) -> None:
    write(repo, "tsconfig.json", '{"extends": "@tsconfig/strictest/tsconfig.json"}')
    _, output = language_plans(repo)
    assert (
        "native: tsc settings not verified; tsconfig.json: extends '@tsconfig/strictest/tsconfig.json' cannot be read"
        in output
    )
    write(
        repo,
        "node_modules/@tsconfig/strictest/tsconfig.json",
        '{"compilerOptions": {"strict": true}}',
    )
    assert "lacks TSC.noImplicitOverride" in language_plans(repo)[1]


def test_existing_linters_are_kept_and_never_doubled(repo: Path) -> None:
    write(repo, "package.json", "{}\n")
    write(repo, "eslint.config.js", "export default [];\n")
    write(repo, "go.mod", "module example.com/shop\n")
    write(repo, ".golangci.yml", 'version: "2"\n')
    write(repo, "run.bash", "#!/bin/bash\n")
    write(repo, ".shellcheckrc", "disable=SC1091\n")
    planned, output = language_plans(repo)
    for name in (".oxlintrc.json", ".golangci.json", ".shellcheckrc"):
        assert name not in planned
    assert "native: kept the existing lint configuration in eslint.config.js" in output
    assert (
        "native: kept the existing golangci-lint configuration in .golangci.yml"
        in output
    )
    assert (
        "native: kept the existing shellcheck configuration in .shellcheckrc" in output
    )


def test_go_module_without_a_path_leaves_golangci_unproposed(repo: Path) -> None:
    write(repo, "go.mod", "go 1.24\n")
    _, output = language_plans(repo)
    assert (
        "native: golangci-lint not proposed; go.mod declares no module path" in output
    )


def test_a_typescript_lint_config_carries_fan_out_only_at_the_catalogue_limit(
    repo: Path,
) -> None:
    source = {"web/cart.ts": "export const total = 1;\n"}
    limit = {"max": 10}
    cases = {
        "oxlint at the limit": (
            ".oxlintrc.json",
            {
                "plugins": ["import"],
                "rules": {"import/max-dependencies": ["error", limit]},
            },
            "",
        ),
        "eslint stricter": (
            ".eslintrc.json",
            {
                "plugins": ["import"],
                "rules": {"import/max-dependencies": [2, {"max": 6}]},
            },
            "",
        ),
        "looser": (
            ".oxlintrc.json",
            {
                "plugins": ["import"],
                "rules": {"import/max-dependencies": ["error", {"max": 15}]},
            },
            "sets import/max-dependencies max to 15, not at most the catalogue's 10",
        ),
        "warning only": (
            ".oxlintrc.json",
            {
                "plugins": ["import"],
                "rules": {"import/max-dependencies": ["warn", limit]},
            },
            "does not enable import/max-dependencies at error",
        ),
        "plugin missing": (
            ".oxlintrc.json",
            {
                "plugins": ["eslint"],
                "rules": {"import/max-dependencies": ["error", limit]},
            },
            "does not load the import plugin import/max-dependencies needs",
        ),
        "no lint config": (
            None,
            {},
            'add import/max-dependencies ["error", {"max": 10}]',
        ),
    }
    for name, (config_file, settings, gap) in cases.items():
        files = dict(source)
        if config_file:
            files[config_file] = json.dumps(settings)
        owned, output = owned_controls(repo / name, files)
        if gap:
            assert owned == {}
            assert "init: typescript FANOUT.general: no repository control " in output
            assert gap in output, output
        else:
            assert owned == {"typescript": {"FANOUT.general": [config_file]}}
        assert "FANOUT.large-module" not in output


def test_golangci_lint_carries_go_layering_and_process_deadlines(repo: Path) -> None:
    forbid = {"forbid": [{"pattern": "^exec\\.Command$"}]}
    depguard = {"rules": {"core": {"deny": [{"pkg": "example.com/app/cli"}]}}}
    enabled = {
        "version": "2",
        "linters": {
            "enable": ["forbidigo", "depguard"],
            "settings": {"forbidigo": forbid, "depguard": depguard},
        },
    }
    cases = {
        "json": (
            ".golangci.json",
            json.dumps(enabled),
            {"STRUCT.dependency-direction", "TEST.subprocess-timeouts"},
        ),
        "toml": (
            ".golangci.toml",
            'version = "2"\n[linters]\ndefault = "all"\n'
            '[linters.settings.forbidigo]\nforbid = ["^exec\\\\.Command$"]\n',
            {"TEST.subprocess-timeouts"},
        ),
        "version 1": (
            ".golangci.json",
            json.dumps({**enabled, "version": "1"}),
            set(),
        ),
        "yaml": (".golangci.yml", "version: '2'\n", set()),
    }
    for name, (config_file, text, rules) in cases.items():
        owned, output = owned_controls(
            repo / name,
            {
                "go.mod": "module example.com/app\n",
                "svc/cart.go": "package svc\n",
                config_file: text,
            },
        )
        assert owned == (
            {"go": dict.fromkeys(sorted(rules), [config_file])} if rules else {}
        )
        if "TEST.subprocess-timeouts" not in rules:
            assert "init: go TEST.subprocess-timeouts: no repository control" in output
        if name == "yaml":
            assert (
                "init: go STRUCT.dependency-direction: guardrails check judges it; .golangci.yml not read"
                in output
            )


def test_drafts_the_fanout_roots_the_pyproject_layout_declares(repo: Path) -> None:
    layouts = {
        "src layout with a console script": (
            {
                "pyproject.toml": PROJECT
                + '\n[project.scripts]\nshop = "shop.cli:main"\n',
                "src/shop/__init__.py": "",
                "src/shop/cli.py": CLI,
                "tests/__init__.py": "",
            },
            ["src"],
            ["shop"],
        ),
        "setuptools find where and include": (
            {
                "pyproject.toml": PROJECT
                + '\n[tool.setuptools.packages.find]\nwhere = ["lib"]\n'
                'include = ["shop*"]\n',
                "lib/shop/__init__.py": "",
                "lib/shop/cli.py": CLI,
                "lib/scratch/__init__.py": "",
                "src/other/__init__.py": "",
            },
            ["lib"],
            ["shop"],
        ),
        "packages at the repository root": (
            {"shop/__init__.py": "", "shop/cli.py": CLI, "docs/__init__.py": ""},
            ["."],
            ["shop"],
        ),
        "a script module without a package marker": (
            {
                "pyproject.toml": PROJECT
                + '\n[project.gui-scripts]\ntill = "till:main"\n',
                "src/till.py": CLI,
            },
            ["src"],
            ["till"],
        ),
    }
    for name, (files, roots, packages) in layouts.items():
        folder = repo / name
        for relative, text in {"pyproject.toml": PROJECT, **files}.items():
            write(folder, relative, text)
        settings, notes = native_python.fanout_settings(folder)
        assert settings == {
            "source_roots": roots,
            "fanout": {"root_packages": packages},
        }, notes
        checkers = {"python": settings}
        assert validator.validate_section("checkers", checkers) == []
        with mock.patch(
            "guardrails.foundation.inventory.listed_paths",
            side_effect=fixture_inventory,
        ):
            assert fanout.run(folder, {"checkers": checkers}, []) == []


def test_roots_init_cannot_derive_are_reported_and_left_undrafted(repo: Path) -> None:
    write(
        repo,
        "pyproject.toml",
        PROJECT + '\n[project.scripts]\nghost = "ghost.cli:main"\n',
    )
    write(repo, "tests/__init__.py", "")
    settings, notes = native_python.fanout_settings(repo)
    assert settings is None
    output = "\n".join(notes)
    assert "ghost" in output
    assert "source_roots" in output
    assert "root_packages" in output


def language_plans(repo: Path) -> tuple[dict[str, str], str]:
    with (
        mock.patch.object(
            native_languages, "repo_paths", side_effect=fixture_inventory
        ),
        mock.patch.object(packs, "staged_first_lines", return_value={}),
    ):
        planned, notes = native_languages.planned_configs(repo)
    return planned, "\n".join(notes)


def owned_controls(repo: Path, files: dict[str, str]) -> tuple[dict[str, Any], str]:
    for relative, text in files.items():
        write(repo, relative, text)
    with mock.patch.object(packs, "owned_paths", return_value=sorted(files)):
        checkers, notes = repo_controls.drafted_checkers(repo, {})
    return ownership.owned({"checkers": checkers}), "\n".join(notes)


@pytest.mark.parametrize(
    ("major", "server", "args"),
    [
        (6, "typescript-language-server", ("--stdio",)),
        (7, "node_modules/typescript/bin/tsc", ("--lsp", "--stdio")),
    ],
)
def test_pinned_typescript_server(
    repo: Path, major: int, server: str, args: tuple[str, ...]
) -> None:
    write(
        repo,
        "node_modules/typescript/package.json",
        json.dumps({"version": f"{major}.0.0"}),
    )
    stack = next(item for item in lsp.servers() if item.name == "typescript")
    pinned = lsp.pinned(repo, stack)
    assert pinned.server == (str(repo / server) if "/" in server else server)
    assert pinned.arguments == args


@pytest.mark.parametrize("stack", lsp.servers(), ids=lambda stack: stack.name)
def test_canary_files_have_a_discoverable_symbol(
    tmp_path: Path, stack: lsp.Stack
) -> None:
    def query(
        server: str,
        workspace: Path,
        symbol: lsp.Symbol,
        active: lsp.Stack,
        timeout: float,
    ) -> int:
        assert active == stack
        assert workspace != tmp_path
        assert symbol.path == workspace / symbol.path.name
        assert symbol.path.name in dict(stack.canary_files)
        assert symbol.name.casefold().replace("_", "") == "agentrailslspcanary"
        return 1

    with mock.patch.object(lsp, "query", side_effect=query):
        result = lsp.canary(tmp_path, stack, stack.server, 1)
    assert result.startswith("references in a canary module ")
    assert result.endswith(" -> 1 locations")
    assert not list(tmp_path.iterdir())


def test_fanout_draft_preserves_existing_python_settings(repo: Path) -> None:
    write(repo, "src/shop/__init__.py", "")
    existing = {
        "python": {"maintained_roots": ["src"], "fanout": {"architectural_max": 8}}
    }
    drafted, _ = command.with_python_checker(repo, existing)
    assert drafted == {
        "python": {
            "maintained_roots": ["src"],
            "fanout": {"architectural_max": 8, "root_packages": ["shop"]},
            "source_roots": ["src"],
        }
    }
