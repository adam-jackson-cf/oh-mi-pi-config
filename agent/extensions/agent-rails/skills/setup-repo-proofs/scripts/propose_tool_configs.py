#!/usr/bin/env python3
"""Propose native tool settings without modifying the target checkout.

Usage: python3 scripts/propose_tool_configs.py --repo <dir> --out <dir>
       [--tiers a,b,c --import-package pkg] [--exclude <glob> ...]
Usage: python3 scripts/propose_tool_configs.py --self-test
Exit codes: 0 success, 1 self-test failure, 2 usage/input error.
Reads Git paths, repository configs and the tool rows of assets/guardrail-rules.json.
Lists files with 'git ls-files --cached' (the index): untracked files never count, since commit-time checks judge the
index and untracked files never reach CI. --exclude drops matching files (fnmatch, repeatable; `dir/**` also drops the
entry `dir` itself, such as a submodule), as list_scope.py does: excluded files are not counted, inspected or proposed
for, and the report's "excluded" gives each glob's matching file count. Languages are counted over the remaining files.
A tool config that a hook or CI command passes by flag (ruff --config, mypy --config-file, golangci-lint -c/--config,
eslint or oxlint -c/--config, biome --config-path, shellcheck --rcfile, tsc -p/--project), read from pre-commit entries
and args, .githooks/*, .husky/*, lefthook and CI workflow run lines, the root Makefile targets they call and the scripts
they call by plain path, is the kept config for that tool: no root config is proposed and settings are read from it.
Ruff known-first-party is never proposed: packages directly under . or src are first-party by Ruff's default src.
Rendered YAML uses plain scalars where YAML reads them as the same string, double quotes elsewhere and 2-space indents.
Coverage floors: Python gets `.coveragerc` with `[report] fail_under` set to TEST.coverage-floor's minimum from
guardrail-rules.json only when no coverage.py config (.coveragerc, setup.cfg, tox.ini or pyproject.toml) holds coverage
settings. A kept config is reported with a gap when its fail_under is missing or below the minimum. TypeScript and
JavaScript (tracked package.json), Go (go.mod) and shell (tracked .sh, .bash, .bats) configs are never written: their
floor settings are read, kept when they meet the minimum, and otherwise reported as unproposed entries naming the
setting to add.
Writes proposals only under --out outside
the target checkout; self-test creates and removes temporary fixture repos.
Prints a JSON report to stdout, or 'self-test ok'. No network access is used.
"""

from __future__ import annotations

import argparse
import configparser
import fnmatch
import json
import os
import posixpath
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path, PurePosixPath
from typing import Any

ASSETS = Path(__file__).resolve().parent.parent / "assets"
SKIPPED = {"tests", "test", "docs", "build", "dist", "node_modules"}
LINT_FILES = (
    ".oxlintrc.json", "oxlint.config.ts", "oxlint.config.js", "oxlint.config.mjs", "oxlint.config.cjs",
    "oxlint.config.mts", "eslint.config.js", "eslint.config.mjs",
    "eslint.config.cjs", "eslint.config.ts", "eslint.config.mts", "eslint.config.cts",
    ".eslintrc", ".eslintrc.js", ".eslintrc.cjs", ".eslintrc.json", ".eslintrc.yml",
    ".eslintrc.yaml", ".eslintrc.mjs", ".eslintrc.cjs.json", "biome.json", "biome.jsonc",
)
GO_FILES = (".golangci.yml", ".golangci.yaml", ".golangci.toml", ".golangci.json")
MAKEFILES = ("GNUmakefile", "makefile", "Makefile")
SLOTS = {"oxlint": ("oxlint", "eslint", "biome")}
PLAIN = re.compile(r"[A-Za-z^/\\$][\w^/.\\$()+=-]*(?: [\w^/.\\$()+=-]+)*")
YAML_WORDS = {"y", "n", "yes", "no", "true", "false", "on", "off", "null", "~"}


def git(repo: Path, *args: str) -> str:
    environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    result = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, env=environment, check=False,
    )
    if result.returncode:
        raise ValueError(result.stderr.decode(errors="replace").strip() or "Git command failed")
    return result.stdout.decode()


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return ""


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


def catalogue_rows(prefix: str) -> dict[str, dict[str, Any]]:
    rules = json.loads((ASSETS / "guardrail-rules.json").read_text(encoding="utf-8"))["rules"]
    return {row["id"].removeprefix(prefix): row["contract"] for row in rules
            if row["kind"] == "tool" and row["id"].startswith(prefix)}


def values(rows: dict[str, dict[str, Any]], group: str) -> dict[str, Any]:
    return {key.removeprefix(group): row["value"] for key, row in rows.items()
            if key.startswith(group) and "value" in row}


def ruff_settings() -> dict[str, Any]:
    rows = catalogue_rows("RUFF.")
    return {
        "root": values(rows, "ROOT."),
        "lint": {"select": [row["selector"] for row in rows.values() if "selector" in row],
                 "ignore": rows["IGNORES"]["ignore"]},
        "lint.per-file-ignores": rows["IGNORES"]["per_file"],
        "lint.isort": values(rows, "ISORT."),
        "lint.mccabe": values(rows, "SETTING.mccabe."),
        "lint.pylint": values(rows, "LIMIT."),
        "format": values(rows, "FORMAT."),
    }


def golangci_settings() -> dict[str, Any]:
    rows = catalogue_rows("GOLANGCI.")
    settings: dict[str, Any] = {}
    for key, row in rows.items():
        linter = row.get("linter")
        if key.startswith("LIMIT.") and linter == "revive":
            rules = settings.setdefault("revive", {"rules": []})["rules"]
            rules.append({"name": row["setting"], "arguments": [row["value"]]})
        elif key.startswith("LIMIT."):
            settings.setdefault(linter, {})[row["setting"]] = row["value"]
        elif key == "RULE.forbidigo.exec-command":
            settings[linter] = {"forbid": row["value"]}
        elif key.startswith("RULE."):
            settings[linter] = row["value"]
    return {
        "version": rows["version"]["value"],
        "run": {"tests": rows["run.tests"]["value"]},
        "linters": {"default": rows["linters.default"]["value"],
                    "enable": [row["linter"] for key, row in rows.items()
                               if key.startswith("ENABLE.")],
                    "settings": settings},
        "formatters": {"enable": [row["formatter"] for key, row in rows.items()
                                  if key.startswith("FORMAT.")]},
    }


def load_data() -> dict[str, Any]:
    oxlint = catalogue_rows("OXLINT.")
    shfmt = catalogue_rows("SHFMT.")
    return {
        "coverage": {"minimum": coverage_minimum()},
        "ruff": ruff_settings(),
        "mypy": {key.removeprefix("SETTING."): value
                 for key, value in values(catalogue_rows("MYPY."), "").items()},
        "tsc": {"compilerOptions": values(catalogue_rows("TSC."), "")},
        "oxlint": {"plugins": oxlint["plugins"]["value"],
                   "categories": values(oxlint, "CATEGORY."),
                   "rules": {row["rule"]: row["value"] for row in oxlint.values() if "rule" in row}},
        "golangci": golangci_settings(),
        "shellcheck": values(catalogue_rows("SHELLCHECK."), ""),
        "shfmt": {"section": next(iter(shfmt.values()))["section"],
                  "settings": values(shfmt, "")},
    }


def packages(paths: list[str]) -> tuple[list[str], list[str]]:
    names, roots = [], []
    for root_name in (".", "src"):
        prefix = "" if root_name == "." else f"{root_name}/"
        found = sorted({
            parts[0] for parts in (PurePosixPath(path[len(prefix):]).parts for path in paths if path.startswith(prefix))
            if len(parts) == 2 and parts[1] == "__init__.py"
            and parts[0] not in SKIPPED and not parts[0].startswith(".")
        })
        if found:
            names.extend(found)
            roots.append(root_name)
    return names, roots


def invoked_label(item: dict[str, Any]) -> str:
    return f"{item['path']} (invoked by {', '.join(item['sources'])})"


def existing(repo: Path, kept: set[str], project: dict[str, Any], tool: str,
             invoked: dict[str, list[dict[str, Any]]]) -> str | None:
    for name in SLOTS.get(tool, (tool,)):
        if invoked.get(name):
            return invoked_label(invoked[name][0])
    files = {
        "ruff": ("ruff.toml", ".ruff.toml"), "mypy": ("mypy.ini", ".mypy.ini"),
        "importlinter": (".importlinter",), "tsc": ("tsconfig.json",),
        "oxlint": LINT_FILES, "golangci-lint": GO_FILES,
        "shellcheck": (".shellcheckrc", "shellcheckrc"), "shfmt": (".editorconfig",),
    }[tool]
    for name in files:
        if name in kept:
            return name
    if tool in project.get("tool", {}):
        return f"pyproject.toml [tool.{tool}]"
    setup = repo / "setup.cfg"
    if tool == "mypy" and "setup.cfg" in kept:
        if re.search(r"^\[mypy\]", setup.read_text(encoding="utf-8"), re.MULTILINE):
            return "setup.cfg [mypy]"
    return None


def toml_value(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def render_ruff(data: dict[str, Any], version: str) -> str:
    lines = [f'target-version = "py{version.replace(".", "")}"']
    for table, values in data["ruff"].items():
        if table != "root":
            lines.extend(["", f"[{table}]"])
        for key, value in values.items():
            key = key if re.fullmatch(r"[A-Za-z0-9_-]+", key) else json.dumps(key)
            lines.append(f"{key} = {toml_value(value)}")
    return "\n".join(lines) + "\n"


def render_mypy(data: dict[str, Any], version: str, names: list[str], roots: list[str]) -> str:
    lines = ["[mypy]", f"python_version = {version}"]
    lines.extend(f"{key} = {value}" for key, value in data["mypy"].items())
    lines.extend([f"packages = {', '.join(names)}", f"mypy_path = {', '.join(roots)}"])
    return "\n".join(lines) + "\n"


def render_layers(package: str, tiers: list[str]) -> str:
    layers = "\n".join(f"    {tier}" for tier in reversed(tiers))
    return (
        f"[importlinter]\nroot_package = {package}\n\n"
        "[importlinter:contract:structure-tiers]\n"
        "name = structure.tiers: import only your own or a lower tier\n"
        f"type = layers\ncontainers =\n    {package}\nlayers =\n{layers}\n"
    )


def jsonc(text: str) -> Any:
    parts, index = [], 0
    while index < len(text):
        if text[index] == '"':
            end = index + 1
            while end < len(text) and text[end] != '"':
                end += 2 if text[end] == "\\" else 1
            parts.append(text[index:end + 1])
            index = end + 1
        elif text.startswith("//", index):
            end = text.find("\n", index)
            index = len(text) if end < 0 else end
        elif text.startswith("/*", index):
            end = text.find("*/", index + 2)
            if end < 0:
                raise ValueError("unterminated block comment")
            parts.append(" ")
            index = end + 2
        else:
            parts.append(text[index])
            index += 1
    return json.loads(re.sub(r",(\s*[}\]])", r"\1", "".join(parts)))


def compiler_options(repo: Path, path: Path, seen: frozenset = frozenset()) -> dict[str, Any]:
    path = path.resolve()
    if path in seen:
        raise ValueError(f"extends cycle at {path.name}")
    data = jsonc(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} is not a JSON object")
    bases = data.get("extends") or []
    bases = [bases] if isinstance(bases, str) else bases
    if not isinstance(bases, list) or not all(isinstance(base, str) for base in bases):
        raise ValueError("extends must be a string or list of strings")
    options = {}
    for base in bases:
        root = path.parent / base if base.startswith((".", "/")) else repo / "node_modules" / base
        target = next(
            (item for item in (root, Path(f"{root}.json"), root / "tsconfig.json")
             if item.is_file()), None,
        )
        if target is None:
            raise ValueError(f"extends {base!r} cannot be read; install repository dependencies")
        options.update(compiler_options(repo, target, seen | {path}))
    own = data.get("compilerOptions") or {}
    if not isinstance(own, dict):
        raise ValueError("compilerOptions is not an object")
    options.update(own)
    return options


def glob_pattern(pattern: str) -> re.Pattern[str]:
    result, index = "", 0
    while index < len(pattern):
        char = pattern[index]
        if pattern.startswith("**", index):
            result, index = result + ".*", index + 2
            continue
        if char == "{" and "}" in pattern[index:]:
            end = pattern.index("}", index)
            result += "(?:" + "|".join(map(re.escape, pattern[index + 1:end].split(","))) + ")"
            index = end + 1
            continue
        result += {"*": "[^/]*", "?": "[^/]"}.get(char, re.escape(char))
        index += 1
    return re.compile(("" if "/" in pattern else "(?:.*/)?") + result.lstrip("/"))


def editor_values(text: str, name: str) -> dict[str, str]:
    values, applies = {}, False
    for line in text.splitlines():
        section = re.match(r"^\s*\[(.+)\]\s*$", line)
        if section:
            applies = glob_pattern(section.group(1)).fullmatch(name) is not None
            continue
        setting = re.match(r"^\s*([A-Za-z0-9_]+)\s*=\s*(.*?)\s*$", line)
        if applies and setting:
            values[setting.group(1).lower()] = setting.group(2).lower()
    return values


def setting_text(value: Any) -> str:
    return json.dumps(value) if isinstance(value, bool) else str(value)


def yaml_scalar(value: Any) -> str:
    if isinstance(value, str) and PLAIN.fullmatch(value) and value.lower() not in YAML_WORDS:
        return value
    return json.dumps(value)


def to_yaml(value: Any, indent: int = 0) -> str:
    """Block YAML for JSON-shaped data; integers stay integers, unlike golangci-lint's JSON loader."""
    pad = " " * indent
    if isinstance(value, dict):
        if not value:
            return pad + "{}\n"
        lines = []
        for key, item in value.items():
            if isinstance(item, (dict, list)) and item:
                lines.append(f"{pad}{yaml_scalar(str(key))}:\n{to_yaml(item, indent + 2)}")
            else:
                lines.append(f"{pad}{yaml_scalar(str(key))}: {to_yaml(item).strip()}\n")
        return "".join(lines)
    if isinstance(value, list):
        if not value:
            return pad + "[]\n"
        lines = []
        for item in value:
            if isinstance(item, (dict, list)) and item:
                nested = to_yaml(item, indent + 2)
                lines.append(f"{pad}- {nested[indent + 2:]}")
            else:
                lines.append(f"{pad}- {to_yaml(item).strip()}\n")
        return "".join(lines)
    return yaml_scalar(value) + "\n"


def merged(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    result = dict(base)
    for key, value in overlay.items():
        result[key] = (merged(result[key], value)
                       if isinstance(value, dict) and isinstance(result.get(key), dict) else value)
    return result


def load_ruff(repo: Path, path: Path, seen: frozenset = frozenset()) -> dict[str, Any]:
    if path in seen or not path.resolve().is_relative_to(repo.resolve()):
        raise ValueError(f"ruff extend chain leaves the repository or loops at {path}")
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    table = data.get("tool", {}).get("ruff", {}) if path.name == "pyproject.toml" else data
    parent = table.get("extend")
    if not isinstance(parent, str):
        return table
    return merged(load_ruff(repo, path.parent / parent, seen | {path}), table)


def ruff_config(repo: Path, paths: list[str]) -> tuple[str, dict[str, Any], Path] | None:
    """The shallowest tracked Ruff entry config (not another's extend base), with its chain merged."""
    found, bases = [], set()
    for name in paths:
        path = PurePosixPath(name)
        if path.name not in ("ruff.toml", ".ruff.toml", "pyproject.toml") or not (repo / name).is_file():
            continue
        try:
            data = tomllib.loads((repo / name).read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError:
            continue
        table = data.get("tool", {}).get("ruff") if path.name == "pyproject.toml" else data
        if table is None:
            continue
        label = f"{name} [tool.ruff]" if path.name == "pyproject.toml" else name
        if isinstance(table.get("extend"), str):
            base = (repo / name).parent.joinpath(table["extend"]).resolve()
            bases.add(base)
            if base.is_relative_to(repo.resolve()):
                label += f" extending {base.relative_to(repo.resolve()).as_posix()}"
        found.append((len(path.parts), name, label))
    entries = [item for item in found if (repo / item[1]).resolve() not in bases]
    if not entries:
        return None
    _, name, label = min(entries)
    return label, load_ruff(repo, repo / name), (repo / name).parent


def ruff_covers(selector: str, code: str) -> bool:
    """Whether a Ruff selector enables a rule code: prefixes match inside one linter only."""
    letters = re.match(r"[A-Z]*", selector)[0]
    linter = re.match(r"[A-Z]*", code)[0]
    return code.startswith(selector) and (letters == linter or (letters == "PL" and linter.startswith("PL")))


def stricter_or_equal(key: str, current: Any, expected: Any) -> bool:
    if isinstance(expected, list) and isinstance(current, list):
        # Extra exclusions skip code the catalogue checks; extra selections only add checks.
        return set(current) <= set(expected) if "exclude" in key else set(expected) <= set(current)
    if key.startswith("max-") and isinstance(current, int) and isinstance(expected, int):
        return current <= expected
    return current == expected


def mypy_table(repo: Path, name: str) -> dict[str, str]:
    if PurePosixPath(name).name == "pyproject.toml":
        table = tomllib.loads(read_text(repo / name)).get("tool", {}).get("mypy", {})
        return {key: setting_text(value) for key, value in table.items()}
    parser = configparser.ConfigParser()
    parser.read(repo / name)
    return dict(parser["mypy"]) if parser.has_section("mypy") else {}


def kept_mypy(repo: Path, kept: set[str], project: dict[str, Any],
              invoked: dict[str, list[dict[str, Any]]]) -> list[tuple[str, dict[str, str]]]:
    if invoked.get("mypy"):
        return [(item["path"], mypy_table(repo, item["path"])) for item in invoked["mypy"]]
    for name in ("mypy.ini", ".mypy.ini", "setup.cfg"):
        parser = configparser.ConfigParser()
        if name in kept and parser.read(repo / name) and parser.has_section("mypy"):
            return [(name, dict(parser["mypy"]))]
    table = project.get("tool", {}).get("mypy")
    return [] if table is None else [("pyproject.toml", {key: setting_text(value) for key, value in table.items()})]


def ruff_gaps(ruff: dict[str, Any], data: dict[str, Any]) -> list[str]:
    lint = ruff.get("lint", {})
    selected = {*lint.get("select", ruff.get("select", [])),
                *lint.get("extend-select", ruff.get("extend-select", []))}
    gaps = [f"ruff config lacks lint.select {code}" for code in data["ruff"]["lint"]["select"]
            if "ALL" not in selected and not any(ruff_covers(item, code) for item in selected)]
    for table, values in data["ruff"].items():
        if table in ("lint", "lint.per-file-ignores"):
            continue
        current = ruff
        for part in ([] if table == "root" else table.split(".")):
            current = current.get(part, {})
        gaps += [f"ruff config lacks {table}.{key} = {setting_text(value)}" if key not in current
                 else f"ruff config sets {table}.{key} = {setting_text(current[key])}, "
                 f"catalogue wants {setting_text(value)}"
                 for key, value in values.items()
                 if not stricter_or_equal(key, current.get(key), value)]
    return gaps


def python_gaps(repo: Path, kept: set[str], project: dict[str, Any], data: dict[str, Any],
                ruffs: list[tuple[str, dict[str, Any]]],
                invoked: dict[str, list[dict[str, Any]]]) -> list[tuple[str, str]]:
    """Catalogue settings each kept Ruff or mypy config lacks or sets less strictly."""
    gaps: list[tuple[str, str]] = []
    for path, ruff in ruffs:
        prefix = f"{path}: " if len(ruffs) > 1 else ""
        gaps += [("ruff", prefix + gap) for gap in ruff_gaps(ruff, data)]
    mypys = kept_mypy(repo, kept, project, invoked)
    for path, mypy in mypys:
        prefix = f"{path}: " if len(mypys) > 1 else ""
        gaps += [("mypy", f"{prefix}mypy config lacks {key} = {setting_text(value)}")
                 for key, value in data["mypy"].items()
                 if str(mypy.get(key, "")).lower() != setting_text(value).lower()]
    return gaps


def coverage_minimum() -> Any:
    rules = json.loads((ASSETS / "guardrail-rules.json").read_text(encoding="utf-8"))["rules"]
    return next(row["contract"]["minimum_floor_percent"] for row in rules if row["id"] == "TEST.coverage-floor")


def meets(value: Any, minimum: Any) -> bool:
    try:
        return float(value) >= minimum
    except (TypeError, ValueError):
        return False


def dig(value: Any, *keys: str) -> Any:
    for key in keys:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def json_object(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def ini_settings(text: str) -> configparser.ConfigParser | None:
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read_string(text)
    except configparser.Error:
        return None
    return parser


def coverage_config(repo: Path, kept: set[str], project: dict[str, Any]) -> tuple[str, Any] | None:
    if ".coveragerc" in kept:
        parser = ini_settings(read_text(repo / ".coveragerc"))
        return ".coveragerc", None if parser is None else parser.get("report", "fail_under", fallback=None)
    for name in ("setup.cfg", "tox.ini"):
        parser = ini_settings(read_text(repo / name)) if name in kept else None
        if parser is not None and any(section.startswith("coverage:") for section in parser.sections()):
            return name, parser.get("coverage:report", "fail_under", fallback=None)
    if dig(project, "tool", "coverage") is not None:
        return "pyproject.toml", dig(project, "tool", "coverage", "report", "fail_under")
    return None


def js_floors(repo: Path, kept: set[str], folder: str) -> list[tuple[str, Any]]:
    def label(name: str) -> str:
        return PurePosixPath(folder, name).as_posix()

    package = json_object(repo / label("package.json"))
    floors: list[tuple[str, Any]] = []
    jest = dig(package, "jest", "coverageThreshold", "global", "lines")
    if jest is not None:
        floors.append((f"{label('package.json')} jest coverageThreshold lines", jest))
    c8 = [(label("package.json"), dig(package, "c8"))]
    if label(".c8rc.json") in kept:
        c8.append((label(".c8rc.json"), json_object(repo / label(".c8rc.json"))))
    for name, settings in c8:
        if dig(settings, "check-coverage") is True and dig(settings, "lines") is not None:
            floors.append((f"{name} c8 lines", dig(settings, "lines")))
    pattern = re.compile(r"(?:thresholds|global)\s*:\s*\{[^}]*?\blines\s*:\s*(\d+(?:\.\d+)?)")
    for path in sorted(kept):
        candidate = PurePosixPath(path)
        if candidate.parent == PurePosixPath(folder) and re.fullmatch(
                r"(?:vitest|vite|jest)\.config\.(?:ts|mts|cts|js|mjs|cjs)", candidate.name):
            match = pattern.search(read_text(repo / path))
            if match:
                floors.append((f"{path} coverage thresholds lines", match[1]))
    return floors


def plan(repo: Path, data: dict[str, Any], tiers: list[str], package: str | None,
         globs: list[str]) -> tuple:
    paths, counts = maintained([path for path in git(repo, "ls-files", "-z", "--cached").split("\0") if path], globs)
    kept_paths = set(paths)
    project_path = repo / "pyproject.toml"
    project = tomllib.loads(read_text(project_path)) if "pyproject.toml" in kept_paths else {}
    invoked: dict[str, list[dict[str, Any]]] = {}
    for item in invoked_configs(repo, paths):
        invoked.setdefault(item["tool"], []).append(item)
    names, roots = packages(paths)
    ruff = ruff_config(repo, paths)
    ruffs = [(item["path"], load_ruff(repo, repo / item["path"])) for item in invoked.get("ruff", [])]
    if ruffs:
        config = repo / invoked["ruff"][0]["path"]
        ruff = invoked_label(invoked["ruff"][0]), ruffs[0][1], config.parent
    elif ruff is not None:
        ruffs = [(ruff[0], ruff[1])]
    ruff_dir = None if ruff is None else ruff[2].resolve().relative_to(repo.resolve()).as_posix()
    ruff_whole = ruff is not None and (bool(invoked.get("ruff")) or ruff_dir == "." or not any(
        path.endswith(".py") and not path.startswith(f"{ruff_dir}/") for path in paths))
    requires = project.get("project", {}).get("requires-python", "")
    if not requires and ruff is not None and (ruff[2] / "pyproject.toml").is_file():
        nested = tomllib.loads((ruff[2] / "pyproject.toml").read_text(encoding="utf-8"))
        requires = nested.get("project", {}).get("requires-python", "")
    match = re.search(r">=\s*(\d+)\.(\d+)", requires) if isinstance(requires, str) else None
    version = f"{match[1]}.{match[2]}" if match else None
    report: dict[str, Any] = {"excluded": counts, "proposed": [], "kept": [], "unproposed": []}
    files = {}
    minimum = data["coverage"]["minimum"]

    def missing(tool: str, reason: str) -> None:
        report["unproposed"].append({"tool": tool, "reason": reason})

    def propose(tool: str, path: str, render: Any) -> None:
        if tool == "ruff" and ruff is not None and not ruff_whole:
            report["kept"].append({"tool": tool, "path": ruff[0]})
            missing(tool, f"kept config {ruff[0]} covers only {ruff_dir}/; the proposed root config covers the rest")
        kept = ruff[0] if tool == "ruff" and ruff_whole else existing(repo, kept_paths, project, tool, invoked)
        if kept:
            report["kept"].append({"tool": tool, "path": kept})
            report["kept"] += [{"tool": tool, "path": invoked_label(item)} for item in invoked.get(tool, [])[1:]]
            return
        content, reason = render()
        if reason:
            missing(tool, reason)
        else:
            files[path] = content
            report["proposed"].append({"tool": tool, "path": path})

    def proofs_check(gap: str) -> None:
        floor = dig(tomllib.loads(read_text(repo / "proofs.toml")), "coverage", "floor") if "proofs.toml" in kept_paths else None
        if floor is None:
            missing("coverage", gap)
        elif meets(floor, minimum):
            report["kept"].append({"tool": "coverage", "path": "proofs.toml [coverage] floor"})
        else:
            missing("coverage", f"proofs.toml [coverage] floor = {floor}; TEST.coverage-floor wants >= {minimum}")

    python = "pyproject.toml" in kept_paths or names or any(path.endswith(".py") for path in paths)
    if python:
        propose("ruff", "ruff.toml", lambda: (
            (render_ruff(data, version), None) if version else
            (None, "set project.requires-python first")))
        propose("mypy", "mypy.ini", lambda: (
            (None, "set project.requires-python first") if not version else
            (render_mypy(data, version, names, roots), None) if names else
            (None, "the repo has no package with __init__.py")))
        for tool, gap in python_gaps(repo, kept_paths, project, data, ruffs, invoked):
            missing(tool, gap)
        coverage = coverage_config(repo, kept_paths, project)
        if coverage is None:
            files[".coveragerc"] = f"[report]\nfail_under = {minimum}\n"
            report["proposed"].append({"tool": "coverage", "path": ".coveragerc"})
        else:
            name, value = coverage
            report["kept"].append({"tool": "coverage", "path": name})
            if value is None:
                missing("coverage", f"{name} lacks TEST.coverage-floor fail_under >= {minimum}")
            elif not meets(value, minimum):
                missing("coverage", f"{name} sets fail_under = {value}; TEST.coverage-floor wants >= {minimum}")
    if tiers or package:
        propose("importlinter", ".importlinter", lambda: (
            (render_layers(package, tiers), None) if package and len(tiers) >= 2 else
            (None, "provide --tiers with at least two layers and --import-package")))
    tracked = [PurePosixPath(path) for path in paths if "node_modules" not in PurePosixPath(path).parts]
    for folder in sorted({path.parent.as_posix() for path in tracked if path.name == "package.json"}):
        where = PurePosixPath(folder, "package.json").as_posix()
        floors = js_floors(repo, kept_paths, folder)
        if not floors:
            missing("coverage", f"{where} lacks TEST.coverage-floor lines >= {minimum}; add coverageThreshold.global.lines (Jest), test.coverage.thresholds.lines (Vitest) or c8 lines with check-coverage")
        for label, value in floors:
            if meets(value, minimum):
                report["kept"].append({"tool": "coverage", "path": label})
            else:
                missing("coverage", f"{label} sets lines = {value}; TEST.coverage-floor wants >= {minimum}")
    tsc_paths = {PurePosixPath(item["path"]).parent.as_posix(): item["path"] for item in invoked.get("tsc", [])}
    configs = {path.parent.as_posix() for path in tracked if path.name == "tsconfig.json"} | set(tsc_paths)
    sources = [path.as_posix() for path in tracked if path.suffix in (".ts", ".tsx", ".mts", ".cts")]
    scripts = [path for path in tracked if path.suffix in (".js", ".jsx", ".mjs", ".cjs")]

    def below(folder: str, path: str) -> bool:
        return folder == "." or path == folder or path.startswith(f"{folder}/")

    ts_dirs = sorted(configs | {
        path.parent.as_posix() for path in tracked if path.name == "package.json"
        and not any(below(config, path.parent.as_posix()) for config in configs)
        and any(below(path.parent.as_posix(), source) for source in sources)
    })
    for ts_dir in ts_dirs:
        name = tsc_paths.get(ts_dir, "tsconfig.json" if ts_dir == "." else f"{ts_dir}/tsconfig.json")
        if name not in kept_paths:
            files[name] = json.dumps({"compilerOptions": data["tsc"]["compilerOptions"]}, indent=2) + "\n"
            report["proposed"].append({"tool": "tsc", "path": name})
            continue
        report["kept"].append({"tool": "tsc", "path": name})
        try:
            options = compiler_options(repo, repo / name)
            for key, value in data["tsc"]["compilerOptions"].items():
                if options.get(key) != value:
                    missing("tsc", f"{name} lacks TSC.{key}: {json.dumps(value)}")
        except (ValueError, OSError) as error:
            missing("tsc", f"{name} tsc settings not verified: {error}")
    if sources or scripts:
        propose("oxlint", ".oxlintrc.json", lambda: (
            json.dumps(data["oxlint"], indent=2) + "\n", None))
    go_mods = sorted(path for path in kept_paths if PurePosixPath(path).name == "go.mod")
    if go_mods:
        def go_config() -> tuple:
            modules = []
            for go_mod in go_mods:
                module = re.search(r"^module\s+(\S+)", (repo / go_mod).read_text(), re.MULTILINE)
                if module is None:
                    return None, f"{go_mod} declares no module path"
                modules.append(module[1])
            config = json.loads(json.dumps(data["golangci"]))
            config["formatters"]["settings"] = {"goimports": {"local-prefixes": modules}}
            return to_yaml(config), None
        propose("golangci-lint", ".golangci.yml", go_config)
        threshold = next((name for name in (".testcoverage.yml", ".testcoverage.yaml") if name in kept_paths), None)
        if threshold is None:
            proofs_check(f"Go has no coverage floor; add threshold.total: {minimum} to .testcoverage.yml or [coverage] floor = {minimum} to proofs.toml")
        else:
            total = re.search(r"^[ \t]*total:[ \t]*(\d+(?:\.\d+)?)[ \t]*(?:#.*)?$", read_text(repo / threshold), re.MULTILINE)
            if total is None:
                missing("coverage", f"{threshold} lacks TEST.coverage-floor threshold.total >= {minimum}")
            elif meets(total[1], minimum):
                report["kept"].append({"tool": "coverage", "path": f"{threshold} threshold.total"})
            else:
                missing("coverage", f"{threshold} sets threshold.total = {total[1]}; TEST.coverage-floor wants >= {minimum}")
    shell_suffixes = sorted({PurePosixPath(path).suffix for path in paths} & {".sh", ".bash", ".bats"})
    if shell_suffixes:
        rc = [f"enable={name}" for name in data["shellcheck"]["enable"]]
        rc.extend(f"{key}={setting_text(value)}" for key, value in data["shellcheck"].items()
                  if key != "enable")
        propose("shellcheck", ".shellcheckrc", lambda: ("\n".join(rc) + "\n", None))
        shfmt = data["shfmt"]
        lines = ["root = true", "", shfmt["section"]]
        lines.extend(f"{key} = {setting_text(value)}" for key, value in shfmt["settings"].items())
        propose("shfmt", ".editorconfig", lambda: ("\n".join(lines) + "\n", None))
        if ".editorconfig" in kept_paths:
            text = (repo / ".editorconfig").read_text(encoding="utf-8")
            for key, value in shfmt["settings"].items():
                if any(editor_values(text, f"script{suffix}").get(key) != setting_text(value)
                       for suffix in shell_suffixes):
                    missing("shfmt", f".editorconfig lacks SHFMT.{key}: {setting_text(value)}")
        proofs_check(f"shell scripts have no coverage floor; add [coverage] floor = {minimum} to proofs.toml; kcov and bashcov have no floor setting")
    return files, report


def generate(repo: Path, out: Path, tiers: list[str], package: str | None, globs: list[str]) -> dict:
    repo, out = repo.resolve(), out.resolve()
    if not repo.is_dir():
        raise ValueError("--repo must be an existing Git checkout")
    checkout = Path(git(repo, "rev-parse", "--show-toplevel").strip()).resolve()
    if repo != checkout:
        raise ValueError("--repo must name the Git checkout root")
    if out.is_relative_to(checkout):
        raise ValueError("--out must resolve outside the target checkout")
    files, report = plan(repo, load_data(), tiers, package, globs)
    for name in files:
        if (out / name).resolve().is_relative_to(checkout):
            raise ValueError("proposal destination resolves inside the target checkout")
    out.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        (out / name).parent.mkdir(parents=True, exist_ok=True)
        (out / name).write_text(content, encoding="utf-8")
    return report


def assert_catalogue_consistency(data: dict[str, Any]) -> None:
    rules = json.loads((ASSETS / "guardrail-rules.json").read_text(encoding="utf-8"))["rules"]
    rows = {row["id"]: row["contract"] for row in rules}
    assert all(rule.split("/")[0] in data["oxlint"]["plugins"] for rule in data["oxlint"]["rules"])
    enabled = set(data["golangci"]["linters"]["enable"])
    for key, row in rows.items():
        if key.startswith(("GOLANGCI.LIMIT.", "GOLANGCI.RULE.")):
            assert row["linter"] in enabled, key
    for key in (
        "OXLINT.LIMIT.complexity", "OXLINT.LIMIT.max-params",
        "OXLINT.LIMIT.max-statements", "OXLINT.LIMIT.max-dependencies",
        "GOLANGCI.LIMIT.gocyclo.min-complexity", "GOLANGCI.LIMIT.funlen.statements",
        "GOLANGCI.LIMIT.revive.argument-limit",
    ):
        row = rows[key]
        limit = row["value"][1]["max"] if key.startswith("OXLINT.") else row["value"]
        mirrored = rows[row["mirrors"]]
        assert limit == mirrored.get("value", mirrored.get("max_non_stdlib_dependencies")), key


def staged(repo: Path, out: Path, tiers: list[str], package: str | None,
           globs: list[str] | None = None) -> dict[str, Any]:
    git(repo, "add", "-A")
    return generate(repo, out, tiers, package, globs or [])


def self_test() -> None:
    assert_catalogue_consistency(load_data())
    minimum = load_data()["coverage"]["minimum"]
    root = Path(tempfile.mkdtemp(prefix="tool-configs-test-"))
    try:
        repo, out = root / "repo", root / "out"
        repo.mkdir()
        git(repo, "init", "-q")
        (repo / "src/target").mkdir(parents=True)
        (repo / "src/target/__init__.py").write_text("")
        project = '[project]\nname = "target"\nrequires-python = ">=3.11"\n'
        (repo / "pyproject.toml").write_text(project)
        report = staged(repo, out, ["core", "cli"], "target")
        assert {item["tool"] for item in report["proposed"]} == {"ruff", "mypy", "importlinter", "coverage"}
        assert (out / ".coveragerc").read_text() == f"[report]\nfail_under = {minimum}\n"
        ruff = tomllib.loads((out / "ruff.toml").read_text())
        assert ruff["target-version"] == "py311"
        assert "known-first-party" not in ruff["lint"]["isort"], ruff
        mypy = configparser.ConfigParser()
        mypy.read(out / "mypy.ini")
        assert mypy["mypy"]["python_version"] == "3.11"
        assert mypy["mypy"]["packages"] == "target"
        assert mypy["mypy"]["mypy_path"] == "src"
        assert "layers =\n    cli\n    core\n" in (out / ".importlinter").read_text()
        assert not (repo / "ruff.toml").exists()
        (repo / "pyproject.toml").write_text(project + "\n[tool.ruff]\nline-length = 100\n")
        report = staged(repo, root / "kept", [], None)
        assert {"tool": "ruff", "path": "pyproject.toml [tool.ruff]"} in report["kept"]
        reasons = [item["reason"] for item in report["unproposed"] if item["tool"] == "ruff"]
        assert "ruff config lacks lint.select C901" in reasons, reasons
        assert "ruff config lacks lint.mccabe.max-complexity = 10" in reasons, reasons
        (repo / "pyproject.toml").write_text(project + "\n[tool.ruff]\nfix = true\n")
        reasons = [item["reason"] for item in staged(repo, root / "kept2", [], None)["unproposed"]]
        assert "ruff config sets root.fix = true, catalogue wants false" in reasons, reasons
        assert not (root / "kept/ruff.toml").exists()
        assert ruff_covers("B", "B006") and not ruff_covers("B", "BLE001")
        assert ruff_covers("PL", "PLR0904") and ruff_covers("C", "C901") and not ruff_covers("C4", "C901")
        assert stricter_or_equal("exclude", [], [".build"]) and not stricter_or_equal("exclude", [".build", "src"], [".build"])
        assert stricter_or_equal("select", ["B", "C901"], ["B"])
        assert stricter_or_equal("max-complexity", 8, 10) and not stricter_or_equal("max-complexity", 12, 10)
        nested = root / "nested"
        (nested / "tools/app").mkdir(parents=True)
        (nested / "shared").mkdir()
        git(nested, "init", "-q")
        (nested / "tools/app/pyproject.toml").write_text(
            '[project]\nname = "app"\nrequires-python = ">=3.12"\n'
            '[tool.ruff]\nextend = "../../shared/ruff.toml"\n')
        (nested / "shared/ruff.toml").write_text('[lint]\nselect = ["B"]\n')
        (nested / "tools/app/main.py").write_text("pass\n")
        report = staged(nested, root / "nested-out", [], None)
        assert {"tool": "ruff", "path": "tools/app/pyproject.toml [tool.ruff] extending shared/ruff.toml"} in report["kept"], report
        assert {"tool": "ruff", "path": "ruff.toml"} not in report["proposed"], report
        reasons = [item["reason"] for item in report["unproposed"] if item["tool"] == "ruff"]
        assert "ruff config lacks lint.select BLE001" in reasons, reasons
        assert not any("requires-python" in reason for reason in reasons), reasons
        (nested / "scripts").mkdir()
        (nested / "scripts/tool.py").write_text("pass\n")
        report = staged(nested, root / "nested-root", [], None)
        assert {"tool": "ruff", "path": "ruff.toml"} in report["proposed"], report
        assert any("covers only tools/app/" in item["reason"] for item in report["unproposed"]), report
        (repo / "package.json").write_text("{}")
        (repo / "src/app.ts").write_text("export {};\n")
        (repo / "go.mod").write_text("module example.com/shop\n")
        (repo / "release.sh").write_text("#!/bin/sh\n")
        out = root / "languages"
        report = staged(repo, out, [], None)
        options = json.loads((out / "tsconfig.json").read_text())["compilerOptions"]
        assert options == load_data()["tsc"]["compilerOptions"]
        assert json.loads((out / ".oxlintrc.json").read_text()) == load_data()["oxlint"]
        go_text = (out / ".golangci.yml").read_text()
        assert "local-prefixes:\n" in go_text and "- example.com/shop\n" in go_text, go_text
        assert re.search(r"arguments:\n\s+- \d+\n", go_text), go_text
        assert 'version: "2"\n' in go_text and "pattern: ^exec\\.Command$\n" in go_text, go_text
        assert go_text.endswith("\n") and not go_text.endswith("\n\n") and "'" not in go_text, go_text
        for line in go_text.splitlines():
            assert line == line.rstrip() and (len(line) - len(line.lstrip())) % 2 == 0, line
        assert [yaml_scalar(item) for item in ("2", "yes", "a: b", "-x", "1.24", "example.com/x", 10, True)] == [
            '"2"', '"yes"', '"a: b"', '"-x"', '"1.24"', "example.com/x", "10", "true"]
        assert not (out / ".golangci.json").exists()
        assert "enable=check-set-e-suppressed\n" in (out / ".shellcheckrc").read_text()
        assert "[*.{sh,bash,bats}]\nindent_style = space\n" in (out / ".editorconfig").read_text()
        (repo / "tsconfig.json").write_text('{"extends":"./base.json"}')
        (repo / "base.json").write_text('{"compilerOptions":{"strict":true,},}')
        (repo / "eslint.config.js").write_text("export default [];\n")
        (repo / ".editorconfig").write_text("[*.{sh,bash}]\nindent_style = space\n")
        report = staged(repo, root / "existing", [], None)
        assert {"tool": "tsc", "path": "tsconfig.json"} in report["kept"]
        assert {"tool": "oxlint", "path": "eslint.config.js"} in report["kept"]
        assert not any("TSC.strict:" in item["reason"] for item in report["unproposed"])
        assert any("SHFMT.indent_size" in item["reason"] for item in report["unproposed"])
        nested_go = root / "nested-go"
        (nested_go / "gate").mkdir(parents=True)
        git(nested_go, "init", "-q")
        (nested_go / "gate/go.mod").write_text("module example.com/shop/gate\n")
        report = staged(nested_go, root / "nested-go-out", [], None)
        assert {"tool": "golangci-lint", "path": ".golangci.yml"} in report["proposed"], report
        assert "- example.com/shop/gate\n" in (root / "nested-go-out/.golangci.yml").read_text()
        bats_only = root / "bats-only"
        (bats_only / "tests").mkdir(parents=True)
        git(bats_only, "init", "-q")
        (bats_only / "tests/release.bats").write_text("@test \"release\" {\n  true\n}\n")
        report = staged(bats_only, root / "bats-out", [], None)
        assert {"tool": "shellcheck", "path": ".shellcheckrc"} in report["proposed"], report
        assert {"tool": "shfmt", "path": ".editorconfig"} in report["proposed"], report
        workspace = root / "workspace"
        for folder in ("dashboard", "web/src", "tools"):
            (workspace / folder).mkdir(parents=True)
        git(workspace, "init", "-q")
        (workspace / "dashboard/package.json").write_text("{}")
        (workspace / "dashboard/tsconfig.json").write_text('{"compilerOptions":{}}')
        (workspace / "web/package.json").write_text("{}")
        (workspace / "web/src/app.ts").write_text("export {};\n")
        (workspace / "tools/package.json").write_text("{}")
        report = staged(workspace, root / "packages", [], None)
        assert {"tool": "tsc", "path": "dashboard/tsconfig.json"} in report["kept"], report
        assert any(item["reason"].startswith("dashboard/tsconfig.json lacks TSC.") for item in report["unproposed"]), report
        assert {"tool": "tsc", "path": "web/tsconfig.json"} in report["proposed"], report
        assert not any(item["path"] == "tools/tsconfig.json" for item in report["proposed"]), report
        assert (root / "packages/web/tsconfig.json").is_file()
        (workspace / "types").mkdir()
        (workspace / "types/package.json").write_text("{}")
        (workspace / "types/index.d.ts").write_text("export {};\n")
        report = staged(workspace, root / "declarations", [], None)
        assert {"tool": "tsc", "path": "types/tsconfig.json"} in report["proposed"], report
        frozen = root / "frozen"
        (frozen / "evaluation/fixture").mkdir(parents=True)
        git(frozen, "init", "-q")
        (frozen / "evaluation/fixture/package.json").write_text("{}")
        (frozen / "evaluation/fixture/app.ts").write_text("export {};\n")
        (frozen / "evaluation/fixture/tool.js").write_text("export {};\n")
        (frozen / "toolchain").mkdir()
        (frozen / "toolchain/package.json").write_text("{}")
        report = staged(frozen, root / "frozen-out", [], None, ["evaluation/**", "absent/**"])
        assert report["excluded"] == {"evaluation/**": 3, "absent/**": 0}, report
        assert report["proposed"] == [], report
        (frozen / "loose.js").write_text("export {};\n")
        (frozen / "loose.sh").write_text("#!/bin/sh\n")
        assert generate(frozen, root / "frozen-untracked", [], None, ["evaluation/**"])["proposed"] == []
        invoked = root / "invoked"
        (invoked / "shared/config").mkdir(parents=True)
        git(invoked, "init", "-q")
        (invoked / "pyproject.toml").write_text('[project]\nname = "app"\nrequires-python = ">=3.12"\n')
        (invoked / "shared/__init__.py").write_text("")
        (invoked / "shared/config/ruff.toml").write_text("line-length = 100\n")
        (invoked / "shared/config/mypy.ini").write_text("[mypy]\nstrict = True\n")
        (invoked / ".coveragerc").write_text(f"[report]\nfail_under = {minimum}\n")
        (invoked / ".pre-commit-config.yaml").write_text(
            "repos:\n  - repo: local\n    hooks:\n      - id: lint\n"
            "        entry: ruff check --config shared/config/ruff.toml\n      - id: types\n"
            "        entry: mypy --config-file=shared/config/mypy.ini\n")
        report = staged(invoked, root / "invoked-out", [], None)
        assert report["proposed"] == [], report
        kept = {item["tool"]: item["path"] for item in report["kept"]}
        assert kept["ruff"] == "shared/config/ruff.toml (invoked by .pre-commit-config.yaml:4)", kept
        assert kept["mypy"] == "shared/config/mypy.ini (invoked by .pre-commit-config.yaml:6)", kept
        reasons = [item["reason"] for item in report["unproposed"]]
        assert "ruff config lacks lint.select C901" in reasons, reasons
        assert "mypy config lacks warn_unused_ignores = True" in reasons and not any(
            reason.startswith("mypy config lacks strict") for reason in reasons), reasons
        multi = root / "multi"
        (multi / "a").mkdir(parents=True)
        (multi / "b").mkdir()
        git(multi, "init", "-q")
        (multi / "pyproject.toml").write_text('[project]\nname = "app"\nrequires-python = ">=3.12"\n')
        (multi / "a/ruff.toml").write_text('[lint]\nselect = ["ALL"]\n')
        (multi / "b/ruff.toml").write_text("line-length = 100\n")
        (multi / ".coveragerc").write_text(f"[report]\nfail_under = {minimum}\n")
        (multi / ".pre-commit-config.yaml").write_text(
            "repos:\n  - repo: local\n    hooks:\n      - id: a\n"
            "        entry: ruff check --config a/ruff.toml a\n      - id: b\n"
            "        entry: ruff check --config b/ruff.toml b\n")
        report = staged(multi, root / "multi-out", [], None)
        assert report["proposed"] == [], report
        kept_ruff = [item["path"].split(" ")[0] for item in report["kept"] if item["tool"] == "ruff"]
        assert kept_ruff == ["a/ruff.toml", "b/ruff.toml"], report
        reasons = [item["reason"] for item in report["unproposed"]]
        assert "b/ruff.toml: ruff config lacks lint.select C901" in reasons, reasons
        assert not any(reason.startswith("a/ruff.toml: ruff config lacks lint.select") for reason in reasons), reasons
        below = root / "coverage-below"
        below.mkdir()
        git(below, "init", "-q")
        (below / "pyproject.toml").write_text(project + f"\n[tool.coverage.report]\nfail_under = {minimum - 5}\n")
        report = staged(below, root / "coverage-below-out", [], None)
        assert {"tool": "coverage", "path": "pyproject.toml"} in report["kept"], report
        assert f"pyproject.toml sets fail_under = {minimum - 5}; TEST.coverage-floor wants >= {minimum}" in [item["reason"] for item in report["unproposed"]], report
        assert not any(item["tool"] == "coverage" for item in report["proposed"]), report
        at_minimum = root / "coverage-minimum"
        at_minimum.mkdir()
        git(at_minimum, "init", "-q")
        (at_minimum / "pyproject.toml").write_text(project + f"\n[tool.coverage.report]\nfail_under = {minimum}\n")
        report = staged(at_minimum, root / "coverage-minimum-out", [], None)
        assert {"tool": "coverage", "path": "pyproject.toml"} in report["kept"], report
        assert not any(item["tool"] == "coverage" for item in report["unproposed"] + report["proposed"]), report
        go_floor = root / "go-floor"
        go_floor.mkdir()
        git(go_floor, "init", "-q")
        (go_floor / "go.mod").write_text("module example.com/shop\n")
        report = staged(go_floor, root / "go-floor-out", [], None)
        assert not any(item["tool"] == "coverage" for item in report["proposed"]), report
        assert any(item["tool"] == "coverage" and "threshold.total" in item["reason"] for item in report["unproposed"]), report
        vitest = root / "vitest"
        vitest.mkdir()
        git(vitest, "init", "-q")
        (vitest / "package.json").write_text("{}")
        (vitest / "vitest.config.ts").write_text("export default { test: { coverage: { thresholds: { lines: %d } } } };\n" % minimum)
        report = staged(vitest, root / "vitest-out", [], None)
        assert {"tool": "coverage", "path": "vitest.config.ts coverage thresholds lines"} in report["kept"], report
        assert not any(item["reason"].startswith("package.json lacks") for item in report["unproposed"]), report
        shell_floor = root / "shell-floor"
        shell_floor.mkdir()
        git(shell_floor, "init", "-q")
        (shell_floor / "run.sh").write_text("#!/bin/sh\n")
        (shell_floor / "proofs.toml").write_text(f"[coverage]\nfloor = {minimum - 5}\n")
        report = staged(shell_floor, root / "shell-floor-out", [], None)
        assert f"proofs.toml [coverage] floor = {minimum - 5}; TEST.coverage-floor wants >= {minimum}" in [item["reason"] for item in report["unproposed"]], report
        plain = root / "plain"
        plain.mkdir()
        git(plain, "init", "-q")
        (plain / "app.js").write_text("export {};\n")
        report = staged(plain, root / "plain-out", [], None)
        assert {"tool": "oxlint", "path": ".oxlintrc.json"} in report["proposed"], report
        assert not any(item["tool"] == "tsc" for item in report["proposed"]), report
        (repo / "pyproject.toml").write_text('[project]\nname = "target"\n')
        (repo / "go.mod").write_text("go 1.24\n")
        report = staged(repo, root / "underivable", [], None)
        assert any(item["tool"] == "ruff" for item in report["unproposed"])
        assert any(item["tool"] == "golangci-lint" for item in report["unproposed"])
        result = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "--repo", str(repo),
             "--out", str(repo / "bad")], capture_output=True, text=True, check=False,
        )
        assert result.returncode == 2, result.stderr
        assert not (repo / "bad").exists()
        (root / "linked").symlink_to(repo, target_is_directory=True)
        try:
            staged(repo, root / "linked", [], None)
        except ValueError:
            pass
        else:
            raise AssertionError("inside-checkout symlink accepted")
    finally:
        shutil.rmtree(root)
    print("self-test ok")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--tiers", help="tier modules relative to --import-package, lowest first (core,cli)")
    parser.add_argument("--import-package")
    parser.add_argument("--exclude", action="append", default=[])
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        try:
            self_test()
            return 0
        except Exception as error:
            print(f"self-test failed: {error}", file=sys.stderr)
            return 1
    if args.repo is None or args.out is None:
        parser.error("--repo and --out are required")
    tiers = args.tiers.split(",") if args.tiers else []
    identifier = r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*"
    if args.tiers is not None and (len(tiers) < 2 or len(set(tiers)) != len(tiers)
                                   or not all(re.fullmatch(identifier, tier) for tier in tiers)):
        parser.error("--tiers requires at least two distinct module names relative to --import-package, lowest first")
    if args.import_package and not re.fullmatch(identifier, args.import_package):
        parser.error("--import-package must be a dotted Python package name")
    try:
        print(json.dumps(generate(args.repo, args.out, tiers, args.import_package, args.exclude), indent=2))
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
