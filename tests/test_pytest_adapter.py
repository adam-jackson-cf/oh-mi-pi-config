from __future__ import annotations

import contextlib
import io
import json
import re
import tempfile
import tomllib
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest import mock

import pytest
from test_agentrails_fixture import (
    approval,
    config,
    fixture,
    fixture_inventory,
    write_config,
)

from guardrails.commands import cli
from guardrails.commands.adapters import pytest as adapter
from guardrails.commands.adapters.conformance import RUNTIME_EVIDENCE, load_cases
from guardrails.commands.adapters.entry_points import entry_points
from guardrails.commands.adapters.owned_source import Source
from guardrails.commands.adapters.pytest import guards, mutation, plugin, symbol_usage
from guardrails.commands.adapters.pytest.cases import (
    CollectionError,
    collect as collect_cases,
)
from guardrails.commands.adapters.pytest.conformance import run_conformance
from guardrails.commands.adapters.pytest.dialect import DIALECT
from guardrails.commands.test_evidence import propagation
from guardrails.foundation.findings import Finding
from guardrails.foundation.source import tree
from guardrails.host.process import run_text
from guardrails.test_report.junit import dialect_for, parse_report, parse_text

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parents[1]

ENGINE = ROOT / "agent/extensions/agent-rails/engine"

LOCK = ENGINE / "requirements-pytest.lock"

CONTAINERFILE = ROOT / ".devcontainer/Containerfile"

FIXTURES = ROOT / "tests/fixtures/pytest_adapter"

RULE_IDS = {
    "TEST.no-self-mocking",
    "TEST.no-test-hooks",
    "TEST.no-evasion",
    "TEST.property-seed",
}


def requirement_entries(text: str) -> dict[str, frozenset[str]]:
    """``{requirement spec: hashes}`` from pip requirement text with ``\\`` continuations."""
    entries = {}
    for line in re.sub(r"\\\n", " ", text).splitlines():
        line = line.split("#", 1)[0] if line.lstrip().startswith("#") else line
        line = re.sub(r"\s#.*$", "", line).strip().strip('"')
        if not line:
            continue
        parts = line.split()
        hashes = frozenset(part for part in parts if part.startswith("--hash="))
        spec = " ".join(part for part in parts if not part.startswith("--hash="))
        entries[spec] = hashes
    return entries


def containerfile_lock() -> dict[str, frozenset[str]]:
    text = re.sub(r"\\\n", " ", CONTAINERFILE.read_text())
    block = next(
        line
        for line in text.splitlines()
        if line.startswith("RUN ") and "requirements-pytest.lock" in line
    )
    quoted = re.findall(r'"([^"]+)"', block.split("> /tmp/requirements-pytest.lock")[0])
    return requirement_entries("\n".join(quoted))


# The fixture config's tests section already declares the pytest adapter.
PYTEST_ONLY: dict[str, Any] = {}


def write_repo_config(repo: Path, sections: dict[str, Any]) -> Path:
    """Write the repo's .agentrails/config.json: the fixture config with ``sections`` applied."""
    if not (repo / ".git").exists():
        run_text(["git", "init", "-q", str(repo)], check=True, timeout=60)
    return write_config(repo, config(**sections))


def run_cli(*argv: str) -> tuple[int, str]:
    args = list(argv)
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = cli.main(args)
    return code, out.getvalue()


class PinnedExtraTests(unittest.TestCase):
    def test_lock_pins_the_pyproject_extra_with_hashes(self) -> None:
        pyproject = tomllib.loads((ENGINE / "pyproject.toml").read_text())
        project = pyproject["project"]
        pins = {*project["optional-dependencies"]["pytest"], *project["dependencies"]}
        entries = requirement_entries(LOCK.read_text())
        specs = {spec.split(";")[0].strip() for spec in entries}
        assert pins <= specs
        assert all(entries.values()), "every locked requirement carries a hash"
        assert all("==" in spec for spec in entries), "every requirement is pinned"

    def test_containerfile_installs_exactly_the_lock(self) -> None:
        assert containerfile_lock() == requirement_entries(LOCK.read_text())
        text = CONTAINERFILE.read_text()
        assert "--require-hashes" in text
        assert re.search(r'ENV PATH="/opt/guardrails/bin:\$\{PATH\}"', text)


class StandardLibraryTests(unittest.TestCase):
    def test_shared_parser_loads_the_pytest_dialect_by_adapter_name(self) -> None:
        assert dialect_for("pytest") is DIALECT

    def test_pytest_report_normalises_into_the_shared_schema(self) -> None:
        report = parse_report(FIXTURES / "dialect-mixed.xml", DIALECT)
        cases = {case.id: case for case in report.cases}
        assert sorted(cases) == [
            "tests/test_basket.py::TestPricing::test_price[2-4]",
            "tests/test_basket.py::test_flaky_total",
            "tests/test_basket.py::test_receipt",
            "tests/test_basket.py::test_rounding",
            "tests/test_basket.py::test_total",
            "tests/test_basket.py::test_vendor",
        ]
        vendor = cases["tests/test_basket.py::test_vendor"]
        assert (vendor.outcome, vendor.reason) == ("skipped", "waiting on vendor fix")
        rounding = cases["tests/test_basket.py::test_rounding"]
        assert (rounding.outcome, rounding.reason) == ("xfail", "known defect")
        receipt = cases["tests/test_basket.py::test_receipt"]
        assert receipt.outcome == "error"
        assert "TEST.t1-isolation" in receipt.reason
        assert cases["tests/test_basket.py::test_flaky_total"].retries == 1
        assert report.properties["guardrails.tier"] == "t1"
        assert report.properties["guardrails.runtime"] == "python 3.11.2"
        assert report.wall_s == 0.512

    def test_subtests_the_suite_counts_are_not_read_as_a_truncated_report(
        self,
    ) -> None:
        tallied = subtest_report(
            '<property name="guardrails.subtests.tests" value="7"/>'
            '<property name="guardrails.subtests.failures" value="1"/>'
            '<property name="guardrails.subtests.errors" value="0"/>'
        )
        assert tallied.declared == {"tests": 2, "failures": 0, "errors": 0}
        assert propagation.truncation_findings(tallied) == []
        untallied = subtest_report("")
        assert [
            item.message for item in propagation.truncation_findings(untallied)
        ] == [
            "suites declare 1 failures but the report holds 0",
            "suites declare 9 tests but the report holds 2",
        ]

    def test_guard_evidence_accepts_a_fully_guarded_fast_tier(self) -> None:
        assert adapter.guard_evidence(FIXTURES / "guards-t1-armed.xml", "t1") == []

    def test_guard_evidence_reports_a_missing_fast_tier_guard(self) -> None:
        findings = adapter.guard_evidence(
            FIXTURES / "guards-t1-user-data-only.xml", "t1"
        )
        assert [item.rule_id for item in findings] == ["TEST.t1-isolation"]

    def test_guard_evidence_rejects_another_tiers_report(self) -> None:
        findings = adapter.guard_evidence(FIXTURES / "guards-t1-armed.xml", "t2")
        assert [item.rule_id for item in findings] == ["TEST.failure-propagation"]

    def test_user_data_guard_protects_home_but_not_allowed_roots(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            home = Path(scratch, "home")
            project = home / "project"
            self.addCleanup(
                setattr, guards.STATE, "protected_root", guards.STATE.protected_root
            )
            self.addCleanup(
                setattr, guards.STATE, "allowed_roots", guards.STATE.allowed_roots
            )
            guards.configure(str(home), [str(project)])
            assert guards.is_protected(str(home / ".config/app.json"))
            assert not guards.is_protected(str(project / "out.txt"))
            assert not guards.is_protected(str(Path(scratch, "elsewhere.txt")))
            write = guards.user_data_violation("open", (str(home / "a"), "w", 0))
            read = guards.user_data_violation("open", (str(home / "a"), "r", 0))
            assert write is not None
            assert "TEST.user-data-guard" in write
            assert read is None

    def test_fast_tier_guard_names_process_and_network_events(self) -> None:
        process = guards.fast_tier_violation(
            "subprocess.Popen", ("git", ["git"], None, None)
        )
        assert process is not None
        assert "TEST.t1-isolation" in process
        assert guards.fast_tier_violation("open", ("x", "r", 0)) is None

    def test_fast_tier_guard_blocks_host_name_resolution(self) -> None:
        for event, args in (
            ("socket.getaddrinfo", ("example.com", 443, 0, 0, 0)),
            ("socket.gethostbyname", ("example.com",)),
            ("socket.gethostbyaddr", ("192.0.2.1",)),
            ("socket.getnameinfo", (("192.0.2.1", 443), 0)),
        ):
            reason = guards.fast_tier_violation(event, args)
            assert reason is not None, event
            assert "TEST.t1-isolation" in reason

    def test_rules_load_with_catalogue_ids_and_known_scopes(self) -> None:
        rules = adapter_lint_rules()
        assert {rule["id"] for rule in rules} == RULE_IDS
        assert all(rule["scope"] in {"tests", "production"} for rule in rules)


class TestOnlySymbolCase(unittest.TestCase):
    PRODUCTION = {
        "shop/cart.py": (
            "def total(items):\n    return sum(items)\n\n\n"
            "def reset_cache_for_tests():\n    pass\n\n\n"
            "def _private():\n    pass\n\n\nclass Basket:\n    pass\n"
        ),
        "shop/cli.py": "from shop.cart import total\n\n\ndef main():\n    print(total([1]))\n",
    }

    TESTS = {
        "tests/test_cart.py": (
            "from shop.cart import Basket, _private, reset_cache_for_tests, total\n"
            "from shop.cli import main\n"
        )
    }

    REPO_CONFIG = {"tests": {"public_entry_points": {"shop": ["shop.cli:main"]}}}

    def findings(
        self,
        production: dict[str, str] | None = None,
        repo_config: dict[str, Any] | None = None,
        manifests: dict[str, str] | None = None,
    ) -> list[Finding]:
        production = production or self.PRODUCTION
        files = {**production, **self.TESTS}
        sources = {
            path: Source(path, text, tree.parse(path, text))
            for path, text in files.items()
        }
        points = entry_points(repo_config or self.REPO_CONFIG)
        owned = symbol_usage.owner(points, files)
        with tempfile.TemporaryDirectory() as scratch:
            for path, text in (manifests or {}).items():
                Path(scratch, path).write_text(text)
            outside = symbol_usage.ScriptManifests(
                Path(scratch), sorted(manifests or {}), points
            )
            return symbol_usage.test_only_findings(
                sources, self.TESTS.__contains__, set(production), owned.index, outside
            )


class TestOnlySymbolTests(TestOnlySymbolCase):
    def test_symbol_only_tests_use_is_reported(self) -> None:
        found = self.findings()
        assert sorted((f.rule_id, f.path, f.message.split("'")[1]) for f in found) == [
            ("TEST.no-test-hooks", "shop/cart.py", "Basket"),
            ("TEST.no-test-hooks", "shop/cart.py", "reset_cache_for_tests"),
        ]
        assert "(tests/test_cart.py)" in found[0].message

    def test_production_use_entry_points_and_exports_pass(self) -> None:
        production = {
            **self.PRODUCTION,
            "shop/__init__.py": (
                "from shop.cart import Basket\nfrom shop.cart import *\n"
                "__all__ = ['reset_cache_for_tests']\n"
            ),
        }
        assert self.findings(production) == []

    def test_console_scripts_are_production_uses(self) -> None:
        manifest = '[project.scripts]\nreset = "shop.cart:reset_cache_for_tests"\n'
        found = self.findings(manifests={"pyproject.toml": manifest})
        assert [item.message.split("'")[1] for item in found] == ["Basket"]
        (broken, *rest) = self.findings(manifests={"pyproject.toml": "[project"})
        assert (broken.rule_id, broken.path) == ("TEST.no-test-hooks", "pyproject.toml")
        assert "cannot read pyproject.toml" in broken.message
        assert len(rest) == 2

    def test_symbol_nothing_uses_is_left_to_other_rules(self) -> None:
        production = {"shop/cart.py": "def unused():\n    pass\n"}
        assert self.findings(production) == []

    def test_concatenated_and_escaped_strings_count_as_production_use(self) -> None:
        production = {
            **self.PRODUCTION,
            "shop/__init__.py": (
                "from shop.cart import *\n"
                "__all__ = ['reset_cache_' 'for_tests', 'Bas\\x6bet']\n"
            ),
        }
        assert self.findings(production) == []


def adapter_lint_rules() -> list[dict[str, Any]]:
    patterns: list[dict[str, Any]] = json.loads(
        (ENGINE / "data/pytest-patterns.json").read_text()
    )
    return patterns


def production_findings(text: str) -> list[str]:
    from guardrails.commands.adapters.pytest import lint

    path = "shop/settings.py"
    loaded = Source(path, text, tree.parse(path, text))
    rules = [rule for rule in lint.load_patterns() if rule.scope == "production"]
    return [item.message for item in lint.file_findings(loaded, rules, frozenset())]


class ProductionHookTests(unittest.TestCase):
    def test_hook_phrases_count_in_declared_names_only(self) -> None:
        assert production_findings(
            "def reset_for_testing():\n    pass\n\n\n"
            "class SwitchTestMode:\n    pass\n\n\n"
            "def total(items, testOnly=False):\n    return len(items)\n"
        ) == [
            "line 1: production code declares a test-only hook (reset_for_testing)",
            "line 5: production code declares a test-only hook (SwitchTestMode)",
            "line 9: production code declares a test-only hook (testOnly)",
        ]
        assert (
            production_findings(
                "import lib\n\nis_testing = lib.reset_for_testing(1)\nlatest_only = 2\n\n\n"
                "def test_only_findings():\n    pass\n"
            )
            == []
        )

    def test_a_binding_written_inside_a_string_binds_nothing(self) -> None:
        assert (
            production_findings(
                'import os\n\nHELP = """\nMODE = "TESTING"\n"""\n\n\n'
                "def mode():\n    return os.environ.get(MODE)\n"
            )
            == []
        )
        assert production_findings(
            'import os\n\nMODE = "TESTING"\n\n\ndef mode():\n'
            "    return os.environ.get(MODE)\n"
        ) == [
            "line 7: production code reads a test marker from the environment or loaded "
            'modules ("TESTING")'
        ]

    def test_comparing_an_environment_value_with_a_test_value_is_a_marker_read(
        self,
    ) -> None:
        assert production_findings(
            "import os\n\nLOCAL = os.environ.get('APP_ENV') == 'test'\n"
            "REMOTE = os.getenv('APP_ENV') != 'production'\n"
        ) == [
            "line 3: production code reads a test marker from the environment or loaded "
            "modules (os.environ.get('APP_ENV') == 'test')"
        ]


class ExtraTests(unittest.TestCase):
    def test_static_collection_reads_testcase_classes_of_any_name(self) -> None:
        collected = collect_cases("tests/test_shop.py", UNITTEST_SHOP_TEST)
        assert set(collected.behaviours) == {
            "tests/test_shop.py::FastPrices::test_price_doubles",
            "tests/test_shop.py::SlowPrices::test_price_of_zero",
        }


def fingerprints(source: str) -> dict[str, str]:
    collected = collect_cases("tests/test_cart.py", source)
    return {
        case.selector.split("::", 1)[1]: case.fingerprint for case in collected.cases
    }


class StaticCaseTests(unittest.TestCase):
    def test_formatting_renamed_locals_and_temporaries_share_one_fingerprint(
        self,
    ) -> None:
        found = fingerprints(DUPLICATE_SHAPES)
        assert (
            found["test_direct"]
            == found["test_formatted"]
            == found["test_temporary_and_renamed"]
        )
        assert found["test_tab_escape"] == found["test_hex_escape"]
        assert found["test_other_value"] != found["test_direct"]

    def test_parametrize_ids_resolve_module_constants_and_folded_values(self) -> None:
        collected = collect_cases("tests/test_cart.py", PARAMETRIZED_SHAPES)
        assert [case.selector.split("::", 1)[1] for case in collected.cases] == [
            "test_totals[row-one]",
            "test_totals[Two]",
            "test_sizes[True-0]",
            "test_sizes[True-1]",
            "test_sizes[unset-0]",
            "test_sizes[unset-1]",
            "test_sizes[a\\tb-0]",
            "test_sizes[a\\tb-1]",
        ]

    def test_unittest_camel_case_names_name_their_behaviour(self) -> None:
        from guardrails.checker.growth import Snapshot, growth_findings

        collected = collect_cases(
            "tests/test_cart.py",
            "import unittest\n\n\nclass Cart(unittest.TestCase):\n"
            "    def testAddsItemToBasket(self):\n        pass\n\n\n"
            "def test_adds_item():\n    pass\n",
        )
        assert sorted(str(value) for value in collected.behaviours.values()) == [
            "adds item",
            "adds item to basket",
        ]
        head = Snapshot({}, dict(collected.behaviours), {})
        assert growth_findings(Snapshot({}, {}, {}), head) == []

    def test_unparsable_test_file_is_a_collection_error(self) -> None:
        with pytest.raises(
            CollectionError, match=r"cannot parse tests/test_cart\.py as python: line 1"
        ):
            collect_cases("tests/test_cart.py", "def test_broken(:\n    pass\n")

    def test_mutation_spans_run_from_the_first_decorator_to_the_last_statement(
        self,
    ) -> None:
        source = (
            "import functools\n\n\n@functools.cache\ndef total(items):\n"
            "    return sum(items)\n    # trailing note\n\n\n"
            "class Account:\n    @property\n    def balance(self):\n        return 0\n"
        )
        assert mutation.spans("src/ledger.py", source) == {
            (None, "total"): (4, 6),
            ("Account", "balance"): (11, 13),
        }


SUBTEST_REPORT = """\
<testsuites><testsuite tests="9" failures="1" errors="0">
<properties>{properties}</properties>
<testcase classname="tests.test_shop.Prices" name="test_rows" file="tests/test_shop.py"/>
<testcase classname="tests.test_shop.Prices" name="test_total" file="tests/test_shop.py"/>
</testsuite></testsuites>
"""


def subtest_report(properties: str) -> Any:
    text = SUBTEST_REPORT.format(properties=properties)
    return DIALECT.complete(Path("report.xml"), parse_text(text, DIALECT, "report.xml"))


UNITTEST_SHOP_TEST = """\
import unittest

import pytest

from shop.core import price

@pytest.mark.fast
class FastPrices(unittest.TestCase):
    def test_price_doubles(self):
        self.assertEqual(price(3), 6)

class PriceCase(unittest.TestCase):
    pytestmark = pytest.mark.slow

class SlowPrices(PriceCase):
    def test_price_of_zero(self):
        self.assertEqual(price(0), 0)
"""

DUPLICATE_SHAPES = """\
from shop.cart import total as add_up


def test_direct():
    assert add_up([1, 2]) == 3


def test_formatted():
    assert (add_up(
        [1, 2,],
    ) == (3))  # same call and assertion


def test_temporary_and_renamed():
    items = [1, 2]
    result = add_up(items)
    assert result == 3


def test_other_value():
    assert add_up([1, 3]) == 3


def test_tab_escape():
    assert add_up(["a\\tb"]) == 3


def test_hex_escape():
    assert add_up(['a\\x09b']) == 3
"""

PARAMETRIZED_SHAPES = """\
import pytest

LABEL = "row"
NAMES = "items, expected"
ROWS = [([1], 1), ([2], 2)]
COUNT = len("ab")


@pytest.mark.parametrize(NAMES, ROWS, ids=[f"{LABEL}-one", "two".replace("t", "T")])
def test_totals(items, expected):
    assert sum(items) == expected


@pytest.mark.parametrize("size", range(COUNT))
@pytest.mark.parametrize("flag", [True, pytest.param(None, id="unset"), "a\\tb"])
def test_sizes(size, flag):
    assert size >= 0
"""


class ConformanceRunTests(unittest.TestCase):
    def harness(self, **checks: Any) -> Any:
        from guardrails.commands.adapters import conformance

        def build(root: Path, case: dict[str, Any]) -> conformance.Project:
            return conformance.Project(root, "placed", {})

        return conformance.Harness("probe", "probe-", build, checks)

    def test_a_crash_inside_one_case_fails_only_that_case(self) -> None:
        from guardrails.commands.adapters import conformance

        def crash(project: Any, case: dict[str, Any]) -> tuple[bool, str]:
            raise AttributeError("adapter bug")

        harness = self.harness(
            source=crash, **{"static-cases": lambda project, case: (True, "ok")}
        )
        cases = [
            case
            for case in conformance.load_cases()
            if case["evidence"] in {"source", "static-cases"}
        ]
        for case, result in zip(
            cases, conformance.run_cases(harness, cases), strict=True
        ):
            with self.subTest(case=case["id"]):
                assert result.passed is (case["evidence"] == "static-cases")
                if not result.passed:
                    assert result.detail == "AttributeError: adapter bug"

    def test_a_missing_prerequisite_is_one_finding_and_blocks_only_runtime_cases(
        self,
    ) -> None:
        from dataclasses import replace

        from guardrails.commands.adapters import conformance

        passing = {
            kind: (lambda project, case: (True, "ok"))
            for kind in ("source", "static-cases", "run-report", "collection")
        }
        harness = replace(
            self.harness(**passing),
            missing=conformance.Prerequisite("no runner here", "install the runner"),
        )
        cases = conformance.load_cases()
        results = conformance.run_cases(harness, cases)
        for case, result in zip(cases, results, strict=True):
            with self.subTest(case=case["id"]):
                runtime = case["evidence"] in conformance.RUNTIME_EVIDENCE
                assert result.passed is not runtime
        found = conformance.findings(harness, results)
        assert [(item.rule_id, item.fix) for item in found] == [
            (conformance.PREREQUISITE, "install the runner")
        ]


@pytest.mark.parametrize(
    "case_id",
    [case["id"] for case in load_cases() if case["evidence"] not in RUNTIME_EVIDENCE],
)
def test_source_conformance(case_id: str) -> None:
    (result,) = run_conformance([case_id])
    assert result.passed, result.detail


def test_parallel_workers_inherit_the_run_s_protected_home(tmp_path: Path) -> None:
    home = tmp_path / "real-home"
    config = SimpleNamespace(
        stash={plugin.SESSION_KEY: SimpleNamespace(protected_home=str(home))}
    )
    workerinput: dict[str, str] = {}
    node = SimpleNamespace(config=config, workerinput=workerinput)
    plugin.pytest_configure_node(cast(Any, node))
    worker = cast(pytest.Config, SimpleNamespace(workerinput=workerinput))
    assert plugin.real_home(worker) == str(home)


class CollectionOptionTests(unittest.TestCase):
    def test_an_invalid_collect_timeout_is_a_finding(self) -> None:
        from guardrails.commands.adapters.pytest.tiers import list_tiers

        with tempfile.TemporaryDirectory() as scratch:
            repo = Path(scratch)
            repo_config = {
                **SHOP_REPO_CONFIG,
                "checkers": {"adapter_pytest": {"collect_timeout_s": 0}},
            }
            (found,) = list_tiers(repo, repo_config, ["t1"], Path(scratch) / "out")
        assert found.rule_id == "TEST.failure-propagation"
        assert "collect_timeout_s must be a positive finite number" in found.message


class MarkerReadTests(unittest.TestCase):
    def test_cli_lint_reports_marker_reads_but_not_marker_shaped_data(self) -> None:
        reads = [
            'os.getenv("SHOP_TESTING")',
            'os.environ.get("PYTEST_CURRENT_TEST")',
            'os.environ.pop("TEST_MODE", None)',
            'os.environ.setdefault("UNDER_TEST", "1")',
            'os.environ["TESTING"]',
            '"TESTING" in os.environ',
            'environ.get("SHOP_TESTING")',
            '"pytest" in sys.modules',
            'sys.modules.get("unittest")',
            'sys.modules["pytest"]',
        ]
        with tempfile.TemporaryDirectory() as scratch:
            repo = Path(scratch)
            (repo / "shop").mkdir()
            (repo / "shop/flags.py").write_text(
                "import os\nimport sys\nfrom os import environ\n\n\n"
                "def flags():\n    return [\n"
                + "".join(f"        {read},\n" for read in reads)
                + "    ]\n"
            )
            (repo / "shop/indirect.py").write_text(
                "import importlib.util\nimport os\n\n"
                'MARKER = "PYTEST_CURRENT_TEST"\n'
                "ENV = os.environ\n"
                'MODE = "SHOP_MODE"\n\n\n'
                "def flags():\n    return [\n"
                "        os.environ.get(MARKER),\n"
                '        ENV.get("PYTEST_CURRENT_TEST"),\n'
                '        importlib.util.find_spec("pytest"),\n'
                "        os.environ.get(MODE),\n"
                "    ]\n"
            )
            (repo / "shop/runners.py").write_text(
                'RUNNERS = ("pytest", "unittest")\n'
                'ARTIFACTS = {"TESTS_INVENTORY": "tests.json"}\n\n\n'
                "def known(name):\n    return name in RUNNERS and ARTIFACTS[name]\n"
            )
            with (
                mock.patch(
                    "guardrails.foundation.inventory.listed_paths",
                    side_effect=fixture_inventory,
                ),
                mock.patch(
                    "guardrails.commands.cli.load_config",
                    return_value=config(**SHOP_REPO_CONFIG),
                ),
            ):
                code, out = run_cli(
                    "adapter",
                    "--repo",
                    str(repo),
                    "pytest",
                    "lint",
                    "shop/flags.py",
                    "shop/indirect.py",
                    "shop/runners.py",
                )
        assert code == 1
        assert marker_lines(out, "shop/flags.py") == list(range(8, 8 + len(reads)))
        assert marker_lines(out, "shop/indirect.py") == [11, 12, 13]
        assert "shop/runners.py" not in out
        assert "remediation TEST.no-test-hooks: root cause: " in out


def marker_lines(out: str, path: str) -> list[int]:
    return sorted(
        int(line.split(": line ")[1].split(":")[0])
        for line in out.splitlines()
        if line.startswith(f"{path}: TEST.no-test-hooks: line ")
    )


class StandardLibraryCliTests(unittest.TestCase):
    def test_cli_prints_tier_arguments_and_mutation_tool(self) -> None:
        with (
            tempfile.TemporaryDirectory() as scratch,
            mock.patch("guardrails.commands.cli.load_config", return_value=config()),
        ):
            repo = Path(scratch)
            report = Path(scratch).parent / "reports/t1.xml"
            code, out = run_cli(
                "adapter",
                "--repo",
                str(repo),
                "pytest",
                "junit-args",
                "--tier",
                "t1",
                "--out",
                str(report),
            )
            assert code == 0
            assert "--guardrails-guard=fast-tier,user-data" in out
            assert "--guardrails-tier=t1" in out
            assert f"--junitxml={report}" in out
            for inside in ("reports/t1.xml", str(Path(scratch) / "t1.xml")):
                code, out = run_cli(
                    "adapter",
                    "--repo",
                    str(repo),
                    "pytest",
                    "junit-args",
                    "--tier",
                    "t1",
                    "--out",
                    inside,
                )
                assert code == 1
                assert "GUARDRAILS.output-outside-repo" in out
            code, out = run_cli(
                "adapter", "--repo", str(repo), "pytest", "mutation-tool"
            )
            assert code == 0
            assert out.startswith("mutmut ")


SHOP_REPO_CONFIG: dict[str, Any] = {
    "tests": {
        "adapters": [
            {
                "name": "pytest",
                "tiers": {
                    "t1": {"selector": "fast", "location": "tests"},
                    "t2": {"selector": "slow", "location": "tests"},
                },
            }
        ],
        "public_entry_points": {"shop": ["shop.core:Basket"]},
        "tiers": {
            "t1": {"command": "pytest -m fast"},
            "t2": {"command": "pytest -m slow"},
            "t3": {"none": True},
        },
        "layout": {"test_file_patterns": ["test_*.py"]},
    },
    "checkers": {},
    "houseStyle": {"version": 1},
    "exceptions": [],
    "approvals": [
        *fixture()["approvals"],
        approval("exemption", "tiers.t3", "no exploratory tier"),
    ],
}


def stage_mutation_fixture(repo: Path) -> Path:
    source = FIXTURES / "mutmut-run"
    core = repo / "src/ledger/core.py"
    core.parent.mkdir(parents=True, exist_ok=True)
    core.write_text((source / "core.py.txt").read_text())
    meta = repo / "mutants/src/ledger/core.py.meta"
    meta.parent.mkdir(parents=True, exist_ok=True)
    meta.write_bytes((source / "core.py.meta").read_bytes())
    return meta


class MutationReportTests(unittest.TestCase):
    def test_mutmut_results_normalise_to_function_spans(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            repo = Path(scratch)
            meta = stage_mutation_fixture(repo)
            report_path = repo / "report.json"
            assert meta.is_file()
            assert mutation.write_report(repo, report_path) == []
            report = json.loads(report_path.read_text())
        spans = {
            (m["id"].rsplit(".", 1)[1], m["start_line"], m["end_line"], m["status"])
            for m in report["mutants"]
        }
        assert spans == {
            ("x_total__mutmut_1", 1, 2, "killed"),
            ("x_clamp__mutmut_1", 5, 10, "survived"),
            ("x_clamp__mutmut_2", 5, 10, "survived"),
            ("xǁAccountǁdeposit__mutmut_1", 14, 15, "killed"),
        }
        assert {m["path"] for m in report["mutants"]} == {"src/ledger/core.py"}

    def test_missing_mutmut_results_are_a_finding(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            repo = Path(scratch)
            report = repo / "report.json"
            (finding,) = mutation.write_report(repo, report)
            assert "no mutmut results" in finding.message
            assert not report.exists()

    def test_exit_codes_map_to_shared_statuses(self) -> None:
        assert [mutation.status(code) for code in (1, 0, 33, 36, None, 2, 34)] == [
            "killed",
            "survived",
            "no_tests",
            "timeout",
            "incomplete",
            "incomplete",
            "incomplete",
        ]


if __name__ == "__main__":
    unittest.main()
