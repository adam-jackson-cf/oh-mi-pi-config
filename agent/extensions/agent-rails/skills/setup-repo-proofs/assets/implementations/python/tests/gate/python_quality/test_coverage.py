from __future__ import annotations

import os
import shutil
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

from gate.python_quality import coverage

from .support import (
    FIXTURES,
    catalogue_contract,
    git,
    git_repository_from_fixture,
    run_cli,
    write_proofs,
)

COVERAGE = FIXTURES / "coverage"
FUTURE = "2999-12-31"
PAST = (datetime.now(UTC).date() - timedelta(days=1)).isoformat()
TODAY = datetime.now(UTC).date().isoformat()
FLOOR = coverage.FLOOR_RULE
RATCHET = coverage.RATCHET_RULE
PYTHON = "python"
SHELL = "shell"
IDENTITY = (
    "-c",
    "user.name=coverage-check",
    "-c",
    "user.email=coverage-check@example.invalid",
    "-c",
    "commit.gpgsign=false",
)


def exception(rule: str, path: str, check: str | None, expires: str = FUTURE) -> str:
    lines = ["[[exception]]", f'rule = "{rule}"', f'path = "{path}"']
    if check is not None:
        lines.append(f'check = "{check}"')
    lines += ['reason = "test"', 'approved_by = "reviewer"', f"expires = {expires}"]
    return "\n".join(lines) + "\n"


def floor(value: str) -> str:
    return f"[coverage]\nfloor = {value}\n"


def run_floor(
    test: unittest.TestCase,
    pack: str,
    scenario: str,
    *,
    proofs: str = "",
    report: str | None = None,
) -> tuple[int, str, str]:
    repo = git_repository_from_fixture(test, "coverage", scenario, proofs=proofs)
    argv = ["floor", "--repo-root", str(repo), "--pack", pack]
    if report is not None:
        argv.extend(["--report", report])
    return run_cli(coverage.main, argv)


def ratchet_repository(
    test: unittest.TestCase, scenario: str, proofs: str | None = None
) -> str:
    repo = git_repository_from_fixture(test, "coverage", f"{scenario}/base")
    git(repo, *IDENTITY, "commit", "--quiet", "--message", "base")
    shutil.copytree(COVERAGE / scenario / "head", repo, dirs_exist_ok=True)
    if proofs is not None:
        write_proofs(repo, proofs)
    return str(repo)


def run_ratchet(
    test: unittest.TestCase, pack: str, scenario: str, *, proofs: str | None = None
) -> tuple[int, str, str]:
    repo = ratchet_repository(test, scenario, proofs)
    argv = ["ratchet", "--repo-root", repo, "--pack", pack, "--base", "HEAD"]
    return run_cli(coverage.main, argv)


def assert_clean(test: unittest.TestCase, result: tuple[int, str, str]) -> None:
    code, stdout, stderr = result
    test.assertEqual(code, 0, stdout + stderr)


def assert_finding(test: unittest.TestCase, result: tuple[int, str, str], rule: str) -> None:
    code, stdout, stderr = result
    test.assertEqual(code, 1, stdout + stderr)
    test.assertIn(f": {rule}: ", stdout)


class PythonFloorTest(unittest.TestCase):
    def test_missing_floor_is_a_finding(self):
        assert_finding(self, run_floor(self, PYTHON, "python-no-floor"), FLOOR)

    def test_floor_in_proofs_is_a_finding_for_python(self):
        result = run_floor(self, PYTHON, "python-no-floor", proofs=floor("95"))
        assert_finding(self, result, FLOOR)

    def test_floor_at_minimum_passes(self):
        assert_clean(self, run_floor(self, PYTHON, "python-floor-at-minimum"))

    def test_floor_below_minimum_is_a_finding(self):
        assert_finding(self, run_floor(self, PYTHON, "python-floor-below-minimum"), FLOOR)

    def test_floor_below_minimum_passes_with_minimum_exception(self):
        proofs = exception(FLOOR, "pyproject.toml", "minimum")
        result = run_floor(self, PYTHON, "python-floor-below-minimum", proofs=proofs)
        assert_clean(self, result)

    def test_expired_minimum_exception_is_a_finding(self):
        proofs = exception(FLOOR, "pyproject.toml", "minimum", PAST)
        result = run_floor(self, PYTHON, "python-floor-below-minimum", proofs=proofs)
        assert_finding(self, result, FLOOR)

    def test_exception_for_another_check_is_a_finding(self):
        proofs = exception(FLOOR, "pyproject.toml", "floor")
        result = run_floor(self, PYTHON, "python-floor-below-minimum", proofs=proofs)
        assert_finding(self, result, FLOOR)

    def test_floor_set_in_two_places_is_a_finding(self):
        result = run_floor(self, PYTHON, "python-floor-at-minimum", proofs=floor("95"))
        assert_finding(self, result, FLOOR)

    def test_minimum_floor_matches_the_catalogue_contract(self):
        self.assertEqual(
            coverage.MINIMUM_FLOOR_PERCENT,
            catalogue_contract(FLOOR)["minimum_floor_percent"],
        )

    def test_minimum_exception_without_check_passes(self):
        proofs = exception(FLOOR, "pyproject.toml", None)
        assert_clean(self, run_floor(self, PYTHON, "python-floor-below-minimum", proofs=proofs))

    def test_minimum_exception_expiring_today_passes(self):
        proofs = exception(FLOOR, "pyproject.toml", "minimum", TODAY)
        assert_clean(self, run_floor(self, PYTHON, "python-floor-below-minimum", proofs=proofs))

    def test_ratchet_exception_does_not_cover_floor(self):
        proofs = exception(RATCHET, "pyproject.toml", None)
        assert_finding(self, run_floor(self, PYTHON, "python-floor-below-minimum", proofs=proofs), FLOOR)

    def test_exception_for_another_path_is_a_finding(self):
        proofs = exception(FLOOR, "setup.cfg", "minimum")
        assert_finding(self, run_floor(self, PYTHON, "python-floor-below-minimum", proofs=proofs), FLOOR)

    def test_exception_glob_passes(self):
        proofs = exception(FLOOR, "*.toml", None)
        assert_clean(self, run_floor(self, PYTHON, "python-floor-below-minimum", proofs=proofs))

    def test_exception_without_expiry_is_a_usage_error(self):
        proofs = '[[exception]]\nrule = "TEST.coverage-floor"\npath = "pyproject.toml"\n'
        code, stdout, stderr = run_floor(self, PYTHON, "python-floor-below-minimum", proofs=proofs)
        self.assertEqual(code, 2, stdout + stderr)

    def test_malformed_proofs_is_a_finding(self):
        result = run_floor(self, PYTHON, "python-floor-at-minimum", proofs="[coverage\nfloor = 95\n")
        assert_finding(self, result, FLOOR)

    def test_undecodable_floor_config_is_a_finding(self):
        repo = git_repository_from_fixture(self, "coverage", "python-no-floor", proofs=floor("95"))
        Path(repo, "pyproject.toml").write_bytes(b'[tool.coverage.report]\nfail_under = 50\n# \xff\n')
        result = run_cli(coverage.main, ["floor", "--repo-root", str(repo), "--pack", PYTHON])
        assert_finding(self, result, FLOOR)

    def test_symlinked_floor_config_is_a_finding(self):
        repo = git_repository_from_fixture(self, "coverage", "python-no-floor", proofs=floor("95"))
        Path(repo, "real.toml").write_text("[tool.coverage.report]\nfail_under = 50\n", encoding="utf-8")
        Path(repo, "pyproject.toml").symlink_to("real.toml")
        result = run_cli(coverage.main, ["floor", "--repo-root", str(repo), "--pack", PYTHON])
        assert_finding(self, result, FLOOR)

    def test_coveragerc_below_minimum_is_a_finding(self):
        assert_finding(self, run_floor(self, PYTHON, "python-coveragerc-floor-below-minimum"), FLOOR)

    def test_setup_cfg_at_minimum_passes(self):
        assert_clean(self, run_floor(self, PYTHON, "python-setup-cfg-floor-at-minimum"))


class PythonRatchetTest(unittest.TestCase):
    def test_added_pragma_is_a_finding(self):
        assert_finding(self, run_ratchet(self, PYTHON, "python-pragma-added"), RATCHET)

    def test_pragma_in_untracked_file_is_a_finding(self):
        assert_finding(self, run_ratchet(self, PYTHON, "python-pragma-untracked"), RATCHET)

    def test_unchanged_pragma_passes(self):
        assert_clean(self, run_ratchet(self, PYTHON, "python-pragma-unchanged"))

    def test_added_pragma_passes_with_pragma_exception(self):
        proofs = exception(RATCHET, "src/app/service.py", "pragma")
        result = run_ratchet(self, PYTHON, "python-pragma-added", proofs=proofs)
        assert_clean(self, result)

    def test_added_configured_marker_is_a_finding(self):
        assert_finding(self, run_ratchet(self, PYTHON, "python-configured-marker"), RATCHET)

    def test_lowered_floor_is_a_finding(self):
        assert_finding(self, run_ratchet(self, PYTHON, "python-floor-lowered"), RATCHET)

    def test_removed_floor_is_a_finding(self):
        assert_finding(self, run_ratchet(self, PYTHON, "python-floor-removed"), RATCHET)

    def test_removed_floor_is_a_finding_even_with_proofs_floor(self):
        result = run_ratchet(self, PYTHON, "python-floor-removed", proofs=floor("97"))
        assert_finding(self, result, RATCHET)

    def test_raised_floor_passes(self):
        assert_clean(self, run_ratchet(self, PYTHON, "python-floor-raised"))

    def test_lowered_floor_passes_with_floor_exception(self):
        proofs = exception(RATCHET, "pyproject.toml", "floor")
        result = run_ratchet(self, PYTHON, "python-floor-lowered", proofs=proofs)
        assert_clean(self, result)

    def test_added_exclusion_is_a_finding(self):
        assert_finding(self, run_ratchet(self, PYTHON, "python-exclusion-added"), RATCHET)

    def test_added_exclusion_passes_with_exclusion_exception(self):
        proofs = exception(RATCHET, "pyproject.toml", "exclusion")
        result = run_ratchet(self, PYTHON, "python-exclusion-added", proofs=proofs)
        assert_clean(self, result)

    def test_added_pragma_passes_with_exception_without_check(self):
        proofs = exception(RATCHET, "src/app/service.py", None)
        assert_clean(self, run_ratchet(self, PYTHON, "python-pragma-added", proofs=proofs))

    def test_lowered_floor_passes_with_exception_without_check(self):
        proofs = exception(RATCHET, "pyproject.toml", None)
        assert_clean(self, run_ratchet(self, PYTHON, "python-floor-lowered", proofs=proofs))

    def test_added_exclusion_passes_with_exception_without_check(self):
        proofs = exception(RATCHET, "pyproject.toml", None)
        assert_clean(self, run_ratchet(self, PYTHON, "python-exclusion-added", proofs=proofs))

    def test_renamed_file_with_unchanged_pragma_passes(self):
        repo = ratchet_repository(self, "python-pragma-renamed")
        git(Path(repo), "rm", "--quiet", "src/app/old.py")
        git(Path(repo), "add", "src/app/new.py")
        argv = ["ratchet", "--repo-root", repo, "--pack", PYTHON, "--base", "HEAD"]
        assert_clean(self, run_cli(coverage.main, argv))

    def test_undecodable_untracked_file_with_pragma_is_a_finding(self):
        repo = ratchet_repository(self, "python-pragma-unchanged")
        Path(repo, "src/app/legacy.py").write_bytes(b"x = 1  # pragma: no cover\n\xff\n")
        argv = ["ratchet", "--repo-root", repo, "--pack", PYTHON, "--base", "HEAD"]
        assert_finding(self, run_cli(coverage.main, argv), RATCHET)

    def test_pragma_in_markdown_file_is_not_scanned(self):
        repo = ratchet_repository(self, "python-pragma-unchanged")
        Path(repo, "docs").mkdir()
        Path(repo, "docs/notes.md").write_text("# pragma: no cover\n", encoding="utf-8")
        argv = ["ratchet", "--repo-root", repo, "--pack", PYTHON, "--base", "HEAD"]
        assert_clean(self, run_cli(coverage.main, argv))

    def test_undecodable_config_at_head_is_a_finding(self):
        repo = ratchet_repository(self, "python-pragma-unchanged")
        Path(repo, "pyproject.toml").write_bytes(b'[tool.coverage.report]\nexclude_also = ["x"]\n# \xff\n')
        argv = ["ratchet", "--repo-root", repo, "--pack", PYTHON, "--base", "HEAD"]
        assert_finding(self, run_cli(coverage.main, argv), RATCHET)

    def test_missing_git_is_a_usage_error(self):
        repo = ratchet_repository(self, "python-pragma-unchanged")
        argv = ["ratchet", "--repo-root", repo, "--pack", PYTHON, "--base", "HEAD"]
        with mock.patch.dict(os.environ, {"PATH": "/nonexistent"}):
            code, stdout, stderr = run_cli(coverage.main, argv)
        self.assertEqual(code, 2, stdout + stderr)
        self.assertIn("git could not run", stderr)

    def test_malformed_proofs_is_a_finding(self):
        assert_finding(self, run_ratchet(self, PYTHON, "python-pragma-unchanged", proofs="[coverage\n"), RATCHET)


class ShellFloorTest(unittest.TestCase):
    def test_missing_floor_is_a_finding(self):
        assert_finding(self, run_floor(self, SHELL, "shell-floor-repo"), FLOOR)

    def test_floor_at_minimum_passes(self):
        assert_clean(self, run_floor(self, SHELL, "shell-floor-repo", proofs=floor("95")))

    def test_floor_below_minimum_is_a_finding(self):
        assert_finding(self, run_floor(self, SHELL, "shell-floor-repo", proofs=floor("90")), FLOOR)

    def test_floor_below_minimum_passes_with_minimum_exception(self):
        proofs = floor("90") + exception(FLOOR, "proofs.toml", "minimum")
        assert_clean(self, run_floor(self, SHELL, "shell-floor-repo", proofs=proofs))

    def test_expired_minimum_exception_is_a_finding(self):
        proofs = floor("90") + exception(FLOOR, "proofs.toml", "minimum", PAST)
        assert_finding(self, run_floor(self, SHELL, "shell-floor-repo", proofs=proofs), FLOOR)

    def test_exception_for_another_check_is_a_finding(self):
        proofs = floor("90") + exception(FLOOR, "proofs.toml", "floor")
        assert_finding(self, run_floor(self, SHELL, "shell-floor-repo", proofs=proofs), FLOOR)

    def test_report_at_floor_passes(self):
        result = run_floor(
            self,
            SHELL,
            "shell-floor-repo",
            proofs=floor("95"),
            report="reports/cobertura-at-floor.xml",
        )
        assert_clean(self, result)

    def test_report_below_floor_is_a_finding(self):
        result = run_floor(
            self,
            SHELL,
            "shell-floor-repo",
            proofs=floor("95"),
            report="reports/bashcov-below.json",
        )
        assert_finding(self, result, FLOOR)

    def test_missing_report_is_a_finding(self):
        result = run_floor(
            self,
            SHELL,
            "shell-floor-repo",
            proofs=floor("95"),
            report="reports/missing.xml",
        )
        assert_finding(self, result, FLOOR)

    def test_undecodable_kcov_script_does_not_affect_floor(self):
        repo = git_repository_from_fixture(self, "coverage", "shell-floor-repo", proofs=floor("95"))
        script = Path(repo, "scripts", "coverage.sh")
        script.parent.mkdir(exist_ok=True)
        script.write_bytes(b"#!/usr/bin/env bash\nkcov \xff\n")
        git(Path(repo), "add", "scripts/coverage.sh")
        assert_clean(self, run_cli(coverage.main, ["floor", "--repo-root", str(repo), "--pack", SHELL]))


class ShellRatchetTest(unittest.TestCase):
    def test_added_pragma_is_a_finding(self):
        assert_finding(self, run_ratchet(self, SHELL, "shell-pragma-added"), RATCHET)

    def test_pragma_in_untracked_file_is_a_finding(self):
        assert_finding(self, run_ratchet(self, SHELL, "shell-pragma-untracked"), RATCHET)

    def test_unchanged_pragma_passes(self):
        assert_clean(self, run_ratchet(self, SHELL, "shell-pragma-unchanged"))

    def test_added_pragma_passes_with_pragma_exception(self):
        proofs = exception(RATCHET, "scripts/run.sh", "pragma")
        result = run_ratchet(self, SHELL, "shell-pragma-added", proofs=proofs)
        assert_clean(self, result)

    def test_added_configured_marker_is_a_finding(self):
        assert_finding(self, run_ratchet(self, SHELL, "shell-configured-marker"), RATCHET)

    def test_lowered_floor_is_a_finding(self):
        result = run_ratchet(self, SHELL, "shell-floor-ratchet", proofs=floor("96"))
        assert_finding(self, result, RATCHET)

    def test_removed_floor_is_a_finding(self):
        assert_finding(self, run_ratchet(self, SHELL, "shell-floor-ratchet", proofs=""), RATCHET)

    def test_raised_floor_passes(self):
        assert_clean(self, run_ratchet(self, SHELL, "shell-floor-ratchet", proofs=floor("98")))

    def test_lowered_floor_passes_with_floor_exception(self):
        proofs = floor("96") + exception(RATCHET, "proofs.toml", "floor")
        result = run_ratchet(self, SHELL, "shell-floor-ratchet", proofs=proofs)
        assert_clean(self, result)

    def test_added_exclusion_is_a_finding(self):
        assert_finding(self, run_ratchet(self, SHELL, "shell-exclusion-added"), RATCHET)

    def test_added_exclusion_passes_with_exclusion_exception(self):
        proofs = exception(RATCHET, "scripts/coverage.sh", "exclusion")
        result = run_ratchet(self, SHELL, "shell-exclusion-added", proofs=proofs)
        assert_clean(self, result)

    def test_continued_kcov_flag_is_a_finding(self):
        assert_finding(self, run_ratchet(self, SHELL, "shell-exclusion-continued"), RATCHET)


if __name__ == "__main__":
    unittest.main()
