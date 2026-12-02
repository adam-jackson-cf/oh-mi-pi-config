from __future__ import annotations

import contextlib
import copy
import io
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from test_agentrails_fixture import approval, exception, fixture as minimal_fixture

from guardrails.commands import cli
from guardrails.commands.adapters import entry_points
from guardrails.commands.config import command as config_command
from guardrails.commands.init import sections_draft
from guardrails.context.config import section_schema, validator
from guardrails.context.config.validator import ConfigError, OfferedQuestion
from guardrails.foundation import decision_store

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures/agentrails"
EXPECTED: dict[str, list[str]] = json.loads(
    (FIXTURES / "expected-problems.json").read_text()
)


def fixture(name: str) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads((FIXTURES / "valid" / name).read_text())
    return loaded


def outcome(path: Path) -> tuple[str, list[str]]:
    try:
        config = validator.read_config(path)
    except ConfigError as error:
        return error.kind, error.problems
    return "invalid", validator.validate(config, origin=None)


def run_cli(*args: str) -> tuple[int, dict[str, Any]]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = cli.main(["config-check", *args])
    return code, json.loads(out.getvalue())


class Fixtures(unittest.TestCase):
    def test_every_valid_fixture_validates_against_its_own_slug(self) -> None:
        names = sorted(path.name for path in (FIXTURES / "valid").glob("*.json"))
        assert names == [
            "ci-disabled.json",
            "exemption-without-approval.json",
            "full.json",
            "judgment-overrides.json",
            "machine-without-budget-approval.json",
            "minimal.json",
        ]
        for name in names:
            with self.subTest(fixture=name):
                config = fixture(name)
                origin = config["repo"]["slug"]
                assert validator.validate(config, origin=origin) == []

    def test_every_invalid_fixture_fails_with_exactly_its_named_problem(self) -> None:
        names = sorted(path.name for path in (FIXTURES / "invalid").glob("*.json"))
        assert names == sorted(EXPECTED)
        for name in names:
            with self.subTest(fixture=name):
                kind, problems = outcome(FIXTURES / "invalid" / name)
                assert kind == "invalid"
                assert len(problems) == len(EXPECTED[name]), problems
                for problem, expected in zip(problems, EXPECTED[name], strict=True):
                    assert problem.startswith(expected), problem


class Validation(unittest.TestCase):
    def test_landing_is_optional_and_accepts_local_and_remote(self) -> None:
        config = fixture("minimal.json")
        assert "landing" not in config
        assert validator.validate(config, origin=None) == []
        for mode in ("local", "remote"):
            config["landing"] = {"mode": mode}
            assert validator.validate(config, origin=None) == []

    def test_landing_rejects_invalid_values_and_unknown_keys(self) -> None:
        config = fixture("minimal.json")
        cases: tuple[tuple[object, str], ...] = (
            (None, "landing: must be an object"),
            ({}, "landing.mode: is missing"),
            ({"mode": "worker"}, "landing.mode: must be one of ['local', 'remote']"),
            ({"mode": True}, "landing.mode: must be one of ['local', 'remote']"),
            (
                {"mode": "remote", "host": "nuc"},
                "landing.host: is not a config key; remove it or fix its spelling",
            ),
        )
        for value, problem in cases:
            with self.subTest(value=value):
                config["landing"] = value
                assert validator.validate(config, origin=None) == [problem]

    def test_a_slug_that_differs_from_the_origin_is_refused(self) -> None:
        config = fixture("minimal.json")
        assert validator.validate(config, origin="example-owner/other") == [
            "repo.slug: is 'example-owner/ledger' but the origin remote names "
            "'example-owner/other'"
        ]
        assert validator.validate(config, origin=None) == []

    def test_a_config_that_is_not_an_object_is_refused(self) -> None:
        assert validator.validate([], origin=None) == ["config: must be a JSON object"]

    def test_shadow_is_refused_for_a_question_without_a_non_blocking_outcome(
        self,
    ) -> None:
        key = "example/decision"
        values = fixture("minimal.json")
        values["judgments"] = {key: {"enabled": True, "mode": "shadow"}}
        with patch.object(
            validator,
            "offered_questions",
            return_value={key: OfferedQuestion("enforced", False)},
        ):
            assert validator.validate(values, origin=None) == [
                f"judgments.{key}: cannot run in shadow mode: only a bool answer or a choice option threshold has a non-blocking outcome"
            ]
        with patch.object(
            validator,
            "offered_questions",
            return_value={key: OfferedQuestion("enforced", True)},
        ):
            assert validator.validate(values, origin=None) == []

    def test_a_malformed_judgment_setting_reports_its_shape(self) -> None:
        config = fixture("minimal.json")
        config["judgments"] = {
            "extension-impact/impact": {"enabled": True},
            "completion-evidence/evidence_gap": {"enabled": "no"},
        }
        assert validator.validate(config, origin=None) == [
            "judgments.extension-impact/impact.mode: is missing",
            "judgments.completion-evidence/evidence_gap.enabled: must be one of [false, true]",
        ]

    def test_ci_wall_clock_budget_is_rejected_in_repo_config(self) -> None:
        config = fixture("minimal.json")
        config["ci"]["budgetSeconds"] = 300
        assert validator.validate(config, origin=None) == [
            "ci.budgetSeconds: is not a config key; remove it or fix its spelling"
        ]

    def test_scalar_sections_report_their_shape(self) -> None:
        config = fixture("minimal.json")
        for name in ("judgments", "tests", "approvals", "exceptions", "repo"):
            config[name] = "none"
        config["gates"]["rules"] = []
        config["gates"]["localReview"] = "yes"
        config["ci"] = []
        assert validator.validate(config, origin=None) == [
            "repo: must be an object",
            "ci: must be an object",
            "gates.rules: must be an object",
            "gates.localReview: must be true or false",
            "judgments: must be an object",
            "tests: must be an object",
            "exceptions: must be a list",
            "approvals: must be a list",
        ]

    def test_leaf_shapes_name_the_expected_value(self) -> None:
        config = fixture("full.json")
        config["onboarding"]["questionnaireVersion"] = True
        config["onboarding"]["skills"]["test-guidance"] = {
            "version": "ABC",
            "ranAt": "2026-13-40T99:00:00Z",
            "scope": {"kind": "paths", "paths": [" "]},
        }
        config["afterMerge"] = {"argv": ["make"], "paths": []}
        config["mergePolicies"][0]["headPrefix"] = 3
        config["checkers"]["check"]["run"] = []
        config["checkers"]["naming"] = []
        config["exceptions"][0]["approvedBy"] = " "
        config["exceptions"].append("NAME.conventions")
        assert validator.validate(config, origin=None) == [
            "onboarding.questionnaireVersion: must be an integer of at least 1",
            "onboarding.skills.test-guidance.version: must be a lowercase hex sha256 digest",
            "onboarding.skills.test-guidance.ranAt: must be an ISO 8601 date-time with a "
            "UTC offset, e.g. 2026-11-24T09:00:00Z",
            "onboarding.skills.test-guidance.scope.paths: must be a non-empty list of "
            "non-blank strings",
            "mergePolicies[0].headPrefix: must be a string",
            "afterMerge.paths: must be a non-empty list of non-blank strings",
            "checkers.naming: must be an object",
            "checkers.check.run: must be a non-empty list of steps from "
            f"{list(validator.CHECK_STEPS)}",
            "exceptions[0].approvedBy: must be a non-blank string",
            f"exceptions[{len(config['exceptions']) - 1}]: must be an object",
        ]

    def test_an_unknown_skill_scope_names_its_options(self) -> None:
        config = fixture("minimal.json")
        config["onboarding"]["skills"]["setup-repo-proofs"]["scope"] = {"kind": "all"}
        config["autonomy"] = []
        assert validator.validate(config, origin=None) == [
            "onboarding.skills.setup-repo-proofs.scope.kind: must be one of "
            '["whole", "changed", "paths"]',
            "autonomy: must be an object",
        ]

    def test_an_exemption_approval_must_name_an_exemptable_field(self) -> None:
        config = fixture("minimal.json")
        config["approvals"].append({
            **config["approvals"][0],
            "kind": "exemption",
            "target": "coverage",
        })
        assert validator.validate(config, origin=None) == [
            "approvals[1].target: must name an exemptable field "
            f"{list(section_schema.EXEMPTION_TARGETS)}"
        ]

    def test_tests_reuse_the_section_schema_adapter_rules(self) -> None:
        config = fixture("minimal.json")
        config["tests"]["adapters"][0]["name"] = "nose"
        assert validator.validate(config, origin=None) == [
            "tests.adapters[0].name: 'nose' is not an installed adapter package"
        ]


class Sections(unittest.TestCase):
    def test_each_checked_section_of_the_full_fixture_validates_alone(self) -> None:
        config = fixture("full.json")
        for name in validator.CHECKED_SECTIONS:
            with self.subTest(section=name):
                assert validator.validate_section(name, config[name]) == []

    def test_a_section_reports_problems_under_its_own_name(self) -> None:
        tests = copy.deepcopy(fixture("minimal.json")["tests"])
        tests["fast_tier_budget"]["machines"][0]["approval"] = "ADR-0008"
        assert validator.validate_section("tests", tests) == [
            "tests.fast_tier_budget.machines[0].approval: is not a config key; remove "
            "it or fix its spelling"
        ]
        assert validator.validate_section("tests", []) == ["tests: must be an object"]

    def test_sections_outside_the_checked_set_are_refused(self) -> None:
        with pytest.raises(ValueError, match="'repo' is not a section"):
            validator.validate_section("repo", {})

    def test_owner_sections_check_their_entries_alone(self) -> None:
        approval = fixture("minimal.json")["approvals"][0]
        assert validator.validate_section("approvals", [approval]) == []
        assert validator.validate_section("approvals", [approval, approval]) == [
            "approvals[1]: repeats an earlier (kind, target)"
        ]
        exception = {
            "rule": "NOT.a-rule",
            "path": "src/**",
            "reason": "r",
            "approvedBy": "o",
            "approvedAt": "2026-11-24T09:00:00Z",
        }
        assert validator.validate_section("exceptions", [exception]) == [
            'exceptions[0].rule: "NOT.a-rule" is not a rule id in the guardrail '
            "catalogue or a judgment question"
        ]


class EntryPointTests(unittest.TestCase):
    def test_each_owned_package_maps_to_a_list_of_modules_and_symbols(self) -> None:
        config = {
            "tests": {
                "public_entry_points": {
                    "ledger": ["ledger.cli:main", "ledger.adapters.bank:run"],
                    "web/src": ["web/src/index.ts:App"],
                    "cart": ["example.com/shop/cart:Total"],
                }
            }
        }
        assert entry_points.entry_points(config) == (
            entry_points.EntryPoint("ledger", "ledger.cli", "main"),
            entry_points.EntryPoint("ledger", "ledger.adapters.bank", "run"),
            entry_points.EntryPoint("web/src", "web/src/index.ts", "App"),
            entry_points.EntryPoint("cart", "example.com/shop/cart", "Total"),
        )
        assert entry_points.entry_points({}) == ()
        assert entry_points.entry_points({"tests": {"public_entry_points": {}}}) == ()

    def test_every_other_form_is_a_config_error(self) -> None:
        for value in [
            {"shop": ["checkout"]},
            {"shop": "shop.cli:main"},
            {"shop": []},
            {"shop": ["shop.cli:main", 3]},
            {"shop": "shop.cli"},
            {"shop": {".": "./src/index.ts"}},
            {"shop": "shop.cli:main.run"},
            {"<package>": "<public entry point>"},
            ["shop.cli:main"],
        ]:
            with self.subTest(value=value):
                config = {"tests": {"public_entry_points": value}}
                with pytest.raises(section_schema.ConfigValueError):
                    entry_points.entry_points(config)
                assert section_schema.leaf_problem(value, "entry_points") is not None


class Constants(unittest.TestCase):
    def test_sections_and_targets_match_the_engine_tables(self) -> None:
        assert len(validator.SECTIONS) == 17
        assert set(validator.CHECKED_SECTIONS) < set(validator.SECTIONS)
        assert set(section_schema.EXEMPTION_TARGETS) == {
            "tiers.t3",
            "verification_surface",
            "identity_artefacts",
            "run_events.nightly_scheduler",
        }
        assert validator.DEFAULT_STEPS == (
            "python-quality",
            "python-fanout",
            "python-scalability",
            "surface-lint",
            "adapter lint",
        )
        assert section_schema.GATE_KEYS[-1] == "rules"

    def test_code_check_rules_leave_out_process_rules(self) -> None:
        rules = validator.code_check_rules()
        assert "CODE.no-comments" in rules
        assert "CONFIG.complete" not in rules
        assert rules < validator.rule_ids()

    def test_offered_questions_carry_the_global_mode_and_shadow_capability(
        self,
    ) -> None:
        offered = validator.offered_questions()
        assert not validator.NOT_CONFIGURABLE & set(offered)
        assert offered["structure-naming/consumer_placement"] == OfferedQuestion(
            "shadow", True
        )
        assert offered["extension-impact/impact"] == OfferedQuestion("shadow", True)
        assert offered["structure-naming/same_thing"].mode == "enforced"

    def test_shadow_capability_is_the_store_s_shared_rule(self) -> None:
        assert decision_store.shadow_capable("bool", {})
        assert decision_store.shadow_capable("choice", {"threshold": 0.5})
        assert not decision_store.shadow_capable("choice", {"round_up_floor": 0.2})

    def test_github_origins_parse_to_a_lowercase_slug(self) -> None:
        for url in (
            "https://github.com/Example-Owner/Ledger.git",
            "git@github.com:example-owner/ledger",
            "ssh://git@github.com/example-owner/ledger.git/\n",
        ):
            with self.subTest(url=url):
                assert validator.parse_origin(url) == "example-owner/ledger"
        assert validator.parse_origin("https://gitlab.com/a/b.git") is None
        assert validator.parse_origin("git@github.com:a/..") is None


class Reading(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)

    def test_a_missing_file_is_missing(self) -> None:
        path = self.temp / "config.json"
        with pytest.raises(ConfigError) as caught:
            validator.read_config(path)
        assert (caught.value.kind, caught.value.path) == ("missing", path)
        assert str(caught.value) == f"config missing: {path} does not exist"

    def test_an_unreadable_file_is_invalid(self) -> None:
        path = self.temp / "config.json"
        path.write_bytes(b"\xff\xfe")
        with pytest.raises(ConfigError) as caught:
            validator.read_config(path)
        assert caught.value.kind == "invalid"
        assert "cannot be read" in caught.value.problems[0]


class Command(unittest.TestCase):
    def test_file_form_validates_a_whole_config_against_an_optional_slug(
        self,
    ) -> None:
        path = FIXTURES / "valid/minimal.json"
        assert run_cli("--file", str(path)) == (
            0,
            {"ok": True, "kind": "ok", "path": str(path), "problems": []},
        )
        code, result = run_cli("--file", str(path), "--slug", "example-owner/other")
        assert (code, result["kind"]) == (1, "invalid")
        assert result["problems"][0].startswith("repo.slug: is 'example-owner/ledger'")

    def test_file_form_reports_missing_and_malformed_files(self) -> None:
        missing = FIXTURES / "absent.json"
        assert run_cli("--file", str(missing)) == (
            1,
            {
                "ok": False,
                "kind": "missing",
                "path": str(missing),
                "problems": [f"{missing} does not exist"],
            },
        )
        code, result = run_cli("--file", str(FIXTURES / "invalid/malformed-json.json"))
        assert (code, result["kind"], result["ok"]) == (1, "invalid", False)

    def test_section_form_validates_one_section_value(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / "commands.json"
        path.write_text(json.dumps({"commit": ["make", "gate"]}))
        assert run_cli("--section", "commands", "--file", str(path))[0] == 0
        path.write_text(json.dumps({"commit": "make gate"}))
        code, result = run_cli("--section", "commands", "--file", str(path))
        assert (code, result["problems"]) == (
            1,
            ["commands.commit: must be a non-empty argv array of non-blank strings"],
        )

    def test_list_rules_offers_each_switchable_rule_its_packs_hold_and_excludes_the_rest(
        self,
    ) -> None:
        repos = {
            "python": ({"python"}, ["src/app.py"]),
            "typescript": ({"typescript"}, ["web/app.ts", "package.json"]),
            "javascript": ({"typescript"}, ["web/app.js"]),
            "go": ({"go"}, ["cmd/tool/main.go"]),
            "shell": ({"shell"}, [".githooks/pre-commit"]),
            "none": (set(), ["README.md"]),
        }
        offered: dict[str, set[str]] = {}
        for name, (present, paths) in repos.items():
            result = config_command.listed_rules(frozenset(present), paths)
            ids = [rule["id"] for rule in result["rules"]]
            excluded = [rule["id"] for rule in result["not_applicable"]]
            assert sorted(ids + excluded) == sorted(validator.code_check_rules()), name
            assert all(rule["summary"] for rule in result["rules"]), name
            assert all(rule["reason"] for rule in result["not_applicable"]), name
            offered[name] = set(ids)
        families = (
            "RUFF.",
            "MYPY.",
            "PYQ",
            "PYS",
            "TSC.",
            "OXLINT.",
            "PRETTIER.",
            "GOLANGCI.",
            "SHELLCHECK.",
            "SHFMT.",
        )
        held = {
            name: {
                family
                for family in families
                if any(rule.startswith(family) for rule in ids)
            }
            for name, ids in offered.items()
        }
        assert held == {
            "python": {"RUFF.", "MYPY.", "PYQ", "PYS"},
            "typescript": {"TSC.", "OXLINT.", "PRETTIER."},
            "javascript": {"OXLINT."},
            "go": {"GOLANGCI."},
            "shell": {"SHELLCHECK.", "SHFMT."},
            "none": set(),
        }
        assert {"FANOUT.general", "FANOUT.large-module"} <= offered["python"]
        assert "FANOUT.general" in offered["typescript"]
        assert "FANOUT.large-module" not in offered["typescript"]
        assert not {"FANOUT.general", "CODE.no-product-mocks"} & offered["shell"]
        assert "STRUCT.dependency-direction" not in offered["shell"]
        assert "STRUCT.prefix-folder" not in offered["go"]
        assert all("CODE.no-comments" in ids for ids in offered.values())

    def test_list_questions_names_the_offered_questions_with_their_modes(
        self,
    ) -> None:
        code, result = run_cli("--list-questions")
        keys = [question["key"] for question in result["questions"]]
        assert code == 0
        assert keys == sorted(validator.offered_questions())
        assert not validator.NOT_CONFIGURABLE & set(keys)
        assert {
            "key": "structure-naming/consumer_placement",
            "mode": "shadow",
            "shadowable": True,
        } in result["questions"]

    def test_needed_approvals_lists_only_a_raised_fast_tier_limit(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        path = root / "tests.json"
        previous = root / "previous.json"
        tests = json.loads((FIXTURES / "valid/minimal.json").read_text())["tests"]
        budget = tests["fast_tier_budget"]
        machine = budget["machines"][0]
        path.write_text(json.dumps({**tests, "verification_surface": {"none": True}}))
        assert run_cli("--needed-approvals", str(path)) == (
            0,
            {"approvals": []},
        ), "a first record and an exemption need no owner approval"
        previous.write_text(
            json.dumps({
                **tests,
                "fast_tier_budget": {
                    **budget,
                    "machines": [{**machine, "wall_limit_s": 15}],
                },
            })
        )
        assert run_cli(
            "--needed-approvals", str(path), "--previous", str(previous)
        ) == (
            0,
            {
                "approvals": [
                    {
                        "kind": "budget",
                        "target": "a1b2c3d4e5f60718",
                        "detail": "fast-tier budget on darwin-arm64, python 3.12 rises: wall 15 s -> 20 s, per test 0.5 s -> 0.5 s",
                    },
                ]
            },
        )
        path.write_text(
            json.dumps({
                **tests,
                "fast_tier_budget": {**budget, "machines": [machine, machine]},
            })
        )
        code, result = run_cli(
            "--needed-approvals", str(path), "--previous", str(previous)
        )
        assert (code, [entry["target"] for entry in result["approvals"]]) == (
            0,
            ["a1b2c3d4e5f60718"],
        ), "one approval covers repeated records of one machine"
        previous.write_text(json.dumps({**tests, "fast_tier_budget": budget}))
        assert run_cli(
            "--needed-approvals", str(path), "--previous", str(previous)
        ) == (
            0,
            {"approvals": []},
        ), "an unchanged or lowered limit needs no owner approval"
        code, result = run_cli("--needed-approvals", str(root / "absent.json"))
        assert (code, result["kind"]) == (1, "missing")

    def test_misused_options_are_usage_errors(self) -> None:
        cases: tuple[list[str], ...] = (
            ["--repo", ".", "--slug", "a/b"],
            ["--file", "x.json", "--section", "tests", "--slug", "a/b"],
            ["--file", "x.json", "--slug", "A/B"],
            ["--file", "x.json", "--section", "repo"],
            ["--list-rules", "--slug", "a/b"],
            ["--list-questions", "--section", "tests"],
            ["--list-rules", "--list-questions"],
            ["--needed-approvals", "x.json", "--section", "tests"],
            ["--repo", ".", "--previous", "y.json"],
            ["--file", "x.json", "--previous", "y.json"],
            [],
        )
        for args in cases:
            with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()):
                with pytest.raises(SystemExit) as caught:
                    cli.main(["config-check", *args])
                assert caught.value.code == 2


def problems(config: dict[str, Any]) -> list[str]:
    return validator.validate(config, origin=None)


def keys_of(found: list[str]) -> set[str]:
    return {problem.split(": ", 1)[0] for problem in found}


def set_nested(target: Any, path: tuple[object, ...], value: object) -> None:
    for step in path[:-1]:
        target = target[step]
    target[path[-1]] = value


def exempt(config: dict[str, Any], target: str) -> None:
    """Mark tests.<target> {none: true} and record the owner's exemption approval."""
    parent, _, leaf = target.rpartition(".")
    holder = config["tests"][parent] if parent else config["tests"]
    holder[leaf] = {"none": True}
    config["approvals"].append(approval("exemption", target, "owner-approved reason"))


class ConfigCompleteTests(unittest.TestCase):
    def test_section_template_reports_every_setup_section(self) -> None:
        found = sections_draft.section_problems(sections_draft.template())
        assert {key.split(".")[0] for key in keys_of(found)} == {
            "commands",
            "structure",
            "houseStyle",
            "tests",
        }
        reported = {key.split(".")[1].split("[")[0] for key in keys_of(found)}
        assert set(validator.TEST_KEYS) <= reported

    def test_placeholders_and_sentinels_count_as_missing(self) -> None:
        for value in (
            "<command>",
            "n/a",
            "N/A",
            "TBD",
            "run TBD later",
            "",
            "none",
            "None: later",
        ):
            with self.subTest(value=value):
                config = minimal_fixture()
                config["tests"]["run_events"]["commit"] = value
                assert keys_of(problems(config)) == {"tests.run_events.commit"}

    def test_absent_keys_and_empty_lists_count_as_missing(self) -> None:
        config = minimal_fixture()
        del config["tests"]["guards"]["network"]
        config["tests"]["fast_tier_budget"]["machines"] = []
        config["tests"]["layout"]["test_file_patterns"] = []
        assert keys_of(problems(config)) == {
            "tests.guards.network",
            "tests.fast_tier_budget.machines",
            "tests.layout.test_file_patterns",
            "approvals[0].target",
        }

    def test_nested_nulls_in_free_form_values_count_as_missing(self) -> None:
        cases = {
            "tests.public_entry_points": {"ledger": None},
            "tests.identity_artefacts": {"docs/ids.json": None},
            "structure.owners": {"directories": {"src/ledger/": None}},
        }
        for key, value in cases.items():
            with self.subTest(key=key):
                config = minimal_fixture()
                section, leaf = key.split(".")
                config[section][leaf] = value
                assert keys_of(problems(config)) == {key}

    def test_command_notes_need_both_owner_notes_and_allow_the_lsp_note(self) -> None:
        cases = {
            "text instead of the notes object": ("repo root", {"tests.command_notes"}),
            "missing interpretation": (
                {"working_directory": "repo root"},
                {"tests.command_notes.interpretation"},
            ),
            "placeholder working directory": (
                {"working_directory": "<directory>", "interpretation": "exit 0 passes"},
                {"tests.command_notes.working_directory"},
            ),
            "null lsp note": (
                {
                    "working_directory": "repo root",
                    "interpretation": "exit 0",
                    "lsp": None,
                },
                {"tests.command_notes.lsp"},
            ),
        }
        for name, (value, expected) in cases.items():
            with self.subTest(name=name):
                config = minimal_fixture()
                config["tests"]["command_notes"] = value
                assert keys_of(problems(config)) == expected
        config = minimal_fixture()
        config["tests"]["command_notes"]["lsp"] = [
            {"server": "pyright", "install": "npm i -g pyright"}
        ]
        assert problems(config) == []

    def test_approved_none_is_allowed_only_in_the_exemptable_places(self) -> None:
        config = minimal_fixture()
        for target in (
            "verification_surface",
            "identity_artefacts",
            "run_events.nightly_scheduler",
        ):
            exempt(config, target)
        assert problems(config) == []
        for key in ("coverage", "guards", "environments", "layout"):
            with self.subTest(key=key):
                elsewhere = minimal_fixture()
                elsewhere["tests"][key] = {"none": True}
                assert f"tests.{key}" in {
                    ".".join(k.split(".")[:2]) for k in keys_of(problems(elsewhere))
                }

    def test_a_t3_exemption_needs_no_approval_and_no_adapter_in_t3(self) -> None:
        config = minimal_fixture()
        t3_selection = config["tests"]["adapters"][0]["tiers"].pop("t3")
        config["tests"]["tiers"]["t3"] = {"none": True}
        assert problems(config) == []
        assert section_schema.exempt_tiers(config) == {"t3"}
        config["tests"]["adapters"][0]["tiers"]["t3"] = t3_selection
        assert keys_of(problems(config)) == {"tests.adapters[0].tiers.t3"}

    def test_unapproved_or_malformed_exemptions_count_as_missing(self) -> None:
        cases = {
            "reason text instead of true": (
                {"none": "no app"},
                "tests.verification_surface.none",
            ),
            "approval text inside": (
                {"none": True, "approval": "ADR-0001"},
                "tests.verification_surface.approval",
            ),
        }
        for name, (value, key) in cases.items():
            with self.subTest(name=name):
                config = minimal_fixture()
                config["tests"]["verification_surface"] = value
                assert key in keys_of(problems(config))
        config = minimal_fixture()
        config["tests"]["run_events"]["nightly_scheduler"] = "none: no scheduler host"
        assert keys_of(problems(config)) == {"tests.run_events.nightly_scheduler"}

    def test_a_recorded_machine_needs_no_budget_approval(self) -> None:
        config = minimal_fixture()
        config["approvals"] = [a for a in config["approvals"] if a["kind"] != "budget"]
        assert problems(config) == []

    def test_budget_limits_must_be_real_numbers(self) -> None:
        cases = {
            ("tests", "fast_tier_budget", "machines", 0, "wall_limit_s"): [
                "20",
                0,
                -1,
                True,
            ],
        }
        for path, values in cases.items():
            for value in values:
                with self.subTest(path=path, value=value):
                    config = minimal_fixture()
                    set_nested(config, path, value)
                    assert len(problems(config)) == 1

    def test_python_settings_name_the_fanout_roots_while_the_engine_runs_fanout(
        self,
    ) -> None:
        roots = {"source_roots": ["src"], "fanout": {"root_packages": ["ledger"]}}
        cases: dict[str, tuple[dict[str, Any], set[str]]] = {
            "both roots": (roots, set()),
            "packages at the repository root": (
                {**roots, "source_roots": ["."]},
                set(),
            ),
            "no source roots": (
                {"fanout": roots["fanout"]},
                {"checkers.python.source_roots"},
            ),
            "no fanout table": (
                {"source_roots": ["src"]},
                {"checkers.python.fanout.root_packages"},
            ),
            "only fanout limits": (
                {"source_roots": ["src"], "fanout": {"architectural_max": 8}},
                {"checkers.python.fanout.root_packages"},
            ),
            "a source root as text": (
                {**roots, "source_roots": "src"},
                {"checkers.python.source_roots"},
            ),
            "a placeholder source root": (
                {**roots, "source_roots": ["<directory>"]},
                {"checkers.python.source_roots"},
            ),
            "a folder as a root package": (
                {**roots, "fanout": {"root_packages": ["src/ledger"]}},
                {"checkers.python.fanout.root_packages"},
            ),
            "fanout as text": (
                {**roots, "fanout": "ledger"},
                {"checkers.python.fanout"},
            ),
        }
        for run in (None, ["python-quality", "python-fanout"]):
            for name, (settings, expected) in cases.items():
                with self.subTest(run=run, case=name):
                    config = minimal_fixture()
                    config["checkers"] = {
                        "python": {"maintained_roots": ["src"], **settings}
                    }
                    if run is not None:
                        config["checkers"]["check"] = {"run": run}
                    assert keys_of(problems(config)) == expected
        unread = {"maintained_roots": ["src"]}
        fanout = ["checks/fanout.py"]
        for check, expected in (
            ({"run": ["python-quality"]}, set()),
            (
                {
                    "run": ["python-quality", "python-fanout"],
                    "repo": {
                        "python": {
                            "FANOUT.general": fanout,
                            "FANOUT.large-module": fanout,
                        }
                    },
                },
                set(),
            ),
            (
                {"repo": {"python": {"FANOUT.general": fanout}}},
                {
                    "checkers.python.source_roots",
                    "checkers.python.fanout.root_packages",
                },
            ),
        ):
            with self.subTest(check=check):
                config = minimal_fixture()
                config["checkers"] = {"python": unread, "check": check}
                assert keys_of(problems(config)) == expected

    def test_checker_settings_may_hold_regular_expressions(self) -> None:
        config = minimal_fixture()
        config["checkers"]["naming"] = {"pattern": r"(?P<name>[a-z]+)"}
        assert problems(config) == []

    def test_exceptions_require_real_strings_and_reject_unknown_fields(self) -> None:
        entry = exception(
            "NAME.conventions",
            "internal/**/*_test.go",
            "Go tests retain the package naming convention",
            check="child-repeats-parent",
        )
        for field in ("rule", "check", "path", "reason"):
            for value in ("", None, 42):
                with self.subTest(field=field, value=value):
                    config = minimal_fixture()
                    config["exceptions"] = [{**entry, field: value}]
                    assert f"exceptions[0].{field}" in keys_of(problems(config))
        for field in ("rule", "path", "reason", "approvedBy", "approvedAt"):
            with self.subTest(missing=field):
                config = minimal_fixture()
                config["exceptions"] = [
                    {key: value for key, value in entry.items() if key != field}
                ]
                assert keys_of(problems(config)) == {f"exceptions[0].{field}"}
        config = minimal_fixture()
        config["exceptions"] = [{**entry, "unexpected": "old decision reference"}]
        assert keys_of(problems(config)) == {"exceptions[0].unexpected"}

    def test_exceptions_accept_globs_optional_checks_and_plain_reasons(self) -> None:
        for entries in (
            [],
            [exception("NAME.conventions", "src/**", "Generated API names")],
            [
                exception(
                    "NAME.conventions",
                    "internal/**/*_test.go",
                    "Go package naming convention",
                    check="child-repeats-parent",
                )
            ],
        ):
            with self.subTest(entries=entries):
                config = minimal_fixture()
                config["exceptions"] = entries
                assert problems(config) == []


class RepoControlConfigTests(unittest.TestCase):
    def test_repo_controls_map_a_language_pack_s_rules_to_their_files(self) -> None:
        files = ["gate/python_quality/fanout.py"]
        cases: dict[str, tuple[object, set[str]]] = {
            "per pack and rule": (
                {
                    "python": {"FANOUT.general": files},
                    "typescript": {"FANOUT.general": [".oxlintrc.json"]},
                },
                set(),
            ),
            "the old step form": (
                {"python-fanout": files},
                {"checkers.check.repo.python-fanout"},
            ),
            "not a map": (["python"], {"checkers.check.repo"}),
            "no packs": ({}, {"checkers.check.repo"}),
            "a rule no control can carry": (
                {"python": {"CODE.no-comments": files}},
                {"checkers.check.repo.python.CODE.no-comments"},
            ),
            "a rule that does not apply to the pack": (
                {"go": {"FANOUT.general": files}},
                {"checkers.check.repo.go.FANOUT.general"},
            ),
            "one file as text": (
                {"python": {"FANOUT.general": files[0]}},
                {"checkers.check.repo.python.FANOUT.general"},
            ),
            "no files": (
                {"python": {"FANOUT.general": []}},
                {"checkers.check.repo.python.FANOUT.general"},
            ),
            "rules as a list": (
                {"python": ["FANOUT.general"]},
                {"checkers.check.repo.python"},
            ),
        }
        for name, (repo, expected) in cases.items():
            with self.subTest(case=name):
                config = minimal_fixture()
                config["checkers"] = {"check": {"run": ["adapter lint"], "repo": repo}}
                assert keys_of(problems(config)) == expected


if __name__ == "__main__":
    unittest.main()
