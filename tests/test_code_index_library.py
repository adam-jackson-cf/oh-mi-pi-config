from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

sys.path.insert(
    0, str(Path(__file__).resolve().parents[1] / "agent/extensions/agent-rails/engine")
)

import numpy as np
import pytest

from guardrails.context.code_index import library, store
from guardrails.context.code_index.definitions import Definition
from guardrails.context.code_index.repo_index import Index, embedding_text

pytestmark = pytest.mark.fast

DIMENSIONS = 64
WORD = re.compile(r"[A-Za-z]+")


def token_vectors(texts: list[str]) -> np.ndarray:
    """A deterministic stand-in for the model: hashed word counts, unit length."""
    rows = np.zeros((len(texts), DIMENSIONS), dtype=np.float32)
    for row, text in enumerate(texts):
        for word in WORD.findall(text.lower()):
            rows[
                row, int(hashlib.sha256(word.encode()).hexdigest(), 16) % DIMENSIONS
            ] += 1
    norms = np.linalg.norm(rows, axis=1, keepdims=True)
    return rows / np.where(norms == 0, 1, norms)


def write(root: Path, files: dict[str, str]) -> None:
    for path, text in files.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)


GRAMMARS = {".py": "python", ".ts": "typescript", ".go": "go"}


def definition(
    path: str, name: str, text: str, *, kind: str = "function", doc: str = ""
) -> Definition:
    return Definition(
        path=path,
        grammar=GRAMMARS[Path(path).suffix],
        kind=kind,
        name=name.rsplit(".", 1)[-1],
        qualname=name,
        start_line=1,
        end_line=5,
        signature=f"def {name}(items)",
        docstring=doc,
        text=text,
        body_hash="",
        structure_hash="",
    )


DECLARATIONS = """declare module "node:fs" {
    /** Reads the whole file at a path. */
    function readFileSync(path: string): string;
    function readFileSync(path: string, encoding: string): string;
    function undocumented(path: string): void;
}
/**
 * Converts a string to an integer.
 */
declare function parseInt(string: string, radix?: number): number;
interface Array<T> {
    /** Returns the item located at the specified index. */
    at(index: number): T | undefined;
}
/** A mapping of keys to values that remembers insertion order. */
declare class OrderedMap<K, V> extends Base {
    /** Returns the value stored under a key. */
    get(key: K): V | undefined;
}
/** A readable source of bytes. */
declare abstract class Source {}
declare class Undocumented {}
"""


class LibrarySetTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.repo = self.root / "repo"
        patch = mock.patch.dict(
            os.environ, {"PI_CODING_AGENT_DIR": str(self.root / "agent")}
        )
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(self.tmp.cleanup)

    def package(
        self, name: str, manifest: dict[str, Any], files: dict[str, str]
    ) -> None:
        folder = self.repo / "node_modules" / name
        write(folder, {"package.json": json.dumps(manifest), **files})

    def test_typescript_built_ins_resolve_from_the_installed_platform_package(
        self,
    ) -> None:
        self.package(
            "typescript",
            {
                "version": "7.0.2",
                "optionalDependencies": {"@typescript/native-os": "7.0.2"},
            },
            {"lib/tsc.js": ""},
        )
        self.package(
            "@typescript/native-os",
            {"version": "7.0.2"},
            {"lib/lib.es5.d.ts": DECLARATIONS},
        )
        found = library._typescript_lib(self.repo)
        assert found is not None
        assert found.builtin
        assert found.root == self.repo / "node_modules/@typescript/native-os/lib"

    def test_typescript_without_built_in_declarations_fails_closed(self) -> None:
        self.package("typescript", {"version": "7.0.2"}, {"lib/tsc.js": ""})
        with pytest.raises(library.LibraryError, match="no lib.es5.d.ts"):
            library._typescript_lib(self.repo)

    def test_development_type_packages_and_the_packages_they_delegate_to_are_sets(
        self,
    ) -> None:
        write(
            self.repo,
            {
                "package.json": json.dumps({
                    "dependencies": {"zod": "4"},
                    "devDependencies": {"@types/bun": "1", "prettier": "3"},
                })
            },
        )
        self.package("zod", {"version": "4.0.0"}, {})
        self.package(
            "@types/bun",
            {"version": "1.4.4", "dependencies": {"bun-types": "1.4.4"}},
            {},
        )
        self.package("bun-types", {"version": "1.4.4"}, {})
        sets = {s.key: s for s in library.script_sets(self.repo)}
        assert sorted(sets) == [
            "npm:@types/bun@1.4.4",
            "npm:bun-types@1.4.4",
            "npm:zod@4.0.0",
        ]
        assert sets["npm:@types/bun@1.4.4"].delegates
        assert not sets["npm:bun-types@1.4.4"].delegates

    def test_declarations_keep_documented_apis_with_their_owner_and_first_overload(
        self,
    ) -> None:
        write(self.root / "lib", {"lib.es5.d.ts": DECLARATIONS})
        found = library._extract_set(
            library.LibrarySet(
                "t", "typescript", "typescript", self.root / "lib", "*.d.ts"
            )
        )
        by_name = {item.qualname: item for item in found}
        assert sorted(by_name) == [
            "Array.at",
            "OrderedMap",
            "OrderedMap.get",
            "Source",
            "node:fs.readFileSync",
            "parseInt",
        ]
        assert by_name["OrderedMap"].kind == "class"
        assert by_name["OrderedMap"].signature == "class OrderedMap<K, V> extends Base"
        assert by_name["Source"].signature == "abstract class Source"
        assert by_name["OrderedMap.get"].kind == "function"
        assert "Converts a string to an integer" in by_name["parseInt"].docstring
        assert "encoding" not in by_name["node:fs.readFileSync"].signature
        assert library.api_text(by_name["Array.at"]).startswith("Array.at\n")

    def test_go_tests_entry_points_and_types_are_not_library_apis(self) -> None:
        write(
            self.root / "src",
            {
                "text/text.go": "package text\n\n// Upper returns s in upper case.\n"
                "func Upper(s string) string {\n\treturn s\n}\n\n"
                "// Pair holds two strings.\ntype Pair struct {\n\tA string\n}\n",
                "text/text_test.go": "package text\n\n// TestUpper checks Upper.\n"
                'func TestUpper(t *T) {\n\tUpper("a")\n}\n',
                "cmd/tool/main.go": "package main\n\n// Run starts the tool.\n"
                "func Run() {\n\treturn\n}\n",
            },
        )
        found = library._extract_set(
            library.LibrarySet("g", "go", "go", self.root / "src", "**/*.go")
        )
        assert [item.qualname for item in found] == ["Upper"]

    def test_a_set_cache_changes_with_the_library_module_and_never_holds_an_empty_built_in(
        self,
    ) -> None:
        assert library._set_extractor() != store.extractor()
        empty = library.LibrarySet(
            "typescript-lib@0",
            "typescript",
            "typescript",
            self.root,
            "*.d.ts",
            builtin=True,
        )
        with (
            mock.patch.dict(
                library.SETS_BY_GRAMMAR, {"typescript": lambda repo: [empty]}
            ),
            pytest.raises(library.LibraryError, match="no documented APIs"),
        ):
            library.library_definitions(self.repo, {"typescript"}, build=True)
        assert library._cached_set("typescript-lib@0") is None

    def test_a_script_repository_without_typescript_reports_built_ins_uncovered(
        self,
    ) -> None:
        dependency = library.LibrarySet(
            "npm:plain@1", "typescript", "plain", self.root, "*.d.ts"
        )
        with mock.patch.dict(
            library.SETS_BY_GRAMMAR, {"javascript": lambda repo: [dependency]}
        ):
            found = library.library_definitions(self.repo, {"javascript"}, build=True)
        assert found.counts == {"npm:plain@1": 0}
        assert found.uncovered == [
            "JavaScript and TypeScript built-ins: the repository has no typescript package",
            "npm:plain@1: no documented APIs",
        ]


class LibraryPairTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        environment = mock.patch.dict(
            os.environ, {"PI_CODING_AGENT_DIR": self.tmp.name}
        )
        model = mock.patch.object(library, "embed", token_vectors)
        environment.start()
        model.start()
        self.addCleanup(environment.stop)
        self.addCleanup(model.stop)
        self.addCleanup(self.tmp.cleanup)

    def result(
        self,
        targets: list[Definition],
        apis: list[Definition],
        others: list[Definition] = (),  # type: ignore[assignment]
    ) -> dict[str, Any]:
        found = library.Libraries(apis, {}, [])
        known = [*targets, *others]
        index = Index(known, token_vectors([embedding_text(d) for d in known]))
        with mock.patch.object(library, "library_definitions", return_value=found):
            return library.pairs(Path(self.tmp.name), targets, index)

    def pairs(self, targets: list[Definition], apis: list[Definition]) -> list[str]:
        return [p["library_api"] for p in self.result(targets, apis)["pairs"]]

    def test_a_definition_meets_only_its_own_language_family(self) -> None:
        words = "split text into chunks of a fixed size"
        target = definition("lib/a.py", "chunks", words, doc=words)
        apis = [
            definition("python/text.py", "chunks", "", doc=words),
            definition("typescript/text.d.ts", "chunks", "", doc=words),
        ]
        assert self.pairs([target], apis) == ["python/text.py::chunks"]

    def test_an_api_the_body_already_calls_is_never_proposed(self) -> None:
        words = "split text into chunks of a fixed size"
        target = definition(
            "lib/a.py",
            "my_chunks",
            f"return chunks(items)  # {words}",
            doc=words,
        )
        api = definition("python/text.py", "chunks", "", doc=words)
        assert self.pairs([target], [api]) == []

    def test_a_type_definition_is_not_compared_with_library_apis(self) -> None:
        words = "a pair of two strings"
        target = definition("pkg/p.go", "Pair", words, kind="type", doc=words)
        api = definition("go/p.go", "Pair", "", doc=words)
        assert self.pairs([target], [api]) == []

    def test_each_definition_keeps_only_its_best_api_with_no_floor(self) -> None:
        target = definition("lib/a.py", "chunks", "split text into chunks")
        apis = [
            definition("python/a.py", "split", "", doc="split text"),
            definition("python/b.py", "chunk", "", doc="text into chunks"),
            definition("python/c.py", "unrelated", "", doc="open a socket"),
        ]
        assert self.pairs([target], apis) == ["python/a.py::split"]

    def test_every_changed_definition_gets_its_one_pair_with_no_run_cap(self) -> None:
        targets = [
            definition(f"lib/m{n}.py", f"f{n}", f"word{n} common") for n in range(30)
        ]
        apis = [definition("python/m.py", "api", "", doc="common")]
        found = self.result(targets, apis)
        assert [p["target"] for p in found["pairs"]] == [t.key for t in targets]
        assert found["uncovered"] == []

    def test_an_api_near_everything_in_the_repository_ranks_below_a_specific_one(
        self,
    ) -> None:
        target = definition("lib/a.py", "chunks", "alpha beta gamma")
        hub = definition("python/h.py", "hub", "", doc="alpha beta gamma delta epsilon")
        specific = definition("python/s.py", "chunk", "", doc="alpha beta")
        others = [
            definition(f"lib/o{n}.py", f"o{n}", "delta epsilon hub items def")
            for n in range(12)
        ]
        cosines = (
            token_vectors([embedding_text(target)]) @ library.vectors([hub, specific]).T
        )
        assert cosines[0, 0] > cosines[0, 1]
        found = self.result([target], [hub, specific], others)
        assert [p["library_api"] for p in found["pairs"]] == ["python/s.py::chunk"]
