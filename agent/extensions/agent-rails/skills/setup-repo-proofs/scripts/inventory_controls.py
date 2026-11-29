#!/usr/bin/env python3
"""Inventory existing repository verification controls without changing the checkout.

Usage:
    python3 scripts/inventory_controls.py --repo <dir> [--offline] [--exclude <glob> ...]
    python3 scripts/inventory_controls.py --self-test

Lists files with 'git ls-files --cached' (the index): untracked files never count, since commit-time checks judge the
index and untracked files never reach CI. --exclude drops matching files (fnmatch, repeatable; `dir/**` also drops the
entry `dir` itself, such as a submodule), as list_scope.py does: excluded files are not counted or inspected, and
"excluded" reports each glob's matching file count. "invoked_configs" lists each tool config a hook or CI command passes
by flag (ruff --config, mypy --config-file, golangci-lint -c/--config, prettier --config, eslint -c/--config,
oxlint -c/--config, biome --config-path, shellcheck --rcfile, tsc -p/--project), read from pre-commit entries and args,
.githooks/*, .husky/*, lefthook run lines, CI workflow run lines, the root Makefile targets those call and the scripts
they call by plain path; tool_configs marks such configs with "invoked_by".

Exit codes: 0 success, 1 command or self-test failure, 2 usage error/non-Git work tree.
Reads Git metadata, working-tree files, adjacent convention assets, and GitHub APIs
unless --offline is set. Writes one JSON object to stdout, or self-test status.
Only --self-test writes files, in disposable repositories under tempfile.mkdtemp().
Requires Python 3.11 or newer; uses only the standard library.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import tomllib
from typing import Any
from urllib.parse import quote, urlparse


ASSETS = Path(__file__).resolve().parent.parent / "assets" / "conventions"
MAKEFILES = ("GNUmakefile", "makefile", "Makefile")
MANIFESTS = {
    "package.json": ("javascript", (
        "package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml", "yarn.lock",
        "bun.lock", "bun.lockb",
    )),
    "pyproject.toml": ("python", ("uv.lock", "poetry.lock", "pdm.lock", "pylock.toml")),
    "Pipfile": ("python", ("Pipfile.lock",)),
    "setup.py": ("python", ("uv.lock", "poetry.lock", "pylock.toml")),
    "setup.cfg": ("python", ("uv.lock", "poetry.lock", "pylock.toml")),
    "go.mod": ("go", ("go.sum",)),
    "go.work": ("go", ("go.work.sum",)),
    "Cargo.toml": ("rust", ("Cargo.lock",)),
    "Gemfile": ("ruby", ("Gemfile.lock",)),
    "composer.json": ("php", ("composer.lock",)),
    "mix.exs": ("elixir", ("mix.lock",)),
    "pubspec.yaml": ("dart", ("pubspec.lock",)),
    "Package.swift": ("swift", ("Package.resolved",)),
    "Podfile": ("cocoapods", ("Podfile.lock",)),
    "Cartfile": ("carthage", ("Cartfile.resolved",)),
    "packages.config": ("dotnet", ("packages.lock.json",)),
    "build.gradle": ("gradle", ("gradle.lockfile",)),
    "build.gradle.kts": ("gradle", ("gradle.lockfile",)),
    "pom.xml": ("maven", ()),
    "deno.json": ("deno", ("deno.lock",)),
    "deno.jsonc": ("deno", ("deno.lock",)),
    "flake.nix": ("nix", ("flake.lock",)),
    "environment.yml": ("conda", ("conda-lock.yml",)),
    "environment.yaml": ("conda", ("conda-lock.yml",)),
    "pixi.toml": ("conda", ("pixi.lock",)),
    "vcpkg.json": ("vcpkg", ()),
    "conanfile.txt": ("conan", ("conan.lock",)),
    "conanfile.py": ("conan", ("conan.lock",)),
    "MODULE.bazel": ("bazel", ("MODULE.bazel.lock",)),
    "DESCRIPTION": ("r", ("renv.lock",)),
    "Project.toml": ("julia", ("Manifest.toml",)),
    "shard.yml": ("crystal", ("shard.lock",)),
    "rebar.config": ("erlang", ("rebar.lock",)),
    "paket.dependencies": ("dotnet", ("paket.lock",)),
    "cpanfile": ("perl", ("cpanfile.snapshot",)),
}
LOCKS = {lock: ecosystem for ecosystem, locks in MANIFESTS.values() for lock in locks}
LOCKS[".terraform.lock.hcl"] = "terraform"
TOOL_CONFIGS = (
    "ruff.toml", ".ruff.toml", "pyproject.toml", "setup.cfg", "tox.ini", "mypy.ini", ".mypy.ini",
    "pytest.ini", ".coveragerc", ".importlinter", "tsconfig.json", "tsconfig.*.json", "jsconfig.json",
    "eslint.config.*", ".eslintrc*", "biome.json", "biome.jsonc", ".oxlintrc.json", "oxlint.config.*",
    "vitest.config.*", "jest.config.*", ".prettierrc*", "prettier.config.*", ".prettierignore",
    ".golangci.yml", ".golangci.yaml", ".golangci.toml", ".golangci.json", ".shellcheckrc",
    "shellcheckrc", ".editorconfig", ".pre-commit-config.yaml", ".pre-commit-config.yml", "lefthook.yml", "lefthook.yaml",
    ".gitleaks.toml", ".gitleaksignore", ".markdownlint*", "CODEOWNERS", "renovate.json",
    "dependabot.yml",
)
PYTHON_LOCK = "*requirements*.lock"
PYTHON_MANIFESTS = ("*requirements*.txt", "*requirements*.in")


class InventoryError(Exception):
    """An inventory command could not answer."""


def child_environment() -> dict[str, str]:
    return {
        key: value for key, value in os.environ.items()
        if not key.startswith("GIT_")
    }


def run(repo: Path, args: list[str]) -> str:
    try:
        result = subprocess.run(
            args, cwd=repo, env=child_environment(), capture_output=True,
            text=True, errors="replace", timeout=30, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise InventoryError(f"{args[0]} failed: {error}") from error
    if result.returncode:
        detail = (result.stderr or result.stdout).strip() or "no output"
        raise InventoryError(f"{args[0]} exited {result.returncode}: {detail}")
    return result.stdout


def git(repo: Path, *args: str) -> str:
    return run(repo, ["git", *args])


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return ""


def github_origin(url: str) -> str | None:
    match = re.fullmatch(r"git@github\.com:([^/]+/[^/]+?)(?:\.git)?/?", url)
    if match:
        return match.group(1)
    parsed = urlparse(url)
    if parsed.scheme not in {"https", "http", "ssh", "git"}:
        return None
    if parsed.hostname != "github.com":
        return None
    path = parsed.path.strip("/")
    if path.endswith(".git"):
        path = path[:-4]
    return path if len(path.split("/")) == 2 else None


def git_details(repo: Path) -> dict:
    try:
        branch = git(repo, "symbolic-ref", "--quiet", "--short", "HEAD").strip()
    except InventoryError:
        branch = None
    try:
        origin_url = git(repo, "remote", "get-url", "origin").strip()
    except InventoryError:
        origin_url = None
    origin = github_origin(origin_url) if origin_url else None
    entries = iter(git(repo, "status", "--porcelain=v1", "-z").split("\0"))
    modified = untracked = 0
    for entry in entries:
        if not entry:
            continue
        if entry[:2] == "??":
            untracked += 1
        elif entry[:2] != "!!":
            modified += 1
            if "R" in entry[:2] or "C" in entry[:2]:
                next(entries, None)
    return {
        "toplevel": str(repo), "branch": branch,
        "status": {"tracked_modified": modified, "untracked": untracked},
        "github_repo": origin, "origin_url": origin_url,
    }


def dependency_files(files: list[str]) -> list[dict]:
    available = set(files)
    found = []
    for filename in files:
        path = Path(filename)
        name = path.name
        if (name in LOCKS or fnmatch.fnmatchcase(name, "pylock.*.toml")
                or fnmatch.fnmatchcase(name, PYTHON_LOCK)):
            found.append({
                "path": filename, "ecosystem": LOCKS.get(name, "python"), "kind": "lock",
            })
            continue
        spec = MANIFESTS.get(name)
        if any(fnmatch.fnmatchcase(name, pattern) for pattern in PYTHON_MANIFESTS):
            spec = ("python", (path.stem + ".lock", "uv.lock", "pylock.toml"))
        elif path.suffix in {".csproj", ".fsproj", ".vbproj"}:
            spec = ("dotnet", ("packages.lock.json",))
        elif path.suffix == ".gemspec":
            spec = ("ruby", ("Gemfile.lock",))
        if spec is None:
            continue
        ecosystem, locks = spec
        sibling = next(
            (str(path.parent / lock) for lock in locks if str(path.parent / lock) in available),
            None,
        )
        found.append({
            "path": filename, "ecosystem": ecosystem, "kind": "manifest",
            "sibling_lock": sibling,
        })
    return found


def make_targets(repo: Path, files: list[str]) -> list[str]:
    for name in MAKEFILES:
        if name in files:
            targets = set()
            for line in read_text(repo / name).splitlines():
                match = re.match(r"^([^\s:#=]+(?:[ \t]+[^\s:#=]+)*)\s*:(?!=)", line)
                if match:
                    targets.update(t for t in match.group(1).split() if not t.startswith("."))
            return sorted(targets)
    return []


def hooks(repo: Path, tracked: list[str]) -> dict:
    configs = []
    managers = set()
    for filename in tracked:
        name = Path(filename).name
        manager = None
        if name in {".pre-commit-config.yaml", ".pre-commit-config.yml"}:
            manager = "pre-commit"
        elif re.fullmatch(r"\.?lefthook(?:-local)?\.(yml|yaml|toml|json)", name):
            manager = "lefthook"
        elif ".husky" in Path(filename).parts:
            manager = "husky"
        elif ".githooks" in Path(filename).parts:
            manager = ".githooks"
        if manager:
            configs.append(filename)
            managers.add(manager)
    try:
        hooks_path = git(repo, "config", "--get", "core.hooksPath").strip()
    except InventoryError:
        hooks_path = None
    active = Path(git(repo, "rev-parse", "--git-path", "hooks").strip())
    if not active.is_absolute():
        active = repo / active
    candidates = [active / "pre-push"]
    candidates.extend(repo / item for item in tracked if Path(item).name == "pre-push")
    ids = []
    for filename in configs:
        if "pre-commit-config" not in filename:
            continue
        for line in read_text(repo / filename).splitlines():
            match = re.match(r"^\s*-\s*id:\s*['\"]?([^'\"\s#]+)", line)
            if match:
                ids.append(match.group(1))
    return {
        "core_hooks_path": hooks_path, "configs": configs, "managers": sorted(managers),
        "pre_commit_hooks": sorted(set(ids)),
        "pre_push_exists": any(path.is_file() for path in candidates),
    }


def workflow_jobs(workflow: str, text: str) -> list[dict]:
    jobs = []
    in_jobs = False
    indent = child = None
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line[0].isspace():
            in_jobs = bool(re.match(r"^jobs:\s*(?:#.*)?$", line))
            indent = child = None
            continue
        if not in_jobs:
            continue
        width = len(line) - len(line.lstrip())
        key = re.match(r"^\s+['\"]?([A-Za-z0-9_-]+)['\"]?:\s*(?:#.*)?$", line)
        if key and (indent is None or width == indent):
            indent, child = width, None
            jobs.append({"workflow": workflow, "job_id": key.group(1), "name": key.group(1)})
            continue
        if not jobs or indent is None or width <= indent:
            continue
        child = width if child is None else child
        match = re.match(r"^\s+name:\s*(.+?)\s*$", line)
        if match and width == child:
            jobs[-1]["name"] = match.group(1).strip("'\"")
    return jobs


CONFIG_FLAGS = {
    "ruff": ("--config",), "mypy": ("--config-file",), "golangci-lint": ("-c", "--config"),
    "prettier": ("--config",), "eslint": ("-c", "--config"), "oxlint": ("-c", "--config"),
    "biome": ("--config-path",), "shellcheck": ("--rcfile",), "tsc": ("-p", "--project"),
}
LAUNCHERS = {"bash", "sh", "zsh", "exec", "source", ".", "python", "python3", "env", "uv", "run", "command"}
SEPARATORS = {"&&", "||", ";", "|", "&", "(", ")", ";;"}
MAKE_RULE = re.compile(r"^([^\s:#=]+(?:[ \t]+[^\s:#=]+)*)\s*::?(?!=)\s*([^;#]*)")


def excluded(name: str, globs: list[str]) -> list[str]:
    return [glob for glob in globs if fnmatch.fnmatchcase(name, glob) or fnmatch.fnmatchcase(name + "/", glob)]


def maintained(files: list[str], globs: list[str]) -> tuple[list[str], dict[str, int]]:
    counts = dict.fromkeys(globs, 0)
    kept = []
    for name in files:
        matched = excluded(name, globs)
        for glob in matched:
            counts[glob] += 1
        if not matched:
            kept.append(name)
    return kept, counts


def unquote(value: str) -> str:
    value = value.strip()
    return value[1:-1] if len(value) > 1 and value[0] == value[-1] and value[0] in "'\"" else value


def logical_lines(text: str, first: int = 1) -> list[tuple[int, str]]:
    found, buffer, start = [], "", first
    for number, line in enumerate(text.splitlines(), first):
        if not buffer:
            start = number
        if line.rstrip().endswith("\\"):
            buffer += line.rstrip()[:-1] + " "
            continue
        found.append((start, buffer + line))
        buffer = ""
    if buffer:
        found.append((start, buffer))
    return [(number, line) for number, line in found if line.strip() and not line.lstrip().startswith("#")]


def yaml_runs(text: str) -> list[tuple[int, str]]:
    lines, found, index = text.splitlines(), [], 0
    while index < len(lines):
        match = re.match(r"^(\s*)(?:-\s+)?run:\s*(.*?)\s*$", lines[index])
        index += 1
        if not match:
            continue
        if match[2][:1] in ("|", ">"):
            start = index
            while index < len(lines) and (not lines[index].strip()
                                          or len(lines[index]) - len(lines[index].lstrip()) > len(match[1])):
                index += 1
            found += logical_lines("\n".join(lines[start:index]), start + 1)
        elif match[2] and not match[2].startswith("#"):
            found.append((index, unquote(match[2])))
    return found


def tool_of(name: str) -> str:
    return next((tool for tool in sorted(CONFIG_FLAGS, key=len, reverse=True)
                 if name == tool or name.startswith(f"{tool}-")), name)


def precommit_commands(text: str) -> list[tuple[int, str]]:
    hooks: list[dict[str, Any]] = []
    in_args = False
    for number, line in enumerate(text.splitlines(), 1):
        start = re.match(r"^(\s*)-\s+id:\s*['\"]?([^'\"\s#]+)", line)
        if start:
            hooks.append({"line": number, "id": start[2], "entry": "", "args": [], "indent": len(start[1])})
            in_args = False
            continue
        if re.match(r"^\s*-\s+repo:", line) or not hooks:
            in_args = False
            continue
        hook = hooks[-1]
        entry = re.match(r"^\s+entry:\s*(.+?)\s*$", line)
        args = re.match(r"^\s+args:\s*(.*?)\s*$", line)
        item = re.match(r"^(\s+)-\s+(.+?)\s*$", line)
        if entry:
            hook["entry"], in_args = unquote(entry[1]), False
        elif args:
            in_args = not args[1]
            inline = args[1].strip()
            if inline.startswith("[") and inline.endswith("]"):
                hook["args"] += [unquote(part) for part in inline[1:-1].split(",") if part.strip()]
        elif in_args and item and len(item[1]) > hook["indent"]:
            hook["args"].append(unquote(item[2]))
        elif re.match(r"^\s+[A-Za-z_]+:", line):
            in_args = False
    return [(hook["line"], " ".join([hook["entry"] or tool_of(hook["id"]), *map(shlex.quote, hook["args"])]))
            for hook in hooks]


def make_rules(text: str) -> dict[str, tuple[list[str], list[tuple[int, str]]]]:
    rules: dict[str, tuple[list[str], list[tuple[int, str]]]] = {}
    current: list[str] = []
    for number, line in logical_lines(text):
        if line.startswith("\t"):
            for target in current:
                rules[target][1].append((number, line.strip().lstrip("@-+")))
            continue
        match = MAKE_RULE.match(line)
        current = match[1].split() if match else []
        prerequisites = [item for item in match[2].split() if item != "|"] if match else []
        for target in current:
            rules.setdefault(target, ([], []))[0].extend(prerequisites)
    return rules


def words(command: str) -> tuple[list[list[str]], list[str]]:
    command = command.replace("$(MAKE)", "make").replace("${MAKE}", "make")
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        tokens = command.split()
    segments: list[list[str]] = [[]]
    for token in tokens:
        if token in SEPARATORS:
            segments.append([])
        else:
            segments[-1].append(token)
    literals = [first or second for first, second in re.findall(r"\"([^\"\\]*)\"|'([^'\\]*)'", command)]
    return [segment for segment in segments if segment], literals


def repo_path(token: str, kept: set[str]) -> str | None:
    value = posixpath.normpath(re.sub(r"^(?:\$\{?\w+\}?/)+", "", token))
    return value if value in kept else None


def flag_configs(segment: list[str], kept: set[str]) -> list[tuple[str, str]]:
    found = []
    for index, token in enumerate(segment):
        tool = PurePosixPath(token).name.split("@")[0]
        if tool not in CONFIG_FLAGS:
            continue
        for position, flag in enumerate(segment[index + 1:], index + 1):
            value = next((flag.split("=", 1)[1] for name in CONFIG_FLAGS[tool] if flag.startswith(f"{name}=")), None)
            if flag in CONFIG_FLAGS[tool] and position + 1 < len(segment):
                value = segment[position + 1]
            target = None if value is None else repo_path(value, kept)
            if tool == "tsc" and value is not None and target is None:
                target = repo_path(f"{value}/tsconfig.json", kept)
            if target is not None:
                found.append((tool, target))
    return found


def command_sources(repo: Path, files: list[str]) -> list[tuple[str, int, str]]:
    queue: list[tuple[str, int, str]] = []
    for name in files:
        path = PurePosixPath(name)
        text = read_text(repo / name)
        if path.name in (".pre-commit-config.yaml", ".pre-commit-config.yml"):
            queue += [(name, number, line) for number, line in precommit_commands(text)]
        elif (re.fullmatch(r"\.?lefthook(?:-local)?\.(yml|yaml)", path.name)
              or path.parent.as_posix() == ".github/workflows" and path.suffix in (".yml", ".yaml")):
            queue += [(name, number, line) for number, line in yaml_runs(text)]
        elif path.parts[0] in (".githooks", ".husky") and "_" not in path.parts[1:-1]:
            queue += [(name, number, line) for number, line in logical_lines(text)]
    return queue


def invoked_configs(repo: Path, files: list[str]) -> list[dict[str, Any]]:
    kept = set(files)
    queue = command_sources(repo, files)
    makefile = next((name for name in MAKEFILES if name in kept), None)
    rules = make_rules(read_text(repo / makefile)) if makefile else {}
    seen: set[str] = set()
    found: dict[tuple[str, str], list[str]] = {}
    while queue:
        source, number, command = queue.pop(0)
        segments, literals = words(command)
        for key in {item for segment in [*segments, literals] for item in flag_configs(segment, kept)}:
            found.setdefault(key, []).append(f"{source}:{number}")
        for segment in segments:
            called = [token for token in segment if not token.startswith("-") and "=" not in token]
            while called and PurePosixPath(called[0]).name in LAUNCHERS:
                called.pop(0)
            if called and called[0] == "make":
                pending = [item for item in called[1:] if item in rules]
                while pending:
                    target = pending.pop()
                    if f"make:{target}" not in seen:
                        seen.add(f"make:{target}")
                        pending += [item for item in rules[target][0] if item in rules]
                        queue += [(str(makefile), line_number, line) for line_number, line in rules[target][1]]
            elif called and (script := repo_path(called[0], kept)) is not None and script not in seen:
                seen.add(script)
                queue += [(script, line_number, line) for line_number, line in logical_lines(read_text(repo / script))]
    return [{"tool": tool, "path": path, "sources": sorted(set(sources))}
            for (tool, path), sources in sorted(found.items())]


def pack_inventory(repo: Path, files: list[str], invoked: list[dict[str, Any]]) -> tuple[dict, list]:
    languages = {}
    for path in sorted(ASSETS.glob("*.json")):
        extensions = json.loads(path.read_text(encoding="utf-8")).get("extensions")
        if not extensions:
            continue
        if path.stem == "typescript":
            scripts = {".js", ".jsx", ".mjs", ".cjs"}
            languages["typescript"] = sum(
                Path(name).suffix in set(extensions) - scripts for name in files)
            languages["javascript"] = sum(Path(name).suffix in scripts for name in files)
        else:
            languages[path.stem] = sum(Path(name).suffix in extensions for name in files)
    sources: dict[str, list[str]] = {}
    for item in invoked:
        sources.setdefault(item["path"], []).extend(item["sources"])
    tooling: list[dict[str, Any]] = [
        {"path": name} for name in files
        if name in sources or any(fnmatch.fnmatchcase(Path(name).name, pattern) for pattern in TOOL_CONFIGS)
    ]
    for entry in tooling:
        if entry["path"] in sources:
            entry["invoked_by"] = sorted(set(sources[entry["path"]]))
    for entry in tooling:
        if Path(entry["path"]).name != "pyproject.toml":
            continue
        try:
            data = tomllib.loads(read_text(repo / entry["path"]))
            tools = data.get("tool", {})
            entry["sections"] = [
                f"tool.{name}" for name in ("ruff", "mypy", "pytest", "coverage") if name in tools
            ]
        except tomllib.TOMLDecodeError as error:
            entry["error"] = str(error)
    return languages, tooling


def agent_skills(files: list[str]) -> list[str]:
    return [name for name in files if Path(name).name == "SKILL.md" and "skills" in Path(name).parts]


def gh_json(repo: Path, args: list[str]) -> object:
    try:
        return json.loads(run(repo, ["gh", *args]))
    except ValueError as error:
        raise InventoryError("gh returned invalid JSON") from error


def required_checks(repo: Path, offline: bool) -> dict:
    if offline:
        return {"status": "unknown", "error": "skipped (--offline)", "checks": None}
    try:
        view = gh_json(repo, ["repo", "view", "--json", "nameWithOwner,defaultBranchRef"])
        if not isinstance(view, dict):
            raise InventoryError("gh returned no repository")
        slug = view.get("nameWithOwner")
        branch = (view.get("defaultBranchRef") or {}).get("name")
        if not isinstance(slug, str) or not isinstance(branch, str):
            raise InventoryError("gh returned no default branch")
        prefix = f"repos/{slug}"
        branch_path = quote(branch, safe="")
        checks = set()
        errors = []
        for endpoint in (
            f"{prefix}/branches/{branch_path}/protection",
            f"{prefix}/rules/branches/{branch_path}",
        ):
            try:
                data = gh_json(repo, ["api", endpoint])
                if endpoint.endswith("/protection"):
                    if not isinstance(data, dict):
                        raise InventoryError("branch protection response is not an object")
                    required = data.get("required_status_checks") or {}
                    checks.update(required.get("contexts") or [])
                    checks.update(item["context"] for item in required.get("checks") or [])
                else:
                    if not isinstance(data, list):
                        raise InventoryError("branch rules response is not a list")
                    for rule in data:
                        if rule.get("type") == "required_status_checks":
                            items = (rule.get("parameters") or {}).get("required_status_checks", [])
                            checks.update(item["context"] for item in items)
            except (InventoryError, KeyError, TypeError, AttributeError) as error:
                errors.append(f"{endpoint}: {error}")
        if errors:
            return {
                "status": "unknown", "error": "; ".join(errors), "checks": None,
                "observed_checks": sorted(checks), "default_branch": branch,
            }
        return {"status": "known", "checks": sorted(checks), "default_branch": branch}
    except (InventoryError, TypeError, AttributeError) as error:
        return {"status": "unknown", "error": str(error), "checks": None}


def inventory(repo: Path, offline: bool, globs: list[str]) -> dict:
    try:
        if git(repo, "rev-parse", "--is-inside-work-tree").strip() != "true":
            raise InventoryError("not a Git work tree")
        repo = Path(git(repo, "rev-parse", "--show-toplevel").strip()).resolve()
    except InventoryError as error:
        raise ValueError(f"--repo is not a Git work tree: {error}") from error
    files, counts = maintained(sorted(set(filter(None, git(repo, "ls-files", "--cached", "-z").split("\0")))), globs)
    invoked = invoked_configs(repo, files)
    languages, tooling = pack_inventory(repo, files, invoked)
    jobs = []
    for filename in files:
        path = Path(filename)
        if path.parent.as_posix() == ".github/workflows" and path.suffix in {".yml", ".yaml"}:
            jobs.extend(workflow_jobs(filename, read_text(repo / filename)))
    return {
        "git": git_details(repo), "make_targets": make_targets(repo, files),
        "hooks": hooks(repo, files), "ci_jobs": jobs, "excluded": counts, "invoked_configs": invoked,
        "required_checks": required_checks(repo, offline),
        "locks_and_manifests": dependency_files(files),
        "tool_configs": tooling, "languages": languages, "agent_skills": agent_skills(files),
    }


def self_test() -> int:
    folder = Path(tempfile.mkdtemp(prefix="repo-controls-"))
    original = globals()["gh_json"]
    try:
        repo = folder / "repo"
        repo.mkdir()
        git(repo, "init", "--quiet")
        fixtures = {
            "Makefile": "verify lint:\n\t@true\n",
            ".github/workflows/ci.yml": "jobs:\n  quality:\n    name: Quality\n    steps: []\n",
            "package.json": "{}\n", "package-lock.json": "{}\n",
            "unlocked/requirements-dev.txt": "pytest\n",
            ".githooks/pre-push": "#!/bin/sh\nexit 0\n",
            ".pre-commit-config.yaml": "repos:\n  - hooks:\n      - id: local-check\n",
            "pyproject.toml": "[tool.ruff]\nline-length = 100\n[tool.pytest.ini_options]\n",
            "example.py": "pass\n",
            "README.md": "# Project\n", "pytest.ini": "[pytest]\n", ".coveragerc": "[run]\n",
            "tool/stub.js": "export {};\n",
            "toolchain/python-requirements.in": "ruff\n",
            "toolchain/python-requirements.lock": "ruff==0.1\n",
            ".agents/skills/testing/SKILL.md": "---\nname: testing\n---\n",
        }
        for filename, text in fixtures.items():
            path = repo / filename
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        git(repo, "add", ".")
        git(repo, "config", "core.hooksPath", ".githooks")
        git(repo, "remote", "add", "origin", "git@github.com:example/project.git")
        result = inventory(repo, True, [])
        assert "verify" in result["make_targets"]
        assert result["ci_jobs"][0]["name"] == "Quality"
        dependencies = {item["path"]: item for item in result["locks_and_manifests"]}
        assert dependencies["package.json"]["sibling_lock"] == "package-lock.json"
        assert dependencies["package-lock.json"]["kind"] == "lock"
        assert dependencies["unlocked/requirements-dev.txt"]["sibling_lock"] is None
        assert result["hooks"]["pre_push_exists"]
        assert result["hooks"]["core_hooks_path"] == ".githooks"
        assert result["required_checks"]["status"] == "unknown"
        assert result["required_checks"]["checks"] is None
        assert "skipped" in result["required_checks"]["error"]
        assert result["git"]["github_repo"] == "example/project"
        assert result["git"]["origin_url"] == "git@github.com:example/project.git"
        assert result["languages"]["python"] == 1
        assert result["languages"]["javascript"] == 1 and result["languages"]["typescript"] == 0
        assert any("tool.ruff" in item.get("sections", []) for item in result["tool_configs"])
        configs = {item["path"] for item in result["tool_configs"]}
        assert {"pytest.ini", ".coveragerc"} <= configs and "README.md" not in configs, configs
        assert dependencies["toolchain/python-requirements.lock"]["kind"] == "lock"
        assert (dependencies["toolchain/python-requirements.in"]["sibling_lock"]
                == "toolchain/python-requirements.lock")
        assert result["agent_skills"] == [".agents/skills/testing/SKILL.md"]
        assert github_origin("https://github.com/example/project.git") == "example/project"
        assert github_origin("ssh://git@github.com/example/project.git") == "example/project"
        assert github_origin("https://elsewhere.test/example/project") is None
        (repo / ".githooks/pre-push").unlink()
        assert not inventory(repo, True, [])["hooks"]["pre_push_exists"]
        invoked_fixtures = {
            ".pre-commit-config.yaml": (
                "repos:\n  - repo: local\n    hooks:\n      - id: gates\n        entry: bash scripts/gates.sh --fix\n"
                "  - repo: https://github.com/astral-sh/ruff-pre-commit\n    hooks:\n      - id: ruff-format\n"
                "        args: [--config, shared/ruff.toml]\n      - id: ruff\n        args:\n"
                "          - --config=shared/ruff.toml\n"),
            "scripts/gates.sh": '#!/bin/sh\n"$VENV/bin/mypy" --config-file \\\n  config/mypy.ini\nmake lint\n',
            "Makefile": "verify lint: golint\n\t@true\ngolint:\n\tgolangci-lint run -c config/golangci.yml\n",
            ".github/workflows/ci.yml": (
                "jobs:\n  quality:\n    name: Quality\n    steps:\n      - run: |\n"
                "          npx --yes prettier@3 --check \\\n"
                "            --config config/prettier.json .\n      - run: uvx ruff check --config missing.toml\n"),
            "shared/ruff.toml": "line-length = 100\n", "config/mypy.ini": "[mypy]\n",
            "config/golangci.yml": "version: \"2\"\n", "config/prettier.json": "{}\n",
            "frozen/a.py": "pass\n", "frozen/b.js": "export {};\n", "frozen/.pre-commit-config.yaml": "repos: []\n",
        }
        for filename, text in invoked_fixtures.items():
            path = repo / filename
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        git(repo, "add", ".")
        (repo / "untracked.py").write_text("pass\n", encoding="utf-8")
        (repo / "untracked").mkdir()
        (repo / "untracked/ruff.toml").write_text("line-length = 100\n", encoding="utf-8")
        result = inventory(repo, True, ["frozen/**", "absent/**"])
        assert result["excluded"] == {"frozen/**": 3, "absent/**": 0}, result["excluded"]
        assert result["languages"]["python"] == 1 and result["languages"]["javascript"] == 1, result["languages"]
        invoked = {(item["tool"], item["path"]): item["sources"] for item in result["invoked_configs"]}
        assert invoked == {
            ("ruff", "shared/ruff.toml"): [".pre-commit-config.yaml:10", ".pre-commit-config.yaml:8"],
            ("mypy", "config/mypy.ini"): ["scripts/gates.sh:2"],
            ("golangci-lint", "config/golangci.yml"): ["Makefile:4"],
            ("prettier", "config/prettier.json"): [".github/workflows/ci.yml:6"],
        }, invoked
        entries = {item["path"]: item for item in result["tool_configs"]}
        assert entries["shared/ruff.toml"]["invoked_by"] == [".pre-commit-config.yaml:10", ".pre-commit-config.yaml:8"]
        assert "config/mypy.ini" in entries and "untracked/ruff.toml" not in entries, entries
        assert "frozen/.pre-commit-config.yaml" not in result["hooks"]["configs"]
        assert maintained(["gitlink", "gitlink/x", "src/a.py"], ["gitlink/**"]) == (["src/a.py"], {"gitlink/**": 2})

        def failed_query(target: Path, args: list[str]) -> object:
            if args[0] == "repo":
                return {"nameWithOwner": "example/project", "defaultBranchRef": {"name": "main"}}
            raise InventoryError("permission denied")

        globals()["gh_json"] = failed_query
        failed = required_checks(repo, False)
        assert failed["status"] == "unknown" and failed["checks"] is None
        assert "permission denied" in failed["error"]
        empty = folder / "not-git"
        empty.mkdir()
        process = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "--repo", str(empty), "--offline"],
            capture_output=True, text=True, check=False,
        )
        assert process.returncode == 2
        print("self-test ok")
        return 0
    except Exception as error:
        print(f"self-test failed: {error}", file=sys.stderr)
        return 1
    finally:
        globals()["gh_json"] = original
        shutil.rmtree(folder)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--exclude", action="append", default=[])
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        return self_test()
    if args.repo is None:
        parser.error("--repo is required unless --self-test is used")
    try:
        result = inventory(args.repo.resolve(), args.offline, args.exclude)
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 2
    except (InventoryError, OSError) as error:
        print(str(error), file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
