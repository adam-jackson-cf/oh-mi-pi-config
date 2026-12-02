from __future__ import annotations

import configparser
import json
import re
import subprocess
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from guardrails.context.changes import DiffError, file_at, git
from guardrails.context.config import packs
from guardrails.context.config.reader import checker_settings
from guardrails.foundation import conventions
from guardrails.foundation.findings import catalogue_rules
from guardrails.foundation.inventory import as_list, matches_any
from guardrails.foundation.source.tree import SourceError, parse, tolerant_tree
from guardrails.host.process import run_bytes

if TYPE_CHECKING:
    from ast_grep_py import SgNode

WRAPPERS = frozenset({
    "parenthesized_expression",
    "as_expression",
    "satisfies_expression",
    "non_null_expression",
})
CONFIG_CALLS = frozenset({"defineConfig", "defineProject"})
OPEN_MEMBERS = frozenset({
    "spread_element",
    "shorthand_property_identifier",
    "method_definition",
})
YAML_NUMBERS = frozenset({"integer_scalar", "float_scalar"})


class TreeError(ValueError):
    pass


@dataclass(frozen=True)
class Opaque:
    text: str


class OpenObject(dict[str, Any]):
    def __init__(self, text: str) -> None:
        super().__init__()
        self.text = text


def number(raw: object) -> float | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    if isinstance(raw, str):
        try:
            return float(raw.strip())
        except ValueError:
            return None
    return None


def read_tree(fmt: str, path: str, text: str) -> Any:
    readers = {
        "toml": toml_tree,
        "ini": ini_tree,
        "json": json_tree,
        "yaml": yaml_tree,
        "script": script_tree,
    }
    return readers[fmt](path, text)


def toml_tree(path: str, text: str) -> Any:
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise TreeError(f"is not valid TOML: {error}") from error


def ini_tree(path: str, text: str) -> Any:
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read_string(text, source=path)
    except configparser.Error as error:
        raise TreeError(f"is not valid INI: {error}") from error
    return {name: dict(parser[name]) for name in parser.sections()}


def json_tree(path: str, text: str) -> Any:
    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        raise TreeError(f"is not valid JSON: {error}") from error


def yaml_tree(path: str, text: str) -> Any:
    root = tolerant_tree(text, "yaml")
    if root.find(kind="ERROR") is not None:
        raise TreeError("is not valid YAML")
    document = root.find(kind="document")
    return {} if document is None else yaml_value(document)


def named_children(node: SgNode) -> list[SgNode]:
    return [child for child in node.children() if child.is_named()]


def yaml_wrapped(node: SgNode) -> Any:
    values = [c for c in named_children(node) if c.kind() not in {"tag", "anchor"}]
    return yaml_value(values[0]) if values else None


def yaml_mapping(node: SgNode) -> Any:
    return {
        str(yaml_value(key)): yaml_value(value)
        for pair in named_children(node)
        if pair.kind() in {"block_mapping_pair", "flow_pair"}
        and (key := pair.child(0)) is not None
        and (value := pair.child(2)) is not None
    }


def yaml_plain(node: SgNode) -> Any:
    named = named_children(node)
    return yaml_scalar(named[0] if named else node)


YAML_READERS: dict[str, Callable[[SgNode], Any]] = {
    "document": yaml_wrapped,
    "block_node": yaml_wrapped,
    "flow_node": yaml_wrapped,
    "block_sequence_item": yaml_wrapped,
    "block_mapping": yaml_mapping,
    "flow_mapping": yaml_mapping,
    "block_sequence": lambda node: [yaml_value(c) for c in named_children(node)],
    "flow_sequence": lambda node: [yaml_value(c) for c in named_children(node)],
    "plain_scalar": yaml_plain,
    "double_quote_scalar": lambda node: node.text()[1:-1],
    "single_quote_scalar": lambda node: node.text()[1:-1],
    "block_scalar": lambda node: node.text(),
}


def yaml_value(node: SgNode) -> Any:
    reader = YAML_READERS.get(node.kind())
    return Opaque(node.text()) if reader is None else reader(node)


def yaml_scalar(node: SgNode) -> Any:
    text = node.text()
    kind = node.kind()
    if kind in YAML_NUMBERS:
        return number(text)
    if kind == "boolean_scalar":
        return text.lower() == "true"
    if kind == "null_scalar":
        return None
    return text


def script_tree(path: str, text: str) -> Any:
    try:
        root = parse(path, text)
    except SourceError as error:
        raise TreeError(str(error)) from error
    exported = root.find(pattern="export default $VALUE") or root.find(
        pattern="module.exports = $VALUE"
    )
    value = None if exported is None else exported.get_match("VALUE")
    found = None if value is None else unwrap(value)
    if found is None or found.kind() != "object":
        raise TreeError("exports no object literal, so it is not statically readable")
    return script_value(found)


def unwrap(node: SgNode) -> SgNode:
    if node.kind() in WRAPPERS:
        inner = next((child for child in node.children() if child.is_named()), None)
        return node if inner is None else unwrap(inner)
    if node.kind() == "call_expression":
        callee = node.field("function")
        arguments = node.field("arguments")
        first = (
            None
            if arguments is None
            else next((c for c in arguments.children() if c.is_named()), None)
        )
        if callee is not None and callee.text() in CONFIG_CALLS and first is not None:
            return unwrap(first)
    return node


def script_value(node: SgNode) -> Any:
    node = unwrap(node)
    kind = node.kind()
    if kind == "object":
        return script_object(node)
    if kind == "array":
        return [script_value(child) for child in node.children() if child.is_named()]
    if kind == "number":
        return number(node.text())
    if kind in {"true", "false"}:
        return kind == "true"
    if kind == "string" or (
        kind == "template_string" and node.find(kind="template_substitution") is None
    ):
        return "".join(
            child.text()
            for child in node.children()
            if child.kind() == "string_fragment"
        )
    return Opaque(node.text())


def script_object(node: SgNode) -> dict[str, Any]:
    members = [child for child in node.children() if child.is_named()]
    found: dict[str, Any] = (
        OpenObject(node.text())
        if any(open_member(member) for member in members)
        else {}
    )
    for member in members:
        key = member.field("key") if member.kind() == "pair" else None
        if key is None or key.kind() == "computed_property_name":
            continue
        value = member.field("value")
        name = script_value(key) if key.kind() == "string" else key.text()
        found[str(name)] = None if value is None else script_value(value)
    return found


def open_member(member: SgNode) -> bool:
    if member.kind() in OPEN_MEMBERS:
        return True
    key = member.field("key") if member.kind() == "pair" else None
    return key is not None and key.kind() == "computed_property_name"


Found = list[tuple[tuple[str, ...], Any]]


def lookup(tree: Any, path: list[str]) -> Found:
    found: Found = []

    def walk(value: Any, rest: list[str], trail: tuple[str, ...]) -> None:
        if not rest:
            found.append((trail, value))
            return
        if not isinstance(value, dict):
            return
        for key in [key for key in value if fnmatchcase(key, rest[0])]:
            if isinstance(value, OpenObject):
                found.append(((*trail, key, *rest[1:]), Opaque(value.text)))
                continue
            walk(value[key], rest[1:], (*trail, key))

    walk(tree, path, ())
    return found


PROOFS_FILE = "proofs.toml"
PROOFS_FLOOR = ["coverage", "floor"]
FLOOR_RULE = "TEST.coverage-floor"
RATCHET_RULE = "TEST.coverage-ratchet"
GIT_TIMEOUT_S = 60

Reader = Callable[[str], str | None]


@dataclass(frozen=True)
class Floor:
    file: str
    setting: str
    raw: object

    @property
    def value(self) -> float | None:
        return number(self.raw)


@dataclass
class PackCoverage:
    pack: str
    floors: list[Floor] = field(default_factory=list)
    settings: dict[tuple[str, str], tuple[str, ...]] = field(default_factory=dict)
    markers: list[str] = field(default_factory=list)
    problems: list[tuple[str, str]] = field(default_factory=list)


def minimum_floor() -> float:
    rule = next(rule for rule in catalogue_rules() if rule["id"] == FLOOR_RULE)
    return float(rule["contract"]["minimum_floor_percent"])


def owns(paths: list[str], layout: str) -> bool:
    return any(path == layout or path.endswith(f"/{layout}") for path in paths)


def harness_packs(repo: Path, config: dict[str, Any], rule: str) -> list[str]:
    paths = packs.owned_paths(repo, config)
    present = packs.packs_of(repo, paths)
    return [
        pack
        for pack in conventions.language_packs()
        if pack in present
        and not all(
            owns(paths, layout)
            for layout in conventions.coverage(pack)["repo_checkers"][rule]
        )
    ]


def proofs_packs(repo: Path, config: dict[str, Any]) -> frozenset[str]:
    present = packs.repo_packs(repo, config)
    return frozenset(
        pack
        for pack in conventions.language_packs()
        if pack in present and conventions.coverage(pack)["floor_in_proofs"]
    )


def items(value: object) -> tuple[str, ...]:
    if value is None or value is False:
        return ()
    if isinstance(value, Opaque):
        return (value.text,)
    if isinstance(value, dict):
        return (json.dumps(value, sort_keys=True, default=str),)
    raw = (
        [str(item) for item in value]
        if isinstance(value, list)
        else str(value).splitlines()
    )
    return tuple(sorted({item.strip() for item in raw if item.strip()}))


def revision_reader(repo: Path, revision: str) -> Reader:
    root = set(git(repo, "ls-tree", "-z", "--name-only", revision).split("\0"))
    cache: dict[str, str | None] = {}

    def read(path: str) -> str | None:
        if "/" not in path and path not in root:
            return None
        if path not in cache:
            cache[path] = file_at(repo, revision, path)
        return cache[path]

    return read


def proofs_floor(read: Reader) -> tuple[Floor | None, list[tuple[str, str]]]:
    text = read(PROOFS_FILE)
    if text is None:
        return None, []
    try:
        tree = read_tree("toml", PROOFS_FILE, text)
    except TreeError as error:
        return None, [(PROOFS_FILE, str(error))]
    found = lookup(tree, PROOFS_FLOOR)
    if not found:
        return None, []
    return Floor(PROOFS_FILE, "[coverage] floor", found[0][1]), []


def config_coverage(pack: str, read: Reader) -> PackCoverage:
    coverage = PackCoverage(pack)
    for entry in conventions.coverage(pack)["configs"]:
        for name in entry["files"]:
            text = read(name)
            if text is None:
                continue
            try:
                tree = read_tree(entry["format"], name, text)
            except TreeError as error:
                coverage.problems.append((name, str(error)))
                continue
            add_config(coverage, entry, name, tree)
    return coverage


def add_config(
    coverage: PackCoverage, entry: dict[str, Any], name: str, tree: Any
) -> None:
    gate = entry.get("floor_gate")
    gated = gate is None or any(value is not False for _, value in lookup(tree, gate))
    if gated:
        coverage.floors.extend(
            Floor(name, ".".join(trail), value)
            for trail, value in lookup(tree, entry["floor"])
        )
    for path in entry["exclusions"]:
        for trail, value in lookup(tree, path):
            if found := items(value):
                coverage.settings[(name, ".".join(trail))] = found
    for path in entry.get("markers", []):
        for _, value in lookup(tree, path):
            coverage.markers.extend(items(value))


def owned_mentions(
    repo: Path, config: dict[str, Any], revision: str, word: str
) -> list[str]:
    command = ["git", "-C", str(repo), "grep", "-z", "-I", "-l", "-F", "-e", word]
    try:
        result = run_bytes(
            [*command, revision, "--"], check=False, timeout=GIT_TIMEOUT_S
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise DiffError(f"cannot run git grep: {error}") from error
    if result.returncode not in (0, 1):
        raise DiffError(
            result.stderr.decode(errors="replace").strip() or "git grep failed"
        )
    listing = result.stdout.decode(errors="replace")
    excluded = as_list(checker_settings(config, "check").get("exclude"))
    prefix = f"{revision}:"
    paths = [entry.removeprefix(prefix) for entry in listing.split("\0") if entry]
    return [
        path
        for path in paths
        if not conventions.ignored_path(path)
        and not matches_any(path, excluded)
        and not is_test_source(path)
    ]


def is_test_source(path: str) -> bool:
    name = PurePosixPath(path).name
    return any(
        fnmatchcase(name, pattern) for pattern in conventions.test_patterns(path)
    )


def command_coverage(pack: str, read: Reader, paths: list[str]) -> PackCoverage:
    coverage = PackCoverage(pack)
    facts = conventions.coverage(pack).get("command_flags")
    if facts is None:
        return coverage
    flag = re.compile(facts["flag"])
    values: dict[tuple[str, str], set[str]] = {}
    for path in paths:
        text = read(path) or ""
        for line in re.sub(r"\\\r?\n", " ", text).splitlines():
            if facts["command"] not in line:
                continue
            for match in flag.finditer(line):
                name, value = match.group(1), match.group(2) or ""
                values.setdefault((path, f"--{name}"), set()).add(value)
                if name in facts["marker_flags"]:
                    coverage.markers.extend(
                        item.strip() for item in value.split(",") if item.strip()
                    )
    coverage.settings = {key: tuple(sorted(found)) for key, found in values.items()}
    return coverage


def pack_coverage(
    repo: Path, config: dict[str, Any], pack: str, revision: str, read: Reader
) -> PackCoverage:
    coverage = config_coverage(pack, read)
    facts = conventions.coverage(pack).get("command_flags")
    if facts is not None:
        paths = owned_mentions(repo, config, revision, facts["command"])
        commands = command_coverage(pack, read, paths)
        coverage.settings.update(commands.settings)
        coverage.markers.extend(commands.markers)
    return coverage
