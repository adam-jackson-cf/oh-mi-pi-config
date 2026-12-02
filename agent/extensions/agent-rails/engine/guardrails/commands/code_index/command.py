"""guardrails code-index: install the pinned model (deploy) and warm a repository's index (onboarding).

Checks never download a model or parse a library: `install-model` runs at deploy, and `warm`
builds the definition vectors and library sets a repository needs before its first gated edit.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

from guardrails.context.code_index import embedding, library, repo_index
from guardrails.context.code_index.languages import grammar_for
from guardrails.context.config.reader import excluded_paths
from guardrails.foundation.findings import Finding
from guardrails.foundation.inventory import InventoryError

RULE = "DUPLICATION.code-index"


def warm(repo: Path, tree: str, excluded: list[str] | None = None) -> dict[str, Any]:
    started = time.monotonic()
    index = repo_index.build(repo, tree, excluded_paths=excluded)
    grammars = {item.grammar for item in index.definitions} | {
        grammar
        for path in repo_index.tree_blobs(repo, tree, excluded)
        if (grammar := grammar_for(path))
    }
    libraries = library.library_definitions(repo, grammars, build=True)
    library.vectors(libraries.apis)
    return {
        "definitions": len(index.definitions),
        "library_apis": len(libraries.apis),
        "library_sets": libraries.counts,
        "library_uncovered": libraries.uncovered,
        "grammars": sorted(grammars),
        "seconds": round(time.monotonic() - started, 1),
    }


def run(repo: Path, config: dict[str, Any], argv: list[str]) -> list[Finding]:
    parse = argparse.ArgumentParser(prog="guardrails code-index")
    parse.add_argument("action", choices=("install-model", "warm"))
    parse.add_argument("--tree", default="HEAD")
    args = parse.parse_args(argv)
    try:
        if args.action == "install-model":
            problems = embedding.problems() and embedding.install()
            if problems:
                return [
                    Finding(
                        RULE, str(embedding.snapshot()), p, "reinstall the pinned model"
                    )
                    for p in problems
                ]
            result: dict[str, Any] = {
                "model": embedding.MODEL,
                "revision": embedding.REVISION,
            }
        else:
            result = warm(repo, args.tree, excluded_paths(config))
    except (
        embedding.ModelError,
        library.LibraryError,
        InventoryError,
        OSError,
    ) as error:
        return [
            Finding(
                RULE, ".", str(error), "fix the cause, then rerun guardrails code-index"
            )
        ]
    json.dump(result, sys.stdout)
    sys.stdout.write("\n")
    return []
