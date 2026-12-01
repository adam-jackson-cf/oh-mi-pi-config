from __future__ import annotations

from functools import cache
from typing import Any

from guardrails.context.config import packs
from guardrails.foundation import conventions
from guardrails.foundation.findings import catalogue_rules
from guardrails.foundation.source import tree

DATA_FILE = "repo-controls.json"
STRUCTURE_SUBCOMMANDS = frozenset({"path-check", "structure"})
EVERY_PACK_SUBCOMMANDS = frozenset({"check", "diff-check"})

Owned = dict[str, dict[str, list[str]]]
Problems = list[tuple[str, str]]


def controls_data() -> dict[str, Any]:
    found: dict[str, Any] = conventions.data(DATA_FILE)
    return found


@cache
def subcommand_rules() -> dict[str, tuple[str, ...]]:
    found: dict[str, dict[str, None]] = {}
    for rule in catalogue_rules():
        for implementation in rule.get("implementation", []):
            found.setdefault(implementation["subcommand"], {})[rule["id"]] = None
    return {name: tuple(rules) for name, rules in found.items()}


def step_rules(step: str) -> tuple[str, ...]:
    return subcommand_rules().get(step.split()[0], ())


def pack_steps() -> dict[str, tuple[str, ...]]:
    return {
        step: tuple(entry["packs"])
        for step, entry in packs.steps().items()
        if entry["packs"]
    }


@cache
def ownable_rules() -> tuple[str, ...]:
    found = dict.fromkeys(controls_data()["controls"])
    for step in pack_steps():
        found.update(dict.fromkeys(step_rules(step)))
    return tuple(found)


def not_applicable(rule: str, pack: str) -> dict[str, str] | None:
    for key, by_pack in controls_data()["not_applicable"].items():
        family = key.endswith("*") and rule.startswith(key[:-1])
        if (key == rule or family) and pack in by_pack:
            reason: dict[str, str] = by_pack[pack]
            return reason
    return tree.not_applicable(rule).get(pack)


def implemented(rule: str, names: frozenset[str]) -> bool:
    return any(rule in subcommand_rules().get(name, ()) for name in names)


def harness_packs(rule: str) -> frozenset[str]:
    found = {
        pack
        for step, served in pack_steps().items()
        if rule in step_rules(step)
        for pack in served
    }
    if implemented(rule, STRUCTURE_SUBCOMMANDS):
        found.update(tree.structure_languages()["languages"])
    if implemented(rule, EVERY_PACK_SUBCOMMANDS):
        found.update(conventions.language_packs())
    return frozenset(pack for pack in found if not_applicable(rule, pack) is None)


def pack_controls(rule: str, pack: str) -> list[dict[str, Any]]:
    entry = controls_data()["controls"].get(rule, {})
    found: list[dict[str, Any]] = entry.get(pack, [])
    return found


def owned(config: dict[str, Any]) -> Owned:
    check = config.get("checkers", {}).get("check", {})
    declared = check.get("repo") if isinstance(check, dict) else None
    return declared if isinstance(declared, dict) else {}


def owns(found: Owned, pack: str | None, rule: str) -> bool:
    rules = found.get(pack) if pack is not None else None
    return isinstance(rules, dict) and rule in rules


def step_owned(step: str, found: Owned, present: frozenset[str]) -> bool:
    served = pack_steps().get(step)
    if not served:
        return False
    judged = [pack for pack in served if pack in present]
    return bool(judged) and all(
        owns(found, pack, rule) for pack in judged for rule in step_rules(step)
    )


def files_problem(value: object) -> str | None:
    if (
        isinstance(value, list)
        and value
        and all(isinstance(item, str) and item.strip() for item in value)
    ):
        return None
    return "must list the repo-relative files of the control that carries the rule"


def rule_problem(rule: str, pack: str) -> str | None:
    if rule not in ownable_rules():
        return f"is not a harness rule a repository control can carry; choose from {list(ownable_rules())}"
    reason = not_applicable(rule, pack)
    if reason is not None:
        return f"does not apply to the {pack} pack: {reason['reason']}"
    return None


def shape_problems(value: object, path: str) -> Problems:
    if not isinstance(value, dict) or not value:
        return [
            (
                path,
                'must map a language pack to its repo-carried rules: {"<pack>": '
                '{"<rule id>": ["<control file>", ...]}}',
            )
        ]
    problems: Problems = []
    for pack, rules in value.items():
        where = f"{path}.{pack}"
        if pack not in conventions.language_packs():
            problems.append((
                where,
                f"is not a language pack; choose from {list(conventions.language_packs())}",
            ))
            continue
        if not isinstance(rules, dict) or not rules:
            problems.append((where, "must map rule ids to the files that carry them"))
            continue
        for rule, files in rules.items():
            problem = rule_problem(rule, pack) or files_problem(files)
            if problem:
                problems.append((f"{where}.{rule}", problem))
    return problems


def lacking(found: Owned, present: frozenset[str]) -> str | None:
    absent = sorted(pack for pack in found if pack not in present)
    if not absent:
        return None
    have = sorted(present) or "no language pack"
    return (
        f"names language packs {absent} this repository lacks "
        f"(it has {have}); remove them"
    )
