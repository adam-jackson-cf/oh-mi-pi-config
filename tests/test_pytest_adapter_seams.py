from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from guardrails.host.process import run_bytes, run_text

sys.path.insert(
    0, str(Path(__file__).resolve().parents[1] / "agent/extensions/agent-rails/engine")
)

import pytest
from test_agentrails_fixture import approval, fixture
from test_pytest_adapter import (
    ENGINE,
    PYTEST_ONLY,
    UNITTEST_SHOP_TEST,
    TestOnlySymbolCase,
    run_cli,
    write_repo_config,
)

from guardrails.commands.adapters import pytest as adapter
from guardrails.commands.adapters.pytest.dialect import DIALECT
from guardrails.commands.adapters.pytest.invocation import tier_arguments
from guardrails.commands.check import whole_repo
from guardrails.commands.test_evidence import propagation
from guardrails.test_report.collect_list import read_ids
from guardrails.test_report.junit import parse_report

pytestmark = pytest.mark.seam


def marker_lines(out: str, path: str) -> list[int]:
    return sorted(
        int(line.split(": line ")[1].split(":")[0])
        for line in out.splitlines()
        if line.startswith(f"{path}: TEST.no-test-hooks: line ")
    )


def git(repo: Path, *args: str) -> None:
    run_bytes(
        ["git", "-C", str(repo), *args],
        check=True,
        timeout=60,
        env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"},
    )


class StandardLibraryTests(unittest.TestCase):
    def test_adapter_modules_import_without_the_extra(self) -> None:
        code = (
            "import sys\n"
            f"sys.path.insert(0, {str(ENGINE)!r})\n"
            "import guardrails.commands.adapters.pytest, guardrails.commands.adapters.pytest.dialect\n"
            "import guardrails.commands.adapters.pytest.guards, guardrails.commands.adapters.pytest.tiers\n"
            "import guardrails.commands.adapters.pytest.lint\n"
            "assert 'pytest' not in sys.modules and 'ast_grep_py' not in sys.modules\n"
        )
        result = run_text([sys.executable, "-I", "-c", code], timeout=60)
        assert result.returncode == 0, result.stderr


GIT_ENV = {
    "GIT_AUTHOR_NAME": "Fixture",
    "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
    "GIT_COMMITTER_NAME": "Fixture",
    "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
}


class TestOnlySymbolTests(TestOnlySymbolCase):
    def test_lint_reports_test_only_symbols_in_linted_production_files(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            repo = Path(scratch)
            repo_config = {
                **self.REPO_CONFIG,
                "tests": {
                    **self.REPO_CONFIG.get("tests", {}),
                    "adapters": [
                        {
                            "name": "pytest",
                            "tiers": {
                                "t1": {"location": "tests", "selector": "fast"},
                                "t2": {"location": "tests", "selector": "slow"},
                                "t3": {"location": "tests", "selector": "explore"},
                            },
                        }
                    ],
                    "layout": {"test_file_patterns": ["test_*.py"]},
                },
            }
            write_repo_config(repo, repo_config)
            for path, text in {**self.PRODUCTION, **self.TESTS}.items():
                (repo / path).parent.mkdir(parents=True, exist_ok=True)
                (repo / path).write_text(text)
            code, out = run_cli(
                "adapter", "--repo", str(repo), "pytest", "lint", "shop/cart.py"
            )
        assert code == 1
        assert "production symbol 'reset_cache_for_tests' is used only by tests" in out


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


class UnreadableSourceTests(unittest.TestCase):
    def test_unparseable_and_undecodable_files_are_findings_not_skips(self) -> None:
        from guardrails.commands.adapters.pytest.lint import lint

        with tempfile.TemporaryDirectory() as scratch:
            repo = shop_repository(Path(scratch))
            (repo / "shop/broken.py").write_text("def broken(:\n    pass\n")
            (repo / "tests/test_bytes.py").write_bytes(b"\xff\xfe")
            git(repo, "add", ".")
            found = lint(repo, SHOP_REPO_CONFIG, [])
        unreadable = sorted(
            (item.rule_id, item.path, item.message.split(":")[0])
            for item in found
            if item.message.startswith("cannot")
        )
        assert unreadable == [
            (
                "TEST.no-evasion",
                "tests/test_bytes.py",
                "cannot read source for AST analysis",
            ),
            (
                "TEST.no-test-hooks",
                "shop/broken.py",
                "cannot parse source for AST analysis",
            ),
        ]

    def test_an_invalid_collect_timeout_is_a_finding(self) -> None:
        from guardrails.commands.adapters.pytest.tiers import list_tiers

        with tempfile.TemporaryDirectory() as scratch:
            repo = shop_repository(Path(scratch))
            repo_config = {
                **SHOP_REPO_CONFIG,
                "checkers": {"adapter_pytest": {"collect_timeout_s": 0}},
            }
            (found,) = list_tiers(repo, repo_config, ["t1"], Path(scratch) / "out")
        assert found.rule_id == "TEST.failure-propagation"
        assert "collect_timeout_s must be a positive finite number" in found.message


SHOP_TEST = """\
import pytest
from shop.core import price


@pytest.mark.fast
def test_price_doubles():
    assert price(3) == 6


@pytest.mark.slow
def test_price_of_zero():
    assert price(0) == 0
"""


def shop_repository(root: Path, test_source: str = SHOP_TEST) -> Path:
    repo = root / "repo"
    (repo / "shop").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / "shop/__init__.py").write_text("")
    (repo / "shop/core.py").write_text(
        "def price(quantity):\n    return quantity * 2\n"
    )
    (repo / "pytest.ini").write_text(
        "[pytest]\nmarkers =\n    fast: t1\n    slow: t2\n"
    )
    (repo / "tests/test_shop.py").write_text(test_source)
    write_repo_config(repo, SHOP_REPO_CONFIG)
    git(repo, "init", "-q")
    git(repo, "add", ".")
    git(
        repo,
        "-c",
        "user.name=test",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "-q",
        "-m",
        "fixture",
    )
    return repo


SELF_MOCKING_TEST = """\
from unittest import mock

import pytest
from shop.core import price


@pytest.mark.fast
def test_price_doubles():
    with mock.patch("shop.core.price"):
        assert price(3)
"""


class CommitScopeTests(unittest.TestCase):
    def test_commit_check_reports_only_the_self_mocks_a_staged_test_adds(
        self,
    ) -> None:
        added = (
            "\n\n@pytest.mark.fast\ndef test_price_of_zero():\n"
            '    with mock.patch("shop.core.price"):\n        assert price(0) == 0\n'
        )
        repo_config = {
            **SHOP_REPO_CONFIG,
            "checkers": {"check": {"run": ["adapter lint"]}},
        }
        with tempfile.TemporaryDirectory() as scratch:
            repo = shop_repository(Path(scratch), SELF_MOCKING_TEST)
            target = repo / "tests/test_shop.py"
            target.write_text("import os\n" + SELF_MOCKING_TEST)
            git(repo, "add", ".")
            untouched = whole_repo.run(repo, repo_config, [])
            target.write_text("import os\n" + SELF_MOCKING_TEST + added)
            git(repo, "add", ".")
            found = whole_repo.run(repo, repo_config, [])
        assert untouched == []
        assert [(item.rule_id, item.message.split(":")[0]) for item in found] == [
            ("TEST.no-self-mocking", "line 16")
        ]


class ExtraTests(unittest.TestCase):
    def test_every_conformance_case_passes(self) -> None:
        from guardrails.commands.adapters.conformance import load_cases
        from guardrails.commands.adapters.pytest.conformance import run_conformance

        results = run_conformance([])
        assert len(results) == len(load_cases())
        for result in results:
            with self.subTest(case=result.case_id):
                assert result.passed, result.detail

    def test_conformance_runs_ignore_the_callers_framework_variables(self) -> None:
        from guardrails.commands.adapters.pytest.conformance import run_conformance

        caller = {
            "PYTEST_PLUGINS": "absent_plugin_module",
            "PYTEST_ADDOPTS": "--absent-option",
        }
        with mock.patch.dict(os.environ, caller):
            (result,) = run_conformance(["fast-tier-clean"])
        assert result.passed, result.detail

    def test_cli_lint_reports_self_mocking_in_a_repository(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            source = SHOP_TEST + (
                "\n\ndef test_patched(monkeypatch):\n"
                "    import shop.core\n"
                "    monkeypatch.setattr('shop.core.price', lambda q: 0)\n"
            )
            repo = shop_repository(Path(scratch), source)
            code, out = run_cli("adapter", "--repo", str(repo), "pytest", "lint")
            assert code == 1
            assert "tests/test_shop.py: TEST.no-self-mocking: line 17" in out

    def test_cli_lint_drops_findings_under_the_record_exclusions(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            source = SHOP_TEST + (
                "\n\ndef test_patched(monkeypatch):\n"
                "    import shop.core\n"
                "    monkeypatch.setattr('shop.core.price', lambda q: 0)\n"
            )
            repo = shop_repository(Path(scratch), source)
            excluded = {
                **SHOP_REPO_CONFIG,
                "checkers": {
                    **SHOP_REPO_CONFIG.get("checkers", {}),
                    "check": {"exclude": ["tests/**"]},
                },
            }
            write_repo_config(repo, excluded)
            code, out = run_cli("adapter", "--repo", str(repo), "pytest", "lint")
            assert "TEST.no-self-mocking" not in out
            assert "shop/core.py: TEST.no-test-hooks" in out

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
            repo = shop_repository(Path(scratch))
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

    def test_tier_listing_feeds_the_shared_collection_check(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            repo = shop_repository(Path(scratch))
            out_dir = Path(scratch, "collections")
            code, out = run_cli(
                "adapter", "--repo", str(repo), "pytest", "tiers", "--out", str(out_dir)
            )
            assert code == 0, out
            listing = (out_dir / "t1.txt").read_text()
            assert "tests/test_shop.py::test_price_doubles" in listing
            code, out = run_cli(
                "collection-check",
                "--repo",
                str(repo),
                "--tier",
                f"t1={out_dir / 't1.txt'}",
                "--tier",
                f"t2={out_dir / 't2.txt'}",
            )
            assert code == 1
            assert "TEST.tier-selectors" in out
            assert "selected by tiers t1, t2" in out

    def test_guard_run_writes_the_shared_run_properties(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            repo = shop_repository(Path(scratch))
            report = Path(scratch, "t1.xml")
            command = [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "-p",
                "no:cacheprovider",
                "-m",
                "fast",
                *tier_arguments("t1", str(report)),
                "tests",
            ]
            environment = {**os.environ, "PYTHONPATH": str(ENGINE)}
            environment.pop("PYTEST_ADDOPTS", None)
            result = run_text(command, cwd=repo, env=environment, timeout=300)
            assert result.returncode == 0, result.stdout + result.stderr
            head = run_text(
                ["git", "-C", str(repo), "rev-parse", "HEAD"], timeout=60
            ).stdout.strip()
            parsed = parse_report(report, DIALECT)
            assert parsed.properties["guardrails.revision"] == head
            assert parsed.properties["guardrails.tier"] == "t1"
            assert parsed.properties["guardrails.exit_code"] == "0"
            assert parsed.properties["guardrails.runtime"].startswith("python 3.")
            assert [case.id for case in parsed.cases] == [
                "tests/test_shop.py::test_price_doubles"
            ]
            assert adapter.guard_evidence(report, "t1") == []

    def test_parallel_workers_guard_the_real_home_of_the_run(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            home, temporary, project = root / "home", root / "tmp", root / "project"
            for folder in (home, temporary, project / "tests"):
                folder.mkdir(parents=True)
            (project / "tests/test_home.py").write_text(
                "import os\nfrom pathlib import Path\n\n\n"
                "def test_writes_the_real_home():\n"
                '    Path(os.environ["REAL_HOME"], "note.txt").write_text("x")\n',
                encoding="utf-8",
            )
            environment = {
                **os.environ,
                "PYTHONPATH": str(ENGINE),
                "HOME": str(home),
                "TMPDIR": str(temporary),
                "REAL_HOME": str(home),
            }
            environment.pop("PYTEST_ADDOPTS", None)
            result = run_text(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "-q",
                    "-p",
                    "no:cacheprovider",
                    "-p",
                    "guardrails.commands.adapters.pytest.plugin",
                    "--guardrails-guard=user-data",
                    "-n",
                    "2",
                    "tests",
                ],
                cwd=project,
                env=environment,
                timeout=300,
            )
            assert result.returncode == 1, result.stdout + result.stderr
            assert "TEST.user-data-guard" in result.stdout
            assert not (home / "note.txt").exists()

    def test_a_clean_run_with_unittest_subtests_passes_report_check(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            repo = shop_repository(Path(scratch), UNITTEST_SUBTEST_TEST)
            report = Path(scratch, "t1.xml")
            environment = {**os.environ, "PYTHONPATH": str(ENGINE)}
            environment.pop("PYTEST_ADDOPTS", None)
            result = run_text(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "-q",
                    "-p",
                    "no:cacheprovider",
                    "-m",
                    "fast",
                    *tier_arguments("t1", str(report)),
                    "tests",
                ],
                cwd=repo,
                env=environment,
                timeout=300,
            )
            assert result.returncode == 0, result.stdout + result.stderr
            parsed = parse_report(report, DIALECT)
            assert propagation.evaluate(parsed, SHOP_REPO_CONFIG, None) == []
            assert parsed.properties["guardrails.subtests.tests"] == "3"

    def test_unittest_suites_take_tier_markers_and_run_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            repo = shop_repository(Path(scratch), UNITTEST_SHOP_TEST)
            (repo / "tests/test_shop_module.py").write_text(UNITTEST_MODULE_TEST)
            out_dir = Path(scratch, "collections")
            code, out = run_cli(
                "adapter", "--repo", str(repo), "pytest", "tiers", "--out", str(out_dir)
            )
            assert code == 0, out
            assert read_ids(out_dir / "t1.txt") == [
                "tests/test_shop.py::FastPrices::test_price_doubles"
            ]
            assert read_ids(out_dir / "t2.txt") == [
                "tests/test_shop.py::SlowPrices::test_price_of_zero",
                "tests/test_shop_module.py::ModulePrices::test_price_of_one",
            ]
            report = Path(scratch, "t1.xml")
            environment = {**os.environ, "PYTHONPATH": str(ENGINE)}
            environment.pop("PYTEST_ADDOPTS", None)
            result = run_text(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "-q",
                    "-p",
                    "no:cacheprovider",
                    "-m",
                    "fast",
                    *tier_arguments("t1", str(report)),
                    "tests",
                ],
                cwd=repo,
                env=environment,
                timeout=300,
            )
            assert result.returncode == 0, result.stdout + result.stderr
            parsed = parse_report(report, DIALECT)
            assert [(case.id, case.outcome) for case in parsed.cases] == [
                ("tests/test_shop.py::FastPrices::test_price_doubles", "passed")
            ]
            assert adapter.guard_evidence(report, "t1") == []


UNITTEST_SUBTEST_TEST = """\
import unittest

import pytest

from shop.core import price

@pytest.mark.fast
class FastPrices(unittest.TestCase):
    def test_price_doubles_every_quantity(self):
        for quantity in (0, 1, 3):
            with self.subTest(quantity=quantity):
                self.assertEqual(price(quantity), quantity * 2)
"""


UNITTEST_MODULE_TEST = """\
from unittest import TestCase

import pytest

from shop.core import price

pytestmark = pytest.mark.slow


class ModulePrices(TestCase):
    def test_price_of_one(self):
        self.assertEqual(price(1), 2)
"""


class ConformancePrerequisiteTests(unittest.TestCase):
    def test_conformance_without_the_extra_names_the_missing_prerequisite(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            repo = Path(scratch)
            write_repo_config(repo, {})
            real_find_spec = importlib.util.find_spec

            def without_pytest(name: str, *args: Any) -> Any:
                return (
                    None
                    if name.split(".")[0] == "pytest"
                    else real_find_spec(name, *args)
                )

            with mock.patch.object(
                importlib.util, "find_spec", side_effect=without_pytest
            ):
                code, out = run_cli(
                    "adapter", "--repo", str(repo), "pytest", "conformance"
                )
        assert code == 1
        assert out.startswith(
            "conformance: GUARDRAILS.adapter-prerequisite: the pytest extra"
        )
        assert "guardrails[pytest]" in out


class StandardLibraryCliTests(unittest.TestCase):
    def test_cli_prints_tier_arguments_and_mutation_tool(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            repo = Path(scratch)
            write_repo_config(repo, PYTEST_ONLY)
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


if __name__ == "__main__":
    unittest.main()
