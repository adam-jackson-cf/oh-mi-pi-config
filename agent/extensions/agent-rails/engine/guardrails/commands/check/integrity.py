from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from guardrails.commands.check import placeholder_bodies, product_code
from guardrails.context.changes import (
    Change,
    DiffError,
    commit_base,
    file_at,
    git,
    name_changes,
    parse_range,
    range_finding,
)
from guardrails.context.config.house_style import apply_exceptions
from guardrails.foundation import conventions
from guardrails.foundation.findings import Finding
from guardrails.foundation.source import comments, python, tree

if TYPE_CHECKING:
    from ast_grep_py import SgNode

COMMENTS = "CODE.no-comments"
PLACEHOLDERS = "CODE.no-placeholder-bodies"
MOCKS = "CODE.no-product-mocks"
DIRECTIVE = re.compile(
    r"^(?:noqa\b|type:\s*ignore\b|pyright:|fmt:\s*(?:off|on)\b|ruff:|isort:|"
    r"pylint:|eslint-|@ts-(?:expect-error|ignore|nocheck)\b|prettier-ignore\b|"
    r"biome-ignore\b|go:(?:build|embed|generate)\b|nolint\b|SPDX-License-Identifier:|"
    r"markdownlint-|/\s*<reference\s|shellcheck\s+(?:source|shell)=|"
    r"yaml-language-server:\s*\$schema=|"
    r".*(?:-\*-.*-\*-|vim:|vi:|ex:)|.*coding[:=]\s*[-\w.]+)"
)
PARSER_DIRECTIVE = re.compile(r"#\s*(?:syntax|escape)\s*=\s*\S+\s*", re.IGNORECASE)


def finding(rule: str, path: str, line: int, message: str) -> Finding:
    return Finding(
        rule,
        path,
        f"line {line}: {message}",
        "implement the behavior without comments, placeholder bodies or product mocks",
    )


def parser_directives(text: str, path: str) -> set[int]:
    if not conventions.parser_directive_file(path):
        return set()
    lines: set[int] = set()
    for number, line in enumerate(text.splitlines(), 1):
        if not PARSER_DIRECTIVE.fullmatch(line):
            break
        lines.add(number)
    return lines


def docstring_findings(root: SgNode, path: str, added: set[int]) -> list[Finding]:
    return [
        finding(COMMENTS, path, number, "added docstring")
        for statement in python.docstrings(root)
        for number in sorted(added.intersection(python.statement_lines(statement)))
    ]


def python_findings(
    text: str, path: str, added: set[int], config: dict[str, Any]
) -> list[Finding]:
    try:
        root = tree.parse(path, text)
    except tree.SourceError as error:
        return [finding(COMMENTS, path, error.line or 1, str(error))]
    return [
        *comment_findings(tree_comments(root, path), text, path, added),
        *docstring_findings(root, path, added),
        *code_findings("python", root, path, added, config),
    ]


def code_findings(
    language: str | None,
    root: SgNode,
    path: str,
    added: set[int],
    config: dict[str, Any],
) -> list[Finding]:
    if language is None:
        return []
    return [
        *(
            finding(PLACEHOLDERS, path, line, "placeholder function body")
            for line in product_code.placeholder_lines(
                language, root, path, added, config
            )
        ),
        *(
            finding(MOCKS, path, line, message)
            for line, message in product_code.mock_sites(
                language, root, path, added, config
            )
        ),
    ]


def tree_comments(root: SgNode, path: str) -> list[comments.Comment]:
    return comments.tree_comments(root, conventions.comment_syntax(path))


def inspect(
    text: str, path: str, added: set[int], config: dict[str, Any]
) -> list[Finding]:
    if not added:
        return []
    language = tree.language_of(path)
    if language == "python":
        return python_findings(text, path, added, config)
    if language is not None:
        return script_findings(text, path, added, config)
    pack = conventions.source_pack(path, text.split("\n", 1)[0])
    syntax = (
        conventions.load_pack(pack)["comment_syntax"]
        if pack
        else conventions.comment_syntax(path)
    )
    findings = comment_findings(
        comments.lexed(text, syntax), text, path, added - parser_directives(text, path)
    )
    if pack == "shell":
        root = placeholder_bodies.shell_tree(text)
        findings.extend(code_findings(pack, root, path, added, config))
    return findings


def comment_findings(
    found: list[comments.Comment], text: str, path: str, added: set[int]
) -> list[Finding]:
    findings = []
    for comment in found:
        if comment.line == 1 and text.startswith("#!"):
            continue
        lines = [line.strip().lstrip("*").strip() for line in comment.text.split("\n")]
        has_directive = any(DIRECTIVE.match(line) for line in lines)
        for line in sorted(
            added.intersection(range(comment.line, comment.end_line + 1))
        ):
            value = lines[line - comment.line]
            if not DIRECTIVE.match(value) and (value or not has_directive):
                findings.append(finding(COMMENTS, path, line, "added comment"))
    return findings


def script_findings(
    text: str, path: str, added: set[int], config: dict[str, Any]
) -> list[Finding]:
    try:
        root = tree.parse(path, text)
    except tree.SourceError as error:
        return [finding(COMMENTS, path, error.line or 1, str(error))]
    return [
        *comment_findings(tree_comments(root, path), text, path, added),
        *code_findings(tree.language_of(path), root, path, added, config),
    ]


def run(repo: Path, config: dict[str, Any], argv: list[str]) -> list[Finding]:
    try:
        diff = parse_range(argv)
        changes = name_changes(repo, diff.base, diff.head)
        return check_files(repo, config, changes, Revisions(diff.base, diff.head))
    except DiffError as error:
        return [range_finding(COMMENTS, error)]


@dataclass(frozen=True)
class Revisions:
    base: str
    head: str | None = None
    staged: bool = False


def check_files(
    repo: Path, config: dict[str, Any], changes: list[Change], revisions: Revisions
) -> list[Finding]:
    findings = []
    base, head, staged = revisions.base, revisions.head, revisions.staged
    for change in changes:
        if change.status[0] not in "ACMR":
            continue
        path = change.path
        text = (
            git(repo, "show", f":{path}")
            if staged
            else file_at(repo, head, path)
            if head
            else (repo / path).read_text(errors="replace")
        )
        if text is None or "\0" in text:
            continue
        args = [
            "diff",
            "-U0",
            "-M",
            "--no-ext-diff",
            *(["--cached"] if staged else []),
            base,
            *([head] if head else []),
            "--",
            *change.paths,
        ]
        patch = git(repo, *args)
        added: set[int] = set()
        for line in patch.splitlines():
            match = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", line)
            if match:
                start, count = int(match[1]), int(match[2] or 1)
                added.update(range(start, start + count))
        if not patch and file_at(repo, base, change.old_path or path) is None:
            added.update(range(1, len(text.splitlines()) + 1))
        findings.extend(inspect(text, path, added, config))
    return apply_exceptions(findings, config)


def commit_findings(repo: Path, config: dict[str, Any]) -> list[Finding]:
    try:
        base = commit_base(repo)
        staged = name_changes(repo, "--cached", base)
        untracked = git(repo, "ls-files", "-z", "--others", "--exclude-standard")
        changes = [
            *name_changes(repo, base),
            *(Change("A", path) for path in untracked.split("\0") if path),
        ]
        findings = check_files(repo, config, staged, Revisions(base, staged=True))
        findings.extend(
            check_files(
                repo,
                config,
                [change for change in changes if (repo / change.path).is_file()],
                Revisions(base),
            )
        )
        return list(dict.fromkeys(findings))
    except (DiffError, OSError) as error:
        return [range_finding(COMMENTS, DiffError(str(error)))]
