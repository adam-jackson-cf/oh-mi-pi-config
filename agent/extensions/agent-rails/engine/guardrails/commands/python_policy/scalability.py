from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

from guardrails.commands.python_policy.settings import (
    finding,
    in_roots,
    inventory_finding,
    load_settings,
    parse_paths,
    python_files,
    read_source,
)
from guardrails.context.config import house_style
from guardrails.foundation.findings import Finding
from guardrails.foundation.inventory import InventoryError

DEFAULT_MAX_LOOP_DEPTH = 2


class ScalabilityVisitor(ast.NodeVisitor):
    def __init__(self, relpath: str, *, max_depth: int | None) -> None:
        self.relpath = relpath
        self.max_depth = max_depth
        self.findings: list[Finding] = []
        self._functions: list[str] = []
        self._depth = 0

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_callable(node, node.name)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_callable(node, node.name)

    def visit_Lambda(self, node: ast.Lambda) -> None:
        for default in (*node.args.defaults, *node.args.kw_defaults):
            if default is not None:
                self.visit(default)
        outer, self._depth = self._depth, 0
        self.visit(node.body)
        self._depth = outer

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

    def visit_GeneratorExp(self, node: ast.GeneratorExp) -> None:
        self._visit_comprehension(node.generators, (node.elt,))

    def visit_DictComp(self, node: ast.DictComp) -> None:
        self._visit_comprehension(node.generators, (node.key, node.value))

    def _owner(self) -> str:
        return self._functions[-1] if self._functions else "<module>"

    def _visit_callable(
        self, node: ast.FunctionDef | ast.AsyncFunctionDef, name: str
    ) -> None:
        for decorator in node.decorator_list:
            self.visit(decorator)
        for default in (*node.args.defaults, *node.args.kw_defaults):
            if default is not None:
                self.visit(default)
        self._functions.append(name)
        outer, self._depth = self._depth, 0
        for statement in node.body:
            self.visit(statement)
        self._depth = outer
        self._functions.pop()

    def _visit_loop(self, node: ast.For | ast.AsyncFor | ast.While) -> None:
        if isinstance(node, (ast.For, ast.AsyncFor)):
            self.visit(node.iter)
        self._enter_loop(node.lineno)
        self.visit(node.test if isinstance(node, ast.While) else node.target)
        for statement in node.body:
            self.visit(statement)
        self._depth -= 1
        for statement in node.orelse:
            self.visit(statement)

    def _visit_comprehension(
        self,
        generators: list[ast.comprehension],
        results: tuple[ast.expr, ...],
        index: int = 0,
    ) -> None:
        if index == len(generators):
            for result in results:
                self.visit(result)
            return
        generator = generators[index]
        self.visit(generator.iter)
        self._enter_loop(generator.target.lineno)
        self.visit(generator.target)
        for condition in generator.ifs:
            self.visit(condition)
        self._visit_comprehension(generators, results, index + 1)
        self._depth -= 1

    def _enter_loop(self, line: int) -> None:
        self._depth += 1
        if self.max_depth is not None and self._depth == self.max_depth + 1:
            self.findings.append(
                finding(
                    "PYS250",
                    self.relpath,
                    line,
                    f"loop depth {self._depth} exceeds {self.max_depth} in {self._owner()}",
                    "extract the inner loop into an independently named computation",
                )
            )


def run(repo: Path, config: dict[str, Any], argv: list[str]) -> list[Finding]:
    selected = parse_paths("python-scalability", argv)
    options = load_settings(config)
    try:
        files = python_files(repo, options, selected)
    except InventoryError as error:
        return [inventory_finding("PYS000", error)]
    max_depth = options.number("", "max_loop_depth", DEFAULT_MAX_LOOP_DEPTH)
    loop_roots = options.scope("loop_roots")
    found: list[Finding] = []
    for relpath in files:
        if not in_roots(relpath, options.paths("maintained_roots")):
            continue
        source = read_source(repo, relpath)
        if source.tree is None:
            found.append(
                finding(
                    "PYS000",
                    relpath,
                    None,
                    source.error,
                    "restore readable UTF-8 Python",
                )
            )
            continue
        visitor = ScalabilityVisitor(
            relpath,
            max_depth=max_depth if in_roots(relpath, loop_roots) else None,
        )
        visitor.visit(source.tree)
        found.extend(visitor.findings)
    return house_style.apply_exceptions(found, config)
