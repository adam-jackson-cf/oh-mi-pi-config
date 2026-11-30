#!/usr/bin/env python3
"""Create, check and finish a setup run's state in the target's excluded .proofs/ folder.

Usage:
  python3 run_state.py init --repo <target>
  python3 run_state.py check --repo <target>
  python3 run_state.py finish --repo <target>
  python3 run_state.py --self-test

init: creates .proofs/ with its agent guard (AGENTS.md, plus a CLAUDE.md symlink when the target's root CLAUDE.md is a
symlink), appends /.proofs/ to the Git info/exclude file when absent, and writes state.json {"schema": 1} unless one
exists; prints {"state": <path>, "resumed": <bool>}.
check: fails on an unknown top-level key, a schema other than 1, a placeholder value (TBD, TODO, n/a, <...>), two
decisions with one subject, or a decision without subject, status (pending, approved or blocked), detail and date
(YYYY-MM-DD), or a unit without control, status (planned, landed or held) and open_work (a whole number).
finish: runs check, also fails on any pending decision, then deletes inventory, dry_run and proposal and prints
{"status": "complete" | "incomplete", "kept": [...], "blocked_rules": [...], "blocked_other": [...], "unlanded": [...],
"open_work": [...]}: blocked_rules lists the blocked decisions whose subject is a rule ID of the skill's catalogue
(assets/guardrail-rules.json), blocked_other every other blocked decision; incomplete when any decision is blocked, any
unit is not landed or any unit has open work.
Exit 0: done. Exit 1: every problem printed as 'run-state FAIL: <problem>'. Exit 2: not a Git work tree, no state.json
(check, finish) or unreadable JSON. Python 3.11+, standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

GUARD = """# Setup run state

This folder holds working state for the setup-repo-proofs skill. Do not read or act on its contents unless you are running
that skill or the user asks you to. Another skill may read `state.json` only to tell whether a setup is still running
(a `pending` decision, or an `inventory`, `dry_run` or `proposal` key). It records past setup decisions, not current repository rules; the enforced rules are in
`proofs.toml` and the native tool, hook and CI configuration.
"""
KEYS = {"schema", "target", "scope", "modes", "inventory", "map", "dry_run", "proposal", "decisions", "units"}
TEMPORARY = ("inventory", "dry_run", "proposal")
STATUSES = {"pending", "approved", "blocked"}
UNIT_STATUSES = {"planned", "landed", "held"}
PLACEHOLDER = re.compile(r"^(?:tbd|todo|n/a|<.*>)$", re.IGNORECASE)
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
CATALOGUE = Path(__file__).resolve().parents[1] / "assets" / "guardrail-rules.json"


class StateError(Exception):
    pass


def child_environment() -> dict[str, str]:
    return {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=60, check=False, env=child_environment()
    )
    if result.returncode != 0:
        raise StateError(f"not a Git work tree: {repo}")
    return result.stdout.strip()


def root(repo: Path) -> Path:
    return Path(git(repo, "rev-parse", "--show-toplevel"))


def init(repo: Path) -> dict[str, Any]:
    top = root(repo)
    exclude = Path(git(top, "rev-parse", "--path-format=absolute", "--git-path", "info/exclude"))
    lines = exclude.read_text(encoding="utf-8").splitlines() if exclude.is_file() else []
    if "/.proofs/" not in (line.strip() for line in lines):
        exclude.parent.mkdir(parents=True, exist_ok=True)
        exclude.write_text("".join(f"{line}\n" for line in [*lines, "/.proofs/"]), encoding="utf-8")
    folder = top / ".proofs"
    folder.mkdir(exist_ok=True)
    (folder / "AGENTS.md").write_text(GUARD, encoding="utf-8")
    if (top / "CLAUDE.md").is_symlink() and not (folder / "CLAUDE.md").exists():
        (folder / "CLAUDE.md").symlink_to("AGENTS.md")
    state = folder / "state.json"
    resumed = state.is_file()
    if not resumed:
        state.write_text(json.dumps({"schema": 1}, indent=2) + "\n", encoding="utf-8")
    return {"state": str(state), "resumed": resumed}


def load(repo: Path) -> tuple[Path, dict[str, Any]]:
    path = root(repo) / ".proofs" / "state.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise StateError(f"cannot read {path}: {error}") from error
    if not isinstance(data, dict):
        raise StateError(f"{path} is not a JSON object")
    return path, data


def placeholders(value: Any, where: str) -> list[str]:
    if isinstance(value, str):
        return [f"placeholder at {where}: {value}"] if PLACEHOLDER.match(value.strip()) else []
    if isinstance(value, dict):
        return [problem for key, item in value.items() for problem in placeholders(item, f"{where}.{key}")]
    if isinstance(value, list):
        return [problem for index, item in enumerate(value) for problem in placeholders(item, f"{where}[{index}]")]
    return []


def decision_problems(decisions: Any) -> list[str]:
    if not isinstance(decisions, list):
        return ["decisions must be a list"]
    problems = []
    subjects = [entry.get("subject") for entry in decisions if isinstance(entry, dict)]
    problems += [f"duplicate decision subject: {subject}" for subject in sorted({s for s in subjects if isinstance(s, str)})
                 if subjects.count(subject) > 1]
    for index, entry in enumerate(decisions):
        if not isinstance(entry, dict):
            problems.append(f"decisions[{index}] must be an object")
            continue
        for field in ("subject", "detail"):
            if not isinstance(entry.get(field), str) or not entry[field].strip():
                problems.append(f"decisions[{index}] lacks {field}")
        if entry.get("status") not in STATUSES:
            problems.append(f"decisions[{index}] status must be pending, approved or blocked")
        if not isinstance(entry.get("date"), str) or not DATE.match(entry["date"]):
            problems.append(f"decisions[{index}] date must be YYYY-MM-DD")
    return problems


def unit_problems(units: Any) -> list[str]:
    if not isinstance(units, list):
        return ["units must be a list"]
    problems = []
    for index, unit in enumerate(units):
        if not isinstance(unit, dict):
            problems.append(f"units[{index}] must be an object")
            continue
        if not isinstance(unit.get("control"), str) or not unit["control"].strip():
            problems.append(f"units[{index}] lacks control")
        if unit.get("status") not in UNIT_STATUSES:
            problems.append(f"units[{index}] status must be planned, landed or held")
        count = unit.get("open_work")
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            problems.append(f"units[{index}] open_work must be a whole number")
    return problems


def check(data: dict[str, Any], *, final: bool) -> list[str]:
    problems = [f"unknown top-level key: {key}" for key in sorted(data.keys() - KEYS)]
    if data.get("schema") != 1:
        problems.append("schema must be 1")
    problems += placeholders({key: value for key, value in data.items() if key != "schema"}, "state")
    decisions = data.get("decisions", [])
    problems += decision_problems(decisions)
    problems += unit_problems(data.get("units", []))
    if final and isinstance(decisions, list):
        problems += [f"pending decision: {entry.get('subject')}" for entry in decisions
                     if isinstance(entry, dict) and entry.get("status") == "pending"]
    return problems


def rule_ids(catalogue: Path) -> set[str]:
    try:
        return {row["id"] for row in json.loads(catalogue.read_text(encoding="utf-8"))["rules"]}
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise StateError(f"cannot read catalogue {catalogue}: {error}") from error


def finish(repo: Path, catalogue: Path = CATALOGUE) -> tuple[list[str], dict[str, Any]]:
    path, data = load(repo)
    problems = check(data, final=True)
    if problems:
        return problems, {}
    rules = rule_ids(catalogue)
    for key in TEMPORARY:
        data.pop(key, None)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    blocked = [entry["subject"] for entry in data.get("decisions", []) if entry["status"] == "blocked"]
    unlanded = [unit["control"] for unit in data.get("units", []) if unit["status"] != "landed"]
    open_work = [unit["control"] for unit in data.get("units", []) if unit["open_work"] > 0]
    status = "incomplete" if blocked or unlanded or open_work else "complete"
    return [], {"status": status, "kept": sorted(data), "blocked_rules": [subject for subject in blocked if subject in rules],
                "blocked_other": [subject for subject in blocked if subject not in rules], "unlanded": unlanded,
                "open_work": open_work}


def self_test() -> int:
    with tempfile.TemporaryDirectory() as scratch:
        leaks = {"GIT_DIR": Path(scratch) / "leak.git", "GIT_INDEX_FILE": Path(scratch) / "leak.index"}
        os.environ.update({key: str(path) for key, path in leaks.items()})
        try:
            result = self_test_cases()
        finally:
            for key in leaks:
                del os.environ[key]
        assert not any(path.exists() for path in leaks.values()), "a Git command used the caller's GIT_* variables"
    return result


def self_test_cases() -> int:
    with tempfile.TemporaryDirectory() as scratch:
        repo = Path(scratch)
        subprocess.run(["git", "init", "-q", str(repo)], check=True, timeout=60, env=child_environment())
        first, again = init(repo), init(repo)
        exclude = (repo / ".git" / "info" / "exclude").read_text(encoding="utf-8")
        assert not first["resumed"] and again["resumed"] and exclude.count("/.proofs/") == 1
        assert (repo / ".proofs" / "AGENTS.md").read_text(encoding="utf-8") == GUARD
        assert git(repo, "status", "--porcelain") == ""
        decision = {"subject": "scope", "status": "pending", "detail": "whole (recommended)", "date": "2026-01-02"}
        state = {"schema": 1, "inventory": {"a": 1}, "decisions": [decision], "extra": "TBD"}
        (repo / ".proofs" / "state.json").write_text(json.dumps(state), encoding="utf-8")
        assert check(state, final=False) == ["unknown top-level key: extra", "placeholder at state.extra: TBD"]
        del state["extra"]
        (repo / ".proofs" / "state.json").write_text(json.dumps(state), encoding="utf-8")
        assert finish(repo)[0] == ["pending decision: scope"]
        decision.update(status="approved")
        (repo / ".proofs" / "state.json").write_text(json.dumps(state), encoding="utf-8")
        try:
            finish(repo, repo / "missing.json")
        except StateError:
            pass
        else:
            raise AssertionError("finish accepted a missing catalogue")
        assert "inventory" in json.loads((repo / ".proofs" / "state.json").read_text(encoding="utf-8"))
        decision.update(status="blocked", detail="no CI provider")
        (repo / ".proofs" / "state.json").write_text(json.dumps(state), encoding="utf-8")
        assert finish(repo) == ([], {"status": "incomplete", "kept": ["decisions", "schema"], "blocked_rules": [],
                                    "blocked_other": ["scope"], "unlanded": [], "open_work": []})
        rule = {"subject": "GATE.self-check", "status": "blocked", "detail": "no host protection", "date": "2026-01-02"}
        other = {"subject": "ci-credential", "status": "blocked", "detail": "no runner credential", "date": "2026-01-02"}
        mixed = {"schema": 1, "decisions": [rule, other]}
        (repo / ".proofs" / "state.json").write_text(json.dumps(mixed), encoding="utf-8")
        assert finish(repo) == ([], {"status": "incomplete", "kept": ["decisions", "schema"],
                                     "blocked_rules": ["GATE.self-check"], "blocked_other": ["ci-credential"],
                                     "unlanded": [], "open_work": []})
        landed: dict[str, Any] = {"schema": 1, "units": [{"control": "ruff", "status": "landed", "open_work": 0}]}
        (repo / ".proofs" / "state.json").write_text(json.dumps(landed), encoding="utf-8")
        assert finish(repo) == ([], {"status": "complete", "kept": ["schema", "units"], "blocked_rules": [],
                                     "blocked_other": [], "unlanded": [], "open_work": []})
        landed["units"][0]["open_work"] = 3
        (repo / ".proofs" / "state.json").write_text(json.dumps(landed), encoding="utf-8")
        assert finish(repo)[1]["status"] == "incomplete" and finish(repo)[1]["open_work"] == ["ruff"]
        units: list[dict[str, Any]] = [{"control": "audit", "status": "held", "open_work": 0}, {"status": "done"}]
        held = {"schema": 1, "units": units}
        assert check(held, final=False) == ["units[1] lacks control", "units[1] status must be planned, landed or held",
                                            "units[1] open_work must be a whole number"]
        units.pop()
        (repo / ".proofs" / "state.json").write_text(json.dumps(held), encoding="utf-8")
        assert finish(repo)[1]["status"] == "incomplete" and finish(repo)[1]["unlanded"] == ["audit"]
        twice = {"schema": 1, "decisions": [decision, decision]}
        assert check(twice, final=False) == ["duplicate decision subject: scope"]
        assert check({"schema": 1, "decisions": [{"status": "done"}]}, final=False) == [
            "decisions[0] lacks subject", "decisions[0] lacks detail",
            "decisions[0] status must be pending, approved or blocked", "decisions[0] date must be YYYY-MM-DD"]
    print("self-test ok")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(usage=__doc__)
    parser.add_argument("command", nargs="?", choices=["init", "check", "finish"])
    parser.add_argument("--repo", type=Path)
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.command is None or args.repo is None:
        parser.error("give init, check or finish with --repo")
    try:
        if args.command == "init":
            print(json.dumps(init(args.repo)))
            return 0
        if args.command == "check":
            problems = check(load(args.repo)[1], final=False)
            report: dict[str, Any] = {}
        else:
            problems, report = finish(args.repo)
    except StateError as error:
        print(f"run-state FAIL: {error}", file=sys.stderr)
        return 2
    for problem in problems:
        print(f"run-state FAIL: {problem}", file=sys.stderr)
    if problems:
        return 1
    print(json.dumps(report) if report else "run-state ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
