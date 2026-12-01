from __future__ import annotations

from typing import TYPE_CHECKING, Any

from guardrails.commands.check import placeholder_bodies, product_mocks
from guardrails.context.config.reader import checker_settings
from guardrails.context.config.suite_files import is_test_source
from guardrails.foundation import conventions
from guardrails.foundation.inventory import as_list, matches_any

if TYPE_CHECKING:
    from ast_grep_py import SgNode


def product_source(path: str, config: dict[str, Any]) -> bool:
    excluded = as_list(checker_settings(config, "check").get("exclude"))
    return not (is_test_source(path, config) or matches_any(path, excluded))


def shell_root(path: str, text: str) -> SgNode | None:
    first_line = text.split("\n", 1)[0]
    if conventions.source_pack(path, first_line) != "shell":
        return None
    return placeholder_bodies.shell_tree(text)


def placeholder_lines(
    language: str, root: SgNode, path: str, added: set[int], config: dict[str, Any]
) -> list[int]:
    if not product_source(path, config):
        return []
    return placeholder_bodies.lines(language, root, path, added)


def mock_sites(
    language: str, root: SgNode, path: str, added: set[int], config: dict[str, Any]
) -> list[product_mocks.Site]:
    if not product_source(path, config):
        return []
    return product_mocks.sites(language, root, added)
