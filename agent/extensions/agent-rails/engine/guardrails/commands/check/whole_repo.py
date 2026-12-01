from __future__ import annotations

import io
import tarfile
import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from guardrails.commands.check.integrity import commit_findings
from guardrails.context.changes import (
    DiffError,
    changed_files,
    range_finding,
    staged_range,
)
from guardrails.context.config import packs
from guardrails.context.config.reader import checker_settings, config_section
from guardrails.context.config.section_schema import ConfigValueError
from guardrails.context.config.validator import CHECK_STEPS, DEFAULT_STEPS
from guardrails.context.scope import git
from guardrails.foundation.findings import Finding, config_label
from guardrails.foundation.inventory import InventoryError, as_list, repo_paths
from guardrails.subcommand.dispatch import (
    config_finding,
    module_names,
    outside_exclusions,
    run_modules,
)

CHECKER = "check"
RULE = "CONFIG.complete"
FULL_SCAN = "--all"
# Rules whose finding can land on a file the change did not touch, such as a map whose link the change
# broke. Outside the diff they report only what the change introduced: findings new since the base.
CROSS_FILE_RULES = ("SURFACE.journeys", "SURFACE.feature-map", "FANOUT.")
CROSS_FILE_STEPS = ("surface-lint", "python-fanout")
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
DELETED = "D"
STAGED_DIFFS = {
    "guardrails.commands.diff.coverage_ratchet": "TEST.coverage-ratchet",
    "guardrails.commands.diff.golden_record": "TEST.golden-change-record",
    "guardrails.commands.diff.identity_artefacts": "TEST.identity-artefacts",
    "guardrails.commands.diff.growth": "TEST.growth.justified",
}
STEP_SETTINGS = {
    "python": (
        "python-quality",
        "python-fanout",
        "python-scalability",
        "python-subprocess-timeouts",
    ),
}


def settings_finding(message: str, fix: str) -> Finding:
    return Finding(RULE, config_label("checkers"), message, fix)


def selected_steps(
    declared: object, present: frozenset[str]
) -> tuple[list[str], list[Finding]]:
    if declared is None:
        return [step for step in DEFAULT_STEPS if packs.serves(step, present)], []
    steps = as_list(declared)
    unknown = [step for step in steps if step not in CHECK_STEPS]
    if not steps or unknown:
        message = (
            f"checkers.check.run names unknown steps {unknown}"
            if unknown
            else "checkers.check.run is empty"
        )
        return [], [settings_finding(message, f"choose steps from {list(CHECK_STEPS)}")]
    return list(dict.fromkeys(steps)), []


def owned_steps(config: dict[str, Any]) -> tuple[dict[str, list[str]], list[Finding]]:
    declared = checker_settings(config, CHECKER).get("repo")
    if declared is None:
        return {}, []
    ownable = [*CHECK_STEPS, "naming", "structure"]
    if not isinstance(declared, dict) or not declared:
        return {}, [
            settings_finding(
                "checkers.check.repo must map steps to repo checker files",
                'write {"<step>": ["<repo-relative checker path>", ...]}',
            )
        ]
    findings = [
        settings_finding(
            f"checkers.check.repo names {step!r}, which the repo cannot own",
            f"choose steps from {ownable}",
        )
        for step in declared
        if step not in ownable
    ]
    findings += [
        settings_finding(
            f"checkers.check.repo.{step} must list the repo checker files",
            "give a non-empty list of repo-relative checker paths",
        )
        for step, checkers in declared.items()
        if not isinstance(checkers, list)
        or not checkers
        or not all(isinstance(checker, str) and checker.strip() for checker in checkers)
    ]
    return (dict(declared), []) if not findings else ({}, findings)


def dead_settings(
    config: dict[str, Any], configured: list[str], owned: dict[str, list[str]]
) -> list[Finding]:
    findings = []
    for section, readers in STEP_SETTINGS.items():
        if section not in config_section(config, "checkers"):
            continue
        wanted = [step for step in readers if step in configured or step in owned]
        if wanted and all(step in owned for step in wanted):
            findings.append(
                settings_finding(
                    f"checkers.{section} configures only repo-owned steps {wanted}",
                    f"remove checkers.{section}; the repo's checkers carry those rules",
                )
            )
    return findings


def configured_steps(
    config: dict[str, Any], present: frozenset[str]
) -> tuple[list[str], list[Finding]]:
    declared = checker_settings(config, CHECKER).get("run")
    steps, findings = selected_steps(declared, present)
    owned, problems = owned_steps(config)
    findings += problems
    clash = sorted(set(as_list(declared)) & set(owned))
    if clash:
        findings.append(
            settings_finding(
                f"checkers.check.run lists repo-owned steps {clash}",
                "list a step in run or in repo, not both",
            )
        )
    findings += dead_settings(config, steps, owned)
    if findings:
        return [], findings
    return [step for step in steps if step not in owned], []


def missing_checkers(repo: Path, config: dict[str, Any]) -> list[Finding]:
    owned, _ = owned_steps(config)
    if not owned:
        return []
    try:
        listed = set(repo_paths(repo))
    except InventoryError as error:
        return [
            Finding(
                RULE, "guardrails check", str(error), "run check inside a git checkout"
            )
        ]
    return [
        settings_finding(
            f"checkers.check.repo.{step} names {checker}, which is not in the repository",
            "name the checker file the repo runs through commands.commit",
        )
        for step, checkers in owned.items()
        for checker in checkers
        if checker not in listed
    ]


def staged_diff_findings(repo: Path, config: dict[str, Any]) -> list[Finding]:
    try:
        diff = staged_range(repo)
    except DiffError as error:
        return [range_finding(rule, error) for rule in STAGED_DIFFS.values()]
    return run_modules(
        tuple(STAGED_DIFFS), repo, config, ["--base", diff.base, "--head", diff.head]
    )


def run_step(
    repo: Path, config: dict[str, Any], step: str, full_scan: bool
) -> list[Finding]:
    name, *argv = step.split()
    if name == "python-quality" and not full_scan:
        argv.extend(["--event", "staged"])
    try:
        modules = module_names(name, config)
    except ConfigValueError as error:
        return [config_finding(error)]
    return run_modules(modules, repo, config, argv)


def staged_paths(repo: Path) -> set[str]:
    return {
        change.path
        for change in changed_files(repo, staged_range(repo))
        if change.status != DELETED
    }


@contextmanager
def base_checkout(repo: Path, commit: str) -> Generator[Path, None, None]:
    """The base commit's files in a private repository, so its checkers list them with git."""
    with tempfile.TemporaryDirectory(prefix="omp-check-base-") as scratch:
        root = Path(scratch)
        archive = git(repo, "archive", "--format=tar", commit)
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(root, filter="data")
        git(root, "init", "-q")
        git(root, "add", "-A")
        yield root


def finding_key(finding: Finding) -> tuple[str, str, str]:
    return finding.rule_id, finding.path, finding.message


def base_findings(
    repo: Path, config: dict[str, Any], base: str, steps: list[str]
) -> set[tuple[str, str, str]]:
    if base == EMPTY_TREE:
        return set()
    with base_checkout(repo, base) as root:
        found = [
            finding
            for step in CROSS_FILE_STEPS
            if step in steps
            for finding in run_step(root, config, step, full_scan=False)
        ]
    return {finding_key(f) for f in outside_exclusions(found, config)}


def in_staged_diff(
    repo: Path, config: dict[str, Any], findings: list[Finding], steps: list[str]
) -> list[Finding]:
    """Findings on files the diff touches, findings on no repo file, and the cross-file findings
    the change introduced elsewhere."""
    try:
        diff = staged_range(repo)
        staged = staged_paths(repo)
        files = set(repo_paths(repo))
        elsewhere = [
            f
            for f in findings
            if f.path in files
            and f.path not in staged
            and f.rule_id.startswith(CROSS_FILE_RULES)
        ]
        existing = base_findings(repo, config, diff.base, steps) if elsewhere else set()
    except (DiffError, InventoryError, OSError, tarfile.TarError) as error:
        return [
            Finding(
                RULE, "guardrails check", str(error), "run check inside a git checkout"
            )
        ]
    introduced = [f for f in elsewhere if finding_key(f) not in existing]
    return [
        finding
        for finding in findings
        if finding.path not in files or finding.path in staged
    ] + introduced


def run(repo: Path, config: dict[str, Any], argv: list[str]) -> list[Finding]:
    if argv not in ([], [FULL_SCAN]):
        return [
            Finding(
                RULE,
                "guardrails check",
                f"check takes no paths and only {FULL_SCAN}, got {argv}",
                f"run it bare to judge the staged diff, or with {FULL_SCAN} when the "
                "owner asks for a full-repository scan; scope exclusions are config settings",
            )
        ]
    full_scan = argv == [FULL_SCAN]
    try:
        present = packs.repo_packs(repo, config)
    except InventoryError as error:
        return [
            Finding(
                RULE, "guardrails check", str(error), "run check inside a git checkout"
            )
        ]
    steps, findings = configured_steps(config, present)
    integrity_findings = commit_findings(repo, config) + staged_diff_findings(
        repo, config
    )
    if not findings:
        findings = missing_checkers(repo, config)
    for step in [] if findings else steps:
        findings.extend(run_step(repo, config, step, full_scan))
    findings = outside_exclusions(findings, config)
    if not full_scan:
        findings = in_staged_diff(repo, config, findings, steps)
    return integrity_findings + findings
