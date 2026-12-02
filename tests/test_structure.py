"""House-style verdicts and the structure, naming and path checkers of the guardrails engine."""

from __future__ import annotations

import copy
import itertools
import json
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

import pytest

from guardrails.commands.check import whole_repo
from guardrails.commands.structure_naming import (
    import_graph,
    layout,
    naming,
    path_check,
)
from guardrails.commands.structure_naming.import_direction import direction_findings
from guardrails.commands.structure_naming.import_graph import import_graph_findings
from guardrails.commands.structure_naming.suite_placement import (
    test_placement_findings as placement_findings,
)
from guardrails.context import scope
from guardrails.context.config import house_style, validator
from guardrails.context.config.house_style import apply_exceptions
from guardrails.foundation import conventions
from guardrails.foundation.findings import Finding

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parents[1]


FIXTURES = ROOT / "tests/fixtures/structure"

VERDICTS = json.loads((FIXTURES / "house-style-verdicts.json").read_text())


class HouseStyleVerdictTests(unittest.TestCase):
    """The shared, stack-neutral verdict set every house-style reader must reproduce."""

    def test_fixture_targets_the_shipped_version_and_sources_are_recorded(self) -> None:
        data = house_style.load_house_style()
        assert VERDICTS["house_style_version"] == data["version"]
        assert len(data["sources"]) >= 5
        assert data["banned_words"] == sorted(set(data["banned_words"]))

    def test_banned_words(self) -> None:
        for word in VERDICTS["banned_words"]["banned"]:
            assert house_style.is_banned_word(word), word
        for word in VERDICTS["banned_words"]["allowed"]:
            assert not house_style.is_banned_word(word), word

    def test_casing(self) -> None:
        for case in VERDICTS["casing"]:
            with self.subTest(case=case):
                assert (
                    house_style.matches_casing(case["name"], case["casing"])
                    == case["matches"]
                )

    def test_versions(self) -> None:
        for case in VERDICTS["versions"]:
            with self.subTest(case=case):
                problem = house_style.version_problem(
                    case["segment"],
                    last=case["last"],
                    standalone_allowed=case["standalone_allowed"],
                )
                assert (problem is not None) == case["violates"]

    def test_test_names(self) -> None:
        for case in VERDICTS["test_names"]:
            with self.subTest(case=case):
                problems = house_style.test_name_problems(case["name"])
                assert bool(problems) == case["violates"], problems

    def test_children_repeat_parent_by_whole_token_sequence(self) -> None:
        repeated_paths = (
            "guardrails/guardrails.py",
            "guardrails/omp_guardrails/entry.py",
            "guardrails/guardrails-core/entry.py",
            "guardrails/omp.guardrails/entry.py",
            "guardrails/ompGuardrails/entry.ts",
            "guardrails/GuardrailsCore/entry.ts",
            "HTTPServer/omp_http_server/entry.py",
            "audit-log/omp_audit_log_core/entry.py",
            "audit.log/ompAuditLog/entry.py",
            "guardrails/_guardrails_/entry.py",
            "guardrails/guardrails.test.py",
            "guardrails/.guardrails/entry.py",
            "guardrails/omp_guardrails.py",
            "guardrails/guardrails-core.ts",
            "guardrails/Guardrails.py",
            "guardrails/.guardrails",
            "harness/harness-tokens.js",
            "performance/test_performance_x.py",
            "base/analyzer_base.py",
            "init/__init__.js",
            "main/__main__.ts",
        )
        for path in repeated_paths:
            with self.subTest(path=path):
                assert (
                    house_style.child_repeats_parent(tuple(path.split("/"))) is not None
                )
        allowed_paths = (
            "rail/guardrails/entry.py",
            "guardrails/guardrailsish/entry.py",
            "audit-log/audit/entry.py",
            "audit-log/log_audit/entry.py",
            "audit-log/audit_event_log/entry.py",
            "guardrails/role.guardrails.py",
            "audit.log/audit.py",
            "init/__init__.py",
            "main/__main__.py",
            "foo/foo.go",
            "foo/foo_test.go",
            "___/role.py",
            "entry.py",
        )
        for path in allowed_paths:
            with self.subTest(path=path):
                assert house_style.child_repeats_parent(tuple(path.split("/"))) is None
        assert (
            house_style.child_repeats_parent((
                "guardrails",
                "omp_guardrails",
                "guardrails.py",
            ))
            == "omp_guardrails"
        )

    def test_test_roots(self) -> None:
        expected = VERDICTS["test_roots"]
        assert conventions.placement("test_sample.py")["root"] == expected["root"]
        assert (
            conventions.placement("test_sample.py")["fixtures_dir"]
            == expected["fixtures_dir"]
        )
        assert expected["python"] in conventions.test_patterns("test_sample.py")
        assert expected["typescript"] in conventions.test_patterns("sample.test.ts")


ENGINE_SOURCE_ROOT = "agent/extensions/agent-rails/engine/guardrails"
ENGINE_LAYERS = {
    "structure": {
        "tiers": [
            "host",
            "foundation",
            "context",
            "test_report",
            "checker",
            "subcommand",
            "commands",
        ],
        "import_direction": {
            "package": "guardrails",
            "source_root": ENGINE_SOURCE_ROOT,
        },
    }
}


class EngineLayerTests(unittest.TestCase):
    def test_engine_modules_import_only_their_own_or_a_lower_layer(self) -> None:
        paths = sorted(
            path.relative_to(ROOT).as_posix()
            for path in (ROOT / ENGINE_SOURCE_ROOT).rglob("*.py")
        )
        found = [
            *import_graph.import_graph_findings(ROOT, ENGINE_LAYERS, inventory=paths),
            *(
                finding
                for path in paths
                for finding in direction_findings(ROOT, path, ENGINE_LAYERS)
            ),
        ]
        assert found == []


CLEAN = json.loads((FIXTURES / "clean-repo.json").read_text())


PYTHON = frozenset({"python"})


def rule_paths(findings: list[Finding], rule_id: str) -> set[str]:
    return {finding.path for finding in findings if finding.rule_id == rule_id}


class CheckerCase(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory(prefix="structure-naming-")
        self.addCleanup(scratch.cleanup)
        self.repo = Path(scratch.name).resolve() / "repo"
        self.repo.mkdir()
        self.repo_config = copy.deepcopy(CLEAN["config"])
        for path, text in CLEAN["files"].items():
            self.write(path, text)

    def write(self, path: str, text: str = "") -> None:
        target = self.repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    def findings(
        self, module: ModuleType, argv: list[str] | None = None
    ) -> set[tuple[str, str]]:
        inventory = sorted(
            path.relative_to(self.repo).as_posix()
            for path in self.repo.rglob("*")
            if path.is_file()
        )
        with patch.object(scope, "repo_paths", return_value=inventory):
            return {
                (item.rule_id, item.path)
                for item in module.run(
                    self.repo, self.repo_config, ["--all", *(argv or [])]
                )
            }

    def all_findings(self) -> set[tuple[str, str]]:
        return self.findings(layout) | self.findings(naming) | self.findings(path_check)


class CheckerTests(CheckerCase):
    def test_clean_repository_has_no_findings(self) -> None:
        assert self.all_findings() == set()

    def test_layout_allowlists_report_folder_placement(self) -> None:
        self.write("scratch/notes.txt")
        self.write("lab/cache/run.json")
        self.write("src/orders/extras/module.py")
        self.write("src/orders/engine/batching/queue.py")
        self.write("src/orders/engine/stages/deep/nested/step.py")
        self.write("lab/workflows/team/broken/run.yaml")
        self.write("lab/workflows/loose.yaml")
        assert self.findings(layout) == {
            ("STRUCT.folder-placement", "scratch/"),
            ("STRUCT.folder-placement", "lab/cache"),
            ("STRUCT.folder-placement", "src/orders/extras/"),
            ("STRUCT.folder-placement", "src/orders/engine/batching/"),
            ("STRUCT.folder-placement", "src/orders/engine/stages/deep/nested"),
            ("STRUCT.folder-placement", "lab/workflows/team/broken/"),
            ("STRUCT.folder-placement", "lab/workflows/loose.yaml"),
        }

    def test_layout_requires_a_root_allowlist_and_reports_forbidden_imports(
        self,
    ) -> None:
        self.write("src/orders/contract/fetch.py", "import requests.adapters\n")
        assert self.findings(layout) == {
            ("STRUCT.dependency-direction", "src/orders/contract/fetch.py")
        }
        del self.repo_config["checkers"]["layout"]["root_files"]
        assert (
            "STRUCT.folder-placement",
            ".agentrails/config.json#checkers",
        ) in self.findings(layout)

    def test_naming_reports_house_style_violations(self) -> None:
        planted = {
            "src/orders/engine/utils.py": "",
            "src/orders/engine/runner_v2.py": "",
            "src/orders/engine/engine.py": "",
            "src/orders/engine/engine-core/entry.py": "",
            "src/orders/engine/BadName.py": "",
            "src/orders/engine/shapes.py": "class bad_shape: ...\n\n\ndef BuildShape(): ...\n",
            "src/orders/engine/fallback.py": "",
        }
        for path, text in planted.items():
            self.write(path, text)
        self.write("docs/Design.md")
        assert self.findings(naming) == {("NAME.conventions", path) for path in planted}

    def test_naming_reports_test_file_names(self) -> None:
        self.write("tests/unit/test_issue_1234.py")
        self.write("tests/unit/order_totals_test.py")
        self.write("tests/unit/test_.py")
        assert self.findings(naming) == {
            ("NAME.test-files", "tests/unit/test_issue_1234.py"),
            ("NAME.test-files", "tests/unit/test_.py"),
        }

    def test_versions_are_allowed_in_exempt_paths_and_standalone_folders(self) -> None:
        self.write("docs/records/v2/review-v3.md")
        self.write("src/orders/engine/stages/v2.json")
        assert self.findings(naming) == set()
        self.repo_config["checkers"]["naming"]["standalone_versions"] = False
        assert self.findings(naming) == {
            ("NAME.conventions", "src/orders/engine/stages/v2.json")
        }

    def test_path_check_reports_ownership_test_placement_and_direction(self) -> None:
        planted = {
            "lab/workflows/team/nightly/notes.md": "",
            "tests/boundary/test_payments_retry.py": "",
            "tests/fixtures/test_sample_order.py": "",
            "tests/scheduled/test_order_soak.py": "",
            "src/orders/engine/checks.py": "import pytest\n\ndef test_engine_runs():\n    assert True\n",
            "src/orders/engine/upward.py": "from orders.cli import main\n",
            "src/orders/contract/reach.py": "from ..engine import runner\n",
        }
        for path, text in planted.items():
            self.write(path, text)
        assert self.findings(path_check, list(planted)) == {
            ("STRUCT.folder-placement", "lab/workflows/team/nightly/notes.md"),
            ("TEST.placement", "tests/boundary/test_payments_retry.py"),
            ("STRUCT.folder-placement", "tests/fixtures/test_sample_order.py"),
            ("TEST.placement", "tests/fixtures/test_sample_order.py"),
            ("STRUCT.folder-placement", "tests/scheduled/test_order_soak.py"),
            ("TEST.placement", "src/orders/engine/checks.py"),
            ("STRUCT.dependency-direction", "src/orders/engine/upward.py"),
            ("STRUCT.dependency-direction", "src/orders/contract/reach.py"),
        }

    def test_path_check_only_reports_framework_backed_collectable_tests(self) -> None:
        cases = {
            "production helper": (
                "def test_patterns(repo_config):\n    return repo_config\n",
                False,
            ),
            "pytest function": (
                "import pytest\n\ndef test_x():\n    assert True\n",
                True,
            ),
            "pytest class": (
                "import pytest\n\nclass TestOrders:\n    def test_x(self):\n        assert True\n",
                True,
            ),
            "unittest class": (
                "import unittest\n\nclass Orders(unittest.TestCase):\n"
                "    def test_x(self):\n        self.assertTrue(True)\n",
                True,
            ),
            "imported TestCase": (
                "from unittest import TestCase\n\nclass Orders(TestCase):\n"
                "    def test_x(self):\n        self.assertTrue(True)\n",
                True,
            ),
            "aliased TestCase": (
                "from unittest import TestCase as Case\n\nclass Orders(Case):\n"
                "    def test_x(self):\n        self.assertTrue(True)\n",
                True,
            ),
            "aliased unittest": (
                "import unittest as unit\n\nclass Orders(unit.TestCase):\n"
                "    def test_x(self):\n        self.assertTrue(True)\n",
                True,
            ),
            "nested function": (
                "import pytest\n\ndef patterns():\n    def test_x():\n        assert True\n",
                False,
            ),
            "ordinary class": (
                "import pytest\n\nclass Patterns:\n    def test_node(self):\n        return True\n",
                False,
            ),
            "nested class helper": (
                "import pytest\n\ndef patterns():\n"
                "    class TestOrders:\n        def test_x(self):\n            assert True\n",
                False,
            ),
            "nested method helper": (
                "import pytest\n\nclass TestOrders:\n    def patterns(self):\n"
                "        def test_x():\n            assert True\n",
                False,
            ),
        }
        path = "src/orders/engine/checks.py"
        for name, (source, collected) in cases.items():
            with self.subTest(case=name):
                self.write(path, source)
                expected = {("TEST.placement", path)} if collected else set()
                assert self.findings(path_check, [path]) == expected

    def test_path_check_reports_tests_the_frameworks_collect_by_any_test_prefix(
        self,
    ) -> None:
        path = "src/orders/engine/checks.py"
        for source in (
            "import unittest\n\nclass Orders(unittest.IsolatedAsyncioTestCase):\n"
            "    async def testTotal(self):\n        self.assertTrue(True)\n",
            "import pytest\n\ndef testTotal():\n    assert True\n",
        ):
            with self.subTest(source=source):
                self.write(path, source)
                assert ("TEST.placement", path) in self.findings(path_check, [path])

    def test_path_check_refuses_paths_outside_the_repository(self) -> None:
        assert self.findings(path_check, ["../outside.py", "/etc/hosts"]) == {
            ("STRUCT.folder-placement", "../outside.py"),
            ("STRUCT.folder-placement", "/etc/hosts"),
        }

    def test_record_exceptions_suppress_only_their_rule_and_path(self) -> None:
        self.write("src/orders/engine/utils.py")
        self.write("src/orders/cli/helpers.py")
        self.repo_config["exceptions"] = [
            {
                "rule": "NAME.conventions",
                "path": "src/orders/engine",
                "reason": "owner approval",
            }
        ]
        assert self.findings(naming) == {
            ("NAME.conventions", "src/orders/cli/helpers.py")
        }

    def test_glob_exception_suppresses_only_the_named_subcheck(self) -> None:
        path = "src/orders/engine/performance/test_performance_v2.py"
        other = "src/orders/engine/performance/test_performance_v3.py"
        exception = {
            "rule": "NAME.conventions",
            "check": "child-repeats-parent",
            "path": "src/**/test_performance_v2.py",
            "reason": "owner approval",
        }
        self.repo_config["exceptions"] = [exception]
        for candidate in (path, other):
            self.write(candidate)

        def inspect(*paths: str) -> list[Finding]:
            found = [
                finding
                for candidate in paths
                for finding in naming.path_findings(
                    self.repo, candidate, self.repo_config
                )
            ]
            return apply_exceptions(found, self.repo_config)

        found = inspect(path, other)
        assert not any(
            item.path == path and item.check == "child-repeats-parent" for item in found
        )
        assert any(
            item.path == path and item.rule_id == "NAME.conventions" for item in found
        )
        assert any(
            item.path == other and item.check == "child-repeats-parent"
            for item in found
        )
        del exception["reason"]
        assert any(item.check == "child-repeats-parent" for item in inspect(path))

    def test_pack_defaults_allow_language_test_placement_without_tier_settings(
        self,
    ) -> None:
        for path, content in (
            ("catalogue/test_reader.py", "def test_reader():\n    assert 1 == 1\n"),
            ("catalogue/reader.test.ts", "export const reader = 1;\n"),
            ("catalogue/reader.spec.js", "export const reader = 1;\n"),
            ("catalogue/reader_test.go", "package catalogue\n"),
            ("catalogue/reader.sh", "printf reader\n"),
            ("catalogue/reader.json", "{}\n"),
        ):
            with self.subTest(path=path):
                self.write(path, content)
                found = placement_findings(self.repo, path, {})
                assert not any(f.rule_id == "TEST.placement" for f in found), found


class ImportGraphTests(unittest.TestCase):
    RULES = {
        "STRUCT.tier-readership",
        "STRUCT.single-owner-placement",
        "STRUCT.sibling-isolation",
    }
    FIXTURE = json.loads((FIXTURES / "import-graph.json").read_text())

    def make_repo(self, files: dict[str, str]) -> Path:
        scratch = tempfile.TemporaryDirectory(prefix="omp-import-graph-")
        self.addCleanup(scratch.cleanup)
        repo = Path(scratch.name) / "repo"
        for path, text in files.items():
            target = repo / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
        return repo

    def test_graph_rules_have_violating_and_conforming_public_outcomes(self) -> None:
        outcomes = ("violating", "conforming")
        for case, outcome in itertools.product(self.FIXTURE["cases"], outcomes):
            with self.subTest(case=case["name"], outcome=outcome):
                repo_config = copy.deepcopy(self.FIXTURE["config"])
                repo = self.make_repo(case[outcome])
                expected = set(case["paths"]) if outcome == "violating" else set()
                findings = import_graph_findings(
                    repo, repo_config, inventory=sorted(case[outcome])
                )
                assert rule_paths(findings, case["rule"]) == expected

    def test_no_import_settings_means_no_graph_findings(self) -> None:
        case = self.FIXTURE["cases"][0]
        repo_config = copy.deepcopy(self.FIXTURE["config"])
        del repo_config["structure"]["import_direction"]
        repo = self.make_repo(case["violating"])
        assert (
            import_graph_findings(
                repo, repo_config, inventory=sorted(case["violating"])
            )
            == []
        )

    def test_scan_excludes_python_outside_its_scope(self) -> None:
        repo_config = copy.deepcopy(self.FIXTURE["config"])
        repo_config["structure"]["import_direction"]["scan"] = ["src/orders/commands"]
        files = dict(self.FIXTURE["cases"][0]["violating"])
        files["src/orders/shared/broken.py"] = "this is not Python!\n"
        repo = self.make_repo(files)
        assert import_graph_findings(repo, repo_config, inventory=sorted(files)) == []

    def test_unused_shared_tier_fails_but_driving_tier_does_not(self) -> None:
        repo_config = copy.deepcopy(self.FIXTURE["config"])
        files = {
            "src/orders/shared/model.py": "VALUE = 1\n",
            "src/orders/commands/export.py": "VALUE = 1\n",
        }
        repo = self.make_repo(files)
        found = import_graph_findings(repo, repo_config, inventory=sorted(files))
        assert {(f.rule_id, f.path) for f in found if f.rule_id in self.RULES} == {
            ("STRUCT.tier-readership", "src/orders/shared")
        }


class ConfiguredStepsTests(unittest.TestCase):
    def test_commit_check_cannot_select_automatic_full_naming_or_structure(
        self,
    ) -> None:

        for checker in ("naming", "structure", "path-check"):
            with self.subTest(checker=checker):
                selected, findings = whole_repo.configured_steps(
                    {"checkers": {"check": {"run": [checker]}}}, frozenset({"python"})
                )
                assert selected == []
                assert any(f.rule_id == "CONFIG.complete" for f in findings)
        assert "naming" not in validator.DEFAULT_STEPS
        assert "structure" not in validator.DEFAULT_STEPS

    def test_default_and_unknown_steps(self) -> None:

        _, problems = whole_repo.configured_steps(
            {"checkers": {"check": {"run": ["diff-check"]}}}, PYTHON
        )
        assert [item.path for item in problems] == [".agentrails/config.json#checkers"]
        assert "checkers.check.run names unknown steps" in problems[0].message

        steps, problems = whole_repo.configured_steps(
            {"checkers": {"check": {}}}, PYTHON
        )
        assert (steps, problems) == (list(validator.DEFAULT_STEPS), [])
        assert "adapter lint" in steps

    def test_check_leaves_out_a_step_only_when_the_repo_carries_its_every_rule(
        self,
    ) -> None:

        fanout = ["src/orders/cli/main.py"]
        for carried, runs in (
            ({"FANOUT.general": fanout}, True),
            ({"FANOUT.general": fanout, "FANOUT.large-module": fanout}, False),
        ):
            with self.subTest(carried=sorted(carried)):
                owned = {"checkers": {"check": {"repo": {"python": carried}}}}
                steps, problems = whole_repo.configured_steps(owned, PYTHON)
                assert problems == []
                assert steps == [
                    step
                    for step in validator.DEFAULT_STEPS
                    if runs or step != "python-fanout"
                ]


def test_existing_paths_suppress_old_names_but_not_new_children(tmp_path: Path) -> None:
    old = "legacyUtils/misc.py"
    new = "legacyUtils/helpers.py"
    assert naming.path_findings(tmp_path, old, {}, existing_paths={old}) == []
    found = naming.path_findings(tmp_path, new, {}, existing_paths={old})
    assert {item.path for item in found} == {new}
