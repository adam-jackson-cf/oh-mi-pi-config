#!/usr/bin/env python3
from __future__ import annotations

import argparse
import ast
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TypeGuard

from .scope import (
    Diagnostic,
    discover_maintained_python_files,
    is_importlib_import_module_call,
    path_matches_prefix,
    repo_relative_path,
)
from .settings import CodeRulesSettings, ScopeSettings, load_settings


def _self_attributes(class_node: ast.ClassDef) -> set[str]:
    attributes: set[str] = set()
    pending: list[ast.AST] = list(class_node.body)
    while pending:
        node = pending.pop()
        if isinstance(node, ast.ClassDef):
            continue
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.ctx, ast.Store)
            and isinstance(node.value, ast.Name)
            and node.value.id == "self"
        ):
            attributes.add(node.attr)
        pending.extend(ast.iter_child_nodes(node))
    return attributes


def _function_scope_for_line(tree: ast.AST, line: int) -> str | None:
    owner: str | None = None
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        end_line = getattr(node, "end_lineno", node.lineno)
        if node.lineno <= line <= end_line:
            owner = node.name
    return owner


def _is_subprocess_call(node: ast.AST) -> TypeGuard[ast.Call]:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in {"run", "Popen"}
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "subprocess"
    )


def _annotation_name(annotation: ast.AST | None) -> str:
    if annotation is None:
        return ""
    if isinstance(annotation, ast.Name):
        return annotation.id
    if isinstance(annotation, ast.Attribute):
        return annotation.attr
    if isinstance(annotation, ast.Subscript):
        return _annotation_name(annotation.value)
    if isinstance(annotation, ast.Constant):
        return str(annotation.value)
    return ""


def _annotation_subscript_children(node: ast.Subscript) -> tuple[ast.AST, ...]:
    annotation_name = _annotation_name(node.value)
    if annotation_name == "Literal":
        return (node.value,)
    if annotation_name == "Annotated" and isinstance(node.slice, ast.Tuple):
        return (node.value, node.slice.elts[0])
    return (node.value, node.slice)


def _annotation_names(annotation: ast.AST | None) -> set[str]:
    names: set[str] = set()
    pending = [annotation] if annotation is not None else []
    while pending:
        node = pending.pop()
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.Subscript):
            pending.extend(_annotation_subscript_children(node))
        elif isinstance(node, ast.BinOp):
            pending.extend([node.left, node.right])
        elif isinstance(node, ast.Tuple | ast.List):
            pending.extend(node.elts)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            try:
                pending.append(ast.parse(node.value, mode="eval").body)
            except SyntaxError:
                names.add(node.value)
    return names


def _class_shape_diagnostics(
    class_node: ast.ClassDef, relpath: str, rules: CodeRulesSettings
) -> list[Diagnostic]:
    diagnostics: list[Diagnostic] = []
    line_count = (
        (getattr(class_node, "end_lineno", class_node.lineno) or class_node.lineno)
        - class_node.lineno
        + 1
    )
    if line_count > rules.class_max_lines:
        diagnostics.append(
            Diagnostic(
                "PYQ200",
                relpath,
                class_node.lineno,
                f"class '{class_node.name}' has {line_count} lines > {rules.class_max_lines}",
            )
        )
    attributes = _self_attributes(class_node)
    if len(attributes) > rules.class_max_instance_attributes:
        diagnostics.append(
            Diagnostic(
                "PYQ203",
                relpath,
                class_node.lineno,
                f"class '{class_node.name}' assigns {len(attributes)} instance attributes > {rules.class_max_instance_attributes}",
            )
        )
    return diagnostics


def _subprocess_boundary_diagnostics(
    tree: ast.AST, relpath: str, rules: CodeRulesSettings
) -> list[Diagnostic]:
    allowed_wrappers = rules.seam_subprocess_wrappers.get(relpath, frozenset())
    diagnostics: list[Diagnostic] = []
    for node in ast.walk(tree):
        if not _is_subprocess_call(node):
            continue
        owner = _function_scope_for_line(tree, node.lineno)
        if owner not in allowed_wrappers:
            diagnostics.append(
                Diagnostic(
                    "PYQ220",
                    relpath,
                    node.lineno,
                    f"subprocess.{getattr(node.func, 'attr', 'run')} must be isolated in an approved seam wrapper",
                )
            )
    return diagnostics


def _dynamic_import_boundary_diagnostics(
    tree: ast.AST, relpath: str, rules: CodeRulesSettings
) -> list[Diagnostic]:
    if not any(path_matches_prefix(relpath, root) for root in rules.dynamic_import_roots):
        return []
    if relpath in rules.adapter_import_allowlist:
        return []
    diagnostics: list[Diagnostic] = []
    for node in ast.walk(tree):
        if is_importlib_import_module_call(node):
            diagnostics.append(
                Diagnostic(
                    "PYQ221",
                    relpath,
                    node.lineno,
                    "dynamic importlib.import_module calls must stay in adapter modules",
                )
            )
    return diagnostics


def _contract_boundary_diagnostics(
    tree: ast.AST, relpath: str, rules: CodeRulesSettings
) -> list[Diagnostic]:
    if relpath not in rules.contract_files:
        return []
    diagnostics: list[Diagnostic] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.AnnAssign):
            continue
        annotation_names = _annotation_names(node.annotation)
        if "Callable" in annotation_names:
            diagnostics.append(
                Diagnostic(
                    "PYQ230",
                    relpath,
                    node.lineno,
                    "contract dataclass fields must use named Callable aliases",
                )
            )
        if "Any" in annotation_names:
            diagnostics.append(
                Diagnostic(
                    "PYQ231",
                    relpath,
                    node.lineno,
                    "contract dataclass fields must not use Any collaborator boundaries",
                )
            )
    return diagnostics


def class_interface_diagnostics_for_source(
    source: str, relpath: str, rules: CodeRulesSettings
) -> list[Diagnostic]:
    diagnostics: list[Diagnostic] = []
    tree = ast.parse(source, filename=relpath)

    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        diagnostics.extend(_class_shape_diagnostics(node, relpath, rules))

    diagnostics.extend(_subprocess_boundary_diagnostics(tree, relpath, rules))
    diagnostics.extend(_dynamic_import_boundary_diagnostics(tree, relpath, rules))
    diagnostics.extend(_contract_boundary_diagnostics(tree, relpath, rules))
    return diagnostics


def class_interface_diagnostics(
    repo_root: Path, paths: Sequence[Path], rules: CodeRulesSettings
) -> list[Diagnostic]:
    diagnostics: list[Diagnostic] = []
    for path in paths:
        relpath = repo_relative_path(repo_root, path)
        try:
            source = path.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            diagnostics.append(
                Diagnostic(
                    "PYQ299", relpath, 1, f"could not decode Python source: {exc}"
                )
            )
            continue
        try:
            diagnostics.extend(class_interface_diagnostics_for_source(source, relpath, rules))
        except SyntaxError as exc:
            diagnostics.append(
                Diagnostic(
                    "PYQ299",
                    relpath,
                    exc.lineno or 1,
                    f"could not parse Python source: {exc.msg}; fix the syntax error",
                )
            )
    return diagnostics


def _selected_paths(
    repo_root: Path, roots: ScopeSettings, raw_paths: Sequence[str]
) -> list[Path]:
    search_roots = (
        [repo_root / raw_path for raw_path in raw_paths] if raw_paths else None
    )
    return discover_maintained_python_files(repo_root, roots, search_roots)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Validate maintained Python class shape and seam boundaries."
    )
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument("paths", nargs="*")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    repo_root = args.repo_root.resolve()
    settings = load_settings(repo_root)
    paths = _selected_paths(repo_root, settings.scope, args.paths)
    diagnostics = class_interface_diagnostics(repo_root, paths, settings.code_rules)
    if diagnostics:
        print("[python-quality] violations:", file=sys.stderr)
        for diagnostic in sorted(diagnostics, key=lambda item: item.render()):
            print(diagnostic.render(), file=sys.stderr)
        return 1
    print(f"[python-quality] OK: {len(paths)} maintained Python files checked")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
