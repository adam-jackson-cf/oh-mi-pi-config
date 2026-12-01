from __future__ import annotations

from typing import Any

from guardrails.context.config import section_schema

FANOUT_STEP = "python-fanout"
DRAFTED_BY_INIT = "guardrails init drafts it from pyproject.toml"


def _package_names(value: object) -> str | None:
    if (
        isinstance(value, list)
        and value
        and all(isinstance(item, str) and item.isidentifier() for item in value)
    ):
        return None
    return "must be a non-empty list of top-level Python package names"


def _source_roots(value: object) -> str | None:
    if isinstance(value, list) and section_schema.texts_problem(value) is None:
        return None
    return "must be a non-empty list of repo-relative folders"


def fanout_roots(
    python: dict[str, Any], path: str, problems: list[tuple[str, str]]
) -> None:
    roots = python.get("source_roots")
    if roots is None:
        problems.append((
            f"{path}.source_roots",
            f"is missing: {FANOUT_STEP} needs the folders the first-party packages "
            'import from (["src"] for a src layout, ["."] for packages at the '
            f"repository root); {DRAFTED_BY_INIT}",
        ))
    elif problem := _source_roots(roots):
        problems.append((f"{path}.source_roots", problem))
    fanout = python.get("fanout", {})
    if not isinstance(fanout, dict):
        problems.append((f"{path}.fanout", "must be an object"))
        return
    packages = fanout.get("root_packages")
    if packages is None:
        problems.append((
            f"{path}.fanout.root_packages",
            f"is missing: {FANOUT_STEP} needs the first-party top-level packages "
            f'whose imports it counts (["shop"] for src/shop); {DRAFTED_BY_INIT}',
        ))
    elif problem := _package_names(packages):
        problems.append((f"{path}.fanout.root_packages", problem))
