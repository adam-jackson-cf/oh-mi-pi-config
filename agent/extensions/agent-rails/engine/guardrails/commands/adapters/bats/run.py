from __future__ import annotations

import math
import shutil
import tempfile
import time
import xml.etree.ElementTree as ElementTree
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from guardrails.checker.real_home import changed_entries, guarded_env, snapshot
from guardrails.commands.adapters.bats.syntax import vocabulary
from guardrails.commands.adapters.bats.tiers import (
    NAME,
    selector_arguments,
    tier_spec,
)
from guardrails.commands.adapters.contract import PROPAGATION, TIER_GUARDS
from guardrails.context.config.reader import checker_settings
from guardrails.foundation.findings import Finding
from guardrails.foundation.inventory import as_list
from guardrails.host.process import run_text
from guardrails.test_report.junit import (
    EXIT_CODE_PROPERTY,
    GUARDS_PROPERTY,
    RUNTIME_PROPERTY,
    TIER_PROPERTY,
    WALL_PROPERTY,
    Case,
    Dialect,
    ReportError,
    parse_text,
)

SETTINGS = "adapter_bats"
USER_DATA = "TEST.user-data-guard"
WATCH_SETTINGS = "guard_run"


def command(config: dict[str, Any]) -> list[str]:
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
    found = shutil.which(vocabulary()["runner"]["command"])
    if found is None:
        raise ValueError(
            f"bats is not on PATH; install the repository's Bats or set "
            f"checkers.{SETTINGS}.command in .agentrails/config.json"
        )
    return [found]


def run_timeout(config: dict[str, Any]) -> float:
    timeout = checker_settings(config, SETTINGS).get("run_timeout_s", 1800)
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not math.isfinite(timeout)
        or timeout <= 0
    ):
        raise ValueError(
            f"checkers.{SETTINGS}.run_timeout_s must be a positive finite number"
        )
    return float(timeout)


def case_file(classname: str, files: list[str]) -> str:
    matches = [
        path
        for path in files
        if path == classname
        or PurePosixPath(path).name == classname
        or PurePosixPath(path).stem == classname
    ]
    return matches[0] if len(matches) == 1 else classname


def native_cases(report: Path, files: list[str]) -> list[Case]:
    try:
        text = report.read_text(encoding="utf-8")
    except OSError as error:
        raise ReportError(f"bats wrote no JUnit report: {error}") from error
    parsed = parse_text(text, Dialect(name=NAME), report.as_posix())
    found = []
    for item in parsed.cases:
        classname, _, name = item.id.partition("::")
        file = case_file(classname, files)
        found.append(
            Case(f"{file}::{name}", file, item.duration_s, item.outcome, 0, item.reason)
        )
    return found


def write_report(out: Path, cases: list[Case], properties: dict[str, str]) -> None:
    root = ElementTree.Element(
        "testsuite",
        tests=str(len(cases)),
        failures=str(sum(case.outcome == "failed" for case in cases)),
        errors=str(sum(case.outcome == "error" for case in cases)),
    )
    holder = ElementTree.SubElement(root, "properties")
    for key, value in properties.items():
        ElementTree.SubElement(holder, "property", name=key, value=value)
    for case in cases:
        element = ElementTree.SubElement(
            root,
            "testcase",
            file=case.file,
            classname=case.file,
            name=case.id.partition("::")[2],
            time=f"{case.duration_s or 0:.3f}",
        )
        if case.outcome in {"failed", "error", "skipped"}:
            tag = "failure" if case.outcome == "failed" else case.outcome
            ElementTree.SubElement(element, tag, message=case.reason)
    out.parent.mkdir(parents=True, exist_ok=True)
    ElementTree.ElementTree(root).write(out, encoding="utf-8", xml_declaration=True)


@dataclass(frozen=True)
class Watch:
    home: Path
    paths: list[str]
    ignore: list[str]


@dataclass(frozen=True)
class GuardedRun:
    code: int
    wall: float
    changed: list[str]
    cases: list[Case]


def guarded_run(
    repo: Path, config: dict[str, Any], argv: list[str], watch: Watch, files: list[str]
) -> GuardedRun:
    runner = vocabulary()["runner"]
    with tempfile.TemporaryDirectory(prefix="guardrails-bats-run-") as folder:
        scratch = Path(folder).resolve()
        environment, _ = guarded_env(scratch)
        evidence = scratch / "evidence"
        evidence.mkdir()
        before = snapshot(watch.home, watch.paths, watch.ignore)
        started = time.monotonic()
        result = run_text(
            [*command(config), *runner["report_arguments"], str(evidence), *argv],
            cwd=repo,
            env=environment,
            timeout=run_timeout(config),
            check=False,
        )
        wall = time.monotonic() - started
        after = snapshot(watch.home, watch.paths, watch.ignore)
        cases = native_cases(evidence / runner["report_file"], files)
    return GuardedRun(result.returncode, wall, changed_entries(before, after), cases)


def run_tier(
    repo: Path,
    config: dict[str, Any],
    tier: str,
    out: Path,
    real_home: Path | None = None,
) -> list[Finding]:
    from guardrails.commands.adapters.bats.tiers import test_files

    spec = tier_spec(config, tier)
    watch_settings = checker_settings(config, WATCH_SETTINGS)
    watched = as_list(watch_settings.get("watch"))
    if not watched:
        return [
            Finding(
                USER_DATA,
                "checkers.guard_run.watch",
                "the bats adapter guards user data through checkers.guard_run.watch, "
                "which names no real-home paths",
                "list the user-data paths the product and its tools write, relative to home",
            )
        ]
    arguments = selector_arguments(spec["selector"])
    locations = as_list(spec.get("location"))
    files = test_files(repo, locations, bool({"-r", "--recursive"} & set(arguments)))
    watch = Watch(
        real_home or Path.home(), watched, as_list(watch_settings.get("ignore"))
    )
    run = guarded_run(repo, config, [*arguments, *locations], watch, files)
    cases = [
        *run.cases,
        *(
            Case(
                f"::guardrails::violation[{index}]",
                "",
                0.0,
                "error",
                0,
                f"{USER_DATA}: {item}",
            )
            for index, item in enumerate(run.changed)
        ),
    ]
    code = run.code or (1 if run.changed or not cases else 0)
    write_report(
        out,
        cases,
        {
            TIER_PROPERTY: tier,
            GUARDS_PROPERTY: ",".join(TIER_GUARDS[tier]),
            RUNTIME_PROPERTY: NAME,
            WALL_PROPERTY: f"{run.wall:.3f}",
            EXIT_CODE_PROPERTY: str(code),
        },
    )
    if code:
        return [
            Finding(
                PROPAGATION,
                out.as_posix(),
                f"bats exited {code}; the run report names the failing tests",
                "fix the failing tests or the user-data writes, then rerun the tier",
            )
        ]
    return []
