from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from guardrails.checker.coverage import (
    RATCHET_RULE,
    Floor,
    PackCoverage,
    harness_packs,
    pack_coverage,
    proofs_floor,
    proofs_packs,
    revision_reader,
)
from guardrails.context.changes import (
    Change,
    DiffError,
    DiffRange,
    changed_files,
    line_changes,
    parse_range,
    range_finding,
)
from guardrails.context.config import packs
from guardrails.context.config.house_style import apply_exceptions
from guardrails.context.config.reader import checker_settings
from guardrails.foundation import conventions
from guardrails.foundation.findings import Finding
from guardrails.foundation.inventory import InventoryError, as_list, matches_any

RULE = RATCHET_RULE
EXCEPTION_FIX = (
    "or have the owner approve an exception for TEST.coverage-ratchet on this path "
    "with check '{check}'"
)
DELETED = "D"


def fix(action: str, check: str) -> str:
    return f"{action}, {EXCEPTION_FIX.format(check=check)}"


def lowest(floors: list[Floor]) -> Floor | None:
    readable = [floor for floor in floors if floor.value is not None]
    return min(readable, key=lambda floor: floor.value or 0.0, default=None)


def floor_findings(base: list[Floor], head: list[Floor]) -> list[Finding]:
    before = lowest(base)
    if before is None or before.value is None:
        return []
    after = lowest(head)
    if after is None or after.value is None:
        subject = head[0] if head else before
        problem = (
            f"coverage floor {subject.setting} in {subject.file} is not statically readable"
            if head
            else f"coverage floor {before.setting} ({before.value:g}) was removed"
        )
        action = f"restore a literal floor of {before.value:g} or higher"
        return [Finding(RULE, subject.file, problem, fix(action, "floor"), "floor")]
    if after.value >= before.value:
        return []
    return [
        Finding(
            RULE,
            after.file,
            f"coverage floor {after.setting} lowered from {before.value:g} to {after.value:g}",
            fix(f"restore a floor of {before.value:g} or higher", "floor"),
            "floor",
        )
    ]


def show(values: tuple[str, ...]) -> str:
    return ", ".join(values) or "nothing"


def exclusion_findings(base: PackCoverage, head: PackCoverage) -> list[Finding]:
    found: list[Finding] = []
    for key in sorted(base.settings.keys() | head.settings.keys()):
        old, new = base.settings.get(key, ()), head.settings.get(key, ())
        if old == new:
            continue
        found.append(
            Finding(
                RULE,
                key[0],
                f"coverage exclusion {key[1]} changed from {show(old)} to {show(new)}",
                fix("restore the exclusion setting from the base commit", "exclusion"),
                "exclusion",
            )
        )
    return found


def marker_matches(pack: str, marker: str, line: str) -> bool:
    if conventions.coverage(pack).get("marker_syntax") != "regex":
        return marker in line
    try:
        return re.search(marker, line) is not None
    except re.error:
        return marker in line


def pragma_findings(
    repo: Path, diff: DiffRange, change: Change, pack: str, markers: list[str]
) -> list[Finding]:
    pragmas = [re.compile(pattern) for pattern in conventions.coverage(pack)["pragmas"]]
    changes = line_changes(repo, diff, *change.paths)
    moved = {text.strip() for _, text in changes.removed}
    return [
        Finding(
            RULE,
            change.path,
            f"line {number} adds a coverage pragma: {text.strip()}",
            fix(
                "remove the pragma and cover the code with outcome or property cases",
                "pragma",
            ),
            "pragma",
        )
        for number, text in changes.added
        if text.strip() not in moved
        and (
            any(pragma.search(text) for pragma in pragmas)
            or any(marker_matches(pack, marker, text) for marker in markers)
        )
    ]


def problem_findings(coverage: PackCoverage) -> list[Finding]:
    return [
        Finding(
            RULE,
            path,
            f"coverage config {problem}",
            f"fix {path} so its coverage settings are literal values the tool reads",
        )
        for path, problem in coverage.problems
    ]


def pack_findings(
    repo: Path,
    config: dict[str, Any],
    diff: DiffRange,
    pack: str,
    proofs: frozenset[str],
) -> list[Finding]:
    readers = [revision_reader(repo, diff.base), revision_reader(repo, diff.head)]
    base, head = (
        pack_coverage(repo, config, pack, revision, read)
        for revision, read in zip((diff.base, diff.head), readers, strict=True)
    )
    floors = []
    for coverage, read in zip((base, head), readers, strict=True):
        found = list(coverage.floors)
        if pack in proofs:
            declared, problems = proofs_floor(read)
            found += [declared] if declared is not None else []
            coverage.problems.extend(problems)
        floors.append(found)
    findings = problem_findings(head)
    findings += floor_findings(floors[0], floors[1])
    findings += exclusion_findings(base, head)
    excluded = as_list(checker_settings(config, "check").get("exclude"))
    changes = changed_files(repo, diff)
    pack_of = packs.path_packs(repo, [change.path for change in changes])
    for change in changes:
        if (
            change.status == DELETED
            or conventions.ignored_path(change.path)
            or matches_any(change.path, excluded)
            or pack_of[change.path] != pack
        ):
            continue
        findings += pragma_findings(repo, diff, change, pack, base.markers)
    return findings


def run(repo: Path, config: dict[str, Any], argv: list[str]) -> list[Finding]:
    try:
        diff = parse_range(argv)
        judged = harness_packs(repo, config, RULE)
        proofs = proofs_packs(repo, config)
        found = [
            finding
            for pack in judged
            for finding in pack_findings(repo, config, diff, pack, proofs)
        ]
    except DiffError as error:
        return [range_finding(RULE, error)]
    except InventoryError as error:
        return [Finding(RULE, ".", str(error), "run the check inside a git checkout")]
    unique = list(dict.fromkeys(found))
    return apply_exceptions(unique, config)
