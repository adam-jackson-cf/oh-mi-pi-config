from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

from guardrails.commands.adapters.bats.syntax import COMMENT, parse, vocabulary, walk
from guardrails.foundation.source import tree

if TYPE_CHECKING:
    from ast_grep_py import SgNode

SUFFIXES = tuple(vocabulary()["suffixes"])


class CollectionError(ValueError):
    pass


@dataclass(frozen=True)
class Case:
    selector: str
    fingerprint: str


@dataclass(frozen=True)
class Collected:
    cases: tuple[Case, ...]
    behaviours: Mapping[str, str | None]


def fingerprint(body: SgNode) -> str:
    tokens = [
        node.text()
        for node in walk(body)
        if node.is_leaf() and node.kind() != COMMENT and node.text().strip()
    ]
    return json.dumps(tokens, separators=(",", ":"), ensure_ascii=False)


def collect(path: str, text: str) -> Collected:
    try:
        script = parse(text)
    except tree.SourceError as error:
        raise CollectionError(str(error)) from error
    cases: list[Case] = []
    behaviours: dict[str, str | None] = {}
    for test in script.tests:
        selector = f"{path}::{test.name}"
        if selector in behaviours:
            raise CollectionError(f"duplicate test name: {selector}")
        behaviours[selector] = test.name
        cases.append(Case(selector, fingerprint(script.body(test))))
    return Collected(tuple(cases), behaviours)
