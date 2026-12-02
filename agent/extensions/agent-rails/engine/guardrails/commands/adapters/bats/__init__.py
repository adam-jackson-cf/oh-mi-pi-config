from __future__ import annotations

import argparse
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from guardrails.commands.adapters.contract import (
    TIER_GUARDS,
    output_finding,
)
from guardrails.foundation.findings import Finding
from guardrails.subcommand.dispatch import SUBCOMMANDS

NAME = "bats"
WRITING_ACTIONS = frozenset({"tiers", "run"})


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(
        prog="guardrails adapter bats", description=SUBCOMMANDS["adapter"].summary
    )
    actions = root.add_subparsers(dest="action")
    lint = actions.add_parser("lint")
    lint.add_argument("paths", nargs="*")
    tiers = actions.add_parser("tiers")
    tiers.add_argument("--out", type=Path, required=True)
    tiers.add_argument(
        "--tier", choices=sorted(TIER_GUARDS), action="append", default=[]
    )
    run = actions.add_parser("run")
    run.add_argument("--tier", choices=sorted(TIER_GUARDS), required=True)
    run.add_argument("--out", type=Path, required=True)
    evidence = actions.add_parser("guard-evidence")
    evidence.add_argument("report", type=Path)
    evidence.add_argument("--tier", choices=sorted(TIER_GUARDS), required=True)
    affected = actions.add_parser("affected")
    affected.add_argument("--base", required=True)
    affected.add_argument("--head", default="HEAD")
    conformance = actions.add_parser("conformance")
    conformance.add_argument("--case", action="append", default=[])
    return root


def lint_action(
    repo: Path, config: dict[str, Any], options: argparse.Namespace
) -> list[Finding]:
    from guardrails.commands.adapters.bats.lint import lint

    return lint(repo, config, options.paths)


def tiers_action(
    repo: Path, config: dict[str, Any], options: argparse.Namespace
) -> list[Finding]:
    from guardrails.commands.adapters.bats.tiers import list_tiers

    return list_tiers(repo, config, options.tier, options.out)


def run_action(
    repo: Path, config: dict[str, Any], options: argparse.Namespace
) -> list[Finding]:
    from guardrails.commands.adapters.bats.run import run_tier
    from guardrails.commands.adapters.contract import report_finding

    try:
        return run_tier(repo, config, options.tier, options.out)
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        return [report_finding(options.out, error, "fix the tier, then rerun it")]


def evidence_action(
    repo: Path, config: dict[str, Any], options: argparse.Namespace
) -> list[Finding]:
    from guardrails.commands.adapters.bats.dialect import guard_evidence

    return guard_evidence(options.report, options.tier)


def affected_action(
    repo: Path, config: dict[str, Any], options: argparse.Namespace
) -> list[Finding]:
    from guardrails.commands.adapters.bats.tiers import affected_arguments

    return affected_arguments(repo, config, options.base, options.head)


def conformance_action(
    repo: Path, config: dict[str, Any], options: argparse.Namespace
) -> list[Finding]:
    from guardrails.commands.adapters.bats.conformance import run_cases

    return run_cases(options.case, config=config)


Action = Callable[[Path, dict[str, Any], argparse.Namespace], list[Finding]]
ACTIONS: dict[str, Action] = {
    "lint": lint_action,
    "tiers": tiers_action,
    "run": run_action,
    "guard-evidence": evidence_action,
    "affected": affected_action,
}


def run(repo: Path, config: dict[str, Any], argv: list[str]) -> list[Finding]:
    options = parser().parse_args(argv or ["lint"])
    if options.action in WRITING_ACTIONS:
        problem = output_finding(repo, options.out)
        if problem:
            return [problem]
    return ACTIONS.get(options.action, conformance_action)(repo, config, options)
