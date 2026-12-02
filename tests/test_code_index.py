from __future__ import annotations

import hashlib
import os
import re
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

import numpy as np
import pytest

from guardrails.commands.duplication import candidates as duplication
from guardrails.commands.structure_naming import home_folder_candidates as home
from guardrails.context.code_index import embedding, languages, repo_index
from guardrails.context.code_index.definitions import Definition, extract
from guardrails.context.code_index.repo_index import Index
from guardrails.foundation import conventions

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


SLUGIFY = '''def slugify(text):
    """Lower-case text joined by hyphens for a URL."""
    words = text.lower().split()
    return "-".join(words)
'''
RENAMED_COPY = '''def to_url_name(title):
    """Lower-case title joined by hyphens for a URL."""
    parts = title.lower().split()
    return "-".join(parts)
'''
UNRELATED = '''def total_amount(records):
    """Sum each record's amount."""
    total = 0
    for record in records:
        total += record["amount"]
    return total
'''


class LanguagePackTests(unittest.TestCase):
    def test_every_code_pack_extension_has_a_grammar(self) -> None:
        for pack in conventions.language_packs():
            with self.subTest(pack=pack):
                facts = conventions.load_pack(pack)
                assert set(facts["grammars"]) == set(facts["extensions"])
        assert languages.pack_extensions() == set(languages.grammars())

    def test_tests_fixtures_declarations_and_vendored_code_are_not_indexed(
        self,
    ) -> None:
        for path in (
            "pkg/test_slug.py",
            "web/slug.test.ts",
            "cmd/slug_test.go",
            "tests/fixtures/slug.py",
            "types/slug.d.ts",
            "vendor/lib/slug.go",
            "node_modules/x/slug.js",
            "README.md",
        ):
            assert languages.grammar_for(path) is None, path
        for path in ("pkg/slug.py", "web/slug.tsx", "cmd/slug.go", "bin/run.sh"):
            assert languages.grammar_for(path) is not None, path


class ExtractionTests(unittest.TestCase):
    def test_each_language_pack_yields_named_definitions_with_docs(self) -> None:
        cases = {
            ("pkg/a.py", "python"): (
                'class A:\n    def m(self):\n        """Doc m."""\n        return 1\n',
                ["A", "A.m"],
            ),
            ("web/a.ts", "typescript"): (
                "/** adds */\nexport function f(a: number): number { return a }\n"
                "export const g = (y: number) => y * 2\nconst n = 3\n",
                ["f", "g"],
            ),
            ("cmd/a.go", "go"): (
                "package p\n// F returns a.\nfunc F(a int) int { return a }\n"
                "func (s *S) M() {}\ntype S struct { A int }\n",
                ["F", "S.M", "S"],
            ),
            ("bin/a.sh", "bash"): ("# greets\ngreet() {\n  echo hi\n}\n", ["greet"]),
        }
        for (path, grammar), (text, names) in cases.items():
            found = extract(path, text, grammar)
            assert [d.qualname for d in found] == names, (
                path,
                [d.qualname for d in found],
            )
        assert (
            extract("pkg/a.py", cases["pkg/a.py", "python"][0], "python")[1].docstring
            == "Doc m."
        )
        assert (
            extract("cmd/a.go", cases["cmd/a.go", "go"][0], "go")[0].docstring
            == "// F returns a."
        )

    def test_a_renamed_copy_hashes_alike_and_different_work_does_not(self) -> None:
        original, copy, other = (
            extract("x.py", text, "python")[0]
            for text in (SLUGIFY, RENAMED_COPY, UNRELATED)
        )
        assert original.body_hash == copy.body_hash
        assert original.body_hash != other.body_hash


class ModelTests(unittest.TestCase):
    def test_a_missing_model_fails_closed_with_the_install_step(self) -> None:
        with (
            tempfile.TemporaryDirectory() as agent,
            mock.patch.dict(os.environ, {"PI_CODING_AGENT_DIR": agent}),
        ):
            embedding.model.cache_clear()
            self.addCleanup(embedding.model.cache_clear)
            assert any(
                "onnx/model.onnx is missing" in problem
                for problem in embedding.problems()
            )
            with pytest.raises(
                embedding.ModelError, match="guardrails code-index install-model"
            ):
                embedding.model()


def owned(path: str, body: str = "") -> Definition:
    """A repository function; `body` stands in for its body hash."""
    return Definition(
        path=path,
        grammar="python",
        kind="function",
        name=Path(path).stem,
        qualname=Path(path).stem,
        start_line=1,
        end_line=5,
        signature=f"def {Path(path).stem}(items)",
        docstring="",
        text="",
        body_hash=body or path,
        structure_hash="",
    )


def neighbourhoods(cosines: list[list[float]]) -> tuple[list[Definition], Index]:
    """One target per row with an other at each of the row's cosines, every row orthogonal to the rest."""
    width = max(len(row) for row in cosines) + 1
    definitions, rows = [], []
    for n, row in enumerate(cosines):
        target = np.zeros(width * len(cosines))
        target[n * width] = 1.0
        definitions.append(owned(f"lib/t{n}.py"))
        rows.append(target)
        for m, cosine in enumerate(row, start=1):
            other = np.zeros(width * len(cosines))
            other[n * width] = cosine
            other[n * width + m] = (1 - cosine**2) ** 0.5
            definitions.append(owned(f"lib/t{n}_o{m}.py"))
            rows.append(other)
    index = Index(definitions, np.stack(rows))
    return [d for d in definitions if "_o" not in d.path], index


class RepositoryPairCapTests(unittest.TestCase):
    def test_a_definition_keeps_its_copies_then_its_nearest_above_the_floor(
        self,
    ) -> None:
        targets, index = neighbourhoods([[0.95, 0.9, 0.6]])
        copy = owned("lib/copy.py", body=targets[0].body_hash)
        index = Index(
            [*index.definitions, copy],
            np.vstack([index.vectors, index.vectors[3]]),
        )
        found = duplication.neighbours(index, targets[0], 0)
        assert [index.definitions[i].path for i, _ in found] == [
            "lib/copy.py",
            "lib/t0_o1.py",
        ]
        targets, index = neighbourhoods([[0.69, 0.5]])
        assert duplication.neighbours(index, targets[0], 0) == []

    def test_a_pr_gets_every_first_pair_before_any_second_up_to_its_cap(self) -> None:
        targets, index = neighbourhoods([[0.9, 0.8]] * 15)
        pairs, left_out = duplication.repo_pairs(index, targets)
        assert len(pairs) == duplication.PER_PR
        assert {p["target"] for p in pairs} == {t.key for t in targets}
        assert left_out == []

    def test_a_definition_the_pr_cap_leaves_out_is_reported_uncovered(self) -> None:
        targets, index = neighbourhoods([[0.9]] * 30)
        pairs, left_out = duplication.repo_pairs(index, targets)
        assert len(pairs) == duplication.PER_PR
        assert len(left_out) == 30 - duplication.PER_PR
        assert all(
            line.endswith(f"the PR reached {duplication.PER_PR} repository pairs")
            for line in left_out
        )


class HomeFolderCandidateTests(unittest.TestCase):
    def test_a_folder_description_is_its_prose_never_its_code(self) -> None:
        files = {
            "billing/__init__.py": "from __future__ import annotations\nimport json\n",
            "shipping/__init__.py": '"""Route and weigh parcels."""\nimport json\n',
            "shipping/doc.go": "// Unused: a README or docstring wins first.\npackage shipping\n",
        }
        with mock.patch.object(
            home, "file_at", side_effect=lambda _repo, _head, path: files.get(path)
        ):
            assert home._description(Path("."), "head", "billing") == ""
            assert (
                home._description(Path("."), "head", "shipping")
                == "Route and weigh parcels."
            )

    def test_candidates_filter_changes_and_compare_only_the_same_language(self) -> None:
        path = "shipping/tax.py"
        index = Index(
            [
                owned(path),
                owned("shipping/parcel.py"),
                owned("billing/refund.py"),
                replace(owned("shipping/ship.sh"), grammar="bash"),
            ],
            np.array([[1, 0], [0.9, 0.19**0.5], [1, 0], [1, 0]], dtype=float),
        )
        with (
            mock.patch.object(repo_index, "build", return_value=index),
            mock.patch.object(repo_index, "changed_paths") as changed,
            mock.patch.object(home, "file_at", return_value=None),
        ):
            changed.return_value = [path, "shipping/unindexed.py"]
            proposed = home.candidates(Path("."), "base", "head", ("python",))
            assert [item["path"] for item in proposed] == [path]
            assert home.candidates(Path("."), "base", "head", ("go",)) == []
            changed.return_value = ["shipping/parcel.py", "shipping/unindexed.py"]
            assert home.candidates(Path("."), "base", "head", ("python",)) == []
