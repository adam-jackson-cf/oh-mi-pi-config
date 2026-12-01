from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from guardrails.checker.coverage import (
    FLOOR_RULE,
    PROOFS_FILE,
    Floor,
    PackCoverage,
    harness_packs,
    minimum_floor,
    number,
    pack_coverage,
    proofs_floor,
    proofs_packs,
    revision_reader,
)
from guardrails.context.changes import DiffError
from guardrails.context.config.house_style import apply_exceptions
from guardrails.foundation import conventions
from guardrails.foundation.findings import Finding
from guardrails.foundation.inventory import InventoryError

RULE = FLOOR_RULE
SUBCOMMAND = "coverage-floor"
REVISION = "HEAD"
REPORT_KINDS = {".xml": "cobertura", ".json": "bashcov"}
PROFILE_KIND = "go-coverprofile"


class ReportError(ValueError):
    pass


def options(argv: list[str]) -> list[Path]:
    parser = argparse.ArgumentParser(prog=f"guardrails {SUBCOMMAND}", add_help=False)
    parser.add_argument("--report", action="append", type=Path, default=[])
    known, extra = parser.parse_known_args(argv)
    if extra:
        raise ValueError(f"unexpected arguments {extra}")
    reports: list[Path] = known.report
    return reports


def report_kind(path: Path) -> str:
    return REPORT_KINDS.get(path.suffix, PROFILE_KIND)


def profile_percent(text: str) -> float:
    lines = text.splitlines()
    if not lines or not lines[0].startswith("mode:"):
        raise ReportError("its first line is not a go test -coverprofile mode line")
    blocks: dict[str, tuple[int, bool]] = {}
    for line in filter(None, lines[1:]):
        fields = line.split()
        if len(fields) != 3 or not fields[1].isdigit() or not fields[2].isdigit():
            raise ReportError(f"malformed profile block {line!r}")
        covered = blocks.get(fields[0], (0, False))[1] or int(fields[2]) > 0
        blocks[fields[0]] = (int(fields[1]), covered)
    total = sum(statements for statements, _ in blocks.values())
    if total == 0:
        raise ReportError("it holds no statements")
    return 100 * sum(s for s, covered in blocks.values() if covered) / total


def measured_percent(path: Path) -> float:
    kind = report_kind(path)
    try:
        if kind == "cobertura":
            rate = number(ElementTree.parse(path).getroot().get("line-rate"))
            value = None if rate is None else rate * 100
        elif kind == "bashcov":
            value = number(
                json.loads(path.read_text(encoding="utf-8"))["result"]["line"]
            )
        else:
            value = profile_percent(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, KeyError, TypeError, ElementTree.ParseError) as error:
        raise ReportError(str(error)) from error
    if value is None or not math.isfinite(value):
        raise ReportError("it states no line coverage")
    return value


def report_findings(
    repo: Path, pack: str, floor: float, reports: list[Path]
) -> list[Finding]:
    kinds = conventions.coverage(pack)["reports"]
    wanted = [report for report in reports if report_kind(report) in kinds]
    if not wanted:
        return [
            Finding(
                RULE,
                PROOFS_FILE,
                f"the {pack} [coverage] floor has no coverage report to measure",
                f"pass the CI run's {' or '.join(kinds)} report with --report",
            )
        ]
    found = []
    for report in wanted:
        label = report.as_posix()
        try:
            measured = measured_percent(
                report if report.is_absolute() else repo / report
            )
        except ReportError as error:
            found.append(
                Finding(
                    RULE,
                    label,
                    f"coverage report cannot be read: {error}",
                    "run the full T1 and T2 suite with coverage so it writes this report",
                )
            )
            continue
        if round(measured, 9) < floor:
            found.append(
                Finding(
                    RULE,
                    label,
                    f"measured line coverage {measured:.2f}% is below the floor {floor:g}%",
                    "add outcome or property cases until owned-code coverage meets the floor",
                )
            )
    return found


def settings_text(pack: str) -> str:
    facts = conventions.coverage(pack)
    homes = [
        f"{entry['files'][0]} {'.'.join(entry['floor'])}" for entry in facts["configs"]
    ]
    if facts["floor_in_proofs"]:
        homes.append(f"{PROOFS_FILE} [coverage] floor")
    return " or ".join(homes)


def home_findings(
    repo: Path, pack: str, homes: list[Floor], reports: list[Path]
) -> list[Finding]:
    minimum = minimum_floor()
    if not homes:
        facts = conventions.coverage(pack)
        path = facts["configs"][0]["files"][0] if facts["configs"] else PROOFS_FILE
        return [
            Finding(
                RULE,
                path,
                f"no {pack} coverage floor is set",
                f"set {settings_text(pack)} to {minimum:g} or more",
            )
        ]
    if len(homes) > 1:
        return [
            Finding(
                RULE,
                home.file,
                f"the {pack} coverage floor is set in more than one place ({home.setting})",
                "keep the floor in one home: the coverage tool's own setting, else "
                f"{PROOFS_FILE} [coverage] floor",
            )
            for home in homes
        ]
    home = homes[0]
    value = home.value
    if value is None:
        return [
            Finding(
                RULE,
                home.file,
                f"coverage floor {home.setting} is not statically readable",
                f"set {home.setting} to a number literal of at least {minimum:g}",
            )
        ]
    found: list[Finding] = []
    if value < minimum:
        found += minimum_findings(home, value, minimum)
    if home.file == PROOFS_FILE:
        found += report_findings(repo, pack, value, reports)
    return found


def minimum_findings(home: Floor, value: float, minimum: float) -> list[Finding]:
    return [
        Finding(
            RULE,
            home.file,
            f"coverage floor {home.setting} is {value:g}, below the minimum {minimum:g}",
            f"raise the floor to {minimum:g}, or have the owner approve an exception for "
            f"{RULE} on {home.file} with check 'minimum'",
            "minimum",
        )
    ]


def pack_findings(
    repo: Path,
    coverage: PackCoverage,
    declared: Floor | None,
    proofs: frozenset[str],
    reports: list[Path],
) -> list[Finding]:
    pack = coverage.pack
    found = [
        Finding(
            RULE, path, f"coverage config {problem}", f"fix {path} so the tool reads it"
        )
        for path, problem in coverage.problems
    ]
    homes = list(coverage.floors)
    if declared is not None and pack in proofs:
        homes.append(declared)
    elif declared is not None and not proofs:
        found.append(
            Finding(
                RULE,
                PROOFS_FILE,
                f"{PROOFS_FILE} [coverage] floor is set, but the {pack} coverage tools "
                "never read it",
                f"move the floor to {settings_text(pack)} and remove it from {PROOFS_FILE}",
            )
        )
    return found + home_findings(repo, pack, homes, reports)


def run(repo: Path, config: dict[str, Any], argv: list[str]) -> list[Finding]:
    try:
        reports = options(argv)
    except ValueError as error:
        return [Finding(RULE, SUBCOMMAND, f"usage: {error}", "pass only --report FILE")]
    try:
        read = revision_reader(repo, REVISION)
        proofs = proofs_packs(repo, config)
        declared, problems = proofs_floor(read)
        found = [
            Finding(RULE, path, problem, f"fix the TOML syntax in {path}")
            for path, problem in problems
        ]
        for pack in harness_packs(repo, config, RULE):
            coverage = pack_coverage(repo, config, pack, REVISION, read)
            found += pack_findings(repo, coverage, declared, proofs, reports)
    except (DiffError, InventoryError) as error:
        return [Finding(RULE, SUBCOMMAND, str(error), "run it inside a git checkout")]
    waivable = [finding for finding in found if finding.check == "minimum"]
    kept = apply_exceptions(waivable, config)
    return [f for f in dict.fromkeys(found) if f.check != "minimum" or f in kept]
