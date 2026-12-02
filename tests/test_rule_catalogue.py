"""The engine rule catalogue, its coverage by these tests, toolchain parity and versions.

Every rule the package proves is named by a test here.
"""

from __future__ import annotations

import ast
import json
import os
import re
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

from guardrails.commands.toolchain import versions
from guardrails.context.config import adapter_declarations
from guardrails.foundation import child_env
from guardrails.subcommand import dispatch

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parents[1]

ENGINE = ROOT / "agent/extensions/agent-rails/engine"
TESTS = ROOT / "tests"
ENGINE_FIXTURES = (
    "fixtures/pytest_adapter",
    "fixtures/python_policy",
    "fixtures/structure",
    "fixtures/surface",
    "fixtures/test_evidence",
)

# Tool rules whose values tests/test_init.py NativeConfigTests and
# LanguageNativeConfigTests check against the data init writes.
NATIVE_PREFIXES = (
    "RUFF.",
    "MYPY.",
    "TSC.",
    "OXLINT.",
    "GOLANGCI.",
    "SHELLCHECK.",
    "SHFMT.",
)


def names_rule(sources: list[Path], rule_id: str) -> bool:
    return any(rule_id in source.read_text(encoding="utf-8") for source in sources)


def imported_sources(sources: list[Path]) -> list[Path]:
    return [
        source
        for imported in implementation_imports(sources)
        for source in module_sources(imported)
    ]


def engine_catalogue() -> dict[str, Any]:
    catalogue: dict[str, Any] = json.loads(
        (ENGINE / "data/guardrail-rules.json").read_bytes()
    )
    return catalogue


def proven_by_package(rule: dict[str, Any]) -> bool:
    return rule.get("kind") == "tool" or bool(rule.get("implementation"))


PLACEHOLDER = re.compile(
    r"\b(todo|tbd|tbc|fixme|xxx|placeholder|lorem|n/a)\b|\.\.\.|<[^>]*>", re.IGNORECASE
)
REMEDIATION_FIELDS = ("root_cause", "fix")
MINIMUM_WORDS = 8


def remediation_problems(entry: dict[str, Any]) -> list[str]:
    remediation = entry.get("remediation")
    if not isinstance(remediation, dict) or set(remediation) != set(REMEDIATION_FIELDS):
        return ["remediation must hold exactly root_cause and fix"]
    problems = []
    for field in REMEDIATION_FIELDS:
        text = remediation[field]
        if not isinstance(text, str) or len(text.split()) < MINIMUM_WORDS:
            problems.append(f"{field} must state at least {MINIMUM_WORDS} words")
        elif PLACEHOLDER.search(text):
            problems.append(f"{field} holds placeholder text")
        elif text in {entry.get("summary"), entry.get("message")}:
            problems.append(f"{field} repeats the rule's summary or message")
    if remediation["root_cause"] == remediation["fix"]:
        problems.append("root_cause and fix must differ")
    return problems


def repeated_remediations(entries: list[dict[str, Any]]) -> list[str]:
    repeated: list[str] = []
    for field in REMEDIATION_FIELDS:
        texts = [entry["remediation"][field] for entry in entries]
        repeated.extend(text for text in set(texts) if texts.count(text) > 1)
    return repeated


def adapter_rule_files() -> dict[str, list[dict[str, Any]]]:
    data = ENGINE / "data"
    script = json.loads((data / "javascript-patterns.json").read_text())
    return {
        "pytest-patterns.json": json.loads((data / "pytest-patterns.json").read_text()),
        "javascript-patterns.json": script["patterns"],
    }


def entry_keys(entries: list[dict[str, Any]]) -> set[str]:
    return {key for entry in entries for key in entry}


class RemediationSchemaTests(unittest.TestCase):
    def test_every_catalogue_rule_states_root_cause_and_fix(self) -> None:
        rules = engine_catalogue()["rules"]
        for rule in rules:
            with self.subTest(rule=rule["id"]):
                assert remediation_problems(rule) == []
        assert repeated_remediations(rules) == []

    def test_every_adapter_pattern_states_root_cause_and_fix(self) -> None:
        for name, entries in adapter_rule_files().items():
            with self.subTest(file=name):
                assert "fix" not in entry_keys(entries)
                for entry in entries:
                    assert remediation_problems(entry) == [], entry["id"]
                assert repeated_remediations(entries) == []


class EngineCatalogueTests(unittest.TestCase):
    """The catalogue ships in the package; its implementation rules resolve to emitting modules."""

    def setUp(self) -> None:
        self.catalogue = engine_catalogue()

    def test_catalogue_ships_as_package_data(self) -> None:
        assert self.catalogue["schema_version"] == 1
        ids = [rule["id"] for rule in self.catalogue["rules"]]
        assert len(ids) == len(set(ids))
        for rule in self.catalogue["rules"]:
            with self.subTest(rule=rule["id"]):
                assert rule["kind"] in {"bespoke", "process", "tool"}
                assert rule["applicability"] in {"always", "conditional"}
                assert isinstance(rule["summary"], str)
                assert rule["summary"]

    def test_path_check_contract_is_a_harness_subcommand_over_config_settings(
        self,
    ) -> None:
        rule = next(
            rule for rule in self.catalogue["rules"] if rule["id"] == "GATE.path-check"
        )
        contract = rule["contract"]
        assert contract["configuration"] == ".agentrails/config.json#checkers"
        assert contract["harness_subcommand"] == "guardrails path-check"
        assert "required_command_field" not in contract
        assert contract["changed_paths_appended_as_arguments"]
        assert contract["success_exit_code"] == 0
        assert contract["violation_exit_nonzero"]

    def test_naming_contract_limits_events_to_new_path_segments(self) -> None:
        rules = {rule["id"]: rule["contract"] for rule in self.catalogue["rules"]}
        assert (
            "content edits do not trigger naming"
            in rules["NAME.conventions"]["event_scope"]
        )
        assert "legacy parent" in rules["NAME.conventions"]["segment_scope"]
        assert "full scans" in rules["NAME.test-files"]["event_scope"]
        exceptions = rules["CONFIG.complete"]["guardrail_exceptions"]
        assert exceptions["field"] == "exceptions"
        assert exceptions["required_fields"] == [
            "rule",
            "path",
            "reason",
            "approvedBy",
            "approvedAt",
        ]
        assert exceptions["optional_fields"] == ["check"]
        assert exceptions["unknown_fields_rejected"]

    def test_implementations_name_subcommands_whose_modules_emit_the_rule(self) -> None:
        for rule in self.catalogue["rules"]:
            for item in rule.get("implementation", []):
                subcommand, module = item["subcommand"], item["module"]
                with self.subTest(rule=rule["id"], module=module):
                    assert set(item) == {"subcommand", "module"}
                    assert subcommand in dispatch.SUBCOMMANDS
                    if subcommand == "adapter":
                        assert module.startswith(adapter_declarations.PACKAGE + ".")
                    else:
                        assert module in dispatch.SUBCOMMANDS[subcommand].modules
                    sources = module_sources(module)
                    assert sources, f"missing module {module}"
                    sources += imported_sources(sources)
                    assert names_rule(sources, rule["id"]), (
                        f"{module} never names {rule['id']}"
                    )

    def test_every_package_proven_rule_is_exercised_by_the_skill_tests(self) -> None:
        """Rules the package proves are proven here, once for every repo: each is named by a test."""
        tests = ROOT / "tests"
        sources = [
            *sorted(TESTS.glob("test_*.py")),
            *(
                path
                for folder in ENGINE_FIXTURES
                for path in (tests / folder).rglob("*")
            ),
        ]
        texts = "".join(
            path.read_text(encoding="utf-8")
            for path in sorted(sources)
            if path.is_file() and path.suffix in {".py", ".json", ".md", ".xml"}
        )
        conformance = [
            ENGINE / "data/conformance-cases.json",
            ENGINE / "data/pytest-conformance-bindings.json",
        ]
        for path in conformance:
            assert path.is_file(), path
        texts += "".join(path.read_text(encoding="utf-8") for path in conformance)
        for rule in self.catalogue["rules"]:
            if not proven_by_package(rule):
                continue
            with self.subTest(rule=rule["id"]):
                # Native tool rules: init writes the native config the tool enforces, and
                # the native config tests check it against every such catalogue row.
                native = rule["kind"] == "tool" and rule["id"].startswith(
                    NATIVE_PREFIXES
                )
                assert native or rule["id"] in texts, (
                    f"no skill test names {rule['id']}"
                )


SKILL_ASSETS = ROOT / "agent/extensions/agent-rails/skills/setup-repo-proofs/assets"

# Engine rows the skill's catalogue has no row for: harness mechanisms, each with why the
# harness needs it.
HARNESS_RULES = {
    "CONFIG.complete": "validates the repository's .agentrails/config.json",
    "DUPLICATION.candidates": "reports why the code-duplication proposer could not run",
    "DUPLICATION.code-index": "reports a code-index install the duplication proposer needs",
    "GATE.path-check": "reports a path-check run outside a readable Git work tree",
    "GUARDRAILS.adapter-prerequisite": "a missing adapter runtime fails conformance",
    "GUARDRAILS.output-outside-repo": "adapter evidence never lands in the checkout",
    "PARITY.dependency-inventory": "the engine's optional analyzer extras stay declared",
    "PARITY.install-guidance": "the engine's documented install matches its installer",
    "STRUCT.consumer-candidates": "proposer failures of the structure-naming judgment",
    "STRUCT.entry-point-placement": "STRUCT.folder-placement's entry-point split per pack",
    "STRUCT.kind-candidates": "proposer failures of the structure-naming judgment",
    "STRUCT.name-pairs": "proposer failures of the structure-naming judgment",
    "STRUCT.overlapping-responsibilities": "repeated code across folders, per pack",
    "STRUCT.prefix-folder": "a concept's prefixed siblings belong in its folder",
    "STRUCT.runtime-data-placement": "STRUCT.folder-placement's run-time data split",
    "STRUCT.tier-readership": "STRUCT.dependency-direction's shared-tier readers",
    "STRUCTURE.home-folder-candidates": "proposer failures of the home-folder judgment",
    "TEST.budget.per-test-time": "test-guidance tiers.md per-test limit a check enforces",
}
# Skill rows the engine carries no row for, each with why.
UNCARRIED_SKILL_RULES = {
    "GIT.required-checks": "the rails merge gate requires ci.requiredContext green on the "
    "exact head (GATE.parity) instead of host branch protection",
    "MYPY.SETTING.show_error_codes": "mypy deprecated the setting and shows error codes "
    "by default; the owner dropped it",
}
# Engine conformance cases the skill does not list: harness cases for skill rules.
HARNESS_CASES = frozenset({
    "conditional-runtime-skip",
    "production-marker-data",
    "production-marker-indirect-read",
    "production-marker-module-read",
    "production-symbol-name-reused",
    "production-symbol-production-caller",
    "production-test-only-symbol",
    "production-unparseable",
})


def skill_catalogue() -> dict[str, dict[str, Any]]:
    rows = json.loads((SKILL_ASSETS / "guardrail-rules.json").read_bytes())["rules"]
    return {rule["id"]: rule for rule in rows}


def case_ids(path: Path) -> set[str]:
    return {case["id"] for case in json.loads(path.read_bytes())["cases"]}


class SkillCatalogueAlignmentTests(unittest.TestCase):
    """The engine names, classes and scopes each rule as the canonical skill does."""

    def setUp(self) -> None:
        self.engine = {rule["id"]: rule for rule in engine_catalogue()["rules"]}
        self.skill = skill_catalogue()

    def test_engine_rows_are_skill_rows_or_named_harness_rules(self) -> None:
        assert set(self.engine) - set(self.skill) == set(HARNESS_RULES)
        assert set(self.skill) - set(self.engine) == set(UNCARRIED_SKILL_RULES)

    def test_shared_rows_keep_the_skill_kind_applicability_and_evidence(self) -> None:
        for rule_id in sorted(set(self.engine) & set(self.skill)):
            engine, skill = self.engine[rule_id], self.skill[rule_id]
            for field in ("kind", "applicability", "evidence_kind"):
                with self.subTest(rule=rule_id, field=field):
                    assert engine.get(field) == skill.get(field)
            with self.subTest(rule=rule_id, field="applies_when"):
                assert engine["contract"].get("applies_when") == skill["contract"].get(
                    "applies_when"
                )

    def test_clean_room_rules_keep_the_skill_contract(self) -> None:
        for rule_id in ("GATE.enforced", "GATE.parity", "TEST.budget.ci-time"):
            with self.subTest(rule=rule_id):
                engine, skill = self.engine[rule_id], self.skill[rule_id]
                assert engine["summary"] == skill["summary"]
                assert engine["remediation"] == skill["remediation"]
                assert all(
                    engine["contract"][key] == value
                    for key, value in skill["contract"].items()
                )
        assert (
            self.engine["TEST.budget.ci-time"]["contract"]["configuration"]
            == ".devcontainer/devcontainer.json#customizations.ci-gate.budgetSeconds"
        )

    def test_tool_rows_keep_the_skill_contract_and_summary(self) -> None:
        for rule_id in sorted(set(self.engine) & set(self.skill)):
            if self.skill[rule_id]["kind"] != "tool":
                continue
            with self.subTest(rule=rule_id):
                engine, skill = self.engine[rule_id], self.skill[rule_id]
                assert engine["contract"] == skill["contract"]
                assert engine["summary"] == skill["summary"]

    def test_conformance_cases_use_the_skill_case_ids(self) -> None:
        engine = case_ids(ENGINE / "data/conformance-cases.json")
        assert engine - case_ids(SKILL_ASSETS / "conformance-cases.json") == (
            HARNESS_CASES
        )
        rules = json.loads((ENGINE / "data/conformance-cases.json").read_bytes())
        for case in rules["cases"]:
            with self.subTest(case=case["id"]):
                assert case["rule"] in self.engine


def module_sources(module: str) -> list[Path]:
    """Source files of an implementation module: one ``.py`` file, or a package's code and rules."""
    path = ENGINE.joinpath(*module.split("."))
    if path.is_dir():
        return sorted(
            p for p in path.rglob("*") if p.suffix in {".py", ".yml", ".json"}
        )
    return [path.with_suffix(".py")] if path.with_suffix(".py").is_file() else []


def implementation_imports(sources: list[Path]) -> set[str]:
    """``guardrails`` modules imported by the given Python sources."""
    imported: set[str] = set()
    for source in sources:
        if source.suffix != ".py":
            continue
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith(
                "guardrails."
            ):
                imported.add(node.module or "")
    return imported


class ChildEnvironmentTests(unittest.TestCase):
    def test_repository_commands_never_see_harness_variables(self) -> None:
        with mock.patch.dict(
            os.environ,
            {
                "AGENT": "agent-name",
                "UV_PROJECT_ENVIRONMENT": "/harness/.venv-engine",
                "GIT_DIR": "x",
                "KEEP": "1",
            },
        ):
            repo_env = child_env.repo_environment()
            clean = child_env.clean_environment()
        assert not {"AGENT", "UV_PROJECT_ENVIRONMENT"} & set(repo_env)
        assert (repo_env["GIT_DIR"], repo_env["KEEP"]) == ("x", "1")
        assert not {"AGENT", "GIT_DIR"} & set(clean)
        assert clean["KEEP"] == "1"
        assert "AGENT" not in child_env.repo_environment({"AGENT": "a", "PATH": "/bin"})


class VersionMatchingTests(unittest.TestCase):
    def test_pep_440_ordering(self) -> None:
        key = versions.version_key
        ordered = [
            "1.0.dev1",
            "1.0a1",
            "1.0b2",
            "1.0rc1",
            "1.0",
            "1.0.post1.dev1",
            "1.0.post1",
        ]
        assert sorted(ordered, key=key) == ordered
        assert key("1.0") == key("1.0.0")
        assert key("1!0.1") > key("2.0")

    def test_requirement_parsing_and_specifiers(self) -> None:
        requirement = versions.parse_requirement(
            'Foo_Bar[x] >=1.2, <2 ; python_version > "3"'
        )
        assert requirement.name == "foo-bar"
        assert requirement.admits("1.9.9")
        assert not requirement.admits("2.0")
        cases = {
            ("pkg==1.4.*", "1.4.7"): True,
            ("pkg==1.4.*", "1.5"): False,
            ("pkg!=1.4.*", "1.5"): True,
            ("pkg~=1.4.2", "1.4.9"): True,
            ("pkg~=1.4.2", "1.5.0"): False,
            ("pkg~=1.4", "1.9"): True,
            ("pkg===1.0", "1.0"): True,
            ("pkg>1.0", "1.0.post1"): True,
            ("pkg", "0.0.1"): True,
            ("pkg @ https://example.invalid/pkg.whl", "9"): True,
        }
        for (text, version), admitted in cases.items():
            with self.subTest(text=text, version=version):
                assert versions.parse_requirement(text).admits(version) == admitted

    def test_unsupported_input_raises(self) -> None:
        for text in ("", "pkg >> 1", "pkg~=1"):
            with self.subTest(text=text), pytest.raises(versions.VersionError):
                versions.parse_requirement(text).admits("1.0")


if __name__ == "__main__":
    unittest.main()
