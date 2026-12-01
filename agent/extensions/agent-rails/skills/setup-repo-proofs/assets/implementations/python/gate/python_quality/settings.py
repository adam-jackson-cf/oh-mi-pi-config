from __future__ import annotations

import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

PROOFS_FILE = "proofs.toml"
TABLE = "python_quality"


@dataclass(frozen=True)
class ScopeSettings:
    maintained_roots: tuple[str, ...] = ()
    skill_roots: tuple[str, ...] = ()


@dataclass(frozen=True)
class CodeRulesSettings:
    class_max_lines: int = 700
    class_max_instance_attributes: int = 12
    seam_subprocess_wrappers: Mapping[str, frozenset[str]] = field(default_factory=dict)
    adapter_import_allowlist: frozenset[str] = frozenset()
    dynamic_import_roots: tuple[str, ...] = ()
    contract_files: frozenset[str] = frozenset()


@dataclass(frozen=True)
class ScalabilitySettings:
    max_loop_depth: int = 2


@dataclass(frozen=True)
class FanoutLimits:
    architectural_max: int = 10
    large_module_nloc: int = 800
    large_module_architectural_max: int = 3


@dataclass(frozen=True)
class PythonQualitySettings:
    scope: ScopeSettings = field(default_factory=ScopeSettings)
    code_rules: CodeRulesSettings = field(default_factory=CodeRulesSettings)
    scalability: ScalabilitySettings = field(default_factory=ScalabilitySettings)
    fanout: FanoutLimits = field(default_factory=FanoutLimits)


def _fail(location: str, problem: str) -> SystemExit:
    return SystemExit(f"[python-quality-settings] {PROOFS_FILE} [{location}] {problem}")


def _table(parent: Mapping[str, object], key: str, location: str) -> Mapping[str, object]:
    value = parent.get(key, {})
    if not isinstance(value, dict):
        raise _fail(location, f"{key} must be a table")
    return value


def _reject_unknown(table: Mapping[str, object], allowed: set[str], location: str) -> None:
    unknown = sorted(set(table) - allowed)
    if unknown:
        raise _fail(location, f"has unknown keys: {', '.join(unknown)}; allowed keys: {', '.join(sorted(allowed))}")


def _integer(table: Mapping[str, object], key: str, default: int, location: str) -> int:
    value = table.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise _fail(location, f"{key} must be a non-negative integer, got {value!r}")
    return value


def _strings(table: Mapping[str, object], key: str, location: str) -> tuple[str, ...]:
    value = table.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise _fail(location, f"{key} must be an array of strings, got {value!r}")
    return tuple(value)


def _wrappers(table: Mapping[str, object], key: str, location: str) -> dict[str, frozenset[str]]:
    wrappers = _table(table, key, location)
    return {
        path: frozenset(_strings(wrappers, path, f"{location}.{key}"))
        for path in wrappers
    }


def _scope(table: Mapping[str, object]) -> ScopeSettings:
    return ScopeSettings(
        maintained_roots=_strings(table, "maintained_roots", TABLE),
        skill_roots=_skill_roots(table),
    )


def _skill_roots(table: Mapping[str, object]) -> tuple[str, ...]:
    roots = _strings(table, "skill_roots", TABLE)
    if any(root.strip("/") in ("", ".") for root in roots):
        raise _fail(TABLE, "skill_roots must name skill folders, never the repository root; use maintained_roots for that")
    return roots


def _code_rules(parent: Mapping[str, object]) -> CodeRulesSettings:
    location = f"{TABLE}.code_rules"
    table = _table(parent, "code_rules", TABLE)
    defaults = CodeRulesSettings()
    _reject_unknown(table, set(CodeRulesSettings.__dataclass_fields__), location)
    return CodeRulesSettings(
        class_max_lines=_integer(table, "class_max_lines", defaults.class_max_lines, location),
        class_max_instance_attributes=_integer(
            table, "class_max_instance_attributes", defaults.class_max_instance_attributes, location
        ),
        seam_subprocess_wrappers=_wrappers(table, "seam_subprocess_wrappers", location),
        adapter_import_allowlist=frozenset(_strings(table, "adapter_import_allowlist", location)),
        dynamic_import_roots=_strings(table, "dynamic_import_roots", location),
        contract_files=frozenset(_strings(table, "contract_files", location)),
    )


def _scalability(parent: Mapping[str, object]) -> ScalabilitySettings:
    location = f"{TABLE}.scalability"
    table = _table(parent, "scalability", TABLE)
    _reject_unknown(table, set(ScalabilitySettings.__dataclass_fields__), location)
    return ScalabilitySettings(
        max_loop_depth=_integer(table, "max_loop_depth", ScalabilitySettings.max_loop_depth, location)
    )


def _fanout(parent: Mapping[str, object]) -> FanoutLimits:
    location = f"{TABLE}.fanout"
    table = _table(parent, "fanout", TABLE)
    defaults = FanoutLimits()
    _reject_unknown(table, set(FanoutLimits.__dataclass_fields__), location)
    return FanoutLimits(
        architectural_max=_integer(table, "architectural_max", defaults.architectural_max, location),
        large_module_nloc=_integer(table, "large_module_nloc", defaults.large_module_nloc, location),
        large_module_architectural_max=_integer(
            table, "large_module_architectural_max", defaults.large_module_architectural_max, location
        ),
    )


def _read_table(repo_root: Path) -> Mapping[str, object]:
    path = repo_root / PROOFS_FILE
    if not path.is_file():
        return {}
    try:
        document = tomllib.loads(path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise SystemExit(f"[python-quality-settings] cannot read {PROOFS_FILE}: {error}; fix the file") from error
    return _table(document, TABLE, "top level")


def parse_settings(table: Mapping[str, object]) -> PythonQualitySettings:
    _reject_unknown(table, {"maintained_roots", "skill_roots", "code_rules", "scalability", "fanout"}, TABLE)
    return PythonQualitySettings(
        scope=_scope(table),
        code_rules=_code_rules(table),
        scalability=_scalability(table),
        fanout=_fanout(table),
    )


def load_settings(repo_root: Path) -> PythonQualitySettings:
    return parse_settings(_read_table(repo_root))
