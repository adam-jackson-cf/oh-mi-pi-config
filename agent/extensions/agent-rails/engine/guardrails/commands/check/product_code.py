from __future__ import annotations

from typing import TYPE_CHECKING, Any

from guardrails.commands.check import placeholder_bodies, product_mocks
from guardrails.context.config.reader import checker_settings
from guardrails.context.config.suite_files import is_test_source
from guardrails.foundation import conventions
from guardrails.foundation.inventory import as_list, matches_any, name_matches

if TYPE_CHECKING:
    from ast_grep_py import SgNode


def excluded(path: str, config: dict[str, Any]) -> bool:
    exclude = as_list(checker_settings(config, "check").get("exclude"))
    return conventions.ignored_path(path) or matches_any(path, exclude)


def product_source(path: str, config: dict[str, Any]) -> bool:
    return not (excluded(path, config) or is_test_source(path, config))


def placeholder_scope(language: str, path: str, config: dict[str, Any]) -> bool:
    if conventions.placeholder_bodies(language)["exempt_paths"] == "test_source":
        return product_source(path, config)
    return not (
        excluded(path, config)
        or any(name_matches(path, item) for item in conventions.test_patterns(path))
    )


def placeholder_lines(
    language: str, root: SgNode, path: str, added: set[int], config: dict[str, Any]
) -> list[int]:
    if not placeholder_scope(language, path, config):
        return []
    return placeholder_bodies.lines(language, root, path, added)


def mock_sites(
    language: str, root: SgNode, path: str, added: set[int], config: dict[str, Any]
) -> list[product_mocks.Site]:
    if not product_source(path, config):
        return []
    return product_mocks.sites(language, root, added)
