"""Public APIs of each language's standard library and the repository's direct dependencies.

A library set (one standard library or one dependency at one version) is extracted once and cached
whole under its version key; `guardrails code-index warm` builds the sets a repository needs, so a
check never parses a library. Shell has no importable library, so it contributes no set.

Only documented functions, methods and classes enter a set: an undocumented API gives the judge no
contract to compare. Tests and entry points (the language pack's `test_patterns` and
`entry_points`) are not importable APIs. A changed definition meets only its own language family's
APIs, and never one its body already calls.
"""

from __future__ import annotations

import hashlib
import importlib
import inspect
import json
import re
import subprocess
import sys
import sysconfig
import tomllib
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from functools import cache
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from guardrails.context.code_index import store
from guardrails.context.code_index.definitions import (
    Definition,
    _comment_doc,
    evidence as definition_evidence,
    extract,
    parse,
    signature as header,
    walk,
)
from guardrails.context.code_index.embedding import embed
from guardrails.context.code_index.languages import PACKS, family
from guardrails.foundation.conventions import load_pack
from guardrails.foundation.inventory import name_matches

if TYPE_CHECKING:
    import numpy as np

    from guardrails.context.code_index.repo_index import Index

# A changed definition's code (its index vector) meets each same-family API contract. Raw cosine
# is not on one scale across definitions and sets, so a shortlist is re-scored by how near each
# side sits to everything: 2*cos - r(definition) - r(api), r being the mean of the CALIBRATION
# nearest cosines (the definition to APIs, the API to the repository's other definitions). There
# is no floor yet: each changed definition gets its PER_DEFINITION best APIs, which bounds Jev's
# calls at a PR to one per changed callable.
SHORTLIST = 8
PER_DEFINITION = 1
CALIBRATION = 10
SKIPPED_DIRS = frozenset({
    "test",
    "tests",
    "testdata",
    "internal",
    "vendor",
    "_vendor",
    "idlelib",
    "site-packages",
})
API_KINDS = frozenset({"function", "method", "class"})
DECLARATION_KINDS = frozenset({
    "function_signature",
    "method_signature",
    "function_declaration",
})
# A declared class is an API of its own, beside its methods: its signature is its header.
CLASS_DECLARATION_KINDS = frozenset({"class_declaration", "abstract_class_declaration"})
GO_REQUIRE = re.compile(r"^\s*(?:require\s+)?([\w./~-]+)\s+(v[\w.+-]+)", re.MULTILINE)


class LibraryError(RuntimeError):
    pass


@dataclass(frozen=True)
class LibrarySet:
    key: str
    language: str
    module: str
    root: Path
    glob: str
    # A language's built-ins: extracting none is a broken install, never an empty library.
    builtin: bool = False
    # A type package that re-exports the type packages it depends on, each its own set.
    delegates: bool = False


@dataclass(frozen=True)
class Libraries:
    """The APIs a repository's grammars can call, and what could not be covered."""

    apis: list[Definition]
    counts: dict[str, int]
    uncovered: list[str]


def _run(*command: str) -> str:
    try:
        return subprocess.run(
            command, check=True, capture_output=True, text=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError) as error:
        raise LibraryError(f"{' '.join(command)} failed: {error}") from error


def _public(path: PurePosixPath, item: Definition, language: str) -> bool:
    if any(part in SKIPPED_DIRS or part.startswith("_") for part in path.parts[:-1]):
        return False
    if item.kind not in API_KINDS:
        return False
    if language == "go":
        return all(part[:1].isupper() for part in item.qualname.split("."))
    stem = path.name.split(".")[0]
    names = item.qualname.split(".")
    return not (stem.startswith("_") and stem != "__init__") and not any(
        name.startswith("_") for name in names
    )


def _declarations(path: str, text: str) -> list[Definition]:
    """Function, method and class signatures a TypeScript declaration file exports."""
    found = []
    for node in walk(parse(text, "typescript")):
        declared = node.kind() in DECLARATION_KINDS | CLASS_DECLARATION_KINDS
        named = node.field("name") if declared else None
        if named is None:
            continue
        owner = node.parent()
        owner_name = owner.field("name") if owner is not None else None
        while owner is not None and owner_name is None:
            owner = owner.parent()
            owner_name = owner.field("name") if owner is not None else None
        # A module declaration's name is a string literal: `declare module "fs"` owns `fs.*`.
        owner_text = owner_name.text().strip("\"'") if owner_name is not None else ""
        prefix = f"{owner_text}." if owner_text else ""
        span = node.range()
        is_class = node.kind() in CLASS_DECLARATION_KINDS
        found.append(
            Definition(
                path=path,
                grammar="typescript",
                kind="class" if is_class else "function",
                name=named.text(),
                qualname=prefix + named.text(),
                start_line=span.start.line + 1,
                end_line=span.end.line + 1,
                signature=header(node, node.text()) if is_class else node.text(),
                docstring=_comment_doc(node),
                text="",
                body_hash="",
                structure_hash="",
            )
        )
    return found


# CPython's built-in and extension modules carry no Python source; their public callables are read
# by introspection. Only compiled modules are imported, so no module-level Python code runs.
INTROSPECT = "<introspect>"


def _compiled_modules() -> list[str]:
    dynload = Path(sysconfig.get_paths()["platstdlib"]) / "lib-dynload"
    names = set(sys.builtin_module_names) | {
        path.name.split(".")[0] for path in dynload.glob("*.so")
    }
    return sorted(name for name in names if not name.startswith("_"))


def _signature(name: str, value: object) -> str:
    try:
        return f"{name}{inspect.signature(value)}"  # type: ignore[arg-type]
    except (TypeError, ValueError):
        doc = (inspect.getdoc(value) or "").splitlines()
        return doc[0] if doc else f"{name}(...)"


def _introspected(module_name: str) -> list[Definition]:
    try:
        module = importlib.import_module(module_name)
    except ImportError:
        return []
    found = []
    for name, value in list(vars(module).items()):
        if name.startswith("_") or not callable(value):
            continue
        members = [(name, value)]
        if inspect.isclass(value):
            members += [
                (f"{name}.{attr}", item)
                for attr, item in list(vars(value).items())
                if not attr.startswith("_") and callable(item)
            ]
        found += [
            Definition(
                path=f"{module_name}/{module_name}",
                grammar="python",
                kind="class" if inspect.isclass(item) else "function",
                name=qualname.rsplit(".", 1)[-1],
                qualname=qualname,
                start_line=0,
                end_line=0,
                signature=_signature(qualname, item),
                docstring=(inspect.getdoc(item) or "")[:600],
                text="",
                body_hash="",
                structure_hash="",
            )
            for qualname, item in members
            if inspect.getdoc(item)
        ]
    return found


def _importable(relative: PurePosixPath, text: str, language: str) -> bool:
    """Not a test file and not an entry point, by the language pack's conventions."""
    pack = load_pack(PACKS[language])
    entry = pack["entry_points"]
    return not (
        any(name_matches(str(relative), p) for p in pack["test_patterns"])
        or any(name_matches(str(relative), p) for p in entry["files"])
        or (entry["source"] and re.search(entry["source"], text, re.MULTILINE))
    )


def _grouped(found: list[Definition]) -> list[Definition]:
    """One API per qualified name in a file: its first documented overload (an overload set's
    docstring sits on one signature); undocumented APIs are dropped; then one API per text."""
    by_name: dict[tuple[str, str], list[Definition]] = {}
    for item in found:
        by_name.setdefault((item.path, item.qualname), []).append(item)
    unique: dict[str, Definition] = {}
    for items in by_name.values():
        documented = next((i for i in items if i.docstring.strip()), None)
        if documented is not None:
            unique.setdefault(api_text(documented), documented)
    return list(unique.values())


def _extract_set(library: LibrarySet) -> list[Definition]:
    if library.glob == INTROSPECT:
        return _grouped([
            item for name in _compiled_modules() for item in _introspected(name)
        ])
    found = []
    for file in sorted(library.root.glob(library.glob)):
        relative = PurePosixPath(file.relative_to(library.root).as_posix())
        if not file.is_file():
            continue
        text = file.read_text(errors="replace")
        if not _importable(relative, text, library.language):
            continue
        path = f"{library.module}/{relative}"
        rows = (
            _declarations(path, text)
            if library.language == "typescript"
            else extract(path, text, library.language)
        )
        found += [
            Definition(**{**item.as_json(), "text": ""})
            for item in rows
            if _public(relative, item, library.language)
        ]
    return _grouped(found)


def python_sets(repo: Path) -> list[LibrarySet]:
    version = f"{sys.version_info.major}.{sys.version_info.minor}"
    sets = [
        LibrarySet(
            f"python-stdlib@{version}",
            "python",
            "python",
            Path(sysconfig.get_paths()["stdlib"]),
            load_pack("python")["library_files"],
            builtin=True,
        ),
        LibrarySet(
            f"python-compiled@{version}",
            "python",
            "python",
            Path(sysconfig.get_paths()["stdlib"]),
            INTROSPECT,
            builtin=True,
        ),
    ]
    project = repo / "pyproject.toml"
    declared = (
        tomllib.loads(project.read_text()).get("project", {}).get("dependencies", [])
        if project.is_file()
        else []
    )
    if not declared:
        return sets
    site = sorted(repo.glob(".venv/lib/python*/site-packages"))
    if not site:
        raise LibraryError(
            "pyproject.toml declares dependencies but no .venv holds them; "
            "install the repository's environment, then warm the code index"
        )
    for requirement in declared:
        name = re.split(r"[\s<>=!~;\[]", requirement, maxsplit=1)[0]
        sets += _python_distribution(site[-1], name)
    return sets


def _python_distribution(site: Path, name: str) -> list[LibrarySet]:
    normal = re.sub(r"[-_.]+", "_", name).lower()
    infos = [
        p for p in site.glob("*.dist-info") if p.name.lower().startswith(normal + "-")
    ]
    if not infos:
        raise LibraryError(f"dependency {name} is declared but not installed in {site}")
    info = infos[0]
    version = info.name[len(normal) + 1 : -len(".dist-info")]
    top = info / "top_level.txt"
    packages = top.read_text().split() if top.is_file() else [normal]
    return [
        LibrarySet(
            f"python:{name}@{version}:{package}",
            "python",
            package,
            site / package,
            load_pack("python")["library_files"],
        )
        for package in packages
        if (site / package).is_dir()
    ]


def go_sets(repo: Path) -> list[LibrarySet]:
    root = Path(_run("go", "env", "GOROOT")) / "src"
    sets = [
        LibrarySet(
            f"go-stdlib@{_run('go', 'env', 'GOVERSION')}",
            "go",
            "go",
            root,
            load_pack("go")["library_files"],
            builtin=True,
        )
    ]
    mod = repo / "go.mod"
    cache = Path(_run("go", "env", "GOMODCACHE")) if mod.is_file() else None
    for module, version in GO_REQUIRE.findall(mod.read_text()) if mod.is_file() else []:
        escaped = re.sub(r"[A-Z]", lambda m: "!" + m.group().lower(), module)
        folder = (cache or Path()) / f"{escaped}@{version}"
        if not folder.is_dir():
            raise LibraryError(
                f"go module {module}@{version} is not in the module cache; run go mod download"
            )
        sets.append(
            LibrarySet(
                f"go:{module}@{version}",
                "go",
                module,
                folder,
                load_pack("go")["library_files"],
            )
        )
    return sets


def _typescript_lib(repo: Path) -> LibrarySet | None:
    """TypeScript's built-in declarations, from its own lib folder or its platform package."""
    package = repo / "node_modules/typescript"
    if not package.is_dir():
        return None
    lib_files = load_pack("typescript")["builtin_library"]
    data = json.loads((package / "package.json").read_text())
    folders = [package / "lib"] + [
        base / name / "lib"
        for name in sorted(data.get("optionalDependencies", {}))
        for base in (package / "node_modules", repo / "node_modules")
    ]
    lib = next((f for f in folders if (f / lib_files["marker"]).is_file()), None)
    if lib is None:
        raise LibraryError(
            f"typescript {data['version']} is installed but no {lib_files['marker']} is in its lib "
            "folder or an installed platform package; reinstall the package dependencies"
        )
    return LibrarySet(
        f"typescript-lib@{data['version']}",
        "typescript",
        "typescript",
        lib,
        lib_files["files"],
        builtin=True,
    )


def _package_set(repo: Path, name: str, delegates: bool = False) -> LibrarySet:
    folder = repo / "node_modules" / name
    if not folder.is_dir():
        raise LibraryError(
            f"dependency {name} is declared but not installed; run the package install"
        )
    version = json.loads((folder / "package.json").read_text()).get(
        "version", "unknown"
    )
    return LibrarySet(
        f"npm:{name}@{version}",
        "typescript",
        name,
        folder,
        load_pack("typescript")["library_files"],
        delegates=delegates,
    )


def _type_packages(repo: Path, names: list[str]) -> dict[str, bool]:
    """Development `@types/*` packages (the runtime's own APIs) and the type packages they
    depend on: name -> whether the package delegates to those dependencies."""
    found: dict[str, bool] = {}
    for name in names:
        manifest = repo / "node_modules" / name / "package.json"
        needs = (
            sorted(json.loads(manifest.read_text()).get("dependencies", {}))
            if manifest.is_file()
            else []
        )
        found[name] = bool(needs)
        found |= {need: found.get(need, False) for need in needs}
    return found


def script_sets(repo: Path) -> list[LibrarySet]:
    manifest = repo / "package.json"
    if not manifest.is_file():
        return []
    data = json.loads(manifest.read_text())
    names = sorted({**data.get("dependencies", {}), **data.get("peerDependencies", {})})
    types = [
        n for n in sorted(data.get("devDependencies", {})) if n.startswith("@types/")
    ]
    builtin = _typescript_lib(repo)
    packages = dict.fromkeys(names, False) | _type_packages(repo, types)
    return [
        *([builtin] if builtin else []),
        *(_package_set(repo, name, delegates) for name, delegates in packages.items()),
    ]


def no_sets(repo: Path) -> list[LibrarySet]:
    """Shell has no importable library."""
    return []


SCRIPT_GRAMMARS = ("typescript", "tsx", "javascript")
SETS_BY_GRAMMAR: dict[str, Callable[[Path], list[LibrarySet]]] = {
    "python": python_sets,
    "go": go_sets,
    "typescript": script_sets,
    "tsx": script_sets,
    "javascript": script_sets,
    "bash": no_sets,
}


@cache
def _set_extractor() -> str:
    """The file extractor's digest plus this module's: a change to set extraction rebuilds sets."""
    return hashlib.sha256(
        (store.extractor() + Path(__file__).read_text()).encode()
    ).hexdigest()


def _cached_set(key: str) -> list[Definition] | None:
    with closing(store.connect()) as connection:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS library_sets (key TEXT, extractor TEXT, payload TEXT, "
            "PRIMARY KEY (key, extractor))"
        )
        row = connection.execute(
            "SELECT payload FROM library_sets WHERE key = ? AND extractor = ?",
            (key, _set_extractor()),
        ).fetchone()
    return [Definition(**item) for item in json.loads(row[0])] if row else None


def _save_set(key: str, found: list[Definition]) -> None:
    with closing(store.connect()) as connection, connection:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS library_sets (key TEXT, extractor TEXT, payload TEXT, "
            "PRIMARY KEY (key, extractor))"
        )
        connection.execute(
            "INSERT OR REPLACE INTO library_sets VALUES (?, ?, ?)",
            (key, _set_extractor(), json.dumps([item.as_json() for item in found])),
        )


def api_text(item: Definition) -> str:
    """The qualified name (an owner such as `Array.at` names the type), signature and docstring."""
    return "\n".join(
        part for part in (item.qualname, item.signature, item.docstring) if part
    )


def library_definitions(repo: Path, grammars: set[str], build: bool) -> Libraries:
    """The APIs for these grammars; without `build`, a cold set fails closed."""
    sets = {s.key: s for g in sorted(grammars) for s in SETS_BY_GRAMMAR[g](repo)}
    found, counts, uncovered = [], {}, []
    if grammars & set(SCRIPT_GRAMMARS) and not any(
        s.builtin and s.language == "typescript" for s in sets.values()
    ):
        uncovered.append(
            "JavaScript and TypeScript built-ins: the repository has no typescript package"
        )
    for key, library in sets.items():
        rows = _cached_set(key)
        if rows is None and not build:
            raise LibraryError(
                f"library set {key} is not indexed; run `guardrails code-index warm`"
            )
        if rows is None:
            rows = _extract_set(library)
            if not rows and library.builtin:
                raise LibraryError(
                    f"built-in set {key} has no documented APIs under {library.root}; "
                    "the language install is incomplete"
                )
            _save_set(key, rows)
        if not rows and not library.delegates:
            uncovered.append(f"{key}: no documented APIs")
        counts[key] = len(rows)
        found += rows
    return Libraries(found, counts, uncovered)


def vectors(found: list[Definition]) -> np.ndarray:
    import numpy as np

    shas = [store.text_sha(api_text(item)) for item in found]
    cached = store.cached_vectors(sorted(set(shas)))
    todo = sorted(
        {
            sha: item
            for sha, item in zip(shas, found, strict=True)
            if sha not in cached
        }.items()
    )
    if todo:
        fresh = embed([api_text(item) for _, item in todo])
        new = {sha: fresh[i] for i, (sha, _) in enumerate(todo)}
        store.save_vectors(new)
        cached |= new
    return np.stack([cached[sha] for sha in shas]) if shas else embed([])


def evidence(item: Definition) -> dict[str, str]:
    module, _, _ = item.path.partition("/")
    return {
        "module": module,
        "file": item.path,
        "name": item.qualname,
        "signature": item.signature,
        "docstring": item.docstring,
    }


def _calls(target: Definition, api: Definition) -> bool:
    return f"{api.name}(" in target.text


def _near_mean(scores: np.ndarray) -> np.ndarray:
    """Each row's mean of its CALIBRATION largest scores; 0 for a row with none."""
    import numpy as np

    if scores.shape[1] == 0:
        return np.zeros(scores.shape[0], dtype=np.float32)
    count = min(CALIBRATION, scores.shape[1])
    means: np.ndarray = np.sort(scores, axis=1)[:, -count:].mean(axis=1)
    return means


def ranked(
    targets: list[Definition],
    forms: np.ndarray,
    apis: list[Definition],
    matrix: np.ndarray,
    others: np.ndarray,
) -> list[list[tuple[float, float, int]]]:
    """Per definition, its best (score, cosine, api position) candidates, best first: the
    SHORTLIST nearest APIs its body does not already call, re-scored against `others` (the
    repository's other same-family definition vectors)."""
    import numpy as np

    cosines = forms @ matrix.T
    near_definition = _near_mean(cosines)
    found = []
    for row, target in enumerate(targets):
        shortlist: list[int] = []
        for i in np.argsort(-cosines[row]):
            if len(shortlist) == SHORTLIST:
                break
            if not _calls(target, apis[i]):
                shortlist.append(int(i))
        near_api = _near_mean(matrix[shortlist] @ others.T)
        scored = [
            (
                float(2 * cosines[row, i] - near_definition[row] - near_api[n]),
                float(cosines[row, i]),
                i,
            )
            for n, i in enumerate(shortlist)
        ]
        found.append(sorted(scored, reverse=True)[:PER_DEFINITION])
    return found


def pairs(
    repo: Path, targets: list[Definition], index: Index, build: bool = False
) -> dict[str, Any]:
    """Each changed callable beside its PER_DEFINITION best same-family library APIs; plus what
    was not compared: a library no set covers."""
    positions = {
        t.key: position
        for t in targets
        if t.kind in API_KINDS and (position := index.position(t.key)) is not None
    }
    callables = [t for t in targets if t.key in positions]
    if not callables:
        return {"pairs": [], "uncovered": []}
    libraries = library_definitions(repo, {t.grammar for t in callables}, build)
    changed = {t.key for t in callables}
    candidates = []
    for kind in sorted({family(t.grammar) for t in callables}):
        apis = [a for a in libraries.apis if family(a.grammar) == kind]
        mine = [t for t in callables if family(t.grammar) == kind]
        if not apis:
            continue
        others = [
            i
            for i, item in enumerate(index.definitions)
            if family(item.grammar) == kind and item.key not in changed
        ]
        found = ranked(
            mine,
            index.vectors[[positions[t.key] for t in mine]],
            apis,
            vectors(apis),
            index.vectors[others],
        )
        candidates += [
            (target, [(s, c, apis[i]) for s, c, i in best])
            for target, best in zip(mine, found, strict=True)
        ]
    kept = [(target, pair) for target, best in candidates for pair in best]
    return {
        "pairs": [
            {
                "target": target.key,
                "library_api": f"{api.path}::{api.qualname}",
                "state": {
                    "pair": {
                        "definition": definition_evidence(target),
                        "library_api": evidence(api),
                    }
                },
                "proposer": {"score": round(score, 4), "cosine": round(cosine, 4)},
            }
            for target, (score, cosine, api) in kept
        ],
        "uncovered": libraries.uncovered,
    }
