"""Which ast-grep grammar parses each language-pack extension, and which nodes are definitions."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath

from guardrails.foundation import conventions
from guardrails.foundation.inventory import name_matches

# Every extension of every code language pack maps to the grammar that parses it; a pack
# extension with no grammar here is a gap the language-pack test refuses.
GRAMMARS = {
    ".py": "python",
    ".pyi": "python",
    ".ts": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".tsx": "tsx",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".go": "go",
    ".sh": "bash",
    ".bash": "bash",
    ".bats": "bash",
    ".zsh": "bash",
}
CODE_PACKS = ("python", "typescript", "go", "shell")
SCRIPT_FAMILY = ("typescript", "tsx", "javascript")
# The language pack whose conventions govern each grammar.
PACKS = {
    "python": "python",
    "go": "go",
    **dict.fromkeys(SCRIPT_FAMILY, "typescript"),
    "bash": "shell",
}


def family(grammar: str) -> str:
    """Grammars whose code can call each other's APIs share a family."""
    return "script" if grammar in SCRIPT_FAMILY else grammar


@dataclass(frozen=True)
class Grammar:
    """Node kinds that define a named unit, and the kinds that nest a qualified name."""

    definitions: frozenset[str]
    containers: frozenset[str]
    # Kinds whose value makes a variable declarator a function definition.
    function_values: frozenset[str] = frozenset()


SCRIPT = Grammar(
    definitions=frozenset({
        "function_declaration",
        "generator_function_declaration",
        "class_declaration",
        "abstract_class_declaration",
        "method_definition",
        "variable_declarator",
    }),
    containers=frozenset({"class_declaration", "abstract_class_declaration"}),
    function_values=frozenset({
        "arrow_function",
        "function_expression",
        "function",
        "generator_function",
    }),
)
RULES = {
    "python": Grammar(
        definitions=frozenset({"function_definition", "class_definition"}),
        containers=frozenset({"class_definition"}),
    ),
    "go": Grammar(
        definitions=frozenset({
            "function_declaration",
            "method_declaration",
            "type_spec",
        }),
        containers=frozenset(),
    ),
    "bash": Grammar(
        definitions=frozenset({"function_definition"}),
        containers=frozenset(),
    ),
    **dict.fromkeys(SCRIPT_FAMILY, SCRIPT),
}


def grammar_for(path: str) -> str | None:
    """The grammar for an owned code file, or None for non-code, ignored or test files."""
    grammar = GRAMMARS.get(PurePosixPath(path).suffix)
    if grammar is None or conventions.ignored_path(path):
        return None
    fixtures = conventions.placement(path).get("fixtures_dir")
    if fixtures and fixtures in PurePosixPath(path).parts[:-1]:
        return None
    name = PurePosixPath(path).name
    if name.endswith((".d.ts", ".d.mts", ".d.cts")):
        return None
    if any(name_matches(path, pattern) for pattern in conventions.test_patterns(path)):
        return None
    return grammar


def pack_extensions() -> set[str]:
    return {
        extension
        for name in CODE_PACKS
        for extension in conventions.load_pack(name)["extensions"]
    }
