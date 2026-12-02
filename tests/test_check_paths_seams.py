"""Exercise the changed-path gate against real Git allowlists and test layouts."""

import importlib.util
import io
import subprocess
import sys
import tempfile
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from pathlib import Path

import pytest
from _subprocess import run_text

pytestmark = pytest.mark.seam

MODULE = Path(__file__).resolve().parents[1] / "scripts/check_paths.py"
spec = importlib.util.spec_from_file_location("check_paths", MODULE)
assert spec is not None
assert spec.loader is not None
check_paths = importlib.util.module_from_spec(spec)
sys.modules["check_paths"] = check_paths
spec.loader.exec_module(check_paths)

PROCESS_TIMEOUT = 60
SCRIPT = Path(__file__).resolve().parents[1] / "scripts/check_paths.py"


class CheckPathsTests(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory(prefix="omp-path-check-test-")
        self.addCleanup(scratch.cleanup)
        self.repo = Path(scratch.name)
        self.git("init", "-q")
        (self.repo / ".gitignore").write_text("*\n!.gitignore\n")
        self.git("add", ".gitignore")

    def git(self, *args: str) -> str:
        return run_text(
            ["git", "-C", str(self.repo), *args], timeout=PROCESS_TIMEOUT, check=True
        ).stdout

    def file(self, path: str, *, tracked: bool = False, allowed: bool = False) -> Path:
        file = self.repo / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("# test input\n")
        if allowed:
            with (self.repo / ".gitignore").open("a") as ignore:
                for parent in reversed(file.relative_to(self.repo).parents):
                    if parent != Path("."):
                        ignore.write(f"!{parent.as_posix()}/\n")
                ignore.write(f"!{path}\n")
        if tracked:
            self.git("add", "-f", "--", path)
        return file

    def check(
        self, *paths: str | Path, cwd: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        out, err = io.StringIO(), io.StringIO()
        argv = list(map(str, paths))
        with chdir(cwd or self.repo), redirect_stdout(out), redirect_stderr(err):
            code = check_paths.main(argv)
        return subprocess.CompletedProcess(argv, code, out.getvalue(), err.getvalue())

    def test_cli_passes_paths_and_returns_the_gate_exit_status(self) -> None:
        self.file("ignored.txt")
        self.file("deleted.test.ts", tracked=True).unlink()
        result = run_text(
            [sys.executable, str(SCRIPT), "ignored.txt", "deleted.test.ts"],
            cwd=self.repo,
            timeout=PROCESS_TIMEOUT,
        )
        self.assert_error(result, "ignored.txt", "add a !ignored.txt re-include")

    def assert_clean(self, result: subprocess.CompletedProcess[str]) -> None:
        assert result.returncode == 0, result.stdout + result.stderr
        assert result.stdout == ""
        assert result.stderr == ""

    def assert_error(
        self, result: subprocess.CompletedProcess[str], path: str, fix: str
    ) -> None:
        assert result.returncode == 1, result.stdout + result.stderr
        assert result.stderr == ""
        lines = result.stdout.splitlines()
        assert len(lines) == 1, result.stdout
        assert lines[0].startswith(f"{path}: "), result.stdout
        assert fix in lines[0]

    def test_tracked_ignored_file_requires_allowlist_fix(self) -> None:
        self.file("source.txt", tracked=True)
        self.assert_error(
            self.check("source.txt"), "source.txt", "add a !source.txt re-include"
        )

    def test_new_ignored_file_names_allowlist_fix(self) -> None:
        self.file("some/new/ignored.txt")
        self.assert_error(
            self.check("some/new/ignored.txt"),
            "some/new/ignored.txt",
            "add a !some/new/ignored.txt re-include",
        )

    def test_untracked_reincluded_file_passes(self) -> None:
        self.file("source.txt", allowed=True)
        self.assert_clean(self.check("source.txt"))

    def test_no_arguments_checks_tracked_files_and_ignored_owned_sources(
        self,
    ) -> None:
        self.file("source.txt", tracked=True, allowed=True)
        self.file("ignored.txt")
        self.file("elsewhere/runtime.py")
        self.file("tests/__pycache__/cached.py")
        self.file("tests/notes.txt")
        self.assert_clean(self.check())
        self.file("misplaced.test.ts", tracked=True, allowed=True)
        self.assert_error(
            self.check(), "misplaced.test.ts", "move test files directly under tests/"
        )
        (self.repo / "misplaced.test.ts").unlink()
        for path in (
            "scripts/new_tool.py",
            "tests/brand-new.test.ts",
            "tests/test_brand_new.py",
        ):
            with self.subTest(path=path):
                self.file(path)
                self.assert_error(self.check(), path, f"add a !{path} re-include")
                (self.repo / path).unlink()

    def test_subdirectory_arguments_resolve_against_working_directory(self) -> None:
        self.file("source/feature.test.ts", allowed=True)
        self.file("ignored.txt")
        cwd = self.repo / "source"
        self.assert_error(
            self.check("feature.test.ts", cwd=cwd),
            "source/feature.test.ts",
            "move test files directly under tests/",
        )
        self.assert_error(
            self.check("../ignored.txt", cwd=cwd),
            "ignored.txt",
            "add a !ignored.txt re-include",
        )

    def test_no_arguments_from_subdirectory_still_checks_repository(self) -> None:
        self.file("source/value.txt", tracked=True, allowed=True)
        self.file("misplaced.test.ts", tracked=True, allowed=True)
        self.assert_error(
            self.check(cwd=self.repo / "source"),
            "misplaced.test.ts",
            "move test files directly under tests/",
        )

    def test_absolute_paths_use_repository_relative_diagnostics(self) -> None:
        file = self.file("some ignored.txt")
        self.assert_error(
            self.check(file), "some ignored.txt", "add a !some ignored.txt re-include"
        )

    def test_absolute_directory_alias_uses_repository_path(self) -> None:
        self.file("ignored.txt")
        alias = self.repo / "alias"
        alias.symlink_to(self.repo, target_is_directory=True)
        self.assert_error(
            self.check(alias / "ignored.txt"),
            "ignored.txt",
            "add a !ignored.txt re-include",
        )

    def test_dangling_symlink_is_checked_without_following_target(self) -> None:
        (self.repo / "link.txt").symlink_to(self.repo / "missing.txt")
        self.assert_error(
            self.check("link.txt"), "link.txt", "add a !link.txt re-include"
        )

    def test_batch_preserves_spaces_and_reports_each_ignored_path(self) -> None:
        paths = ("first ignored.txt", "second.txt")
        for path in paths:
            self.file(path)
        result = self.check(*paths)
        assert result.returncode == 1, result.stderr
        assert len(result.stdout.splitlines()) == 2
        for path in paths:
            assert (
                f"{path}: ignored by the .gitignore allowlist; add a !{path} re-include"
                in result.stdout
            )


if __name__ == "__main__":
    unittest.main()
