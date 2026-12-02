from __future__ import annotations

import copy
import json
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

from guardrails.commands.init.native_languages import TsconfigError, jsonc
from guardrails.context.config import ownership, packs
from guardrails.foundation import conventions
from guardrails.foundation.findings import catalogue_rules
from guardrails.foundation.inventory import InventoryError

ERROR_LEVELS = ("error", "deny", 2)
TOML_SUFFIX = ".toml"
YAML_SUFFIXES = (".yml", ".yaml")
GOLANGCI_VERSION = "2"

Carried = tuple[list[str] | None, str | None]


class UnreadableConfigError(ValueError):
    pass


def layout_path(paths: list[str], layout: str) -> str | None:
    return next(
        (path for path in paths if path == layout or path.endswith(f"/{layout}")),
        None,
    )


def catalogue_value(rule_id: str) -> Any:
    rule = next(rule for rule in catalogue_rules() if rule["id"] == rule_id)
    return rule["contract"]["value"]


def read_config(repo: Path, name: str) -> dict[str, Any]:
    if name.endswith(YAML_SUFFIXES):
        raise UnreadableConfigError(
            "init reads JSON and TOML configs only; convert it or record the rule "
            "through init --settings"
        )
    try:
        text = (repo / name).read_text(encoding="utf-8")
        data = tomllib.loads(text) if name.endswith(TOML_SUFFIX) else jsonc(text)
    except (OSError, UnicodeError, TsconfigError, tomllib.TOMLDecodeError) as error:
        raise UnreadableConfigError(str(error)) from error
    if not isinstance(data, dict):
        raise UnreadableConfigError("it is not an object")
    return data


def mapping(value: object, key: str) -> dict[str, Any]:
    found = value.get(key) if isinstance(value, dict) else None
    return found if isinstance(found, dict) else {}


def listing(value: object, key: str) -> list[Any]:
    found = value.get(key) if isinstance(value, dict) else None
    return found if isinstance(found, list) else []


def checker_control(repo: Path, paths: list[str], control: dict[str, Any]) -> Carried:
    found = layout_path(paths, control["path"])
    return ([found], None) if found else (None, None)


def looser_options(
    name: str, rule: str, setting: object, wanted: list[Any]
) -> str | None:
    options = setting[1] if isinstance(setting, list) and len(setting) > 1 else {}
    limits = wanted[1] if len(wanted) > 1 and isinstance(wanted[1], dict) else {}
    for key, limit in limits.items():
        value = options.get(key) if isinstance(options, dict) else None
        if not isinstance(value, int) or isinstance(value, bool) or value > limit:
            return f"{name} sets {rule} {key} to {value}, not at most the catalogue's {limit}"
    return None


def lint_rule(repo: Path, paths: list[str], control: dict[str, Any]) -> Carried:
    name = next((name for name in control["files"] if name in paths), None)
    if name is None:
        return None, None
    rule, plugin = control["rule"], control["plugin"]
    try:
        data = read_config(repo, name)
    except UnreadableConfigError as error:
        return None, f"{name} not read: {error}"
    setting = mapping(data, "rules").get(rule)
    level = setting[0] if isinstance(setting, list) and setting else setting
    if level not in ERROR_LEVELS:
        return None, f"{name} does not enable {rule} at error"
    if plugin not in listing(data, "plugins"):
        return None, f"{name} does not load the {plugin} plugin {rule} needs"
    looser = looser_options(name, rule, setting, catalogue_value(control["catalogue"]))
    return (None, looser) if looser else ([name], None)


def forbid_patterns(settings: dict[str, Any]) -> set[str]:
    return {
        str(item.get("pattern") if isinstance(item, dict) else item)
        for item in listing(settings, "forbid")
    }


def forbidigo_carries(settings: dict[str, Any], control: dict[str, Any]) -> bool:
    wanted = {item["pattern"] for item in catalogue_value(control["catalogue"])}
    return wanted <= forbid_patterns(settings)


def depguard_carries(settings: dict[str, Any], control: dict[str, Any]) -> bool:
    return any(listing(rule, "deny") for rule in mapping(settings, "rules").values())


LINTER_SETTINGS: dict[str, Callable[[dict[str, Any], dict[str, Any]], bool]] = {
    "forbidigo": forbidigo_carries,
    "depguard": depguard_carries,
}


def golangci_linter(repo: Path, paths: list[str], control: dict[str, Any]) -> Carried:
    name = next((name for name in control["files"] if name in paths), None)
    if name is None:
        return None, None
    linter = control["linter"]
    try:
        data = read_config(repo, name)
    except UnreadableConfigError as error:
        return None, f"{name} not read: {error}"
    if str(data.get("version")) != GOLANGCI_VERSION:
        return None, f"{name} is not a version {GOLANGCI_VERSION} golangci-lint config"
    linters = mapping(data, "linters")
    enabled = linter in listing(linters, "enable") or (
        linters.get("default") == "all" and linter not in listing(linters, "disable")
    )
    if not enabled:
        return None, f"{name} does not enable {linter}"
    settings = mapping(mapping(linters, "settings"), linter)
    if not LINTER_SETTINGS[linter](settings, control):
        return None, f"{name} enables {linter} without the settings that carry the rule"
    return [name], None


CONTROL_KINDS: dict[str, Callable[[Path, list[str], dict[str, Any]], Carried]] = {
    "checker": checker_control,
    "lint-rule": lint_rule,
    "golangci-linter": golangci_linter,
}


def wanted_control(control: dict[str, Any]) -> str:
    if control["kind"] == "lint-rule":
        value = json.dumps(catalogue_value(control["catalogue"]))
        return (
            f"{control['rule']} {value} with the {control['plugin']} plugin in "
            f"{' or '.join(control['files'])}"
        )
    return f"the {control['linter']} linter in {' or '.join(control['files'])}"


def carried(
    repo: Path, paths: list[str], controls: list[dict[str, Any]]
) -> tuple[list[str] | None, list[str]]:
    notes = []
    for control in controls:
        files, note = CONTROL_KINDS[control["kind"]](repo, paths, control)
        if files:
            return files, []
        if note:
            notes.append(note)
    return None, notes


def run_rules(settings: dict[str, Any]) -> set[str]:
    listed = settings.get("run")
    run = listed if isinstance(listed, list) else []
    return {rule for step in run for rule in ownership.step_rules(str(step))}


def recorded(
    repo: Path, paths: list[str], found: ownership.Owned, pack: str, rule: str
) -> str | None:
    if ownership.owns(found, pack, rule):
        return None
    controls = ownership.pack_controls(rule, pack)
    files, notes = carried(repo, paths, controls)
    if files:
        found.setdefault(pack, {})[rule] = files
        return (
            f"init: checkers.check.repo.{pack}.{rule}: the repository's own "
            f"{', '.join(files)} carries this rule"
        )
    if pack not in ownership.harness_packs(rule):
        fix = "; ".join(notes) or f"add {wanted_control(controls[0])}"
        return (
            f"init: {pack} {rule}: no repository control carries it and no "
            f"guardrails check judges it; {fix}"
        )
    if notes:
        return f"init: {pack} {rule}: guardrails check judges it; {'; '.join(notes)}"
    return None


def drafted_checkers(repo: Path, checkers: object) -> tuple[object, list[str]]:
    if not isinstance(checkers, dict):
        return checkers, []
    try:
        paths = packs.owned_paths(repo, {"checkers": checkers})
        present = packs.packs_of(repo, paths)
    except InventoryError as error:
        return checkers, [f"init: repository controls not read: {error}"]
    check = checkers.get("check")
    settings = dict(check) if isinstance(check, dict) else {}
    found = copy.deepcopy(ownership.owned({"checkers": checkers}))
    chosen = run_rules(settings)
    lines = [
        line
        for rule, entry in ownership.controls_data()["controls"].items()
        for pack in conventions.language_packs()
        if pack in entry and pack in present and rule not in chosen
        if (line := recorded(repo, paths, found, pack, rule)) is not None
    ]
    if found == ownership.owned({"checkers": checkers}):
        return checkers, lines
    return {**checkers, "check": {**settings, "repo": found}}, lines
