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
from guardrails.host.process import run_bytes

SHEBANG_BYTES = 256
STEPS_FILE = "check-steps.json"
BLOB_MODES = frozenset({"100644", "100755"})
MERGED_STAGE = "0"
GIT_TIMEOUT_S = 60


def index_git(repo: Path, *args: str, data: bytes | None = None) -> bytes:
    try:
        result = run_bytes(
            ["git", "-C", str(repo), *args],
            data=data,
            check=False,
            timeout=GIT_TIMEOUT_S,
        )
    except OSError as error:
        raise InventoryError(f"cannot run git: {error}") from error
    if result.returncode != 0:
        raise InventoryError(
            result.stderr.decode(errors="replace").strip() or f"git {args[0]} failed"
        )
    return result.stdout


def staged_blobs(repo: Path, paths: list[str]) -> dict[str, str]:
    wanted = set(paths)
    found = {}
    for entry in index_git(repo, "ls-files", "-s", "-z").decode().split("\0"):
        if not entry:
            continue
        metadata, path = entry.split("\t", 1)
        mode, oid, stage = metadata.split()
        if path in wanted and mode in BLOB_MODES and stage == MERGED_STAGE:
            found[path] = oid
    return found


def blob_heads(repo: Path, oids: list[str]) -> dict[str, bytes]:
    output = index_git(
        repo, "cat-file", "--batch", data="".join(f"{oid}\n" for oid in oids).encode()
    )
    heads, offset = {}, 0
    for oid in oids:
        end = output.index(b"\n", offset)
        size = int(output[offset:end].split()[2])
        heads[oid] = output[end + 1 : end + 1 + min(size, SHEBANG_BYTES)]
        offset = end + 2 + size
    return heads


def staged_first_lines(repo: Path, paths: list[str]) -> dict[str, str]:
    oids = staged_blobs(repo, paths) if paths else {}
    heads = blob_heads(repo, sorted(set(oids.values()))) if oids else {}
    return {
        path: heads[oid].split(b"\n", 1)[0].decode(errors="replace")
        for path, oid in oids.items()
    }


def path_packs(repo: Path, paths: list[str]) -> dict[str, str | None]:
    found: dict[str, str | None] = {}
    scripts = []
    for path in paths:
        name: str = conventions.for_path(path)["name"]
        if name in conventions.language_packs():
            found[path] = name
        elif PurePosixPath(path).suffix:
            found[path] = None
        else:
            scripts.append(path)
    lines = staged_first_lines(repo, scripts)
    for path in scripts:
        found[path] = conventions.shebang_pack(lines.get(path, ""))
    return found


def owned_paths(repo: Path, config: dict[str, Any]) -> list[str]:
    excluded = as_list(checker_settings(config, "check").get("exclude"))
    return [
        path
        for path in tracked_paths(repo)
        if not conventions.ignored_path(path) and not matches_any(path, excluded)
    ]


def packs_of(repo: Path, paths: list[str]) -> frozenset[str]:
    return frozenset(
        pack for pack in path_packs(repo, paths).values() if pack is not None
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
