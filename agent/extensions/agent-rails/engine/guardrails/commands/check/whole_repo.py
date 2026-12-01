from __future__ import annotations

import io
import re
import tarfile
import tempfile
from collections import Counter, defaultdict
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from guardrails.commands.check.integrity import commit_findings
from guardrails.context.changes import (
    Change,
    DiffError,
    changed_files,
    line_changes,
    range_finding,
    staged_range,
)
from guardrails.context.config.reader import checker_settings, config_section
from guardrails.context.config.section_schema import ConfigValueError
from guardrails.context.config.validator import CHECK_STEPS
from guardrails.foundation.findings import Finding, config_label
from guardrails.foundation.inventory import InventoryError, as_list, repo_paths
from guardrails.host.process import run_bytes
from guardrails.subcommand.dispatch import (
    config_finding,
    module_names,
    outside_exclusions,
    run_modules,
)

CHECKER = "check"
RULE = "CONFIG.complete"
OPT_IN_STEPS = ("python-subprocess-timeouts",)
DEFAULT_STEPS = tuple(step for step in CHECK_STEPS if step not in OPT_IN_STEPS)
STEPS = CHECK_STEPS
FULL_SCAN = "--all"
# Rules whose finding can land on a file the change did not touch, such as a map whose link the change
# broke. Outside the diff they report only what the change introduced: findings new since the base.
CROSS_FILE_RULES = ("SURFACE.journeys", "SURFACE.feature-map", "FANOUT.")
LINE = re.compile(r"\bline (\d+)\b")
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


def selected_steps(declared: object) -> tuple[list[str], list[Finding]]:
    if declared is None:
        return list(DEFAULT_STEPS), []
    steps = as_list(declared)
    unknown = [step for step in steps if step not in STEPS]
    if not steps or unknown:
        message = (
            f"checkers.check.run names unknown steps {unknown}"
            if unknown
            else "checkers.check.run is empty"
        )
        return [], [settings_finding(message, f"choose steps from {list(STEPS)}")]
    return list(dict.fromkeys(steps)), []


def owned_steps(config: dict[str, Any]) -> tuple[dict[str, list[str]], list[Finding]]:
    declared = checker_settings(config, CHECKER).get("repo")
    if declared is None:
        return {}, []
    ownable = [*STEPS, "naming", "structure"]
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


def configured_steps(config: dict[str, Any]) -> tuple[list[str], list[Finding]]:
    declared = checker_settings(config, CHECKER).get("run")
    steps, findings = selected_steps(declared)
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


def _git(repo: Path, *args: str) -> bytes:
    result = run_bytes(["git", "-C", str(repo), *args], check=False)
    if result.returncode:
        raise InventoryError(result.stderr.decode(errors="replace").strip())
    return result.stdout


@contextmanager
def base_checkout(repo: Path, commit: str) -> Generator[Path, None, None]:
    """The base commit's files in a private repository, so its checkers list them with git."""
    with tempfile.TemporaryDirectory(prefix="omp-check-base-") as scratch:
        root = Path(scratch)
        archive = _git(repo, "archive", "--format=tar", commit)
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(root, filter="data")
        _git(root, "init", "-q")
        _git(root, "add", "-A")
        yield root


Key = tuple[str, str, str]


def finding_key(finding: Finding, path: str) -> Key:
    return finding.rule_id, path, LINE.sub("line", finding.message)


def finding_line(finding: Finding) -> int | None:
    found = LINE.search(finding.message)
    return int(found[1]) if found else None


def base_findings(
    repo: Path, config: dict[str, Any], base: str, steps: list[str]
) -> Counter[Key]:
    if base == EMPTY_TREE:
        return Counter()
    with base_checkout(repo, base) as root:
        found = [
            finding
            for step in steps
            for finding in run_step(root, config, step, full_scan=False)
        ]
    return Counter(finding_key(f, f.path) for f in outside_exclusions(found, config))


def introduced(
    judged: list[Finding],
    existing: Counter[Key],
    staged: dict[str, Change],
    written: dict[str, set[int]],
) -> list[Finding]:
    groups: dict[Key, list[int]] = defaultdict(list)
    for index, finding in enumerate(judged):
        change = staged.get(finding.path)
        origin = (change.old_path or change.path) if change else finding.path
        groups[finding_key(finding, origin)].append(index)
    kept: set[int] = set()
    for key, members in groups.items():
        fresh = [
            index
            for index in members
            if finding_line(judged[index]) in written.get(judged[index].path, set())
        ]
        rest = [index for index in members if index not in fresh]
        spare = max(0, len(members) - existing[key] - len(fresh))
        kept.update(fresh + rest[:spare])
    return [finding for index, finding in enumerate(judged) if index in kept]


def in_staged_diff(
    repo: Path, config: dict[str, Any], findings: list[Finding], steps: list[str]
) -> list[Finding]:
    """Findings on no repo file, and the findings the change introduced: on the files it
    touches, those new since the base or on lines it wrote; elsewhere, the cross-file findings
    new since the base."""
    try:
        diff = staged_range(repo)
        staged = {
            change.path: change
            for change in changed_files(repo, diff)
            if change.status != DELETED
        }
        files = set(repo_paths(repo))
        judged = [
            f
            for f in findings
            if f.path in files
            and (f.path in staged or f.rule_id.startswith(CROSS_FILE_RULES))
        ]
        existing = (
            base_findings(repo, config, diff.base, steps) if judged else Counter()
        )
        written = {
            path: {
                number
                for number, _ in line_changes(repo, diff, *staged[path].paths).added
            }
            for path in {f.path for f in judged if f.path in staged}
        }
    except (DiffError, InventoryError, OSError, tarfile.TarError) as error:
        return [
            Finding(
                RULE, "guardrails check", str(error), "run check inside a git checkout"
            )
        ]
    return [f for f in findings if f.path not in files] + introduced(
        judged, existing, staged, written
    )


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
    steps, findings = configured_steps(config)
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
