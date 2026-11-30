#!/usr/bin/env python3
from __future__ import annotations

import argparse
import ast
import fnmatch
import sys
from pathlib import Path

from .scope import (
    Diagnostic,
    discover_maintained_python_files,
    repo_relative_path,
)
from .settings import ScopeSettings, load_settings

RULE = "CODE.no-product-mocks"
MOCK_LIBRARIES = ("unittest.mock", "mock", "pytest_mock")


def is_mock_module(name: str) -> bool:
    return any(name == library or name.startswith(f"{library}.") for library in MOCK_LIBRARIES)


def imported_modules(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
        return [node.module, *(f"{node.module}.{alias.name}" for alias in node.names)]
    return []


def diagnostics_for_file(repo_root: Path, path: Path) -> list[Diagnostic]:
    relpath = repo_relative_path(repo_root, path)
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=relpath)
    except (SyntaxError, UnicodeDecodeError) as error:
        line = getattr(error, "lineno", None) or 1
        return [Diagnostic(RULE, relpath, line, f"cannot parse Python source: {error}; fix the file")]
    found = []
    for node in ast.walk(tree):
        names = [name for name in imported_modules(node) if is_mock_module(name)]
        if names:
            found.append(Diagnostic(
                RULE, relpath, node.lineno,
                f"product code imports the mock library {names[0]}; move the substitute to test support code",
            ))
    return found


def collect_diagnostics(
    repo_root: Path, roots: ScopeSettings, paths: list[str], excludes: list[str]
) -> list[Diagnostic]:
    search_roots = [repo_root / item for item in paths] or None
    diagnostics: list[Diagnostic] = []
    for path in discover_maintained_python_files(repo_root, roots, search_roots):
        relpath = repo_relative_path(repo_root, path)
        if not any(fnmatch.fnmatch(relpath, pattern) for pattern in excludes):
            diagnostics.extend(diagnostics_for_file(repo_root, path))
    return sorted(diagnostics, key=lambda item: (item.relpath, item.line))


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Fail on mock libraries imported by product code.")
    parser.add_argument("--repo-root", type=Path, default=Path.cwd(), help="Repository root to inspect.")
    parser.add_argument("--exclude", action="append", default=[], help="Glob of test, support or fixture paths.")
    parser.add_argument("paths", nargs="*", help="Repo-relative files or directories to check.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    repo_root = args.repo_root.resolve()
    diagnostics = collect_diagnostics(repo_root, load_settings(repo_root).scope, args.paths, args.exclude)
    for diagnostic in diagnostics:
        print(diagnostic.render())
    return 1 if diagnostics else 0


if __name__ == "__main__":
    raise SystemExit(main())
