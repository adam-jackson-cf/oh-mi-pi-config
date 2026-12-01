from __future__ import annotations

from pathlib import Path
from typing import Any

from guardrails.context.config import packs
from guardrails.foundation.inventory import InventoryError


def layout_path(paths: list[str], layout: str) -> str | None:
    return next(
        (path for path in paths if path == layout or path.endswith(f"/{layout}")),
        None,
    )


def owned_steps(repo: Path, checkers: dict[str, Any]) -> dict[str, list[str]]:
    paths = packs.owned_paths(repo, {"checkers": checkers})
    present = packs.packs_of(repo, paths)
    found: dict[str, list[str]] = {}
    for step, entry in packs.steps().items():
        for pack, layouts in entry["repo_checkers"].items():
            matched = [layout_path(paths, layout) for layout in layouts]
            if pack in present and all(matched):
                found[step] = [path for path in matched if path is not None]
    return found


def drafted_checkers(repo: Path, checkers: object) -> tuple[object, list[str]]:
    if not isinstance(checkers, dict):
        return checkers, []
    try:
        owned = owned_steps(repo, checkers)
    except InventoryError as error:
        return checkers, [f"init: repository checkers not read: {error}"]
    check = checkers.get("check")
    settings = dict(check) if isinstance(check, dict) else {}
    listed = settings.get("run")
    run = listed if isinstance(listed, list) else []
    given = settings.get("repo")
    repo_steps = dict(given) if isinstance(given, dict) else {}
    lines = []
    for step, files in owned.items():
        if step in run or step in repo_steps:
            continue
        repo_steps[step] = files
        lines.append(
            f"init: checkers.check.repo.{step}: the repository's own "
            f"{', '.join(files)} carries this step"
        )
    if not lines:
        return checkers, []
    return {**checkers, "check": {**settings, "repo": repo_steps}}, lines
