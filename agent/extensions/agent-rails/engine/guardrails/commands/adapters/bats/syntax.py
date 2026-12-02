from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cache
from typing import TYPE_CHECKING, Any

from guardrails.foundation import conventions
from guardrails.foundation.source import tree

if TYPE_CHECKING:
    from ast_grep_py import SgNode

PATTERNS_FILE = "bats-patterns.json"
GRAMMAR = "bash"
TEST_FUNCTION = "guardrails_bats_test_{}"
COMMENT = "comment"


@cache
def vocabulary() -> dict[str, Any]:
    found: dict[str, Any] = conventions.data(PATTERNS_FILE)
    return found


@dataclass(frozen=True)
class BatsTest:
    name: str
    line: int
    tags: frozenset[str]
    function: str


@dataclass(frozen=True)
class Script:
    root: SgNode
    tests: tuple[BatsTest, ...]

    def body(self, test: BatsTest) -> SgNode:
        for node in walk(self.root):
            name = node.field("name") if node.kind() == "function_definition" else None
            if name is not None and name.text() == test.function:
                body = node.field("body")
                if body is not None:
                    return body
        raise tree.SourceError(f"{test.name}: test has no body", test.line)


def walk(node: SgNode) -> Iterator[SgNode]:
    yield node
    for child in node.children():
        yield from walk(child)


def tag_set(text: str) -> set[str]:
    return {item.strip() for item in text.split(",") if item.strip()}


def parse(text: str) -> Script:
    patterns = vocabulary()["test"]
    header = re.compile(patterns["header"])
    test_tags = re.compile(patterns["test_tags"])
    file_tags = re.compile(patterns["file_tags"])
    lines: list[str] = []
    tests: list[BatsTest] = []
    pending: set[str] = set()
    every: set[str] = set()
    for number, line in enumerate(text.splitlines(), 1):
        found = header.match(line)
        if found is not None:
            function = TEST_FUNCTION.format(len(tests))
            tags = frozenset(pending | every)
            tests.append(BatsTest(found["name"], number, tags, function))
            pending = set()
            lines.append(f"{function}() {{")
            continue
        if (tagged := file_tags.match(line)) is not None:
            every |= tag_set(tagged["tags"])
        elif (tagged := test_tags.match(line)) is not None:
            pending |= tag_set(tagged["tags"])
        elif line.strip() and not line.lstrip().startswith("#"):
            pending = set()
        lines.append(line)
    root = tree.tolerant_tree("\n".join(lines) + "\n", GRAMMAR)
    broken = root.find(kind="ERROR")
    if broken is not None:
        at = broken.range().start.line + 1
        raise tree.SourceError(f"shell source does not parse at line {at}", at)
    return Script(root, tuple(tests))


def commands(node: SgNode) -> Iterator[tuple[SgNode, str]]:
    for item in walk(node):
        if item.kind() == "command":
            name = item.field("name")
            if name is not None:
                yield item, name.text()


def statements(body: SgNode) -> list[SgNode]:
    return [
        item for item in body.children() if item.is_named() and item.kind() != COMMENT
    ]
