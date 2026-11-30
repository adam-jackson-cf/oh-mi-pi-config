#!/usr/bin/env python3
"""List the indexed lines that name each catalogue rule, as rule-ID evidence for the inventory.

Usage:
  python3 find_rule_evidence.py --repo <target> --catalog <guardrail-rules.json> [--exclude <glob> ...]
  python3 find_rule_evidence.py --self-test

For every catalogue rule it searches the text files 'git ls-files --cached' lists (the index: untracked files never
count; .proofs/ excluded) for the rule ID, for each tool identifier its contract names (selector, rule, linter,
formatter) and for the name of each reference checker module (python_quality/fanout.py gives python_quality/fanout
and python_quality.fanout; Go's goquality/placeholder/placeholder.go gives goquality/placeholder;
TypeScript and shell scripts also match by file name, placeholder.ts); an identifier of four
characters or fewer matches only as a quoted string ("F", 'B'). MYPY rules also
match mypy config files (mypy.ini, .mypy.ini, setup.cfg [mypy], pyproject.toml [tool.mypy]): the section header for a
rule without a setting, override sections for MYPY.module-overrides, and else the lines that set the rule's setting (the
ID tail or a setting name in its contract), plus a --<setting> flag on a line naming mypy. PRETTIER rules match
.prettierrc*, prettier.config.* and .prettierignore files (line 0) and lines naming prettier.
--exclude drops matching files (fnmatch, repeatable; `dir/**` also drops the entry `dir` itself, such as a
submodule), as list_scope.py does: they are not searched, and "excluded" reports each glob's matching file count.
Prints one JSON object: {"excluded": {<glob>: <n>}, "rules": {<id>: {"terms": [...], "count": <n>, "hits": [{"path",
"line", "text"}]}}}, with at most 20 hits per rule; an empty hits list means absent. Reads Git state only; writes
nothing.
Exit 0: printed. Exit 2: not a Git work tree or an unreadable catalogue. Python 3.11+, standard library only.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any

IDENTIFIERS = ("selector", "rule", "linter", "formatter")
MAX_HITS = 20
QUOTED_MAX_LENGTH = 4
MYPY_FILES = ("mypy.ini", ".mypy.ini", "setup.cfg", "pyproject.toml")
SETTING = re.compile(r"[a-z]+(?:_[a-z]+)*")
FAMILY_FILES = {"PRETTIER": (".prettierrc*", "prettier.config.*", ".prettierignore")}


class EvidenceError(Exception):
    pass


def excluded(name: str, globs: list[str]) -> list[str]:
    return [glob for glob in globs if fnmatch.fnmatchcase(name, glob) or fnmatch.fnmatchcase(name + "/", glob)]


def child_environment() -> dict[str, str]:
    return {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}


def git(repo: Path, *args: str, data: bytes | None = None) -> bytes:
    result = subprocess.run(
        ["git", "-C", str(repo), *args], input=data, capture_output=True, timeout=120, check=False, env=child_environment()
    )
    if result.returncode:
        raise EvidenceError(result.stderr.decode(errors="replace").strip() or f"git {args[0]} failed")
    return result.stdout


def indexed(repo: Path, globs: list[str]) -> tuple[dict[str, str], dict[str, int]]:
    counts = dict.fromkeys(globs, 0)
    blobs = {}
    for entry in filter(None, git(repo, "ls-files", "--cached", "-s", "-z").decode().split("\0")):
        meta, name = entry.split("\t", 1)
        mode, oid = meta.split()[:2]
        matched = excluded(name, globs)
        for glob in matched:
            counts[glob] += 1
        if not matched and mode in ("100644", "100755") and PurePosixPath(name).parts[0] != ".proofs":
            blobs[name] = oid
    return blobs, counts


def contents(repo: Path, blobs: dict[str, str]) -> dict[str, list[str]]:
    names = sorted(blobs)
    output = git(repo, "cat-file", "--batch", data="".join(f"{blobs[name]}\n" for name in names).encode())
    texts, offset = {}, 0
    for name in names:
        header_end = output.index(b"\n", offset)
        size = int(output[offset:header_end].split()[2])
        body = output[header_end + 1:header_end + 1 + size]
        offset = header_end + 2 + size
        if b"\0" not in body:
            texts[name] = body.decode("utf-8", errors="replace").splitlines()
    return texts


def family(row: dict[str, Any]) -> str:
    return str(row["id"]).split(".", 1)[0]


def checker_names(row: dict[str, Any]) -> list[str]:
    found = []
    for item in row.get("reference", []):
        script = item.get("script") if isinstance(item, dict) else None
        if isinstance(script, str):
            path = PurePosixPath(script)
            if path.suffix == ".go":
                found.append(f"{path.parent.parent.name}/{path.parent.name}")
            elif path.suffix in (".ts", ".sh"):
                found += [f"{path.parent.name}/{path.stem}", path.name]
            else:
                found += [f"{path.parent.name}/{path.stem}", f"{path.parent.name}.{path.stem}"]
    return found


def mypy_settings(row: dict[str, Any]) -> list[str]:
    tail = str(row["id"]).removeprefix("MYPY.").removeprefix("SETTING.")
    found = [tail] if SETTING.fullmatch(tail) else []
    found += [value for value in row["contract"].values()
              if isinstance(value, str) and "_" in value and SETTING.fullmatch(value)]
    return list(dict.fromkeys(found))


def terms(row: dict[str, Any]) -> list[str]:
    contract = row["contract"]
    found = [row["id"]]
    for key in IDENTIFIERS:
        value = contract.get(key)
        if isinstance(value, str) and value:
            found += [f'"{value}"', f"'{value}'"] if len(value) <= QUOTED_MAX_LENGTH else [value]
    found += checker_names(row)
    if family(row) in FAMILY_FILES:
        found.append(family(row).lower())
    return list(dict.fromkeys(found))


def mypy_sections(name: str, lines: list[str]) -> list[tuple[int, str, str]]:
    base = PurePosixPath(name).name
    if base not in MYPY_FILES:
        return []
    found, section = [], ""
    for number, line in enumerate(lines, 1):
        header = re.match(r"^\s*\[\[?\s*([^\]]+?)\s*\]\]?\s*$", line)
        if header:
            title = header[1]
            if base == "pyproject.toml":
                section = ("main" if title == "tool.mypy" else "override" if title.startswith("tool.mypy.") else "")
            else:
                section = "main" if title == "mypy" else "override" if title.startswith("mypy-") else ""
            if section:
                found.append((number, f"[{section}]", line))
        elif section:
            found.append((number, section, line))
    return found


def mypy_evidence(row: dict[str, Any], texts: dict[str, list[str]]) -> tuple[list[str], list[dict[str, Any]]]:
    settings = mypy_settings(row)
    overrides = "overrides" in str(row["id"])
    labels = (["mypy override sections"] if overrides else [f"mypy setting {name}" for name in settings]
              if settings else ["mypy config section"])
    flags = [f"--{name.replace('_', '-')}" for name in settings]
    labels += [f"{flag} with mypy" for flag in flags]
    hits = []
    for name, lines in texts.items():
        for number, kind, line in mypy_sections(name, lines):
            key = re.match(r"^\s*([A-Za-z0-9_-]+)\s*=", line)
            if (overrides and kind == "[override]" or not overrides and not settings and kind == "[main]"
                    or not overrides and key is not None and key[1].lower().replace("-", "_") in settings):
                hits.append({"path": name, "line": number, "text": line.strip()[:200]})
        for number, line in enumerate(lines, 1):
            if "mypy" in line and any(re.search(rf"(?<![\w-]){re.escape(flag)}(?![\w-])", line) for flag in flags):
                hits.append({"path": name, "line": number, "text": line.strip()[:200]})
    return labels, hits


def search(patterns: list[str], texts: dict[str, list[str]]) -> list[dict[str, Any]]:
    hits = []
    for name, lines in texts.items():
        hits += [{"path": name, "line": number, "text": line.strip()[:200]}
                 for number, line in enumerate(lines, 1) if any(pattern in line for pattern in patterns)]
    return hits


def rule_evidence(row: dict[str, Any], texts: dict[str, list[str]]) -> dict[str, Any]:
    patterns = terms(row)
    hits = search(patterns, texts)
    labels = list(patterns)
    if family(row) == "MYPY":
        extra, found = mypy_evidence(row, texts)
        labels += extra
        hits += found
    for glob in FAMILY_FILES.get(family(row), ()):
        labels.append(f"file {glob}")
        hits += [{"path": name, "line": 0, "text": PurePosixPath(name).name}
                 for name in texts if fnmatch.fnmatchcase(PurePosixPath(name).name, glob)]
    unique = {(hit["path"], hit["line"]): hit for hit in hits}
    ordered = [unique[key] for key in sorted(unique)]
    return {"terms": labels, "count": len(ordered), "hits": ordered[:MAX_HITS]}


def evidence(repo: Path, catalog: Path, globs: list[str]) -> dict[str, Any]:
    if subprocess.run(["git", "-C", str(repo), "rev-parse", "--is-inside-work-tree"], capture_output=True,
                      timeout=60, check=False, env=child_environment()).returncode != 0:
        raise EvidenceError(f"not a Git work tree: {repo}")
    try:
        rows = json.loads(catalog.read_text(encoding="utf-8"))["rules"]
    except (OSError, ValueError, KeyError) as error:
        raise EvidenceError(f"cannot read catalogue: {error}") from error
    blobs, counts = indexed(repo, globs)
    texts = contents(repo, blobs)
    return {"excluded": counts, "rules": {row["id"]: rule_evidence(row, texts) for row in rows}}


def self_test() -> int:
    with tempfile.TemporaryDirectory() as scratch:
        leaks = {"GIT_DIR": Path(scratch) / "leak.git", "GIT_INDEX_FILE": Path(scratch) / "leak.index"}
        os.environ.update({key: str(path) for key, path in leaks.items()})
        try:
            result = self_test_cases()
        finally:
            for key in leaks:
                del os.environ[key]
        assert not any(path.exists() for path in leaks.values()), "a Git command used the caller's GIT_* variables"
    return result


def self_test_cases() -> int:
    with tempfile.TemporaryDirectory() as scratch:
        repo, catalog = Path(scratch) / "repo", Path(scratch) / "rules.json"
        subprocess.run(["git", "init", "-q", str(repo)], check=True, timeout=60, env=child_environment())
        files = {
            "ruff.toml": '[lint]\nselect = ["F", "C901"]\n',
            "check.py": 'RULE = "NAME.conventions"\nFORMAT = 1\n',
            "mypy.ini": ("[mypy]\nstrict = True\nwarn_unused_ignores = True\n\n"
                         "[mypy-yaml.*]\nignore_missing_imports = True\n"),
            "pyproject.toml": '[tool.ruff]\nline-length = 100\n[tool.mypy]\nfollow_untyped_imports = true\n',
            "scripts/gate.sh": "mypy --warn-unused-ignores src\nruff check --strict\n"
                               "uv run python -m gate.python_quality.fanout --max 10\n",
            "gate/cmd/check/main.go": 'package main\n\nimport "example.com/gate/goquality/placeholder"\n',
            "gate/typescript-quality/main.ts": 'import { productMockFindings } from "./product-mocks.ts";\n',
            ".prettierrc": '{"proseWrap": "preserve"}\n',
            "package.json": '{"devDependencies": {"prettier": "3.3.3"}}\n',
            "frozen/pins.json": '{"rule": "NAME.conventions", "tool": "prettier"}\n',
            "frozen/mypy.ini": "[mypy]\nstrict = True\n",
        }
        for name, text in files.items():
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_text(text, encoding="utf-8")
        (repo / ".proofs").mkdir()
        (repo / ".proofs" / "state.json").write_text('"NAME.conventions"', encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "."], check=True, timeout=60, env=child_environment())
        (repo / "untracked.py").write_text('RULE = "NAME.conventions"\n', encoding="utf-8")
        rows = [{"id": "RUFF.SELECT.F", "contract": {"selector": "F"}},
                {"id": "RUFF.SETTING.mccabe.max-complexity", "contract": {"selector": "C901", "value": 10}},
                {"id": "NAME.conventions", "contract": {}},
                {"id": "TEST.placement", "contract": {}},
                {"id": "MYPY.strict", "contract": {"value": "True"}},
                {"id": "MYPY.warn_unused_ignores", "contract": {"value": "True"}},
                {"id": "MYPY.follow_imports",
                 "contract": {"value": "normal", "untyped_third_party": "follow_untyped_imports"}},
                {"id": "MYPY.module-overrides", "contract": {"unscoped_exceptions_forbidden": True}},
                {"id": "MYPY.package-coverage", "contract": {}},
                {"id": "FANOUT.general", "contract": {"max_non_stdlib_dependencies": 10},
                 "reference": [{"script": "assets/implementations/python/gate/python_quality/fanout.py"}]},
                {"id": "CODE.no-placeholder-bodies", "contract": {},
                 "reference": [{"script": "assets/implementations/go/gate/goquality/placeholder/placeholder.go"}]},
                {"id": "CODE.no-product-mocks", "contract": {},
                 "reference": [{"script": "assets/implementations/typescript/gate/typescript-quality/product-mocks.ts"}]},
                {"id": "PRETTIER.version", "contract": {"single_exact_repository_pin": True}}]
        catalog.write_text(json.dumps({"rules": rows}), encoding="utf-8")
        report = evidence(repo, catalog, ["frozen/**", "missing/**"])
        rules = report["rules"]

        def places(rule: str) -> list[tuple[str, int]]:
            return [(hit["path"], hit["line"]) for hit in rules[rule]["hits"]]

        assert report["excluded"] == {"frozen/**": 2, "missing/**": 0}, report["excluded"]
        assert rules["RUFF.SELECT.F"]["hits"] == [{"path": "ruff.toml", "line": 2, "text": 'select = ["F", "C901"]'}]
        assert rules["RUFF.SELECT.F"]["terms"] == ["RUFF.SELECT.F", '"F"', "'F'"]
        assert rules["RUFF.SETTING.mccabe.max-complexity"]["count"] == 1
        assert places("NAME.conventions") == [("check.py", 1)], places("NAME.conventions")
        assert rules["TEST.placement"]["hits"] == []
        assert places("MYPY.strict") == [("mypy.ini", 2)], places("MYPY.strict")
        assert places("MYPY.warn_unused_ignores") == [("mypy.ini", 3), ("scripts/gate.sh", 1)]
        assert places("MYPY.follow_imports") == [("pyproject.toml", 4)], places("MYPY.follow_imports")
        assert places("MYPY.module-overrides") == [("mypy.ini", 5)], places("MYPY.module-overrides")
        assert places("MYPY.package-coverage") == [("mypy.ini", 1), ("pyproject.toml", 3)]
        assert places("FANOUT.general") == [("scripts/gate.sh", 3)], places("FANOUT.general")
        assert places("CODE.no-placeholder-bodies") == [("gate/cmd/check/main.go", 3)], places("CODE.no-placeholder-bodies")
        assert places("CODE.no-product-mocks") == [("gate/typescript-quality/main.ts", 1)], places("CODE.no-product-mocks")
        assert "python_quality.fanout" in rules["FANOUT.general"]["terms"]
        assert places("PRETTIER.version") == [(".prettierrc", 0), ("package.json", 1)], places("PRETTIER.version")
    print("self-test ok")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(usage=__doc__)
    parser.add_argument("--repo", type=Path)
    parser.add_argument("--catalog", type=Path)
    parser.add_argument("--exclude", action="append", default=[])
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.repo is None or args.catalog is None:
        parser.error("give --repo and --catalog")
    try:
        print(json.dumps(evidence(args.repo, args.catalog, args.exclude), indent=1))
    except EvidenceError as error:
        print(f"rule-evidence FAIL: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
