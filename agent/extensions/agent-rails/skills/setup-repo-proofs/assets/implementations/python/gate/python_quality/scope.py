from __future__ import annotations

import ast
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TypeGuard

from .settings import ScopeSettings


@dataclass(frozen=True)
class Diagnostic:
    code: str
    relpath: str
    line: int
    message: str

    def render(self) -> str:
        return f"{self.relpath}:{self.line}: {self.code} {self.message}"


def is_importlib_import_module_call(node: ast.AST) -> TypeGuard[ast.Call]:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "import_module"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "importlib"
    )


@dataclass(frozen=True)
class ExclusionRule:
    pattern: str
    anywhere: bool = False


EXCLUSION_RULES: tuple[ExclusionRule, ...] = (
    ExclusionRule(".build/"),
    ExclusionRule(".git/", anywhere=True),
    ExclusionRule(".mypy_cache/", anywhere=True),
    ExclusionRule(".pytest_cache/", anywhere=True),
    ExclusionRule(".ruff_cache/", anywhere=True),
    ExclusionRule(".tox/", anywhere=True),
    ExclusionRule(".venv/", anywhere=True),
    ExclusionRule("__pycache__/", anywhere=True),
    ExclusionRule("build/"),
    ExclusionRule("dist/"),
    ExclusionRule("node_modules/", anywhere=True),
    ExclusionRule("site-packages/", anywhere=True),
    ExclusionRule("venv/", anywhere=True),
)


def repo_relative_path(repo_root: Path, path: Path) -> str:
    resolved_root = repo_root.resolve()
    resolved_path = path.resolve()
    return resolved_path.relative_to(resolved_root).as_posix()


def path_matches_prefix(relpath: str, prefix: str) -> bool:
    normalized_prefix = prefix.rstrip("/")
    if normalized_prefix in ("", "."):
        return True
    return relpath == normalized_prefix or relpath.startswith(f"{normalized_prefix}/")


def exclusion_for_relpath(relpath: str) -> ExclusionRule | None:
    normalized = relpath.removeprefix("./")
    folders = normalized.split("/")[:-1]
    for rule in EXCLUSION_RULES:
        pattern = rule.pattern.rstrip("/")
        if path_matches_prefix(normalized, pattern) or (rule.anywhere and pattern in folders):
            return rule
    return None


def is_excluded_relpath(relpath: str) -> bool:
    return exclusion_for_relpath(relpath) is not None


def is_maintained_python_relpath(relpath: str, roots: ScopeSettings) -> bool:
    normalized = relpath.removeprefix("./")
    if not normalized.endswith(".py"):
        return False
    if any(path_matches_prefix(normalized, root) for root in roots.skill_roots):
        return (
            "/scripts/" in normalized
            and "/.build/" not in normalized
            and not is_excluded_relpath(normalized)
        )
    if is_excluded_relpath(normalized):
        return False
    return any(path_matches_prefix(normalized, root) for root in roots.maintained_roots)


def discover_unexcluded_python_files(
    repo_root: Path, search_roots: Sequence[Path] | None = None
) -> list[Path]:
    lexical_root = repo_root.absolute()
    resolved_root = repo_root.resolve()
    roots = search_roots if search_roots is not None else (repo_root,)
    files: set[Path] = set()
    for search_root in roots:
        if not _is_unexcluded_path(lexical_root, resolved_root, search_root):
            continue
        candidates: Sequence[Path]
        if search_root.is_file():
            candidates = (search_root,) if search_root.suffix == ".py" else ()
        elif search_root.is_dir():
            candidates = _walk_unexcluded_python_files(
                lexical_root, resolved_root, search_root
            )
        else:
            candidates = ()
        files.update(
            candidate
            for candidate in candidates
            if not candidate.is_symlink()
            and _is_unexcluded_path(lexical_root, resolved_root, candidate)
        )
    return sorted(files)


def _is_unexcluded_path(lexical_root: Path, resolved_root: Path, path: Path) -> bool:
    try:
        lexical_relpath = path.absolute().relative_to(lexical_root).as_posix()
    except ValueError:
        return False
    if exclusion_for_relpath(lexical_relpath) is not None:
        return False
    try:
        resolved_relpath = path.resolve().relative_to(resolved_root).as_posix()
    except ValueError:
        return False
    return exclusion_for_relpath(resolved_relpath) is None


def _walk_unexcluded_python_files(
    lexical_root: Path, resolved_root: Path, search_root: Path
) -> list[Path]:
    result = subprocess.run(
        [
            "git",
            "-C",
            str(lexical_root),
            "ls-files",
            "-z",
            "--cached",
            "--",
            str(search_root.absolute()),
        ],
        capture_output=True,
        check=True,
        timeout=60,
    )
    return [
        lexical_root / name
        for name in result.stdout.decode("utf-8").split("\0")
        if name.endswith(".py") and (lexical_root / name).is_file()
    ]


def discover_maintained_python_files(
    repo_root: Path, roots: ScopeSettings, search_roots: Sequence[Path] | None = None
) -> list[Path]:
    missing = [str(path) for path in search_roots or () if not path.exists()]
    if missing:
        raise SystemExit(f"[python-quality-scope] no such path: {', '.join(missing)}")
    if not roots.maintained_roots and not roots.skill_roots:
        raise SystemExit(
            "[python-quality-scope] no maintained roots configured: set proofs.toml"
            " [python_quality] maintained_roots (or skill_roots) to the target's Python source roots"
        )
    return [
        path
        for path in discover_unexcluded_python_files(repo_root, search_roots)
        if is_maintained_python_relpath(repo_relative_path(repo_root, path), roots)
    ]
