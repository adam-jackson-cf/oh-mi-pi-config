"""TEST.coverage-floor, TEST.coverage-ratchet, TEST.golden-change-record and TEST.identity-artefacts
over git repositories."""

from __future__ import annotations

import contextlib
import io
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from test_diff_checks import (
    AFFECTED_FILES,
    AFFECTED_REPO_CONFIG,
    BASE_REPO_CONFIG,
    CART_TEST,
    CONFIG_FLOOR_HOME,
    COVERAGE_REPO_CONFIG,
    FLOOR,
    GROWTH_REPO_CONFIG,
    PACKS,
    RATCHET,
    SUMMED,
    rules,
    with_floor,
)
from test_git_fixture import FixtureRepo as FixtureRepo

from guardrails.commands import cli
from guardrails.commands.diff import (
    coverage_ratchet,
    golden_record,
    growth,
    identity_artefacts,
)
from guardrails.commands.test_evidence import coverage_floor
from guardrails.context import changes

pytestmark = pytest.mark.seam


class GoldenRecordTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = FixtureRepo(self)
        self.base = self.repo.commit(
            {
                "tests/fixtures/golden/report.txt": "total 3\n",
                "docs/golden-changes.md": "# Golden changes\n",
            },
            BASE_REPO_CONFIG,
        )

    def check(self, repo_config: dict[str, Any] = BASE_REPO_CONFIG) -> list[Any]:
        return golden_record.run(self.repo.path, repo_config, ["--base", self.base])

    def test_changed_golden_without_record_is_reported(self) -> None:
        self.repo.commit({"tests/fixtures/golden/report.txt": "total 4\n"})
        assert rules(self.check()) == [
            ("TEST.golden-change-record", "tests/fixtures/golden/report.txt")
        ]

    def test_record_naming_the_golden_clears_it(self) -> None:
        self.repo.commit({
            "tests/fixtures/golden/report.txt": "total 4\n",
            "docs/golden-changes.md": "# Golden changes\n\n- tests/fixtures/golden/report.txt:"
            " totals now include refunds\n",
        })
        assert self.check() == []

    def test_record_naming_another_file_does_not_count(self) -> None:
        self.repo.commit({
            "tests/fixtures/golden/report.txt": "total 4\n",
            "docs/golden-changes.md": "# Golden changes\n\n- other.txt: reason\n",
        })
        assert len(self.check()) == 1

    def test_deleted_golden_needs_a_record_and_new_golden_does_not(self) -> None:
        self.repo.commit({
            "tests/fixtures/golden/report.txt": None,
            "tests/fixtures/golden/new.txt": "x\n",
        })
        assert rules(self.check()) == [
            ("TEST.golden-change-record", "tests/fixtures/golden/report.txt")
        ]


class IdentityArtefactTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = FixtureRepo(self)
        self.base = self.repo.commit(
            {
                "migrations/001_init.sql": "create table t (id int);\n",
                "src/app.py": "x = 1\n",
                "tests/unit/test_app.py": "def test_x():\n    pass\n",
            },
            BASE_REPO_CONFIG,
        )

    def check(self, repo_config: dict[str, Any] = BASE_REPO_CONFIG) -> list[Any]:
        return identity_artefacts.run(
            self.repo.path, repo_config, ["--base", self.base]
        )

    def test_artefact_change_in_test_only_work_is_reported(self) -> None:
        self.repo.commit({
            "migrations/001_init.sql": "create table t (id bigint);\n",
            "tests/unit/test_app.py": "def test_x():\n    assert True\n",
            "docs/notes.md": "notes\n",
        })
        findings = self.check()
        assert rules(findings) == [
            ("TEST.identity-artefacts", "migrations/001_init.sql")
        ]
        assert "never edit an applied migration" in findings[0].message

    def test_artefact_change_with_production_change_passes(self) -> None:
        self.repo.commit({
            "migrations/001_init.sql": "create table t (id bigint);\n",
            "src/app.py": "x = 2\n",
        })
        assert self.check() == []

    def test_test_only_work_without_artefacts_passes(self) -> None:
        self.repo.commit({"tests/unit/test_app.py": "def test_x():\n    assert 1\n"})
        assert self.check() == []


class TestGrowthSeams(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = FixtureRepo(self)
        self.base = self.repo.commit(
            {
                "src/shop/cart.py": "def total(items):\n    return 0\n",
                "tests/unit/test_cart.py": CART_TEST,
            },
            GROWTH_REPO_CONFIG,
        )

    def check(self, repo_config: dict[str, Any] = GROWTH_REPO_CONFIG) -> list[Any]:
        return growth.run(self.repo.path, repo_config, ["--base", self.base])

    def test_duplicate_call_path_and_assertion_is_reported_with_both_names(
        self,
    ) -> None:
        renamed = (
            "def test_no_items_total_zero():\n"
            "    # behaviour: an empty cart totals zero\n"
            "    assert total([]) == 0\n"
        )
        self.repo.commit({
            "tests/unit/test_cart_again.py": "from shop.cart import total\n\n\n"
            + renamed
        })
        findings = self.check()
        assert rules(findings) == [
            ("TEST.duplicate-path", "tests/unit/test_cart_again.py")
        ]
        assert (
            "tests/unit/test_cart.py::test_empty_cart_totals_zero"
            in findings[0].message
        )
        assert "merge or remove" in findings[0].fix

    def test_each_changed_test_file_is_collected_by_its_own_framework(self) -> None:
        repo_config = {
            **BASE_REPO_CONFIG,
            "tests": {
                **BASE_REPO_CONFIG.get("tests", {}),
                "layout": {
                    **BASE_REPO_CONFIG["tests"]["layout"],
                    "test_file_patterns": ["test_*.py", "*.test.ts"],
                },
                "adapters": [
                    {"name": "pytest", "tiers": {"t1": {"location": "tests/unit"}}},
                    {"name": "bun_test", "tiers": {"t1": {"location": "tests/unit"}}},
                ],
            },
        }
        self.repo.commit({
            "tests/unit/test_cart.py": CART_TEST + "\n" + SUMMED.format(comment=""),
            "tests/unit/cart.test.ts": (
                "import { test, expect } from 'bun:test';\n"
                "test('sum', () => { expect(1 + 1).toBe(2); });\n"
            ),
        })
        findings = self.check(repo_config)
        assert rules(findings) == [("TEST.growth.justified", "tests/unit/cart.test.ts")]
        assert "tests/unit/cart.test.ts::sum has no descriptive" in findings[0].message


class DiffCheckCliTests(unittest.TestCase):
    def test_diff_check_reports_golden_and_coverage_findings(self) -> None:
        repo = FixtureRepo(self)
        base = repo.commit(
            {"tests/fixtures/golden/report.txt": "a\n"}, BASE_REPO_CONFIG
        )
        repo.commit({
            "tests/fixtures/golden/report.txt": "b\n",
            "src/app.py": "x = 1  # pragma: no cover\n",
        })
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            location = ["--repo", str(repo.path)]
            code = cli.main(["diff-check", *location, "--base", base])
        printed = output.getvalue()
        assert code == 1
        assert "TEST.golden-change-record" in printed
        assert "TEST.coverage-ratchet" in printed


class AffectedSelectionSeams(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = FixtureRepo(self)
        self.base = self.repo.commit(AFFECTED_FILES, AFFECTED_REPO_CONFIG)

    def test_cli_and_adapter_print_the_selection(self) -> None:
        self.repo.commit({"src/shop/cart.py": "x = 2\n"})
        location = ["--repo", str(self.repo.path)]
        args = [*location, "pytest", "affected", "--base", self.base]
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = cli.main(["affected", *location, "--base", self.base])
            adapter_code = cli.main(["adapter", *args])
        assert (code, adapter_code) == (0, 0)
        lines = out.getvalue().splitlines()
        assert lines == [
            "journeys/checkout.journey.py",
            "tests/boundary/test_cart_flow.py",
            "-m boundary -- journeys/checkout.journey.py tests/boundary/test_cart_flow.py",
        ]


class BlobBatchTests(unittest.TestCase):
    def test_reads_multiple_blobs_in_requested_order(self) -> None:
        repo = FixtureRepo(self)
        repo.commit({"one.txt": "one\n", "two.txt": "two\nlines\n"})
        one, two = (
            repo.git("rev-parse", f"HEAD:{path}") for path in ("one.txt", "two.txt")
        )
        assert changes.read_blobs(repo.path, []) == {}
        assert changes.read_blobs(repo.path, [two, one]) == {
            one: b"one\n",
            two: b"two\nlines\n",
        }

    def test_invalid_batch_response_is_a_git_error(self) -> None:
        failed = SimpleNamespace(returncode=1, stdout=b"", stderr=b"bad object")
        with (
            patch.object(changes, "run_bytes", return_value=failed),
            pytest.raises(changes.DiffError, match="bad object"),
        ):
            changes.read_blobs(Path("."), ["0" * 40])


class CoverageGitTests(unittest.TestCase):
    def test_ratchet_reads_native_settings_from_the_committed_revisions(self) -> None:
        repo = FixtureRepo(self)
        base = repo.commit({"app.py": "VALUE = 1\n", **PACKS["python"].floor("97")})
        head = repo.commit(PACKS["python"].floor("96"))
        (repo.path / "pyproject.toml").write_text(
            PACKS["python"].floor("99")["pyproject.toml"]
        )
        found = coverage_ratchet.run(
            repo.path, COVERAGE_REPO_CONFIG, ["--base", base, "--head", head]
        )
        assert rules(found) == [(RATCHET, "pyproject.toml")]
        assert "lowered from 97 to 96" in found[0].message

    def test_floor_reads_head_and_requires_a_report_for_the_config_fallback(
        self,
    ) -> None:
        repo = FixtureRepo(self)
        repo.commit({"main.go": "package main\n"})
        found = coverage_floor.run(repo.path, with_floor(95), [])
        assert rules(found) == [(FLOOR, CONFIG_FLOOR_HOME)]
        assert "no coverage report" in found[0].message
