from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import Any

from guardrails.context.config.reader import checker_settings
from guardrails.foundation import conventions
from guardrails.foundation.inventory import (
    InventoryError,
    as_list,
    matches_any,
    tracked_paths,
)

SHEBANG_BYTES = 256
STEPS_FILE = "check-steps.json"


def first_line(repo: Path, path: str) -> str:
    target = repo / path
    if target.is_symlink() or not target.is_file():
        return ""
    with target.open("rb") as handle:
        head = handle.read(SHEBANG_BYTES)
    return head.split(b"\n", 1)[0].decode(errors="replace")


def path_pack(repo: Path, path: str) -> str | None:
    name: str = conventions.for_path(path)["name"]
    if name in conventions.language_packs():
        return name
    if PurePosixPath(path).suffix:
        return None
    return conventions.shebang_pack(first_line(repo, path))


def owned_paths(repo: Path, config: dict[str, Any]) -> list[str]:
    excluded = as_list(checker_settings(config, "check").get("exclude"))
    return [
        path
        for path in tracked_paths(repo)
        if not conventions.ignored_path(path) and not matches_any(path, excluded)
    ]


def packs_of(repo: Path, paths: list[str]) -> frozenset[str]:
    return frozenset(
        pack for path in paths if (pack := path_pack(repo, path)) is not None
    )


def repo_packs(repo: Path, config: dict[str, Any]) -> frozenset[str]:
    return packs_of(repo, owned_paths(repo, config))


def listed_packs(repo: Path, config: dict[str, Any]) -> frozenset[str] | str:
    try:
        return repo_packs(repo, config)
    except InventoryError as error:
        return str(error)


def steps() -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = conventions.data(STEPS_FILE)["steps"]
    return found


def serves(step: str, packs: frozenset[str]) -> bool:
    wanted = steps()[step]["packs"]
    return not wanted or bool(packs.intersection(wanted))


def default_steps() -> tuple[str, ...]:
    return tuple(step for step, entry in steps().items() if entry["default"])


def unserved(named: list[str], packs: frozenset[str]) -> list[str]:
    return [step for step in named if step in steps() and not serves(step, packs)]


def lacking(run: list[str], present: frozenset[str]) -> str | None:
    absent = unserved(run, present)
    if not absent:
        return None
    have = sorted(present) or "no language pack"
    return (
        f"names steps {absent} for language packs this repository lacks "
        f"(it has {have}); remove them"
    )
