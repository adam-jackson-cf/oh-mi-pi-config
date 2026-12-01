from __future__ import annotations

import re
from collections.abc import Callable
from functools import cache
from typing import TYPE_CHECKING, Any

from guardrails.foundation import conventions
from guardrails.foundation.inventory import name_matches
from guardrails.foundation.source import go, python, tree, typescript

if TYPE_CHECKING:
    from ast_grep_py import SgNode

PYTHON_CLASSES = frozenset({"class_definition"})
PYTHON_FUNCTIONS = frozenset({"function_definition"})
TYPESCRIPT_FUNCTIONS = frozenset({
    "arrow_function",
    "function_declaration",
    "function_expression",
    "generator_function",
    "generator_function_declaration",
    "method_definition",
})
TYPESCRIPT_BODIES = frozenset({"statement_block"})
GO_FUNCTIONS = frozenset({"function_declaration", "func_literal", "method_declaration"})
SHELL_FUNCTIONS = frozenset({"function_definition"})
SHELL_BODIES = frozenset({"compound_statement"})


@cache
def placeholder_text(language: str) -> re.Pattern[str]:
    phrases = conventions.placeholder_bodies(language)["phrases"]
    alternatives = "|".join(re.escape(phrase) for phrase in phrases)
    return re.compile(rf"\b(?:{alternatives})\b", re.IGNORECASE)


def touched(nodes: list[SgNode], added: set[int]) -> bool:
    return any(
        added.intersection(range(tree.line(node), tree.end_line(node) + 1))
        for node in nodes
    )


def declaration_names(
    found: list[python.PythonImport], vocabulary: dict[str, Any]
) -> dict[str, str]:
    names = {
        name: name
        for name in [*vocabulary["exempt_decorators"], *vocabulary["exempt_bases"]]
    }
    for item in found:
        if (
            item.statement == "from"
            and not item.level
            and item.module in vocabulary["declarers"]
        ):
            names.update(zip(item.bindings, item.names, strict=True))
    return names


def protocol_members(root: SgNode, names: dict[str, str], bases: list[str]) -> set[int]:
    members: set[int] = set()
    for node in tree.of_kinds(root, PYTHON_CLASSES):
        superclasses = node.field("superclasses")
        if superclasses is not None and any(
            (base.kind() == "identifier" and names.get(base.text()) in bases)
            or (
                base.kind() == "attribute"
                and (attribute := base.field("attribute")) is not None
                and attribute.text() in bases
            )
            for base in tree.named(superclasses)
        ):
            members.update(
                member.range().start.index
                for member in python.members(node.field("body"))
            )
    return members


def python_placeholder(item: SgNode, raises: list[str]) -> bool:
    kind = item.kind()
    if kind == "pass_statement":
        return True
    values = tree.named(item)
    if kind == "expression_statement":
        return len(values) == 1 and values[0].kind() == "ellipsis"
    if kind != "raise_statement" or not values:
        return False
    raised = values[0]
    if raised.kind() == "call":
        raised = raised.field("function") or raised
    return raised.kind() == "identifier" and raised.text() in raises


def python_lines(root: SgNode, added: set[int]) -> list[int]:
    vocabulary = conventions.placeholder_bodies("python")
    names = declaration_names(python.imports(root), vocabulary)
    exempt = protocol_members(root, names, vocabulary["exempt_bases"])
    found = []
    for node in tree.of_kinds(root, PYTHON_FUNCTIONS):
        decorators = {
            names.get(name, name)
            for text in python.decorators(node)
            for name in [text.split("(")[0].split(".")[-1].strip()]
        }
        body = node.field("body")
        if (
            body is None
            or node.range().start.index in exempt
            or decorators.intersection(vocabulary["exempt_decorators"])
        ):
            continue
        statements = tree.named(body)
        if python.docstring(body) is not None:
            statements = statements[1:]
        if (
            len(statements) == 1
            and python_placeholder(statements[0], vocabulary["raises"])
            and touched(statements, added)
        ):
            found.append(tree.line(statements[0]))
    return found


def thrown_error(statement: SgNode) -> tuple[SgNode | None, SgNode | None]:
    values = tree.named(statement)
    thrown = values[0] if values else None
    if thrown is None or thrown.kind() not in {"new_expression", "call_expression"}:
        return None, None
    callee = thrown.field(
        "constructor" if thrown.kind() == "new_expression" else "function"
    )
    arguments = thrown.field("arguments")
    message = tree.named(arguments)[0] if arguments and tree.named(arguments) else None
    return callee, message


def error_name(callee: SgNode | None) -> str:
    if callee is None:
        return ""
    if callee.kind() == "member_expression":
        callee = callee.field("property")
    return "" if callee is None else callee.text()


def typescript_lines(root: SgNode, added: set[int]) -> list[int]:
    vocabulary = conventions.placeholder_bodies("typescript")
    found = []
    for node in tree.of_kinds(root, TYPESCRIPT_FUNCTIONS):
        body = node.field("body")
        if body is None or body.kind() not in TYPESCRIPT_BODIES:
            continue
        statements = tree.named(body)
        if len(statements) != 1 or statements[0].kind() != "throw_statement":
            continue
        callee, message = thrown_error(statements[0])
        text = typescript.literal(message)
        if (
            error_name(callee).endswith(vocabulary["error_suffix"])
            and text is not None
            and placeholder_text("typescript").search(text)
            and touched(statements, added)
        ):
            found.append(tree.line(statements[0]))
    return found


def go_statements(body: SgNode) -> list[SgNode]:
    items = tree.named(body)
    if len(items) == 1 and items[0].kind() == "statement_list":
        return tree.named(items[0])
    return items


def go_placeholder(statement: SgNode, call: str) -> bool:
    values = tree.named(statement)
    if statement.kind() != "expression_statement" or len(values) != 1:
        return False
    expression = values[0]
    function = expression.field("function")
    arguments = expression.field("arguments")
    if (
        expression.kind() != "call_expression"
        or function is None
        or function.kind() != "identifier"
        or function.text() != call
        or arguments is None
        or len(tree.named(arguments)) != 1
    ):
        return False
    text = go.string_value(tree.named(arguments)[0])
    return text is not None and placeholder_text("go").search(text) is not None


def go_lines(root: SgNode, added: set[int]) -> list[int]:
    call = conventions.placeholder_bodies("go")["call"]
    found = []
    for node in tree.of_kinds(root, GO_FUNCTIONS):
        body = node.field("body")
        statements = [] if body is None else go_statements(body)
        if (
            len(statements) == 1
            and go_placeholder(statements[0], call)
            and touched(statements, added)
        ):
            found.append(tree.line(statements[0]))
    return found


def shell_tree(source: str) -> SgNode:
    return tree.tolerant_tree(source, conventions.load_pack("shell")["grammar"])


def shell_statements(node: SgNode) -> list[SgNode]:
    body = node.field("body")
    if body is None or body.kind() not in SHELL_BODIES or body.find(kind="ERROR"):
        return []
    return tree.named(body)


def shell_placeholder(texts: list[str], vocabulary: dict[str, Any]) -> bool:
    if len(texts) == 1 and texts[0] in vocabulary["bodies"]:
        return True
    printers = "|".join(re.escape(name) for name in vocabulary["printers"])
    exits = "|".join(re.escape(name) for name in vocabulary["exits"])
    return (
        1 <= len(texts) <= 2
        and re.match(rf"(?:{printers})\s", texts[0]) is not None
        and placeholder_text("shell").search(texts[0]) is not None
        and (
            len(texts) == 1
            or re.fullmatch(rf"(?:{exits})\s+[1-9][0-9]*", texts[1]) is not None
        )
    )


def shell_lines(root: SgNode, added: set[int]) -> list[int]:
    vocabulary = conventions.placeholder_bodies("shell")
    found = []
    for node in tree.of_kinds(root, SHELL_FUNCTIONS):
        statements = shell_statements(node)
        if (
            statements
            and shell_placeholder(
                [item.text().strip() for item in statements], vocabulary
            )
            and touched(statements, added)
        ):
            found.append(tree.line(node))
    return found


CHECKS: dict[str, Callable[[SgNode, set[int]], list[int]]] = {
    "python": python_lines,
    "typescript": typescript_lines,
    "go": go_lines,
    "shell": shell_lines,
}


def lines(language: str, root: SgNode, path: str, added: set[int]) -> list[int]:
    exempt = conventions.placeholder_bodies(language)["exempt_files"]
    if any(name_matches(path, pattern) for pattern in exempt):
        return []
    return CHECKS[language](root, added)
