from __future__ import annotations

import unittest
from pathlib import Path

from gate.python_quality import code_rules, scope
from gate.python_quality.settings import load_settings

from .support import git_repository_from_fixture, python_quality, run_cli, track_all


def roots(key: str, *values: str) -> str:
    listed = ", ".join(f'"{value}"' for value in values)
    return python_quality(f"{key} = [{listed}]")


class ScopeTest(unittest.TestCase):
    def repository(self, scenario: str, proofs: str) -> Path:
        return git_repository_from_fixture(self, "scope", scenario, proofs)

    def discovered(self, repo_root: Path, search_roots: list[Path] | None = None) -> list[str]:
        configured = load_settings(repo_root).scope
        return [
            scope.repo_relative_path(repo_root, path)
            for path in scope.discover_maintained_python_files(repo_root, configured, search_roots)
        ]

    def test_only_tracked_python_files_under_a_maintained_root_are_discovered(self) -> None:
        repo_root = self.repository("maintained-roots", roots("maintained_roots", "src"))
        (repo_root / "src/app/draft.py").write_text("DRAFT = True\n", encoding="utf-8")
        self.assertEqual(self.discovered(repo_root), ["src/app/service.py"])

    def test_a_root_given_with_a_trailing_slash_matches_the_same_files(self) -> None:
        repo_root = self.repository("maintained-roots", roots("maintained_roots", "src/"))
        self.assertEqual(self.discovered(repo_root), ["src/app/service.py"])

    def test_a_root_prefix_does_not_match_a_sibling_directory(self) -> None:
        repo_root = self.repository("maintained-roots", roots("maintained_roots", "src/ap"))
        self.assertEqual(self.discovered(repo_root), [])

    def test_several_maintained_roots_are_all_discovered(self) -> None:
        repo_root = self.repository("maintained-roots", roots("maintained_roots", "src", "tools"))
        self.assertEqual(self.discovered(repo_root), ["src/app/service.py", "tools/release.py"])

    def test_skill_roots_contribute_only_their_scripts(self) -> None:
        repo_root = self.repository("skill-roots", roots("skill_roots", "skills"))
        self.assertEqual(self.discovered(repo_root), ["skills/demo/scripts/run.py"])

    def test_bundled_exclusions_override_maintained_roots(self) -> None:
        repo_root = self.repository("exclusions", roots("maintained_roots", "src", "dist", "build"))
        self.assertEqual(self.discovered(repo_root), ["src/app/service.py"])

    def test_a_tracked_file_in_a_nested_bytecode_cache_is_excluded(self) -> None:
        repo_root = self.repository("exclusions", roots("maintained_roots", "src"))
        cache = repo_root / "src/app/__pycache__"
        cache.mkdir()
        (cache / "cached.py").write_text("CACHED = True\n", encoding="utf-8")
        track_all(repo_root)
        self.assertEqual(self.discovered(repo_root), ["src/app/service.py"])

    def test_a_symlinked_python_file_is_not_discovered(self) -> None:
        repo_root = self.repository("maintained-roots", roots("maintained_roots", "src"))
        (repo_root / "src/app/alias.py").symlink_to(repo_root / "src/app/service.py")
        track_all(repo_root)
        self.assertEqual(self.discovered(repo_root), ["src/app/service.py"])

    def test_search_roots_narrow_discovery_to_the_named_paths(self) -> None:
        repo_root = self.repository("maintained-roots", roots("maintained_roots", "src", "tools"))
        self.assertEqual(self.discovered(repo_root, [repo_root / "tools"]), ["tools/release.py"])
        self.assertEqual(
            self.discovered(repo_root, [repo_root / "src/app/service.py"]), ["src/app/service.py"]
        )

    def test_an_excluded_search_root_yields_no_files(self) -> None:
        repo_root = self.repository("exclusions", roots("maintained_roots", "src", "dist"))
        self.assertEqual(self.discovered(repo_root, [repo_root / "dist"]), [])

    def test_a_mistyped_search_root_stops_instead_of_passing_empty(self) -> None:
        repo_root = self.repository("exclusions", roots("maintained_roots", "src"))
        with self.assertRaisesRegex(SystemExit, r"no such path: .*src/ap$"):
            self.discovered(repo_root, [repo_root / "src/ap"])

    def test_bundled_exclusions_name_the_matching_rule(self) -> None:
        self.assertEqual(scope.exclusion_for_relpath("build/generated.py"), scope.ExclusionRule("build/"))
        venv = scope.ExclusionRule(".venv/", anywhere=True)
        self.assertEqual(scope.exclusion_for_relpath("./.venv/lib/site.py"), venv)
        self.assertEqual(
            scope.exclusion_for_relpath("src/app/__pycache__/cached.py"), scope.ExclusionRule("__pycache__/", anywhere=True)
        )
        self.assertIsNone(scope.exclusion_for_relpath("src/app/service.py"))
        self.assertIsNone(scope.exclusion_for_relpath("builder/service.py"))

    def test_tool_and_dependency_folders_are_excluded_at_any_depth(self) -> None:
        for relpath, pattern in (
            ("src/app/.venv/lib/site.py", ".venv/"),
            ("services/api/.mypy_cache/stub.py", ".mypy_cache/"),
            ("web/node_modules/pkg/setup.py", "node_modules/"),
            ("vendor/lib/python3.11/site-packages/pkg/core.py", "site-packages/"),
        ):
            with self.subTest(relpath=relpath):
                expected = scope.ExclusionRule(pattern, anywhere=True)
                self.assertEqual(scope.exclusion_for_relpath(relpath), expected)

    def test_a_nested_build_or_dist_folder_is_source_not_output(self) -> None:
        for relpath in ("src/app/build/steps.py", "src/release/dist/channels.py"):
            with self.subTest(relpath=relpath):
                self.assertIsNone(scope.exclusion_for_relpath(relpath))

    def test_discovery_without_maintained_roots_stops_with_a_configuration_error(self) -> None:
        repo_root = git_repository_from_fixture(self, "scope", "maintained-roots")
        with self.assertRaisesRegex(SystemExit, r"no maintained roots configured: set proofs.toml \[python_quality\] maintained_roots"):
            scope.discover_maintained_python_files(repo_root, load_settings(repo_root).scope)

    def test_a_checker_without_maintained_roots_stops_with_a_configuration_error(self) -> None:
        repo_root = git_repository_from_fixture(self, "scope", "maintained-roots")
        with self.assertRaisesRegex(SystemExit, r"\[python-quality-scope\] no maintained roots configured"):
            run_cli(code_rules.main, ["--repo-root", str(repo_root)])


if __name__ == "__main__":
    unittest.main()
