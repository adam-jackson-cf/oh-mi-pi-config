from __future__ import annotations

import posixpath
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from guardrails.commands.adapters import hook_vocabulary, owned_source
from guardrails.commands.adapters.bats.syntax import (
    Script,
    commands,
    parse,
    statements,
    vocabulary,
    walk,
)
from guardrails.context.config.house_style import apply_exceptions
from guardrails.context.config.suite_files import adapter_suite, in_suite
from guardrails.foundation import conventions
from guardrails.foundation.findings import Finding
from guardrails.foundation.source import tree

if TYPE_CHECKING:
    from ast_grep_py import SgNode

NAME = "bats"
SELF_MOCKING = "TEST.no-self-mocking"
EVASION = "TEST.no-evasion"
HOOKS = "TEST.no-test-hooks"
FIXES = {
    SELF_MOCKING: "call the owned script's functions unchanged; fake only the commands it runs, through its documented arguments or PATH",
    EVASION: "make the test run and pass, or record an owner-approved exception",
    HOOKS: "remove the hook; tests must exercise the production path unchanged",
}
LOAD_SUFFIX = ".bash"


@dataclass(frozen=True)
class Shell:
    path: str
    script: Script


def line(node: SgNode) -> int:
    return node.range().start.line + 1


def finding(rule: str, path: str, node: SgNode, message: str) -> Finding:
    return Finding(rule, path, f"line {line(node)}: {message}", FIXES[rule])


def shell_files(paths: list[str]) -> list[str]:
    return sorted(
        path for path in paths if conventions.for_path(path)["name"] == "shell"
    )


def defined_functions(root: SgNode) -> dict[str, SgNode]:
    found = {}
    for node in walk(root):
        name = node.field("name") if node.kind() == "function_definition" else None
        if name is not None:
            found[name.text()] = node
    return found


def word(node: SgNode) -> str:
    return "".join(
        item.text()
        for item in walk(node)
        if item.is_leaf() and item.kind() not in {'"', "'"}
    )


def sourced(path: str, script: Script, tracked: set[str]) -> set[str]:
    found = set()
    loaders = set(vocabulary()["source_commands"])
    for command, name in commands(script.root):
        arguments = command.field_children("argument")
        if name not in loaders or not arguments:
            continue
        target = arguments[0].text().strip("\"'")
        for prefix in vocabulary()["directory_prefixes"]:
            target = target.removeprefix(prefix)
        folder = PurePosixPath(path).parent.as_posix()
        for candidate in (target, target + LOAD_SUFFIX):
            resolved = posixpath.normpath(posixpath.join(folder, candidate))
            if resolved in tracked:
                found.add(resolved)
    return found


def called(root: SgNode) -> list[str]:
    callers = set(vocabulary()["call_commands"])
    found = []
    for command, name in commands(root):
        found.append(name)
        arguments = command.field_children("argument")
        if name in callers and arguments:
            found.append(arguments[0].text())
    return found


def evasion(shell: Shell) -> list[Finding]:
    found = []
    skip = vocabulary()["skip_command"]
    for test in shell.script.tests:
        first = next(iter(statements(shell.script.body(test))), None)
        if first is not None and first.kind() == "command":
            name = first.field("name")
            if name is not None and name.text() == skip:
                found.append(
                    finding(EVASION, shell.path, first, f"static skip in {test.name!r}")
                )
    retries = set(vocabulary()["retry_variables"])
    for node in walk(shell.script.root):
        name = node.field("name") if node.kind() == "variable_assignment" else None
        if name is not None and name.text() in retries:
            found.append(
                finding(
                    EVASION, shell.path, node, f"retries until green ({node.text()})"
                )
            )
    return found


def self_mocking(
    shell: Shell, owned: Mapping[str, Shell], tracked: set[str]
) -> list[Finding]:
    owned_names: dict[str, str] = {}
    for target in sourced(shell.path, shell.script, tracked):
        if target in owned:
            owned_names.update(
                (name, target) for name in defined_functions(owned[target].script.root)
            )
    return [
        finding(
            SELF_MOCKING,
            shell.path,
            node,
            f"redefines {name} from owned {owned_names[name]}",
        )
        for name, node in defined_functions(shell.script.root).items()
        if name in owned_names
    ]


def marker_reads(shell: Shell) -> list[Finding]:
    root = shell.script.root
    markers = {
        assigned.text(): value
        for node in walk(root)
        if node.kind() == "variable_assignment"
        and (assigned := node.field("name")) is not None
        and (value := node.field("value")) is not None
        and hook_vocabulary.matches("marker_name", word(value))
    }
    found = []
    for node in walk(root):
        if node.kind() not in {"simple_expansion", "expansion"}:
            continue
        variable = next(
            (item for item in walk(node) if item.kind() == "variable_name"), None
        )
        if variable is None:
            continue
        indirect = any(item.text() == "!" for item in node.children())
        if hook_vocabulary.matches("marker_name", variable.text()) or (
            indirect and variable.text() in markers
        ):
            found.append(
                finding(
                    HOOKS,
                    shell.path,
                    node,
                    f"production code reads a test marker ({node.text()})",
                )
            )
    found.extend(
        finding(
            HOOKS,
            shell.path,
            node,
            f"production code declares a test-only hook ({name})",
        )
        for name, node in defined_functions(root).items()
        if hook_vocabulary.hook_phrase(name)
    )
    return found


def test_only(
    reported: set[str],
    shells: Mapping[str, Shell],
    is_test: Any,
    tracked: set[str],
    public: set[tuple[str, str]],
) -> list[Finding]:
    definitions = {
        path: defined_functions(shell.script.root) for path, shell in shells.items()
    }
    used: dict[tuple[str, str], set[bool]] = {}
    for path, shell in shells.items():
        reachable = [path, *sorted(sourced(path, shell.script, tracked))]
        for name in called(shell.script.root):
            owner = next(
                (item for item in reachable if name in definitions.get(item, {})), None
            )
            if owner is not None:
                used.setdefault((owner, name), set()).add(is_test(path))
    return [
        finding(HOOKS, path, node, f"production function {name} is used only by tests")
        for path in sorted(reported)
        for name, node in definitions[path].items()
        if used.get((path, name)) == {True} and (path, name) not in public
    ]


def lint(
    repo: Path,
    config: dict[str, Any],
    paths: list[str],
    *,
    inventory: list[str] | None = None,
) -> list[Finding]:
    points = owned_source.configured_entry_points(config)
    if isinstance(points, Finding):
        return [points]
    roots = tuple(point.package.rstrip("/") for point in points)
    suite = adapter_suite(config, NAME)

    def is_test(path: str) -> bool:
        return in_suite(path, suite)

    def owned_path(path: str) -> bool:
        return any(
            root in {"", "."} or path == root or path.startswith(root + "/")
            for root in roots
        )

    tracked = owned_source.repository_paths(repo, inventory)
    chosen = set(
        shell_files(owned_source.repository_paths(repo, paths) if paths else tracked)
    )
    shells: dict[str, Shell] = {}
    findings = []
    for path in shell_files(tracked):
        test = is_test(path)
        if not test and not owned_path(path):
            continue
        try:
            shells[path] = Shell(path, parse(tree.read(repo, path)))
        except owned_source.READ_ERRORS as error:
            if path in chosen:
                findings.append(owned_source.unparseable(path, error, test=test))
    owned = {path: shell for path, shell in shells.items() if not is_test(path)}
    for path in sorted(chosen & shells.keys()):
        shell = shells[path]
        if is_test(path):
            findings.extend([
                *evasion(shell),
                *self_mocking(shell, owned, set(tracked)),
            ])
        else:
            findings.extend(marker_reads(shell))
    public = {(point.module, point.symbol) for point in points}
    findings.extend(
        test_only(chosen & owned.keys(), shells, is_test, set(tracked), public)
    )
    return apply_exceptions(findings, config)
