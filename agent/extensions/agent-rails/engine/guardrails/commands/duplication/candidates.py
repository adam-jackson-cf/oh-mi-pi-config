"""code-duplication candidates: pairs of a changed definition and an existing one that may duplicate it.

Code proposes, Jev judges: this prints the pairs the `code-duplication` judgment asks about, each
with the proposer's own measurements kept for the arms that tuning compares.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path, PurePosixPath
from typing import Any

from guardrails.context.changes import DiffError, file_at
from guardrails.context.code_index import embedding, library, repo_index
from guardrails.context.code_index.definitions import Definition, evidence, extract
from guardrails.context.code_index.languages import grammar_for
from guardrails.context.code_index.repo_index import Index
from guardrails.context.config.reader import excluded_paths
from guardrails.foundation.findings import Finding
from guardrails.foundation.inventory import InventoryError, matches_any
from guardrails.host.process import run_bytes

RULE = "DUPLICATION.candidates"
# Provisional proposer cutoffs, tuned as arms. The rails judge a PR's whole diff, so its pairs are
# capped: at most PER_DEFINITION per changed definition (copies first, then the nearest at or above
# the cosine floor) and PER_PR in all, every definition's first pair before any second.
COSINE_FLOOR = 0.70
PER_DEFINITION = 2
PER_PR = 24
KIND_GROUPS = {
    "function": "callable",
    "method": "callable",
    "class": "class",
    "type": "type",
}


def _git(repo: Path, *args: str) -> str:
    result = run_bytes(["git", "-C", str(repo), *args], check=False)
    if result.returncode:
        raise InventoryError(result.stderr.decode(errors="replace").strip())
    return result.stdout.decode()


def working_overlay(repo: Path, excluded: list[str] | None = None) -> dict[str, str]:
    """Uncommitted code files: their working-tree text replaces HEAD's in the index."""
    patterns = excluded or []
    rows = _git(repo, "status", "--porcelain", "-z", "--untracked-files=all")
    paths = [row[3:] for row in rows.split("\0") if len(row) > 3 and row[1] != "D"]
    return {
        path: (repo / path).read_text(errors="replace")
        for path in paths
        if grammar_for(path)
        and not matches_any(path, patterns)
        and (repo / path).is_file()
    }


def changed_definitions(path: str, before: str | None, after: str) -> list[Definition]:
    """Definitions in `after` that are new or whose text differs from `before`."""
    grammar = grammar_for(path) or ""
    old = {d.qualname: d.text for d in extract(path, before, grammar)} if before else {}
    return [
        item
        for item in extract(path, after, grammar)
        if item.lines >= repo_index.MIN_LINES and old.get(item.qualname) != item.text
    ]


def _nested(a: Definition, b: Definition) -> bool:
    return a.path == b.path and (
        a.start_line <= b.start_line <= a.end_line
        or b.start_line <= a.start_line <= b.end_line
    )


def _calls(a: Definition, b: Definition) -> bool:
    return f"{b.name}(" in a.text or f"{a.name}(" in b.text


def excluded(target: Definition, other: Definition) -> bool:
    """Pairs code decides without asking: the same symbol, nesting, a call, or unlike kinds."""
    return (
        other.key == target.key
        or _nested(target, other)
        or _calls(target, other)
        or KIND_GROUPS[target.kind] != KIND_GROUPS[other.kind]
    )


def _pair(target: Definition, other: Definition, cosine: float) -> dict[str, Any]:
    first, second = sorted((target, other), key=lambda item: item.key)
    return {
        "target": target.key,
        "existing": other.key,
        "state": {"pair": {"first": evidence(first), "second": evidence(second)}},
        "proposer": {
            "cosine": round(cosine, 4),
            "body_match": other.body_hash == target.body_hash,
        },
    }


def neighbours(
    index: Index, target: Definition, position: int
) -> list[tuple[int, float]]:
    """The target's best PER_DEFINITION others: exact or renamed copies first, then the nearest at
    or above the cosine floor, each group by cosine."""
    scores = index.vectors @ index.vectors[position]
    copies = sorted(
        (
            i
            for i, other in enumerate(index.definitions)
            if other.body_hash == target.body_hash and not excluded(target, other)
        ),
        key=lambda i: -float(scores[i]),
    )
    near: list[int] = []
    for i in sorted(range(len(scores)), key=lambda i: -float(scores[i])):
        if len(copies) + len(near) >= PER_DEFINITION or float(scores[i]) < COSINE_FLOOR:
            break
        if i not in copies and not excluded(target, index.definitions[i]):
            near.append(i)
    return [(i, float(scores[i])) for i in [*copies, *near][:PER_DEFINITION]]


def repo_pairs(
    index: Index, targets: list[Definition]
) -> tuple[list[dict[str, Any]], list[str]]:
    """At most PER_PR pairs, every target's first before any target's second (copies, then by
    cosine, within each round); plus each target the cap left out."""
    found = []
    for target in targets:
        position = index.position(target.key)
        if position is not None:
            found.append((target, neighbours(index, target, position)))
    rounds = [
        sorted(
            ((target, best[n]) for target, best in found if len(best) > n),
            key=lambda pair: (
                index.definitions[pair[1][0]].body_hash != pair[0].body_hash,
                -pair[1][1],
            ),
        )
        for n in range(PER_DEFINITION)
    ]
    kept = [pair for round_ in rounds for pair in round_][:PER_PR]
    covered = {target.key for target, _ in kept}
    left_out = [
        f"{target.key}: not compared, the PR reached {PER_PR} repository pairs"
        for target, best in found
        if best and target.key not in covered
    ]
    return [
        _pair(target, index.definitions[i], cosine) for target, (i, cosine) in kept
    ], left_out


def _targets_for_range(
    repo: Path, base: str, head: str, excluded: list[str] | None = None
) -> list[Definition]:
    targets = []
    for path in repo_index.changed_paths(repo, base, head, excluded):
        after = file_at(repo, head, path)
        if after is not None:
            targets += changed_definitions(path, file_at(repo, base, path), after)
    return targets


def candidates(
    repo: Path, args: argparse.Namespace, excluded: list[str] | None = None
) -> dict[str, Any]:
    patterns = excluded or []
    if args.event == "edit":
        if matches_any(args.path, patterns):
            return {
                "targets": [],
                "definitions": 0,
                "pairs": [],
                "uncovered": [],
                "library_pairs": [],
                "library_uncovered": [],
            }
        overlay = working_overlay(repo, patterns)
        proposed = Path(args.content_file).read_text()
        on_disk = overlay.get(args.path) or file_at(repo, "HEAD", args.path)
        overlay[args.path] = proposed
        targets = changed_definitions(args.path, on_disk, proposed)
        index = repo_index.build(repo, "HEAD", overlay, excluded_paths=patterns)
    else:
        targets = _targets_for_range(repo, args.base, args.head, patterns)
        index = repo_index.build(repo, args.head, excluded_paths=patterns)
    found = library.pairs(repo, targets, index)
    pairs, left_out = repo_pairs(index, targets)
    return {
        "targets": [item.key for item in targets],
        "definitions": len(index.definitions),
        "pairs": pairs,
        "uncovered": left_out,
        "library_pairs": found["pairs"],
        "library_uncovered": found["uncovered"],
    }


def parser() -> argparse.ArgumentParser:
    parse = argparse.ArgumentParser(prog="guardrails duplication-candidates")
    parse.add_argument("--event", choices=("edit", "range"), default="range")
    parse.add_argument("--path", help="repo-relative file the edit writes (edit event)")
    parse.add_argument(
        "--content-file", help="file holding the proposed content (edit event)"
    )
    parse.add_argument("--base")
    parse.add_argument("--head")
    return parse


def run(repo: Path, config: dict[str, Any], argv: list[str]) -> list[Finding]:
    args = parser().parse_args(argv)
    if args.event == "edit" and not (args.path and args.content_file):
        return [
            Finding(RULE, ".", "an edit needs --path and --content-file", "pass both")
        ]
    if args.event == "range" and not (args.base and args.head):
        return [Finding(RULE, ".", "a range needs --base and --head", "pass both")]
    if args.event == "edit" and PurePosixPath(args.path).is_absolute():
        return [
            Finding(
                RULE, args.path, "--path must be repo-relative", "pass the repo path"
            )
        ]
    try:
        result = candidates(repo, args, excluded_paths(config))
    except (
        DiffError,
        InventoryError,
        OSError,
        library.LibraryError,
        embedding.ModelError,
    ) as error:
        return [Finding(RULE, ".", str(error), "fix the repository state, then rerun")]
    json.dump(result, sys.stdout, indent=1)
    sys.stdout.write("\n")
    return []
