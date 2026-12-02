from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

import pytest
from test_pytest_adapter import (
    ENGINE,
    SHOP_REPO_CONFIG,
    UNITTEST_SHOP_TEST,
    TestOnlySymbolCase,
    run_cli,
    write_repo_config,
)

from guardrails.commands.adapters import pytest as adapter
from guardrails.commands.adapters.conformance import RUNTIME_EVIDENCE, load_cases
from guardrails.commands.adapters.pytest.conformance import run_conformance
from guardrails.commands.adapters.pytest.dialect import DIALECT
from guardrails.commands.adapters.pytest.invocation import tier_arguments
from guardrails.commands.test_evidence import propagation
from guardrails.host.process import run_bytes, run_text
from guardrails.test_report.collect_list import read_ids
from guardrails.test_report.junit import parse_report

pytestmark = pytest.mark.seam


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


class ExtraTests(unittest.TestCase):
    def test_cli_lint_drops_findings_under_the_record_exclusions(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            source = SHOP_TEST + (
                "\n\ndef test_patched(monkeypatch):\n"
                "    import shop.core\n"
                "    monkeypatch.setattr('shop.core.price', lambda q: 0)\n"
            )
            repo = shop_repository(Path(scratch), source)
            args = ("adapter", "--repo", str(repo), "pytest", "lint")
            code, out = run_cli(*args)
            assert code == 1
            assert "tests/test_shop.py: TEST.no-self-mocking" in out
            excluded = {
                **SHOP_REPO_CONFIG,
                "checkers": {
                    **SHOP_REPO_CONFIG.get("checkers", {}),
                    "check": {"exclude": ["tests/**"]},
                },
            }
            write_repo_config(repo, excluded)
            code, out = run_cli(*args)
            assert code == 1
            assert "TEST.no-self-mocking" not in out
            assert "shop/core.py: TEST.no-test-hooks" in out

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

    def test_unittest_suites_take_tier_markers_and_run_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            repo = shop_repository(Path(scratch), UNITTEST_SHOP_TEST)
            (repo / "tests/test_shop_module.py").write_text(UNITTEST_MODULE_TEST)
            (repo / "tests/test_subtests.py").write_text(UNITTEST_SUBTEST_TEST)
            out_dir = Path(scratch, "collections")
            code, out = run_cli(
                "adapter", "--repo", str(repo), "pytest", "tiers", "--out", str(out_dir)
            )
            assert code == 0, out
            assert read_ids(out_dir / "t1.txt") == [
                "tests/test_shop.py::FastPrices::test_price_doubles",
                "tests/test_subtests.py::FastPrices::test_price_doubles_every_quantity",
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
                ("tests/test_shop.py::FastPrices::test_price_doubles", "passed"),
                (
                    "tests/test_subtests.py::FastPrices::test_price_doubles_every_quantity",
                    "passed",
                ),
            ]
            assert adapter.guard_evidence(report, "t1") == []
            assert propagation.evaluate(parsed, SHOP_REPO_CONFIG, None) == []
            assert parsed.properties["guardrails.subtests.tests"] == "3"
            head = run_text(
                ["git", "-C", str(repo), "rev-parse", "HEAD"], timeout=60
            ).stdout.strip()
            assert parsed.properties["guardrails.revision"] == head
            assert parsed.properties["guardrails.tier"] == "t1"
            assert parsed.properties["guardrails.exit_code"] == "0"
            assert parsed.properties["guardrails.runtime"].startswith("python 3.")


def test_parallel_workers_guard_the_real_home_of_the_run() -> None:
    with tempfile.TemporaryDirectory() as scratch:
        home, temporary, project = (
            Path(scratch) / name for name in ("home", "tmp", "project")
        )
        for folder in (home, temporary, project):
            folder.mkdir()
        protected = home / "note.txt"
        (project / "test_home.py").write_text(
            "from pathlib import Path\n\n\n"
            "def test_writes_the_real_home():\n"
            f"    Path({str(protected)!r}).write_text('x')\n",
            encoding="utf-8",
        )
        environment = {
            **os.environ,
            "PYTHONPATH": str(ENGINE),
            "HOME": str(home),
            "TMPDIR": str(temporary),
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        }
        environment.pop("PYTEST_ADDOPTS", None)
        environment.pop("PYTEST_PLUGINS", None)
        result = run_text(
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "-p",
                "no:cacheprovider",
                "-p",
                "xdist.plugin",
                "-p",
                "guardrails.commands.adapters.pytest.plugin",
                "--guardrails-guard=user-data",
                "-n",
                "2",
                "test_home.py",
            ],
            cwd=project,
            env=environment,
            timeout=60,
        )
        output = result.stdout + result.stderr
        assert result.returncode == 1, output
        assert "TEST.user-data-guard" in output
        assert not protected.exists()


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


@pytest.mark.parametrize(
    "case_id",
    [case["id"] for case in load_cases() if case["evidence"] in RUNTIME_EVIDENCE],
)
def test_runtime_conformance(case_id: str, monkeypatch: pytest.MonkeyPatch) -> None:
    if case_id == "t1-clean":
        monkeypatch.setenv("PYTEST_PLUGINS", "absent_plugin_module")
        monkeypatch.setenv("PYTEST_ADDOPTS", "--absent-option")
    (result,) = run_conformance([case_id])
    assert result.passed, result.detail


if __name__ == "__main__":
    unittest.main()
