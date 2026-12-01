#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

USAGE = """Prove that a proofs.toml validator, in any language, behaves as references/validator-contract.md states.

Usage:
  python3 check_validator_conformance.py [--cases <file>] -- <validator argv...>

For every case in the cases file (default: assets/validator-conformance.json) it builds the fixture repository in a
temporary directory (the shared files with the case's 'files' over them, staged, then its 'untracked' files), writes
the case's proofs.toml, runs '<validator argv> --root <dir>' with the case's options
(--catalog <file>, --structure-only, --live-host-query, --base <commit>) and compares the validator's sorted 'proofs FAIL: <error>'
lines, its exit status and any expected stdout lines with the case. A case with 'base_edits' first commits the base proofs with
those edits (with 'base_absent', no proofs file) and passes that commit as --base; 'base_commit' passes its value instead.
With 'proofs_link', proofs.toml is a symlink to proofs-head.toml holding the case's proofs.
The validator runs with GIT_DIR and GIT_INDEX_FILE
naming a decoy repository whose origin differs, as a Git hook would set them; a validator that passes them to a command
it starts reads the wrong origin or writes the decoy index. Writes nothing outside its temporary directory.
Exit 0: prints 'conformance ok: <n> cases'. Exit 1: prints every mismatch. Exit 2: unreadable cases or no validator.
"""
DEFAULT_CASES = (
    Path(__file__).resolve().parents[1] / "assets" / "validator-conformance.json"
)
TIMEOUT_SECONDS = 300
DECOY_ORIGIN = "https://github.com/Decoy/elsewhere.git"


def toml_lines(data: dict[str, Any], prefix: tuple[str, ...] = ()) -> list[str]:
    """TOML for JSON-shaped data: JSON strings, numbers, booleans and arrays are valid TOML values."""
    lines, nested = [], []
    for key, value in data.items():
        header = ".".join(json.dumps(part) for part in (*prefix, key))
        if isinstance(value, dict):
            nested.append((f"[{header}]", value, key))
        elif (
            isinstance(value, list)
            and value
            and all(isinstance(item, dict) for item in value)
        ):
            nested += [(f"[[{header}]]", item, key) for item in value]
        else:
            lines.append(f"{json.dumps(key)} = {json.dumps(value)}")
    for header, table, key in nested:
        lines += ["", header, *toml_lines(table, (*prefix, key))]
    return lines


def edited(base: dict[str, Any], edits: list[dict[str, Any]]) -> dict[str, Any]:
    """The base proofs with each edit applied in order; a null value deletes the key or list item."""
    data: dict[str, Any] = json.loads(json.dumps(base))
    for edit in edits:
        *parents, last = edit["path"]
        target: Any = data
        for key in parents:
            target = target[key]
        if edit["value"] is None:
            del target[last]
        else:
            target[last] = edit["value"]
    return data


def child_environment() -> dict[str, str]:
    return {
        key: value for key, value in os.environ.items() if not key.startswith("GIT_")
    }


def decoy_environment(scratch: Path) -> dict[str, str]:
    decoy = scratch / "decoy"
    subprocess.run(
        ["git", "init", "-q", str(decoy)],
        check=True,
        timeout=30,
        env=child_environment(),
    )
    subprocess.run(
        ["git", "-C", str(decoy), "remote", "add", "origin", DECOY_ORIGIN],
        check=True,
        timeout=30,
        env=child_environment(),
    )
    return {
        **child_environment(),
        "GIT_DIR": str(decoy / ".git"),
        "GIT_INDEX_FILE": str(scratch / "decoy.index"),
    }


def write_files(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def fixture(root: Path, spec: dict[str, Any], case: dict[str, Any]) -> None:
    subprocess.run(
        ["git", "init", "-q", str(root)],
        check=True,
        timeout=30,
        env=child_environment(),
    )
    subprocess.run(
        ["git", "-C", str(root), "remote", "add", "origin", spec["origin"]],
        env=child_environment(),
        check=True,
        timeout=30,
    )
    write_files(root, {**spec["files"], **case.get("files", {})})
    subprocess.run(
        ["git", "-C", str(root), "add", "-A"],
        check=True,
        timeout=30,
        env=child_environment(),
    )
    write_files(root, case.get("untracked", {}))


def commit_base(root: Path, cases: dict[str, Any], case: dict[str, Any]) -> str:
    if not case.get("base_absent"):
        base = edited(cases["base"], case.get("base_edits", []))
        (root / "proofs.toml").write_text("\n".join(toml_lines(base)) + "\n", encoding="utf-8")
    for args in (
        ["add", "-A"],
        [
            "-c", "user.name=conformance", "-c", "user.email=conformance@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "-q", "-m", "base",
        ],
    ):
        subprocess.run(["git", "-C", str(root), *args], check=True, timeout=30, env=child_environment())
    result = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
        env=child_environment(),
    )
    return result.stdout.strip()


def run_case(
    validator: list[str], cases: dict[str, Any], case: dict[str, Any], scratch: Path
) -> list[str]:
    root = scratch / "repo"
    fixture(root, cases["fixture"], case)
    base_commit = case.get("base_commit")
    if "base_edits" in case or case.get("base_absent"):
        base_commit = commit_base(root, cases, case)
    proofs = edited(cases["base"], case["edits"])
    text = "\n".join(toml_lines(proofs)) + "\n"
    if case.get("proofs_link"):
        (root / "proofs.toml").unlink(missing_ok=True)
        (root / "proofs-head.toml").write_text(text, encoding="utf-8")
        (root / "proofs.toml").symlink_to("proofs-head.toml")
    else:
        (root / "proofs.toml").write_text(text, encoding="utf-8")
    argv = [
        *validator,
        "--root",
        str(scratch / "absent" if case.get("root_missing") else root),
    ]
    if "catalog" in case:
        catalog = scratch / "catalog.json"
        catalog.write_text(
            json.dumps(cases["catalogs"][case["catalog"]]), encoding="utf-8"
        )
        argv += ["--catalog", str(catalog)]
    if case.get("structure_only"):
        argv.append("--structure-only")
    if case.get("live"):
        argv.append("--live-host-query")
    if base_commit:
        argv += ["--base", base_commit]
    result = subprocess.run(
        argv,
        cwd=scratch,
        env=decoy_environment(scratch),
        capture_output=True,
        text=True,
        check=False,
        timeout=TIMEOUT_SECONDS,
    )
    found = sorted(
        line.removeprefix("proofs FAIL: ")
        for line in result.stderr.splitlines()
        if line.startswith("proofs FAIL: ")
    )
    status = 2 if case.get("root_missing") else 1 if case["expect"] else 0
    problems = []
    if found != sorted(case["expect"]):
        problems.append(f"errors: expected {sorted(case['expect'])}, got {found}")
    if result.returncode != status:
        problems.append(f"exit: expected {status}, got {result.returncode}")
    if (scratch / "decoy.index").exists():
        problems.append("environment: a command the validator started used the caller's GIT_INDEX_FILE")
    if "stdout" in case and result.stdout.splitlines() != case["stdout"]:
        problems.append(
            f"stdout: expected {case['stdout']}, got {result.stdout.splitlines()}"
        )
    return problems


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    split = args.index("--") if "--" in args else len(args)
    parser = argparse.ArgumentParser(
        description=USAGE, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    options = parser.parse_args(args[:split])
    validator = args[split + 1 :]
    if not validator:
        print("conformance FAIL: give the validator command after --", file=sys.stderr)
        return 2
    try:
        cases = json.loads(options.cases.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        print(f"conformance FAIL: cannot read cases: {exc}", file=sys.stderr)
        return 2
    failures = 0
    for case in cases["cases"]:
        with tempfile.TemporaryDirectory() as tmp:
            problems = run_case(validator, cases, case, Path(tmp).resolve())
        for problem in problems:
            print(f"conformance FAIL: {case['name']}: {problem}", file=sys.stderr)
        failures += bool(problems)
    if failures:
        return 1
    print(f"conformance ok: {len(cases['cases'])} cases")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
