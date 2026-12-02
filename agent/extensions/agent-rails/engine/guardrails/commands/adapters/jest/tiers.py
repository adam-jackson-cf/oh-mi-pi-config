from __future__ import annotations

import json
import re
import shlex
import subprocess
from pathlib import Path
from typing import Any

from guardrails.commands.adapters.contract import PROPAGATION, collect_timeout
from guardrails.commands.adapters.javascript.cases import collect
from guardrails.context.config.adapter_declarations import adapter_tiers
from guardrails.context.config.reader import checker_settings
from guardrails.foundation.child_env import repo_environment
from guardrails.foundation.findings import Finding
from guardrails.foundation.inventory import as_list
from guardrails.foundation.source import tree
from guardrails.host.process import run_text

NAME = "jest"
SETTINGS = "adapter_jest"
NAME_PATTERN_FLAGS = ("-t", "--testNamePattern")


def selector_arguments(selector: str) -> list[str]:
    return shlex.split(selector)


def name_pattern(arguments: list[str]) -> tuple[list[str], re.Pattern[str] | None]:
    kept: list[str] = []
    pattern = None
    index = 0
    while index < len(arguments):
        flag, equals, value = arguments[index].partition("=")
        if flag in NAME_PATTERN_FLAGS:
            if not equals:
                index += 1
                if index == len(arguments):
                    raise ValueError(f"{flag} needs a pattern")
                value = arguments[index]
            pattern = re.compile(value)
        else:
            kept.append(arguments[index])
        index += 1
    return kept, pattern


def command(repo: Path, config: dict[str, Any]) -> list[str]:
    configured = checker_settings(config, SETTINGS).get("command")
    if configured is not None:
        if (
            not isinstance(configured, list)
            or not configured
            or not all(isinstance(part, str) for part in configured)
        ):
            raise ValueError(
                f"checkers.{SETTINGS}.command must be a nonempty argv list"
            )
        return configured
    executable = repo / "node_modules/jest/bin/jest.js"
    if not executable.is_file():
        raise ValueError(
            "install the repository's locked Jest dependency or set "
            f"checkers.{SETTINGS}.command in .agentrails/config.json"
        )
    return ["node", str(executable)]


def listed_ids(repo: Path, files: object, pattern: re.Pattern[str] | None) -> list[str]:
    if not isinstance(files, list) or not all(isinstance(item, str) for item in files):
        raise ValueError("jest --listTests --json must print an array of paths")
    ids = []
    for item in files:
        relative = (repo / item).resolve().relative_to(repo.resolve()).as_posix()
        collected = collect(relative, tree.read(repo, relative))
        for case in collected.cases:
            name = case.selector.split("::", 1)[1]
            if pattern is None or pattern.search(name.replace(" > ", " ")):
                ids.append(case.selector)
    if len(ids) != len(set(ids)):
        raise ValueError("Jest files collected duplicate test IDs")
    return sorted(ids)


def collect_tier(
    repo: Path, config: dict[str, Any], tier: str, out: Path
) -> list[Finding]:
    spec = adapter_tiers(config, NAME).get(tier)
    try:
        if not isinstance(spec, dict) or not isinstance(spec.get("selector"), str):
            raise ValueError(
                f"the jest adapter needs a native Jest selector for tier {tier}"
            )
        arguments, pattern = name_pattern(selector_arguments(spec["selector"]))
        result = run_text(
            [
                *command(repo, config),
                "--listTests",
                "--json",
                *arguments,
                *as_list(spec.get("location")),
            ],
            cwd=repo,
            env=repo_environment(),
            timeout=collect_timeout(config, SETTINGS),
            check=False,
        )
        if result.returncode:
            tail = " ".join((result.stdout + result.stderr).split())[-600:]
            raise ValueError(f"jest --listTests exited {result.returncode}: {tail}")
        ids = listed_ids(repo, json.loads(result.stdout), pattern)
        if not ids:
            raise ValueError(
                "selector collected no tests; empty collection never passes"
            )
        out.mkdir(parents=True, exist_ok=True)
        (out / f"{tier}.txt").write_text(
            "\n".join([f"# tier {tier} selector {spec['selector']!r}", *ids]) + "\n",
            encoding="utf-8",
        )
    except (
        OSError,
        ValueError,
        TypeError,
        re.error,
        subprocess.TimeoutExpired,
    ) as error:
        return [
            Finding(
                PROPAGATION,
                f"tiers.{tier}",
                str(error),
                "fix the tier's selector or location in tests.adapters[].tiers, or the "
                "Jest installation, and collect again",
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
