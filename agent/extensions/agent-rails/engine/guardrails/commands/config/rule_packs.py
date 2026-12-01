from __future__ import annotations

from fnmatch import fnmatchcase
from typing import Any

from guardrails.foundation import conventions
from guardrails.foundation.inventory import name_matches
from guardrails.foundation.source.tree import not_applicable

RULE_PACKS_FILE = "rule-packs.json"


def family(rule_id: str) -> dict[str, Any] | None:
    families: list[dict[str, Any]] = conventions.data(RULE_PACKS_FILE)["families"]
    return next(
        (entry for entry in families if fnmatchcase(rule_id, entry["rules"])), None
    )


def held(present: frozenset[str]) -> str:
    return ", ".join(sorted(present)) or "no language pack"


def family_reason(
    entry: dict[str, Any], present: frozenset[str], paths: list[str]
) -> str | None:
    if not present.intersection(entry["packs"]):
        return f"{entry['reason']}; this repository has {held(present)}"
    files: list[str] = entry.get("files", [])
    if files and not any(name_matches(path, glob) for path in paths for glob in files):
        return f"{entry['reason']}; this repository tracks no {', '.join(files)}"
    return None


def not_applicable_reason(
    rule_id: str, present: frozenset[str], paths: list[str]
) -> str | None:
    entry = family(rule_id)
    if entry is not None:
        return family_reason(entry, present, paths)
    excluded = not_applicable(rule_id)
    if not present or not present <= excluded.keys():
        return None
    return "; ".join(f"{pack}: {excluded[pack]['reason']}" for pack in sorted(present))
