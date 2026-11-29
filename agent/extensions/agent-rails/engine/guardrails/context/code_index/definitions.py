"""Named definitions (functions, classes, methods, types) extracted from one source file."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any

from guardrails.context.code_index.languages import RULES, Grammar

if TYPE_CHECKING:
    from ast_grep_py import SgNode

# Stored text per definition: enough for a judge's bounded body, never a whole module.
MAX_TEXT = 4000
# Body lines a judge's state holds per definition.
BODY_LINES = 60
# Wrappers whose leading comments document the definition inside them.
STATEMENT_WRAPPERS = frozenset({
    "export_statement",
    "lexical_declaration",
    "variable_declaration",
    "type_declaration",
    "decorated_definition",
    "ambient_declaration",
})
LITERAL_KINDS = frozenset({
    "string",
    "string_content",
    "string_fragment",
    "template_string",
    "raw_string",
    "interpreted_string_literal",
    "raw_string_literal",
    "rune_literal",
    "integer",
    "float",
    "number",
    "int_literal",
    "float_literal",
    "imaginary_literal",
    "true",
    "false",
})
CLASS_KINDS = frozenset({
    "class_definition",
    "class_declaration",
    "abstract_class_declaration",
})
TYPE_KINDS = frozenset({"type_spec"})


@dataclass(frozen=True)
class Definition:
    path: str
    grammar: str
    kind: str
    name: str
    qualname: str
    start_line: int
    end_line: int
    signature: str
    docstring: str
    text: str
    body_hash: str
    structure_hash: str

    @property
    def lines(self) -> int:
        return self.end_line - self.start_line + 1

    @property
    def key(self) -> str:
        return f"{self.path}::{self.qualname}"

    def as_json(self) -> dict[str, Any]:
        return asdict(self)


def parse(text: str, grammar: str) -> SgNode:
    from ast_grep_py import SgRoot

    return SgRoot(text, grammar).root()


def walk(node: SgNode) -> Iterator[SgNode]:
    yield node
    for child in node.children():
        yield from walk(child)


def _digest(parts: list[str]) -> str:
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


def normalised_tokens(node: SgNode) -> list[str]:
    """Leaf tokens with identifiers and literals replaced, so renamed copies hash alike."""
    tokens = []
    for item in walk(node):
        kind = item.kind()
        if kind == "comment" or item.children():
            continue
        if "identifier" in kind:
            tokens.append("ID")
        elif kind in LITERAL_KINDS:
            tokens.append("LIT")
        else:
            tokens.append(item.text())
    return tokens


def structure(node: SgNode) -> list[str]:
    return [
        item.kind()
        for item in walk(node)
        if item.is_named() and item.kind() != "comment"
    ]


def _name(node: SgNode, rules: Grammar) -> str | None:
    if node.kind() == "variable_declarator":
        value = node.field("value")
        if value is None or value.kind() not in rules.function_values:
            return None
    named = node.field("name")
    return named.text() if named is not None else None


def _kind(node: SgNode, inside_class: bool) -> str:
    if node.kind() in CLASS_KINDS:
        return "class"
    if node.kind() in TYPE_KINDS:
        return "type"
    if node.kind() in {"method_definition", "method_declaration"} or inside_class:
        return "method"
    return "function"


def _receiver(node: SgNode) -> list[str]:
    receiver = node.field("receiver")
    if receiver is None:
        return []
    named = next(
        (item for item in walk(receiver) if item.kind() == "type_identifier"), None
    )
    return [named.text()] if named is not None else []


def _containers(node: SgNode, rules: Grammar) -> list[str]:
    if node.kind() == "method_declaration":
        return _receiver(node)
    names = []
    parent = node.parent()
    while parent is not None:
        if parent.kind() in rules.containers:
            named = parent.field("name")
            if named is not None:
                names.append(named.text())
        parent = parent.parent()
    return list(reversed(names))


def _anchor(node: SgNode) -> SgNode:
    anchor = node
    parent = anchor.parent()
    while parent is not None and parent.kind() in STATEMENT_WRAPPERS:
        anchor = parent
        parent = anchor.parent()
    return anchor


def _comment_doc(node: SgNode) -> str:
    lines = []
    sibling = _anchor(node).prev()
    while sibling is not None and sibling.kind() == "comment":
        lines.append(sibling.text())
        sibling = sibling.prev()
    return "\n".join(reversed(lines))


def _python_doc(node: SgNode) -> str:
    body = node.field("body")
    first = body.children()[0] if body is not None and body.children() else None
    if first is None or first.kind() != "expression_statement":
        return ""
    string = first.children()[0] if first.children() else None
    if string is None or string.kind() != "string":
        return ""
    return string.text().strip("\"' \n")


def docstring(node: SgNode, grammar: str) -> str:
    return _python_doc(node) if grammar == "python" else _comment_doc(node)


def signature(node: SgNode, text: str) -> str:
    body = node.field("body")
    if body is None:
        return text.splitlines()[0] if text else ""
    start = node.range().start.index
    return text[: body.range().start.index - start].strip()


def _definition(
    path: str, grammar: str, node: SgNode, rules: Grammar
) -> Definition | None:
    name = _name(node, rules)
    if not name:
        return None
    containers = _containers(node, rules)
    text = node.text()
    span = node.range()
    return Definition(
        path=path,
        grammar=grammar,
        kind=_kind(node, bool(containers)),
        name=name,
        qualname=".".join([*containers, name]),
        start_line=span.start.line + 1,
        end_line=span.end.line + 1,
        signature=signature(node, text),
        docstring=docstring(node, grammar)[:MAX_TEXT],
        text=text[:MAX_TEXT],
        body_hash=_digest(normalised_tokens(node)),
        structure_hash=_digest(structure(node)),
    )


def extract(path: str, text: str, grammar: str) -> list[Definition]:
    """Every named definition in one file, in source order."""
    rules = RULES[grammar]
    found = []
    for node in walk(parse(text, grammar)):
        if node.kind() not in rules.definitions:
            continue
        definition = _definition(path, grammar, node, rules)
        if definition is not None:
            found.append(definition)
    return found


def evidence(item: Definition) -> dict[str, str]:
    """The bounded fields a judge reads for one definition."""
    return {
        "path": item.path,
        "name": item.qualname,
        "signature": item.signature,
        "docstring": item.docstring,
        "body": "\n".join(item.text.splitlines()[:BODY_LINES]),
    }
