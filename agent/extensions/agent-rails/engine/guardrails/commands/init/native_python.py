from __future__ import annotations

import json
import re
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath
from typing import Any, TypeGuard

from guardrails.commands.init.native_tools import HEADER, load_data
from guardrails.context.config.reader import structure_settings
from guardrails.context.config.section_schema import PLACEHOLDER
from guardrails.foundation import conventions
from guardrails.foundation.inventory import as_list
from guardrails.foundation.source import modules, tree

PYPROJECT = "pyproject.toml"
REQUIRES = re.compile(r">=\s*(\d+)\.(\d+)")
NON_PRODUCT = frozenset({"tests", "test", "docs"})
LAYOUT_ROOTS = (".", "src")
FANOUT_KEYS = "checkers.python.source_roots and checkers.python.fanout.root_packages"


def pyproject(repo: Path) -> dict[str, Any]:
    """The root pyproject.toml's tables, {} when there is none; SourceError when it does
    not read as TOML."""
    if not (repo / PYPROJECT).is_file():
        return {}
    return modules.pyproject(PYPROJECT, tree.read(repo, PYPROJECT))


def python_version(project: dict[str, Any]) -> tuple[int, int] | None:
    requires = project.get("project", {}).get("requires-python")
    match = REQUIRES.search(requires) if isinstance(requires, str) else None
    return (int(match.group(1)), int(match.group(2))) if match else None


def top_packages(repo: Path, root_name: str) -> list[str]:
    root = repo / root_name
    if not root.is_dir():
        return []
    return sorted(
        child.name
        for child in root.iterdir()
        if child.is_dir()
        and (child / modules.package_marker()).is_file()
        and child.name not in NON_PRODUCT
        and not conventions.ignored_path(f"{child.name}/{modules.package_marker()}")
        and not child.name.startswith(".")
    )


def packages(repo: Path) -> tuple[list[str], list[str]]:
    names: list[str] = []
    roots: list[str] = []
    for root_name in LAYOUT_ROOTS:
        found = top_packages(repo, root_name)
        if found:
            names.extend(found)
            roots.append(root_name)
    return names, roots


def package_find(project: dict[str, Any]) -> dict[str, Any] | None:
    declared = project.get("tool", {}).get("setuptools", {}).get("packages")
    find = declared.get("find") if isinstance(declared, dict) else None
    return find if isinstance(find, dict) else None


def discovered_packages(
    repo: Path, project: dict[str, Any]
) -> tuple[dict[str, str], list[str]]:
    find = package_find(project)
    if find is None:
        roots, include, exclude = list(LAYOUT_ROOTS), ["*"], []
    else:
        roots = as_list(find.get("where", ["."]))
        include = as_list(find.get("include", ["*"]))
        exclude = as_list(find.get("exclude", []))
    roots = [PurePosixPath(root).as_posix() for root in roots]
    found: dict[str, str] = {}
    for root in roots:
        for name in top_packages(repo, root):
            if (
                name.isidentifier()
                and any(fnmatchcase(name, pattern) for pattern in include)
                and not any(fnmatchcase(name, pattern) for pattern in exclude)
            ):
                found.setdefault(name, root)
    return found, roots


def script_root(repo: Path, roots: list[str], name: str) -> str | None:
    files = [name + extension for extension in conventions.runtime_extensions("python")]
    return next(
        (
            root
            for root in roots
            if (repo / root / name).is_dir()
            or any((repo / root / file).is_file() for file in files)
        ),
        None,
    )


def fanout_settings(repo: Path) -> tuple[dict[str, Any] | None, list[str]]:
    try:
        text = tree.read(repo, PYPROJECT)
        project = modules.pyproject(PYPROJECT, text)
        scripts = modules.project_scripts(PYPROJECT, text)
    except (OSError, tree.SourceError) as error:
        return None, [
            f"checkers: cannot read {PYPROJECT} ({error}); set {FANOUT_KEYS} by hand"
        ]
    found, roots = discovered_packages(repo, project)
    report: list[str] = []
    for script, target in scripts:
        name = target.partition(":")[0].strip().split(".")[0]
        if name in found or not name.isidentifier():
            continue
        root = script_root(repo, roots, name)
        if root is None:
            report.append(
                f"checkers: script {script} runs {name}, which no source root "
                f"({', '.join(roots)}) holds"
            )
        else:
            found[name] = root
    if not found:
        return None, [
            *report,
            f"checkers: {FANOUT_KEYS} not drafted; {PYPROJECT} declares no first-party "
            f"package under {', '.join(roots)}; set them by hand",
        ]
    source_roots = [root for root in roots if root in found.values()]
    packages_found = sorted(found)
    return {
        "source_roots": source_roots,
        "fanout": {"root_packages": packages_found},
    }, [
        *report,
        f"checkers: drafted checkers.python.source_roots {json.dumps(source_roots)} and "
        f"checkers.python.fanout.root_packages {json.dumps(packages_found)} from "
        f"{PYPROJECT}; check them",
    ]


def toml_value(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        return "[" + ", ".join(toml_value(item) for item in value) + "]"
    return json.dumps(value)


def toml_key(key: str) -> str:
    return key if re.fullmatch(r"[A-Za-z0-9_-]+", key) else json.dumps(key)


def render_ruff(
    data: dict[str, Any], version: tuple[int, int], first_party: list[str]
) -> str:
    ruff = data["ruff"]
    lines = [HEADER.rstrip("\n"), f'target-version = "py{version[0]}{version[1]}"']
    lines.extend(
        f"{toml_key(key)} = {toml_value(value)}" for key, value in ruff["root"].items()
    )
    for table, values in ruff.items():
        if table == "root":
            continue
        lines.extend(["", f"[{table}]"])
        if table == "lint.isort":
            lines.append(f"known-first-party = {toml_value(first_party)}")
        lines.extend(
            f"{toml_key(key)} = {toml_value(value)}" for key, value in values.items()
        )
    return "\n".join(lines) + "\n"


def ini_value(value: object) -> str:
    if isinstance(value, bool):
        return "True" if value else "False"
    return str(value)


def render_mypy(
    data: dict[str, Any], version: tuple[int, int], names: list[str], roots: list[str]
) -> str:
    lines = [
        HEADER.rstrip("\n"),
        "[mypy]",
        f"python_version = {version[0]}.{version[1]}",
    ]
    lines.extend(f"{key} = {ini_value(value)}" for key, value in data["mypy"].items())
    lines.append(f"packages = {', '.join(names)}")
    lines.append(f"mypy_path = {', '.join(roots)}")
    return "\n".join(lines) + "\n"


def render_importlinter(package: str, tiers: list[str]) -> str:
    layers = "\n".join(f"    {tier}" for tier in reversed(tiers))
    return (
        f"{HEADER}[importlinter]\nroot_package = {package}\n\n"
        "[importlinter:contract:structure-tiers]\n"
        "name = structure.tiers: import only your own or a lower tier\n"
        f"type = layers\ncontainers =\n    {package}\nlayers =\n{layers}\n"
    )


def ini_has_section(path: Path, section: str) -> bool:
    if not path.is_file():
        return False
    text = path.read_text(encoding="utf-8", errors="replace")
    return re.search(rf"^\[{re.escape(section)}\]", text, re.MULTILINE) is not None


def existing(repo: Path, project: dict[str, Any], tool: str) -> str | None:
    files = {
        "ruff": ("ruff.toml", ".ruff.toml"),
        "mypy": ("mypy.ini", ".mypy.ini"),
        "importlinter": (".importlinter",),
    }[tool]
    for name in files:
        if (repo / name).is_file():
            return name
    if tool in project.get("tool", {}):
        return f"pyproject.toml [tool.{tool}]"
    if tool == "mypy" and ini_has_section(repo / "setup.cfg", "mypy"):
        return "setup.cfg [mypy]"
    return None


def real_text(value: object) -> TypeGuard[str]:
    return (
        isinstance(value, str) and bool(value.strip()) and not PLACEHOLDER.search(value)
    )


def planned_configs(
    repo: Path, config: dict[str, Any]
) -> tuple[dict[str, str], list[str]]:
    try:
        project = pyproject(repo)
    except (OSError, tree.SourceError) as error:
        return {}, [
            f"native: cannot read {PYPROJECT} ({error}); no Python tool configuration "
            "proposed until it reads"
        ]
    data = load_data()
    version = python_version(project)
    names, roots = packages(repo)
    planned: dict[str, str] = {}
    report: list[str] = []
    for tool, path in (("ruff", "ruff.toml"), ("mypy", "mypy.ini")):
        kept = existing(repo, project, tool)
        if kept:
            report.append(f"native: kept the existing {tool} configuration in {kept}")
        elif version is None:
            report.append(
                f"native: {tool} not proposed; set project.requires-python first"
            )
        elif tool == "ruff":
            planned[path] = render_ruff(data, version, names)
        elif not names:
            report.append(
                "native: mypy not proposed; the repo has no package with __init__.py"
            )
        else:
            planned[path] = render_mypy(data, version, names, roots)
    structure = structure_settings(config)
    direction = structure.get("import_direction")
    package = direction.get("package") if isinstance(direction, dict) else None
    tiers: list[Any] = (
        structure["tiers"] if isinstance(structure.get("tiers"), list) else []
    )
    kept = existing(repo, project, "importlinter")
    if kept:
        report.append(
            f"native: kept the existing import-linter configuration in {kept}"
        )
    elif (
        real_text(package)
        and len(tiers) >= 2
        and all(real_text(tier) for tier in tiers)
    ):
        planned[".importlinter"] = render_importlinter(package, tiers)
    else:
        report.append(
            "native: import-linter not proposed; set structure.tiers and "
            "structure.import_direction.package, then run init again"
        )
    return planned, report
