"""Committed trees for the structure-naming name-pair proposer and its name-pairs command."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from typing import Any

import pytest

from guardrails.commands.structure_naming.name_pair import candidates

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = json.loads((ROOT / "tests/fixtures/structure/name-pairs.json").read_text())
PYTHON = ("python",)


def proposed(pairs: list[dict[str, Any]]) -> set[tuple[str, frozenset[str]]]:
    return {
        (
            "+".join(pair["features"]["rules"]),
            frozenset((
                pair["state"]["first"]["name"],
                pair["state"]["second"]["name"],
            )),
        )
        for pair in pairs
    }


class NamePairTests(unittest.TestCase):
    def test_each_tree_proposes_exactly_its_pairs(self) -> None:
        for case in FIXTURE["cases"]:
            with self.subTest(case=case["name"]):
                pairs = candidates.name_pair_candidates(
                    FIXTURE["tree"],
                    set(case["changed"]),
                    case.get("config", {}),
                    PYTHON,
                )
                assert proposed(pairs) == {
                    (rule, frozenset((first, second)))
                    for rule, first, second in case["pairs"]
                }

    def test_test_and_fixture_folders_propose_no_pairs(self) -> None:
        case = next(case for case in FIXTURE["cases"] if case["pairs"])
        located = {"tests": {"layout": {"support_dir": "e2e"}}}
        for folder, repo_config in (
            ("tests/", {}),
            ("fixtures/", {}),
            ("pkg/support/", {}),
            ("e2e/", located),
        ):
            with self.subTest(folder=folder):
                tree = {folder + path: text for path, text in FIXTURE["tree"].items()}
                changed = {folder + path for path in case["changed"]}
                assert (
                    candidates.name_pair_candidates(tree, changed, repo_config, PYTHON)
                    == []
                )

    def test_folders_only_named_like_tests_still_propose_pairs(self) -> None:
        case = next(case for case in FIXTURE["cases"] if case["pairs"])
        for folder in ("src/testimonials/", "internal/testutil/", "pkg/testdata/"):
            with self.subTest(folder=folder):
                tree = {folder + path: text for path, text in FIXTURE["tree"].items()}
                changed = {folder + path for path in case["changed"]}
                assert candidates.name_pair_candidates(tree, changed, {}, PYTHON)

    def test_typescript_and_go_pairs_come_only_when_a_measurement_asks(
        self,
    ) -> None:
        tree = {
            "web/store.ts": "export function fetchUser() {}\nexport const getUser = fetchUser;\n",
            "svc/store.go": "package svc\n\nfunc FetchUser() {}\n\nvar GetUser = FetchUser\n",
        }
        assert candidates.name_pair_candidates(tree, set(tree), {}, PYTHON) == []
        asked = candidates.name_pair_candidates(
            tree, set(tree), {}, ("typescript", "go")
        )
        assert [pair["id"] for pair in asked] == [
            "svc/store.go::GetUser<>svc/store.go::FetchUser",
            "web/store.ts::getUser<>web/store.ts::fetchUser",
        ]

    def test_each_pair_carries_both_names_evidence_and_its_proposer_score(self) -> None:
        (pair,) = candidates.name_pair_candidates(
            FIXTURE["tree"], {"src/shop/api.py"}, {}, PYTHON
        )
        first, second = pair["state"]["first"], pair["state"]["second"]
        assert (first["kind"], second["kind"]) == ("alias binding", "function")
        assert second["definition"]["signature"] == "def fetch_user(uid):"
        assert second["uses"][0] == (
            "src/shop/api.py:1: from shop.store import fetch_user as get_user"
        )
        assert len(second["uses"]) <= candidates.USE_SITES
        assert pair["proposer_score"] == 0.5 * pair["features"]["name_sim"] + 0.5
        assert pair["id"] == "src/shop/api.py::get_user<>src/shop/store.py::fetch_user"

    def test_external_and_member_names_carry_their_own_evidence(self) -> None:
        tree = {
            "app/__init__.py": "",
            "app/models.py": "class Store:\n    def get(self):\n        return 1\n",
            "app/views.py": (
                "from app.models import Store\nreader = Store.missing\nother = thing.value\n"
                + "print(thing.value, Store.missing)\n" * 4
            ),
        }
        pairs = {
            pair["id"]: pair["state"]["second"]
            for pair in candidates.name_pair_candidates(
                tree, {"app/views.py"}, {}, PYTHON
            )
        }
        external = pairs["app/views.py::other<>::thing.value"]
        member = pairs["app/views.py::reader<>app/models.py::Store.missing"]
        assert (external["kind"], external["definition"]) == (
            "name not defined in this repository",
            None,
        )
        assert external["uses"] == [
            "app/views.py:3: other = thing.value",
            "app/views.py:4: print(thing.value, Store.missing)",
            "app/views.py:5: print(thing.value, Store.missing)",
        ]
        assert member["kind"] == "member of class Store"
        assert member["definition"]["signature"] == "class Store:"
        assert candidates.evidence(
            candidates.Sources(tree, lambda path: False),
            {"name": "x", "kind": "function", "path": "a.py"},
        ) == {
            "name": "x",
            "kind": "function",
            "path": "a.py",
            "definition": None,
            "uses": [],
        }
