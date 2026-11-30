#!/usr/bin/env python3
from __future__ import annotations

import argparse
import ast
import sys
from collections.abc import Sequence
from pathlib import Path

from .scope import (
    Diagnostic,
    discover_maintained_python_files,
    repo_relative_path,
)
from .settings import PythonQualitySettings, load_settings


class ScalabilityVisitor(ast.NodeVisitor):
    def __init__(self, relpath: str, max_loop_depth: int) -> None:
        self.relpath = relpath
        self.max_loop_depth = max_loop_depth
        self.diagnostics: list[Diagnostic] = []
        self._function_stack: list[str] = []
        self._loop_depth = 0

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_function(node)

    def visit_For(self, node: ast.For) -> None:
        self._visit_loop(node)

    def visit_AsyncFor(self, node: ast.AsyncFor) -> None:
        self._visit_loop(node)

    def visit_While(self, node: ast.While) -> None:
        self._visit_loop(node)

    def visit_ListComp(self, node: ast.ListComp) -> None:
        self._visit_comprehension(node.generators, (node.elt,))

    def visit_SetComp(self, node: ast.SetComp) -> None:
        self._visit_comprehension(node.generators, (node.elt,))

    def visit_DictComp(self, node: ast.DictComp) -> None:
        self._visit_comprehension(node.generators, (node.key, node.value))

    def visit_GeneratorExp(self, node: ast.GeneratorExp) -> None:
        self._visit_comprehension(node.generators, (node.elt,))

    def visit_Lambda(self, node: ast.Lambda) -> None:
        for default in (*node.args.defaults, *node.args.kw_defaults):
            if default is not None:
                self.visit(default)
        previous_loop_depth = self._loop_depth
        self._loop_depth = 0
        self.visit(node.body)
        self._loop_depth = previous_loop_depth

    def _visit_function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        for decorator in node.decorator_list:
            self.visit(decorator)
        for default in (*node.args.defaults, *node.args.kw_defaults):
            if default is not None:
                self.visit(default)
        self._function_stack.append(node.name)
        previous_loop_depth = self._loop_depth
        self._loop_depth = 0
        for statement in node.body:
            self.visit(statement)
        self._loop_depth = previous_loop_depth
        self._function_stack.pop()

    def _visit_loop(self, node: ast.For | ast.AsyncFor | ast.While) -> None:
        if isinstance(node, (ast.For, ast.AsyncFor)):
            self.visit(node.iter)
        self._enter_loop(node.lineno)
        if isinstance(node, ast.While):
            self.visit(node.test)
        else:
            self.visit(node.target)
        for statement in node.body:
            self.visit(statement)
        self._loop_depth -= 1
        for statement in node.orelse:
            self.visit(statement)

    def _visit_comprehension(
        self,
        generators: list[ast.comprehension],
        result_nodes: tuple[ast.expr, ...],
        index: int = 0,
    ) -> None:
        if index == len(generators):
            for result_node in result_nodes:
                self.visit(result_node)
            return
        generator = generators[index]
        self.visit(generator.iter)
        self._enter_loop(generator.target.lineno)
        self.visit(generator.target)
        for condition in generator.ifs:
            self.visit(condition)
        self._visit_comprehension(generators, result_nodes, index + 1)
        self._loop_depth -= 1

    def _enter_loop(self, lineno: int) -> None:
        self._loop_depth += 1
        if self._loop_depth > self.max_loop_depth:
            self.diagnostics.append(
                Diagnostic(
                    "PYS250",
                    self.relpath,
                    lineno,
                    (
                        f"nested loop depth {self._loop_depth} exceeds "
                        f"{self.max_loop_depth} in {self._current_function()}"
                    ),
                )
            )

    def _current_function(self) -> str:
        return self._function_stack[-1] if self._function_stack else "<module>"


def diagnostics_for_file(repo_root: Path, path: Path, max_loop_depth: int) -> list[Diagnostic]:
    relpath = repo_relative_path(repo_root, path)
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=relpath)
    except SyntaxError as exc:
        line = exc.lineno or 1
        return [
            Diagnostic(
                "PYS000", relpath, line, f"could not parse Python file: {exc.msg}"
            )
        ]
    except UnicodeDecodeError as exc:
        return [
            Diagnostic("PYS000", relpath, 1, f"could not decode Python file as UTF-8: {exc.reason}")
        ]
    visitor = ScalabilityVisitor(relpath, max_loop_depth)
    visitor.visit(tree)
    return visitor.diagnostics


def collect_diagnostics(
    repo_root: Path, settings: PythonQualitySettings, paths: Sequence[str] = ()
) -> list[Diagnostic]:
    diagnostics: list[Diagnostic] = []
    selected = [Path(path).as_posix().rstrip("/") for path in paths]
    max_loop_depth = settings.scalability.max_loop_depth
    for path in discover_maintained_python_files(repo_root, settings.scope):
        relpath = repo_relative_path(repo_root, path)
        if selected and not any(
            relpath == item or relpath.startswith(f"{item}/") for item in selected
        ):
            continue
        diagnostics.extend(diagnostics_for_file(repo_root, path, max_loop_depth))
    return sorted(diagnostics, key=lambda item: (item.relpath, item.line, item.code))


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Fail on Python scalability patterns.")
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path.cwd(),
        help="Repository root to inspect.",
    )
    parser.add_argument(
        "paths", nargs="*", help="Repo-relative files or directories to check."
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    repo_root = args.repo_root.resolve()
    diagnostics = collect_diagnostics(repo_root, load_settings(repo_root), args.paths)
    if diagnostics:
        print("Python scalability quality check failed:")
        for diagnostic in diagnostics:
            print(diagnostic.render())
        return 1
    print("Python scalability quality check passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
