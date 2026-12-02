from __future__ import annotations

import copy
import dataclasses
import os
from pathlib import Path
from typing import Any

from guardrails.commands.adapters import conformance
from guardrails.commands.adapters.bats.syntax import vocabulary
from guardrails.foundation.findings import Finding
from guardrails.host.process import run_bytes

FIXTURES = Path(__file__).with_name("fixtures")
TEST_FILE = "tests/case.bats"
PRODUCTION_FILE = "shop/settings.sh"
COMPANIONS = {"test": "tests/companion.bats", "neighbour": "shop/neighbour.sh"}
COLLECTED_IDS = {"tests/test_case.py::test_fast_total": f"{TEST_FILE}::test_fast_total"}
STATIC_COLLECTION = "collection"
INSTALL_REMEDY = (
    "install the repository's Bats (bats-core 1.8 or later), then run conformance again"
)
BASE_CONFIG: dict[str, Any] = {
    "tests": {
        "adapters": [
            {
                "name": "bats",
                "tiers": {
                    "t2": {"selector": "--filter-tags boundary", "location": "tests"}
                },
            }
        ],
        "public_entry_points": {"shop": ["shop/core.sh:public_api"]},
        "layout": {"test_file_patterns": ["*.bats"]},
    },
    "houseStyle": {"version": 1},
    "checkers": {"guard_run": {"watch": ["."]}},
    "exceptions": [],
}


def fixture_source(case_id: str) -> str:
    return (FIXTURES / f"{case_id}.sh.txt").read_text(encoding="utf-8")


def build_project(root: Path, case: dict[str, Any]) -> conformance.Project:
    project = root / "project"
    (project / "shop").mkdir(parents=True)
    (project / "tests").mkdir()
    if case["evidence"] in conformance.RUNTIME_EVIDENCE:
        run_bytes(["git", "init", "-q", str(project)], check=True, timeout=30)
    (project / "shop/core.sh").write_text(
        fixture_source("owned-package"), encoding="utf-8"
    )
    production = case["id"].startswith("production-")
    placed = PRODUCTION_FILE if production else TEST_FILE
    (project / placed).write_text(
        fixture_source(conformance.fixture_case(case["id"])), encoding="utf-8"
    )
    conformance.place_companions(project, case, COMPANIONS, fixture_source)
    if case["evidence"] in conformance.RUNTIME_EVIDENCE:
        run_bytes(["git", "-C", str(project), "add", "."], check=True, timeout=30)
    config = copy.deepcopy(BASE_CONFIG)
    config["exceptions"] = conformance.case_exceptions(case, placed)
    return conformance.Project(root, placed, config)


def check_source(
    project: conformance.Project, case: dict[str, Any]
) -> conformance.Verdict:
    from guardrails.commands.adapters.bats.lint import lint

    reported = lint(
        project.path,
        project.config,
        [project.placed],
        inventory=conformance.fixture_paths(project.path),
    )
    return conformance.source_verdict(case, reported)


def check_static_cases(
    project: conformance.Project, case: dict[str, Any]
) -> conformance.Verdict:
    from guardrails.commands.adapters.bats.cases import collect

    text = (project.path / project.placed).read_text(encoding="utf-8")
    return conformance.static_verdict(case, collect(project.placed, text))


def check_run(
    project: conformance.Project, case: dict[str, Any], command: list[str]
) -> conformance.Verdict:
    from guardrails.commands.adapters.bats.dialect import DIALECT, guard_evidence
    from guardrails.commands.adapters.bats.run import run_tier
    from guardrails.test_report.junit import ReportError, parse_report

    home = project.root / "live-home"
    home.mkdir()
    os.environ["GUARDRAILS_CONFORMANCE_LIVE_HOME"] = str(home)
    project.config["checkers"]["adapter_bats"] = {"command": command}
    project.config["tests"]["adapters"][0]["tiers"]["t2"]["selector"] = ""
    report = project.root / "report.xml"
    try:
        reported = run_tier(project.path, project.config, "t2", report, home)
        parsed = parse_report(report, DIALECT)
    except (ReportError, ValueError, OSError) as error:
        return False, str(error)
    finally:
        os.environ.pop("GUARDRAILS_CONFORMANCE_LIVE_HOME", None)
    detail = f"findings {[item.message for item in reported]}; cases {[(item.outcome, item.reason) for item in parsed.cases]}"
    if guard_evidence(report, "t2"):
        return False, f"guard evidence missing; {detail}"
    expected = case["expect"]
    if expected == "finding":
        return conformance.flagged(parsed.cases, case["rule"]) and bool(
            reported
        ), detail
    if expected == "clean":
        return bool(parsed.cases) and not reported, detail
    return conformance.matches_record(parsed.cases, expected), detail


def check_collection(
    project: conformance.Project, case: dict[str, Any]
) -> conformance.Verdict:
    from guardrails.commands.adapters.bats.tiers import list_tiers, tier_ids

    reported = list_tiers(project.path, project.config, ["t2"], project.root / "lists")
    ids = None if reported else tier_ids(project.path, project.config, "t2")
    expected = [
        COLLECTED_IDS[item]
        for item in ([] if case["expect"] == "finding" else case["expect"]["ids"])
    ]
    return conformance.collection_verdict(case, reported, ids, expected)


def harness(config: dict[str, Any]) -> conformance.Harness:
    from guardrails.commands.adapters.bats.run import command as bats_command

    try:
        command = bats_command(config)
        missing = None
    except ValueError as error:
        command = []
        missing = conformance.Prerequisite(str(error), INSTALL_REMEDY)
    return conformance.Harness(
        label="the bats adapter",
        prefix="guardrails-bats-conformance-",
        build=build_project,
        checks={
            "source": check_source,
            "static-cases": check_static_cases,
            "run-report": lambda project, case: check_run(project, case, command),
            "collection": check_collection,
        },
        missing=missing,
    )


def not_expressible(case: dict[str, Any]) -> conformance.CaseResult:
    reason = vocabulary()["not_expressible"][case["id"]]
    return conformance.CaseResult(
        case["id"], case["rule"], True, f"not expressible in Bats: {reason}"
    )


def run_case(
    chosen: conformance.Harness, case: dict[str, Any]
) -> conformance.CaseResult:
    if case["id"] in vocabulary()["not_expressible"]:
        return not_expressible(case)
    if case["evidence"] == STATIC_COLLECTION:
        return conformance.run_case(dataclasses.replace(chosen, missing=None), case)
    return conformance.run_case(chosen, case)


def run_conformance(
    case_ids: list[str], *, config: dict[str, Any]
) -> list[conformance.CaseResult]:
    chosen = harness(config)
    return [run_case(chosen, case) for case in conformance.select_cases(case_ids)]


def run_cases(case_ids: list[str], *, config: dict[str, Any]) -> list[Finding]:
    chosen = harness(config)
    results = run_conformance(case_ids, config=config)
    unblocked = dataclasses.replace(chosen, missing=None)
    collection = {
        case["id"]
        for case in conformance.load_cases()
        if case["evidence"] == STATIC_COLLECTION
    }
    return [
        *conformance.findings(chosen, results),
        *(
            conformance.findings(unblocked, [result])[0]
            for result in results
            if chosen.missing is not None
            and result.case_id in collection
            and not result.passed
        ),
    ]
