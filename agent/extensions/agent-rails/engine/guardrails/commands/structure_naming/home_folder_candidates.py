"""home-folder candidates: changed files the code index places nearer another folder than their own.

A file's vector is the mean of its definitions' vectors and a folder's is the mean of its other
files'. A file is proposed when the nearest folder of its language family beats its current folder
by the margin; the structure-naming home_folder questions then judge it. Prints JSON.
"""

from __future__ import annotations

import argparse
import ast
import itertools
import json
import sys
from collections import defaultdict
from collections.abc import Collection
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from guardrails.commands.structure_naming.scan_scope import (
    checked,
    excluded_paths,
    language_list,
)
from guardrails.context.changes import DiffError, file_at
from guardrails.context.code_index import embedding, repo_index
from guardrails.context.code_index.definitions import Definition
from guardrails.context.code_index.languages import family
from guardrails.foundation.findings import Finding
from guardrails.foundation.inventory import InventoryError
from guardrails.foundation.source.tree import language_of

if TYPE_CHECKING:
    import numpy as np

    from guardrails.context.code_index.repo_index import Index

RULE = "STRUCTURE.home-folder-candidates"
# Provisional: how far the nearest other folder must beat the current one; tuned as an arm.
MARGIN = 0.05
# The languages whose files this proposer places: those the code index embeds and the language
# packs name.
READS = ("python", "typescript", "go")
MEMBERS = 4
SIGNATURES = 3
DESCRIPTION_CHARS = 300


def _unit(vectors: list[np.ndarray]) -> np.ndarray:
    import numpy as np

    mean = np.mean(np.stack(vectors), axis=0)
    norm = float(np.linalg.norm(mean))
    unit: np.ndarray = mean / (norm or 1.0)
    return unit


def file_vectors(index: Index) -> dict[str, np.ndarray]:
    rows: dict[str, list[np.ndarray]] = defaultdict(list)
    for position, item in enumerate(index.definitions):
        rows[item.path].append(index.vectors[position])
    return {path: _unit(vectors) for path, vectors in rows.items()}


def folder_of(path: str) -> str:
    return str(PurePosixPath(path).parent)


def _prose(name: str, text: str) -> list[str]:
    """The folder's own description: README text, a package docstring or a Go package comment."""
    if name == "__init__.py":
        try:
            doc = ast.get_docstring(ast.parse(text)) or ""
        except SyntaxError:
            return []
        return doc.splitlines()
    if name == "doc.go":
        return [
            line.removeprefix("//")
            for line in itertools.takewhile(
                lambda line: not line.startswith("package"), text.splitlines()
            )
            if line.startswith("//")
        ]
    return [line.lstrip("#") for line in text.splitlines()]


def _description(repo: Path, head: str, folder: str) -> str:
    for name in ("README.md", "__init__.py", "doc.go"):
        text = file_at(repo, head, f"{folder}/{name}" if folder != "." else name)
        lines = [line.strip() for line in _prose(name, text or "") if line.strip()]
        if lines:
            return " ".join(lines[:3])[:DESCRIPTION_CHARS]
    return ""


def top_level(found: list[Definition], path: str) -> list[Definition]:
    return [item for item in found if item.path == path and "." not in item.qualname]


def _signatures(index: Index, path: str) -> list[str]:
    return [
        item.signature.splitlines()[0] for item in top_level(index.definitions, path)
    ][:SIGNATURES]


def folder_state(
    repo: Path, head: str, index: Index, folder: str, members: list[str]
) -> dict[str, Any]:
    return {
        "path": folder,
        "description": _description(repo, head, folder),
        "members": [
            {"file": PurePosixPath(m).name, "signatures": _signatures(index, m)}
            for m in sorted(members)[:MEMBERS]
        ],
    }


def candidates(
    repo: Path,
    base: str,
    head: str,
    languages: Collection[str],
    excluded: list[str] | None = None,
) -> list[dict[str, Any]]:
    """The changed files of `languages` whose nearest folder beats their own by the margin."""
    index = repo_index.build(repo, head, excluded_paths=excluded)
    vectors = file_vectors(index)
    grammar = {item.path: item.grammar for item in index.definitions}
    folders: dict[str, list[str]] = defaultdict(list)
    for path in vectors:
        folders[folder_of(path)].append(path)
    found = []
    for path in repo_index.changed_paths(repo, base, head, excluded):
        language = language_of(path)
        if path not in vectors or language not in languages:
            continue
        current = folder_of(path)
        others = [m for m in folders[current] if m != path]
        if not others:
            continue
        mine, kind = vectors[path], family(grammar[path])
        peers = {
            folder: [m for m in members if m != path and family(grammar[m]) == kind]
            for folder, members in folders.items()
        }
        score = {
            folder: float(_unit([vectors[m] for m in members]) @ mine)
            for folder, members in peers.items()
            if members
        }
        if current not in score:
            continue
        best = max(
            (f for f in score if f != current), key=lambda f: score[f], default=None
        )
        if best is None or score[best] - score[current] < MARGIN:
            continue
        found.append({
            "path": path,
            "language": language,
            "proposer": {"margin": round(score[best] - score[current], 4)},
            "state": {
                "file": {"path": path, "signatures": _signatures(index, path)},
                "folders": {
                    "current": folder_state(repo, head, index, current, others),
                    "alternative": folder_state(repo, head, index, best, folders[best]),
                },
            },
        })
    return found


def run(repo: Path, config: dict[str, Any], argv: list[str]) -> list[Finding]:
    parse = argparse.ArgumentParser(prog="guardrails home-folder-candidates")
    parse.add_argument("--base", required=True)
    parse.add_argument("--head", required=True)
    parse.add_argument("--languages", required=True, type=language_list)
    args = parse.parse_args(argv)
    try:
        languages = checked(args.languages, READS)
        found = candidates(
            repo, args.base, args.head, languages, excluded_paths(config)
        )
    except (
        DiffError,
        InventoryError,
        OSError,
        ValueError,
        embedding.ModelError,
    ) as error:
        return [Finding(RULE, ".", str(error), "fix the repository state, then rerun")]
    json.dump({"candidates": found}, sys.stdout, indent=1)
    sys.stdout.write("\n")
    return []
