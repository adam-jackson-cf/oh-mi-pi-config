from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from guardrails.foundation import conventions
from guardrails.foundation.source import go, python, tree, typescript

if TYPE_CHECKING:
    from ast_grep_py import SgNode

TYPESCRIPT_CALLS = frozenset({"call_expression"})


Site = tuple[int, str]


def library_site(line: int, name: str) -> Site:
    return line, f"mock library {name} imported in product code"


def mocked(name: str, libraries: list[str], separator: str) -> bool:
    return any(
        name == library or name.startswith(library + separator) for library in libraries
    )


def import_ends(root: SgNode, kinds: frozenset[str]) -> dict[int, int]:
    ends: dict[int, int] = {}
    for node in tree.of_kinds(root, kinds):
        ends[tree.line(node)] = max(ends.get(tree.line(node), 0), tree.end_line(node))
    return ends


def python_sites(
    root: SgNode, added: set[int], vocabulary: dict[str, Any]
) -> list[Site]:
    ends = import_ends(root, python.IMPORT_KINDS)
    found: list[Site] = []
    for item in python.imports(root):
        names = [item.module]
        if item.statement == "from":
            names.extend(f"{item.module}.{name}" for name in item.names)
        mocks = [name for name in names if mocked(name, vocabulary["libraries"], ".")]
        if (
            not item.level
            and mocks
            and added.intersection(range(item.line, ends[item.line] + 1))
        ):
            found.append(library_site(item.line, mocks[0]))
    return found


def typescript_sites(
    root: SgNode, added: set[int], vocabulary: dict[str, Any]
) -> list[Site]:
    ends = import_ends(root, typescript.IMPORT_KINDS)
    found = [
        library_site(item.line, item.specifier)
        for item in typescript.imports(root)
        if mocked(item.specifier, vocabulary["libraries"], "/")
        and added.intersection(range(item.line, ends[item.line] + 1))
    ]
    for node in tree.of_kinds(root, TYPESCRIPT_CALLS):
        function = node.field("function")
        name = "" if function is None else "".join(function.text().split())
        if tree.line(node) in added and name in vocabulary["calls"]:
            found.append((tree.line(node), f"mock call {name} in product code"))
    return sorted(found, key=lambda site: site[0])


def go_sites(root: SgNode, added: set[int], vocabulary: dict[str, Any]) -> list[Site]:
    return [
        library_site(item.line, item.path)
        for item in go.imports(root)
        if item.line in added and mocked(item.path, vocabulary["libraries"], "/")
    ]


CHECKS: dict[str, Callable[[SgNode, set[int], dict[str, Any]], list[Site]]] = {
    "python": python_sites,
    "typescript": typescript_sites,
    "go": go_sites,
}


def sites(language: str, root: SgNode, added: set[int]) -> list[Site]:
    vocabulary = conventions.product_mocks(language)
    if "not_applicable" in vocabulary:
        return []
    return CHECKS[language](root, added, vocabulary)
