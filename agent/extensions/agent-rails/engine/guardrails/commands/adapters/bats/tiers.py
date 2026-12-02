from __future__ import annotations

import shlex
from pathlib import Path
from typing import Any

from guardrails.checker.affected import TierCommand, print_affected
from guardrails.commands.adapters.bats.cases import SUFFIXES, collect
from guardrails.commands.adapters.bats.syntax import parse, vocabulary
from guardrails.commands.adapters.contract import PROPAGATION
from guardrails.context.config.adapter_declarations import adapter_tiers
from guardrails.foundation.findings import Finding
from guardrails.foundation.inventory import as_list
from guardrails.foundation.source import tree

NAME = "bats"
RECURSIVE = frozenset({"-r", "--recursive"})


def selector_arguments(selector: str) -> list[str]:
    return shlex.split(selector)


def tier_spec(config: dict[str, Any], tier: str) -> dict[str, Any]:
    reason = vocabulary()["not_applicable"].get(tier)
    if reason is not None:
        raise ValueError(f"the bats adapter takes no tier {tier}: {reason}")
    spec = adapter_tiers(config, NAME).get(tier)
    if not isinstance(spec, dict) or not isinstance(spec.get("selector"), str):
        raise ValueError(f"the bats adapter needs a bats selector for tier {tier}")
    return spec


def tag_filters(arguments: list[str]) -> list[list[str]]:
    flag = vocabulary()["test"]["filter_flag"]
    filters = []
    for index, item in enumerate(arguments):
        name, equals, value = item.partition("=")
        if name != flag:
            continue
        if not equals:
            if index + 1 == len(arguments):
                raise ValueError(f"{flag} needs a tag list")
            value = arguments[index + 1]
        filters.append([part for part in value.split(",") if part])
    return filters


def selected(tags: frozenset[str], filters: list[list[str]]) -> bool:
    return not filters or any(
        all(
            (part[1:] not in tags) if part.startswith("!") else (part in tags)
            for part in group
        )
        for group in filters
    )


def test_files(repo: Path, locations: list[str], recursive: bool) -> list[str]:
    files: set[str] = set()
    for location in locations or ["."]:
        target = (repo / location).resolve()
        if target.is_file():
            found = [target]
        elif target.is_dir():
            found = list(target.rglob("*") if recursive else target.iterdir())
        else:
            raise ValueError(f"bats location {location!r} does not exist")
        files.update(
            item.relative_to(repo.resolve()).as_posix()
            for item in found
            if item.is_file() and item.name.endswith(SUFFIXES)
        )
    return sorted(files)


def tier_ids(repo: Path, config: dict[str, Any], tier: str) -> list[str]:
    spec = tier_spec(config, tier)
    arguments = selector_arguments(spec["selector"])
    filters = tag_filters(arguments)
    recursive = bool(RECURSIVE & set(arguments))
    ids: list[str] = []
    for path in test_files(repo, as_list(spec.get("location")), recursive):
        text = tree.read(repo, path)
        script = parse(text)
        names = {test.name for test in script.tests if selected(test.tags, filters)}
        ids.extend(
            case.selector
            for case in collect(path, text).cases
            if case.selector.split("::", 1)[1] in names
        )
    return sorted(ids)


def collect_tier(
    repo: Path, config: dict[str, Any], tier: str, out: Path
) -> list[Finding]:
    try:
        ids = tier_ids(repo, config, tier)
        if not ids:
            raise ValueError(
                "selector collected no tests; empty collection never passes"
            )
        selector = adapter_tiers(config, NAME)[tier]["selector"]
        out.mkdir(parents=True, exist_ok=True)
        (out / f"{tier}.txt").write_text(
            "\n".join([f"# tier {tier} selector {selector!r}", *ids]) + "\n",
            encoding="utf-8",
        )
    except (OSError, ValueError) as error:
        return [
            Finding(
                PROPAGATION,
                f"tiers.{tier}",
                str(error),
                "fix the tier's selector or location in tests.adapters[].tiers, or the "
                "Bats test files, and collect again",
            )
        ]
    return []


def list_tiers(
    repo: Path, config: dict[str, Any], tiers: list[str], out: Path
) -> list[Finding]:
    findings = []
    for tier in tiers or sorted(adapter_tiers(config, NAME)):
        findings.extend(collect_tier(repo, config, tier, out))
    return findings


def affected_arguments(
    repo: Path, config: dict[str, Any], base: str, head: str
) -> list[Finding]:
    def t2_arguments(selector: object, paths: list[str]) -> list[str]:
        return [*selector_arguments(str(selector)), *paths]

    return print_affected(
        repo, config, TierCommand(NAME, SUFFIXES, t2_arguments), base, head
    )
