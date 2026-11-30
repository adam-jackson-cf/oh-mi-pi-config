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

RULE = "CODE.no-placeholder-bodies"
EXEMPT_DECORATORS = frozenset({"abstractmethod", "overload"})


def decorator_name(node: ast.expr) -> str:
    target = node.func if isinstance(node, ast.Call) else node
    if isinstance(target, ast.Subscript):
        target = target.value
    if isinstance(target, ast.Attribute):
        return target.attr
    return target.id if isinstance(target, ast.Name) else ""


def is_protocol(node: ast.ClassDef) -> bool:
    return any(decorator_name(base) == "Protocol" for base in node.bases)


def is_placeholder(statement: ast.stmt) -> bool:
    if isinstance(statement, ast.Pass):
        return True
    if isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Constant):
        return statement.value.value is Ellipsis
    if isinstance(statement, ast.Raise) and statement.exc is not None:
        return decorator_name(statement.exc) == "NotImplementedError"
    return False


def without_docstring(body: list[ast.stmt]) -> list[ast.stmt]:
    first = body[0]
    if len(body) > 1 and isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
        return body[1:] if isinstance(first.value.value, str) else body
    return body


def exempt(node: ast.FunctionDef | ast.AsyncFunctionDef, in_protocol: bool) -> bool:
    return in_protocol or any(decorator_name(item) in EXEMPT_DECORATORS for item in node.decorator_list)


def placeholder_functions(tree: ast.AST, in_protocol: bool = False) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    found: list[ast.FunctionDef | ast.AsyncFunctionDef] = []
    for node in ast.iter_child_nodes(tree):
        if isinstance(node, ast.ClassDef):
            found.extend(placeholder_functions(node, is_protocol(node)))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            body = without_docstring(node.body)
            if len(body) == 1 and is_placeholder(body[0]) and not exempt(node, in_protocol):
                found.append(node)
            found.extend(placeholder_functions(node))
    return found


def diagnostics_for_file(repo_root: Path, path: Path) -> list[Diagnostic]:
    relpath = repo_relative_path(repo_root, path)
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=relpath)
    except (SyntaxError, UnicodeDecodeError) as error:
        line = getattr(error, "lineno", None) or 1
        return [Diagnostic(RULE, relpath, line, f"cannot parse Python source: {error}; fix the file")]
    return [
        Diagnostic(
            RULE, relpath, node.lineno, f"{node.name} has a placeholder body; implement it or delete the function"
        )
        for node in placeholder_functions(tree)
    ]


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
    parser = argparse.ArgumentParser(description="Fail on whole-function placeholder bodies.")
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
