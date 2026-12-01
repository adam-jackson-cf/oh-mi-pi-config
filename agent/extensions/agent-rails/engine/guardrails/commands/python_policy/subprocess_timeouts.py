from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

from guardrails.commands.python_policy.call_names import import_names, qualified_name
from guardrails.commands.python_policy.settings import (
    finding,
    inventory_finding,
    load_settings,
    parse_paths,
    python_files,
    read_source,
)
from guardrails.context.config import house_style
from guardrails.context.config.suite_files import is_test_source
from guardrails.foundation.findings import Finding
from guardrails.foundation.inventory import InventoryError

RULE = "TEST.subprocess-timeouts"
FIX = "supply a positive timeout; bound async waits with asyncio.wait_for"
SYNCHRONOUS = frozenset(
    f"subprocess.{method}" for method in ("run", "call", "check_call", "check_output")
)
PROCESS_FACTORIES = frozenset({
    "subprocess.Popen",
    "asyncio.create_subprocess_exec",
    "asyncio.create_subprocess_shell",
})
PROCESS_ANNOTATIONS = frozenset({"subprocess.Popen", "asyncio.subprocess.Process"})


def positive_timeout(node: ast.AST | None) -> bool:
    if node is None:
        return False
    if isinstance(node, ast.Constant):
        value = node.value
        return (
            isinstance(value, int | float) and not isinstance(value, bool) and value > 0
        )
    if isinstance(node, ast.UnaryOp) and isinstance(node.operand, ast.Constant):
        if isinstance(node.op, ast.USub) and isinstance(
            node.operand.value, int | float
        ):
            return -node.operand.value > 0
        return positive_timeout(node.operand)
    return True


def keyword_timeout(call: ast.Call) -> ast.AST | None:
    return next((item.value for item in call.keywords if item.arg == "timeout"), None)


class ProcessWaits(ast.NodeVisitor):
    def __init__(self, imports: dict[str, str]) -> None:
        self.imports = imports
        self.processes: dict[str, str] = {}
        self.bounded: set[int] = set()
        self.lines: list[int] = []

    def name(self, node: ast.AST) -> str:
        return qualified_name(node, self.imports)

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        imports, processes = self.imports, self.processes
        self.imports, self.processes = (
            {**imports, **import_names(node)},
            processes.copy(),
        )
        for argument in (
            *node.args.posonlyargs,
            *node.args.args,
            *node.args.kwonlyargs,
        ):
            self.processes.pop(argument.arg, None)
            self.imports.pop(argument.arg, None)
            annotation = self.name(argument.annotation) if argument.annotation else ""
            if annotation in PROCESS_ANNOTATIONS:
                self.processes[argument.arg] = annotation
        self.generic_visit(node)
        self.imports, self.processes = imports, processes

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self.visit_FunctionDef(node)

    def assign(self, target: ast.AST, value: ast.AST | None) -> None:
        if not isinstance(target, ast.Name | ast.Attribute):
            return
        if isinstance(value, ast.Await):
            value = value.value
        kind = self.name(value.func) if isinstance(value, ast.Call) else ""
        if kind in PROCESS_FACTORIES:
            self.processes[ast.unparse(target)] = kind
        else:
            self.processes.pop(ast.unparse(target), None)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self.assign(node.target, node.value)
        self.generic_visit(node)

    def visit_Assign(self, node: ast.Assign) -> None:
        for target in node.targets:
            self.assign(target, node.value)
        self.generic_visit(node)

    def visit_With(self, node: ast.With) -> None:
        for item in node.items:
            if item.optional_vars is not None:
                self.assign(item.optional_vars, item.context_expr)
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        name = self.name(node.func)
        if name == "asyncio.wait_for":
            timeout = keyword_timeout(node) or (
                node.args[1] if len(node.args) > 1 else None
            )
            future = (
                node.args[0]
                if node.args
                else next(
                    (item.value for item in node.keywords if item.arg == "fut"), None
                )
            )
            if positive_timeout(timeout) and future is not None:
                self.bounded.update(id(child) for child in ast.walk(future))
        process = ""
        if isinstance(node.func, ast.Attribute) and node.func.attr in {
            "wait",
            "communicate",
        }:
            if isinstance(node.func.value, ast.Name | ast.Attribute):
                process = self.processes.get(ast.unparse(node.func.value), "")
            elif isinstance(node.func.value, ast.Call):
                constructor = self.name(node.func.value.func)
                process = constructor if constructor == "subprocess.Popen" else ""
        if (name in SYNCHRONOUS or process) and not self.is_bounded(node, process):
            self.lines.append(node.lineno)
        self.generic_visit(node)

    def is_bounded(self, node: ast.Call, process: str) -> bool:
        if process.startswith("asyncio."):
            return id(node) in self.bounded
        timeout = keyword_timeout(node)
        if timeout is None and process and isinstance(node.func, ast.Attribute):
            position = 0 if node.func.attr == "wait" else 1
            timeout = node.args[position] if len(node.args) > position else None
        return positive_timeout(timeout)


def unbounded_lines(tree: ast.AST) -> list[int]:
    visitor = ProcessWaits(import_names(tree))
    visitor.visit(tree)
    return visitor.lines


def run(repo: Path, config: dict[str, Any], argv: list[str]) -> list[Finding]:
    selected = parse_paths("python-subprocess-timeouts", argv)
    try:
        files = python_files(repo, load_settings(config), selected)
    except InventoryError as error:
        return [inventory_finding(RULE, error)]
    found: list[Finding] = []
    for relpath in files:
        if not is_test_source(relpath, config):
            continue
        source = read_source(repo, relpath)
        if source.tree is None:
            found.append(
                finding(RULE, relpath, None, source.error, "repair the Python syntax")
            )
            continue
        found.extend(
            finding(
                RULE, relpath, line, "process call or wait has no positive timeout", FIX
            )
            for line in unbounded_lines(source.tree)
        )
    return house_style.apply_exceptions(found, config)
