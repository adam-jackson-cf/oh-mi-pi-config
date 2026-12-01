from __future__ import annotations

import argparse
import configparser
import fnmatch
import json
import math
import os
import re
import subprocess
import sys
import tomllib
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from xml.etree import ElementTree

from .settings import PROOFS_FILE

MINIMUM_FLOOR_PERCENT = 95
FLOOR_RULE = "TEST.coverage-floor"
RATCHET_RULE = "TEST.coverage-ratchet"
PYTHON_PACK = "python"
SHELL_PACK = "shell"
GIT_TIMEOUT_SECONDS = 60
PYTHON_CONFIGS = ("pyproject.toml", ".coveragerc", "setup.cfg", "tox.ini")
PREFIXED_CONFIGS = ("setup.cfg", "tox.ini")
SECTION_PREFIX = "coverage:"
PYTHON_EXCLUSION_KEYS = ("omit", "include", "source", "exclude_lines", "exclude_also")
PYTHON_MARKER_KEYS = ("exclude_lines", "exclude_also")
PYTHON_PRAGMA = re.compile(r"#\s*(pragma|PRAGMA)[:\s]?\s*(no|NO)\s*(cover|COVER)")
SHELL_PRAGMA = "# :nocov:"
PYTHON_SOURCE_SUFFIXES = (".py",)
SHELL_SOURCE_SUFFIXES = (".sh", ".bash", ".bats")
KCOV = "kcov"
KCOV_FLAG = re.compile(r"--((?:exclude|include)-[a-z-]+)(?:=(\S+))?")
KCOV_MARKER_FLAGS = ("exclude-line", "exclude-region")
HUNK_HEADER = re.compile(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


class UsageError(Exception):
    pass


@dataclass(frozen=True)
class Finding:
    relpath: str
    line: int
    rule: str
    problem: str
    fix: str

    def render(self) -> str:
        return f"{self.relpath}:{self.line}: {self.rule}: {self.problem}; {self.fix}"


class ConfigError(Exception):
    def __init__(self, relpath: str, problem: str, fix: str) -> None:
        super().__init__(problem)
        self.relpath = relpath
        self.problem = problem
        self.fix = fix

    def finding(self, rule: str) -> Finding:
        return Finding(self.relpath, 1, rule, self.problem, self.fix)


@dataclass(frozen=True)
class Home:
    relpath: str
    raw: object


@dataclass(frozen=True)
class Exemption:
    rule: str
    path: str
    check: str | None
    expires: date


Settings = dict[tuple[str, str], tuple[str, ...]]
Added = dict[str, list[tuple[int, str]]]


def _git(repo_root: Path, *arguments: str) -> subprocess.CompletedProcess[bytes]:
    environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    try:
        return subprocess.run(
            ["git", "-C", str(repo_root), *arguments],
            capture_output=True,
            check=False,
            env=environment,
            timeout=GIT_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise UsageError(f"git could not run: {error}") from error


def _git_output(repo_root: Path, *arguments: str, allowed: tuple[int, ...] = (0,)) -> str:
    result = _git(repo_root, *arguments)
    if result.returncode not in allowed:
        detail = result.stderr.decode("utf-8", "replace").strip()
        raise UsageError(f"git failed: {detail}")
    return result.stdout.decode("utf-8", "replace")


def _resolve_base(repo_root: Path, base: str) -> str:
    result = _git(repo_root, "rev-parse", "--verify", "--quiet", f"{base}^{{commit}}")
    if result.returncode != 0:
        raise UsageError(f"base {base!r} is not a commit")
    return result.stdout.decode("utf-8").strip()


def _blob(repo_root: Path, revision: str, relpath: str) -> str | None:
    result = _git(repo_root, "cat-file", "blob", f"{revision}:{relpath}")
    if result.returncode != 0:
        return None
    try:
        return result.stdout.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ConfigError(
            relpath, f"is not valid UTF-8 at {revision}", f"save {relpath} as UTF-8"
        ) from error


def _read_text(repo_root: Path, relpath: str) -> str | None:
    path = repo_root / relpath
    if path.is_symlink():
        raise ConfigError(relpath, "is a symbolic link", f"replace {relpath} with a regular file")
    if not path.exists():
        return None
    if not path.is_file():
        raise ConfigError(relpath, "is not a regular file", f"replace {relpath} with a regular file")
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        raise ConfigError(relpath, "is not valid UTF-8", f"save {relpath} as UTF-8") from error
    except OSError as error:
        raise ConfigError(
            relpath, f"cannot be read: {error.strerror or error}", f"make {relpath} readable"
        ) from error


def _kcov_paths(repo_root: Path, revision: str | None) -> list[str]:
    arguments = ["grep", "-z", "-I", "-l", "-F", "-e", KCOV]
    if revision is not None:
        arguments.append(revision)
    output = _git_output(repo_root, *arguments, allowed=(0, 1))
    prefix = "" if revision is None else f"{revision}:"
    return [entry.removeprefix(prefix) for entry in output.split("\0") if entry]


def _tool_names(pack: str, repo_root: Path, revision: str | None) -> Sequence[str]:
    if pack == PYTHON_PACK:
        return PYTHON_CONFIGS
    return _kcov_paths(repo_root, revision)


def _texts(names: Sequence[str], read: Callable[[str], str | None]) -> dict[str, str]:
    return {name: text for name in names if (text := read(name)) is not None}


def _tool_texts(pack: str, repo_root: Path) -> dict[str, str]:
    return _texts(_tool_names(pack, repo_root, None), lambda name: _read_text(repo_root, name))


def _base_texts(pack: str, repo_root: Path, revision: str) -> dict[str, str]:
    names = _tool_names(pack, repo_root, revision)
    return _texts(names, lambda name: _blob(repo_root, revision, name))


def _toml(text: str, relpath: str) -> dict[str, object]:
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(
            relpath, f"is not valid TOML: {error}", f"fix the TOML syntax in {relpath}"
        ) from error


def _parse_proofs(text: str | None) -> dict[str, object]:
    return {} if text is None else _toml(text, PROOFS_FILE)


def _python_sections(relpath: str, text: str) -> dict[str, dict[str, object]]:
    if relpath == "pyproject.toml":
        tool = _toml(text, relpath).get("tool")
        coverage = tool.get("coverage") if isinstance(tool, dict) else None
        if not isinstance(coverage, dict):
            return {}
        return {name: value for name, value in coverage.items() if isinstance(value, dict)}
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read_string(text)
    except configparser.Error as error:
        raise ConfigError(
            relpath, f"is not valid INI: {error}", f"fix the INI syntax in {relpath}"
        ) from error
    sections: dict[str, dict[str, object]] = {}
    for name in parser.sections():
        key = name
        if relpath in PREFIXED_CONFIGS:
            if not name.startswith(SECTION_PREFIX):
                continue
            key = name.removeprefix(SECTION_PREFIX)
        sections[key] = dict(parser[name])
    return sections


def _number(raw: object) -> float | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        value = float(raw)
    elif isinstance(raw, str):
        try:
            value = float(raw.strip())
        except ValueError:
            return None
    else:
        return None
    return value if math.isfinite(value) else None


def _items(value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    raw = [str(item) for item in value] if isinstance(value, list) else str(value).splitlines()
    return tuple(sorted({item.strip() for item in raw if item.strip()}))


def _file_settings(relpath: str, text: str) -> Settings:
    settings: Settings = {}
    for section, values in _python_sections(relpath, text).items():
        for key in PYTHON_EXCLUSION_KEYS:
            items = _items(values.get(key))
            if items:
                settings[(relpath, f"{section}.{key}")] = items
    return settings


def _python_settings(texts: dict[str, str]) -> Settings:
    settings: Settings = {}
    for name in PYTHON_CONFIGS:
        if name in texts:
            settings.update(_file_settings(name, texts[name]))
    return settings


def _kcov_flags(text: str) -> list[tuple[str, str]]:
    flags: list[tuple[str, str]] = []
    for line in re.sub(r"\\\r?\n", " ", text).splitlines():
        if KCOV in line:
            flags.extend((match.group(1), match.group(2) or "") for match in KCOV_FLAG.finditer(line))
    return flags


def _shell_settings(texts: dict[str, str]) -> Settings:
    values: dict[tuple[str, str], set[str]] = {}
    for relpath, text in texts.items():
        for flag, value in _kcov_flags(text):
            values.setdefault((relpath, f"--{flag}"), set()).add(value)
    return {key: tuple(sorted(items)) for key, items in values.items()}


def _settings(pack: str, texts: dict[str, str]) -> Settings:
    return _shell_settings(texts) if pack == SHELL_PACK else _python_settings(texts)


def _kcov_markers(texts: dict[str, str]) -> tuple[str, ...]:
    markers: list[str] = []
    for text in texts.values():
        for flag, value in _kcov_flags(text):
            if flag in KCOV_MARKER_FLAGS:
                markers.extend(item.strip() for item in value.split(",") if item.strip())
    return tuple(markers)


def _markers(pack: str, texts: dict[str, str]) -> tuple[str, ...]:
    if pack == SHELL_PACK:
        return _kcov_markers(texts)
    return tuple(
        marker
        for key, items in _python_settings(texts).items()
        if key[1].rsplit(".", 1)[-1] in PYTHON_MARKER_KEYS
        for marker in items
    )


def _floor_homes(pack: str, texts: dict[str, str], proofs: dict[str, object]) -> list[Home]:
    homes: list[Home] = []
    if pack == PYTHON_PACK:
        for name in PYTHON_CONFIGS:
            if name in texts:
                report = _python_sections(name, texts[name]).get("report", {})
                if "fail_under" in report:
                    homes.append(Home(name, report["fail_under"]))
    coverage = _proofs_coverage(proofs)
    if pack != PYTHON_PACK and "floor" in coverage:
        homes.append(Home(PROOFS_FILE, coverage["floor"]))
    return homes


def _proofs_coverage(proofs: dict[str, object]) -> dict[str, object]:
    coverage = proofs.get("coverage", {})
    if not isinstance(coverage, dict):
        raise UsageError(f"{PROOFS_FILE} [coverage] must be a table")
    return coverage


def _proofs_floor_findings(pack: str, proofs: dict[str, object]) -> list[Finding]:
    if pack != PYTHON_PACK or "floor" not in _proofs_coverage(proofs):
        return []
    return [
        Finding(
            PROOFS_FILE,
            1,
            FLOOR_RULE,
            "python coverage floor must not be set in proofs.toml",
            "move the floor to fail_under in the coverage report settings",
        )
    ]


def _lowest(homes: list[Home]) -> tuple[float, Home] | None:
    readable = [(value, home) for home in homes if (value := _number(home.raw)) is not None]
    return min(readable, key=lambda item: item[0], default=None)


def _exemption(entry: object) -> Exemption:
    if not isinstance(entry, dict):
        raise UsageError(f"{PROOFS_FILE} [[exception]] entries must be tables")
    check = entry.get("check")
    try:
        return Exemption(
            str(entry["rule"]),
            str(entry["path"]),
            None if check is None else str(check),
            date.fromisoformat(str(entry["expires"])),
        )
    except (KeyError, ValueError) as error:
        raise UsageError(
            f"{PROOFS_FILE} [[exception]] needs rule, path and an ISO expires date: {error}"
        ) from error


def _exemptions(proofs: dict[str, object]) -> list[Exemption]:
    entries = proofs.get("exception", [])
    if not isinstance(entries, list):
        raise UsageError(f"{PROOFS_FILE} [[exception]] must be an array of tables")
    return [_exemption(entry) for entry in entries]


def _exempt(exemptions: list[Exemption], rule: str, check: str, relpath: str, today: date) -> bool:
    return any(
        item.rule == rule
        and (item.check is None or item.check == check)
        and item.expires >= today
        and fnmatch.fnmatchcase(relpath, item.path)
        for item in exemptions
    )


def _floor_fix(pack: str) -> str:
    if pack == PYTHON_PACK:
        return f"set fail_under to {MINIMUM_FLOOR_PERCENT} or more in the coverage report settings"
    return f"set [coverage] floor = {MINIMUM_FLOOR_PERCENT} in {PROOFS_FILE}"


def _floor_findings(
    pack: str, homes: list[Home], exemptions: list[Exemption], today: date
) -> list[Finding]:
    if not homes:
        return [Finding(PROOFS_FILE, 1, FLOOR_RULE, "no coverage floor is set", _floor_fix(pack))]
    if len(homes) > 1:
        return [
            Finding(home.relpath, 1, FLOOR_RULE, "coverage floor is set in more than one place", "keep the floor in one place")
            for home in homes
        ]
    home = homes[0]
    value = _number(home.raw)
    if value is None:
        return [
            Finding(
                home.relpath,
                1,
                FLOOR_RULE,
                f"coverage floor {home.raw!r} is not statically readable",
                f"set the floor to a literal number of at least {MINIMUM_FLOOR_PERCENT}",
            )
        ]
    if value >= MINIMUM_FLOOR_PERCENT or _exempt(exemptions, FLOOR_RULE, "minimum", home.relpath, today):
        return []
    return [
        Finding(
            home.relpath,
            1,
            FLOOR_RULE,
            f"coverage floor {value:g} is below the minimum {MINIMUM_FLOOR_PERCENT}",
            f"raise the floor to {MINIMUM_FLOOR_PERCENT} or add an approved exception with check 'minimum'",
        )
    ]


def _report_percent(path: Path) -> float:
    if path.suffix == ".xml":
        rate = _number(ElementTree.parse(path).getroot().get("line-rate"))
        if rate is None:
            raise ValueError("no line-rate attribute")
        return rate * 100
    if path.suffix == ".json":
        line = _number(json.loads(path.read_text(encoding="utf-8"))["result"]["line"])
        if line is None:
            raise ValueError("no result.line value")
        return line
    raise ValueError("unsupported report format")


def _report_findings(repo_root: Path, report: Path, homes: list[Home]) -> list[Finding]:
    lowest = _lowest(homes)
    if lowest is None:
        return []
    floor = lowest[0]
    label = str(report)
    try:
        measured = _report_percent(repo_root / report)
    except (OSError, ValueError, KeyError, TypeError, SyntaxError) as error:
        return [Finding(label, 1, FLOOR_RULE, f"coverage report is unreadable: {error}", "generate the coverage report at this path")]
    if round(measured, 9) >= floor:
        return []
    return [
        Finding(
            label,
            1,
            FLOOR_RULE,
            f"measured coverage {measured:.2f} is below the floor {floor:g}",
            "raise coverage until the report meets the floor",
        )
    ]


def floor_findings(pack: str, repo_root: Path, report: Path | None, today: date) -> list[Finding]:
    try:
        proofs = _parse_proofs(_read_text(repo_root, PROOFS_FILE))
        texts = _tool_texts(pack, repo_root) if pack == PYTHON_PACK else {}
        homes = _floor_homes(pack, texts, proofs)
    except ConfigError as error:
        return [error.finding(FLOOR_RULE)]
    findings = _proofs_floor_findings(pack, proofs)
    findings += _floor_findings(pack, homes, _exemptions(proofs), today)
    if report is not None:
        findings += _report_findings(repo_root, report, homes)
    return findings


def _floor_ratchet(base: list[Home], head: list[Home], exemptions: list[Exemption], today: date) -> list[Finding]:
    before = _lowest(base)
    if before is None:
        return []
    floor = before[0]
    after = _lowest(head)
    if after is None:
        if head:
            relpath = head[0].relpath
            problem = f"coverage floor {head[0].raw!r} is not statically readable"
        else:
            relpath = before[1].relpath
            problem = f"coverage floor {floor:g} was removed"
        if _exempt(exemptions, RATCHET_RULE, "floor", relpath, today):
            return []
        return [
            Finding(relpath, 1, RATCHET_RULE, problem, f"restore a literal floor of {floor:g} or higher")
        ]
    if after[0] >= floor:
        return []
    relpath = after[1].relpath
    if _exempt(exemptions, RATCHET_RULE, "floor", relpath, today):
        return []
    return [
        Finding(
            relpath,
            1,
            RATCHET_RULE,
            f"coverage floor lowered from {floor:g} to {after[0]:g}",
            f"restore a floor of {floor:g} or higher",
        )
    ]


def _show(values: tuple[str, ...]) -> str:
    return ", ".join(values) or "nothing"


def _exclusion_ratchet(before: Settings, after: Settings, exemptions: list[Exemption], today: date) -> list[Finding]:
    findings: list[Finding] = []
    for key in sorted(before.keys() | after.keys()):
        old = before.get(key, ())
        new = after.get(key, ())
        if old == new or _exempt(exemptions, RATCHET_RULE, "exclusion", key[0], today):
            continue
        findings.append(
            Finding(
                key[0],
                1,
                RATCHET_RULE,
                f"{key[1]} changed from {_show(old)} to {_show(new)}",
                "revert the exclusion change or record an approved exception with check 'exclusion'",
            )
        )
    return findings


def _python_marker_matches(marker: str, line: str) -> bool:
    try:
        return re.search(marker, line) is not None
    except re.error:
        return marker in line


def _pragma_in(pack: str, line: str, markers: tuple[str, ...]) -> bool:
    if pack == SHELL_PACK:
        return SHELL_PRAGMA in line or any(marker in line for marker in markers)
    return PYTHON_PRAGMA.search(line) is not None or any(
        _python_marker_matches(marker, line) for marker in markers
    )


def _pragma_ratchet(
    pack: str, added: Added, markers: tuple[str, ...], exemptions: list[Exemption], today: date
) -> list[Finding]:
    findings: list[Finding] = []
    suffixes = SHELL_SOURCE_SUFFIXES if pack == SHELL_PACK else PYTHON_SOURCE_SUFFIXES
    for relpath, lines in added.items():
        if not relpath.endswith(suffixes):
            continue
        if _exempt(exemptions, RATCHET_RULE, "pragma", relpath, today):
            continue
        for line_number, line in lines:
            if _pragma_in(pack, line, markers):
                findings.append(
                    Finding(
                        relpath,
                        line_number,
                        RATCHET_RULE,
                        "coverage pragma added to a changed line",
                        "remove the coverage pragma or record an approved exception with check 'pragma'",
                    )
                )
    return findings


def _parse_added(diff: str) -> Added:
    added: Added = {}
    current: str | None = None
    line_number = 0
    in_hunk = False
    for raw in diff.split("\n"):
        if raw.startswith("diff --git "):
            current = None
            in_hunk = False
        elif not in_hunk and raw.startswith("+++ "):
            name = raw[4:].rstrip("\t")
            current = None if name == "/dev/null" else name.removeprefix("b/")
            if current is not None:
                added.setdefault(current, [])
        elif raw.startswith("@@"):
            match = HUNK_HEADER.match(raw)
            in_hunk = match is not None
            if match is not None:
                line_number = int(match.group(1))
        elif in_hunk and raw.startswith("+"):
            if current is not None:
                added[current].append((line_number, raw[1:]))
            line_number += 1
    return added


def _untracked_added(repo_root: Path) -> Added:
    listing = _git_output(repo_root, "ls-files", "--others", "--exclude-standard", "-z")
    added: Added = {}
    for relpath in filter(None, listing.split("\0")):
        path = repo_root / relpath
        if path.is_symlink() or not path.is_file():
            continue
        try:
            data = path.read_bytes()
        except OSError as error:
            raise UsageError(f"cannot read untracked file {relpath}: {error.strerror or error}") from error
        added[relpath] = list(enumerate(data.decode("utf-8", "replace").split("\n"), start=1))
    return added


def _added_lines(repo_root: Path, revision: str) -> Added:
    diff = _git_output(
        repo_root,
        "-c",
        "core.quotePath=false",
        "diff",
        "--no-color",
        "--no-ext-diff",
        "--no-textconv",
        "--find-renames",
        "--unified=0",
        "--src-prefix=a/",
        "--dst-prefix=b/",
        revision,
        "--",
    )
    return {**_parse_added(diff), **_untracked_added(repo_root)}


def ratchet_findings(pack: str, repo_root: Path, base: str, today: date) -> list[Finding]:
    revision = _resolve_base(repo_root, base)
    try:
        head_proofs = _parse_proofs(_read_text(repo_root, PROOFS_FILE))
        base_proofs = _parse_proofs(_blob(repo_root, revision, PROOFS_FILE))
        base_texts = _base_texts(pack, repo_root, revision)
        head_texts = _tool_texts(pack, repo_root)
        base_homes = _floor_homes(pack, base_texts, base_proofs)
        head_homes = _floor_homes(pack, head_texts, head_proofs)
        base_settings = _settings(pack, base_texts)
        head_settings = _settings(pack, head_texts)
        markers = _markers(pack, base_texts)
    except ConfigError as error:
        return [error.finding(RATCHET_RULE)]
    exemptions = _exemptions(head_proofs)
    return (
        _floor_ratchet(base_homes, head_homes, exemptions, today)
        + _exclusion_ratchet(base_settings, head_settings, exemptions, today)
        + _pragma_ratchet(pack, _added_lines(repo_root, revision), markers, exemptions, today)
    )


def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--repo-root", type=Path, default=Path("."))
    parser.add_argument("--pack", choices=(PYTHON_PACK, SHELL_PACK), default=PYTHON_PACK)


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m gate.python_quality.coverage")
    commands = parser.add_subparsers(dest="command", required=True)
    floor = commands.add_parser("floor")
    _add_common(floor)
    floor.add_argument("--report", type=Path)
    ratchet = commands.add_parser("ratchet")
    _add_common(ratchet)
    ratchet.add_argument("--base", required=True)
    args = parser.parse_args(argv)
    if args.command == "floor" and args.report is not None and args.pack != SHELL_PACK:
        parser.error("--report applies only to --pack shell")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    today = datetime.now(UTC).date()
    try:
        if args.command == "floor":
            findings = floor_findings(args.pack, args.repo_root, args.report, today)
            passed = "Coverage floor check passed."
        else:
            findings = ratchet_findings(args.pack, args.repo_root, args.base, today)
            passed = "Coverage ratchet check passed."
    except UsageError as error:
        print(f"[coverage] {error}", file=sys.stderr)
        return 2
    if findings:
        for finding in findings:
            print(finding.render())
        return 1
    print(passed)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
