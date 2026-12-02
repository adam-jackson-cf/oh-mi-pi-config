from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from guardrails.commands.adapters import owned_source
from guardrails.commands.adapters.go.dialect import vocabulary
from guardrails.commands.adapters.go.ownership import GO_MOD, GoModules, under
from guardrails.commands.adapters.go.tiers import flag_value
from guardrails.commands.adapters.go.toolchain import NAME, selector_arguments
from guardrails.context.config.adapter_declarations import adapter_tiers, as_texts
from guardrails.context.config.house_style import apply_exceptions
from guardrails.foundation.findings import Finding
from guardrails.foundation.source import go as go_source, tree

if TYPE_CHECKING:
    from ast_grep_py import SgNode

RULE = "TEST.fast-tier-isolation"
TAGS = re.compile(r"[\w.]+")


def tier_tags(config: dict[str, Any]) -> frozenset[str]:
    tags: set[str] = set()
    for tier, spec in adapter_tiers(config, NAME).items():
        if tier == "t1":
            continue
        value = flag_value(selector_arguments(str(spec.get("selector", ""))), "-tags")
        tags.update(item for item in re.split(r"[,\s]+", value or "") if item)
    return frozenset(tags)


def constraint_tags(root: SgNode) -> frozenset[str]:
    return frozenset(
        tag
        for node in root.children()
        if node.kind() == "comment"
        and (constraint := go_source.BUILD.fullmatch(node.text())) is not None
        for tag in TAGS.findall(constraint.group(1))
    )


def forbidden(import_path: str) -> bool:
    guard = vocabulary()["fast_tier"]
    return import_path in guard["imports"] or any(
        import_path == item or import_path.startswith(item + "/")
        for item in guard["import_trees"]
    )


@dataclass
class Packages:
    repo: Path
    tracked: Collection[str]
    modules: GoModules
    imports: dict[str, list[str]] = field(default_factory=dict)

    def folder_imports(self, folder: str) -> list[str]:
        if folder not in self.imports:
            found: list[str] = []
            for path in sorted(self.tracked):
                pure = PurePosixPath(path)
                if (
                    pure.parent.as_posix() != folder
                    or not go_source.built_path(path)
                    or go_source.is_test_file(path)
                ):
                    continue
                try:
                    root = tree.tolerant_tree(tree.read(self.repo, path), "go")
                except (OSError, UnicodeError, tree.SourceError):
                    continue
                found.extend(item.path for item in go_source.imports(root))
            self.imports[folder] = found
        return self.imports[folder]

    def reached(self, importer: str, import_path: str) -> tuple[str, str] | None:
        pending = [(import_path, importer)]
        seen: set[str] = set()
        while pending:
            current, source = pending.pop(0)
            folder = self.modules.folder(source, current)
            if folder is None or current in seen:
                continue
            seen.add(current)
            anchor = f"{folder}/{GO_MOD}"
            for item in self.folder_imports(folder):
                if forbidden(item):
                    return item, current
                pending.append((item, anchor))
        return None


def fast_tier_file(path: str, root: SgNode, config: dict[str, Any]) -> bool:
    spec = adapter_tiers(config, NAME).get("t1")
    if spec is None or not go_source.is_test_file(path):
        return False
    locations = [
        item.strip().removeprefix("./").rstrip("/") or "."
        for item in as_texts(spec.get("location"))
    ]
    if not any(under(path, location) for location in locations or ["."]):
        return False
    return not constraint_tags(root) & tier_tags(config)


def isolation_findings(
    path: str, root: SgNode, config: dict[str, Any], packages: Packages
) -> list[Finding]:
    if not fast_tier_file(path, root, config):
        return []
    found = []
    for item in go_source.imports(root):
        if forbidden(item.path):
            reach = "process creation or the network"
        else:
            reached = packages.reached(path, item.path)
            if reached is None:
                continue
            reach = f"{reached[0]} through {reached[1]}"
        found.append(
            Finding(
                RULE,
                path,
                f"line {item.line}: T1 test imports {item.path}, which reaches {reach}",
                vocabulary()["fixes"][RULE],
            )
        )
    return found


def lint(repo: Path, config: dict[str, Any], paths: list[str]) -> list[Finding]:
    tracked = owned_source.repository_paths(repo)
    chosen = owned_source.repository_paths(repo, paths) if paths else tracked
    packages = Packages(repo, tracked, GoModules(repo, set(tracked)))
    findings = []
    for path in sorted(chosen):
        if not go_source.built_path(path) or not go_source.is_test_file(path):
            continue
        try:
            root = tree.parse(path, tree.read(repo, path))
        except (OSError, UnicodeError, tree.SourceError):
            continue
        findings.extend(isolation_findings(path, root, config, packages))
    return apply_exceptions(findings, config)
