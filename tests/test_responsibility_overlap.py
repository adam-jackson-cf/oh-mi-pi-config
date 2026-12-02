"""Committed repositories for the STRUCT.overlapping-responsibilities check."""

from __future__ import annotations

import json
import unittest
from collections import defaultdict
from pathlib import Path, PurePosixPath
from typing import Any

import pytest

from guardrails.commands.structure_naming import responsibility_overlap as overlap
from guardrails.foundation.findings import catalogue_rules, remediations
from guardrails.foundation.source.tree import source_language

pytestmark = pytest.mark.fast

FIXTURE = json.loads(
    (
        Path(__file__).resolve().parent
        / "fixtures/structure/responsibility-overlap.json"
    ).read_text()
)
COPIED = FIXTURE["base"]["src/billing/report.py"]
SCRIPT_COPY = """export function summariseOrders(orders: Order[], customer: string) {
  const totals = new Map<string, number>();
  for (const order of orders) {
    if (order.customer === customer) {
      totals.set(order.sku, (totals.get(order.sku) ?? 0) + order.amount);
    }
  }
  return [...totals.entries()].sort((a, b) => a[1] - b[1]);
}

const short = (a: number) => a + 1;

export class Ledger {
  balance(entries: Entry[]): number {
    let total = 0;
    for (const entry of entries) {
      total += entry.credit ? entry.amount : -entry.amount;
    }
    return total;
  }
}
"""
GO_COPY = """package billing

func SummariseOrders(orders []Order, customer string) map[string]int {
\ttotals := map[string]int{}
\tfor _, order := range orders {
\t\tif order.Customer == customer {
\t\t\ttotals[order.SKU] += order.Amount
\t\t}
\t}
\treturn totals
}

func (l *Ledger) Balance(entries []Entry) int {
\ttotal := 0
\tfor _, entry := range entries {
\t\tif entry.Credit {
\t\t\ttotal += entry.Amount
\t\t}
\t}
\treturn total
}
"""


class DefinitionTests(unittest.TestCase):
    def test_docstrings_and_comments_do_not_change_the_features(self) -> None:
        annotated = COPIED.replace(
            "    totals = {}\n",
            '    """Totals per customer."""\n    totals = {}  # running totals\n',
        )
        plain = overlap.definitions("a", "a/x.py", COPIED)
        noted = overlap.definitions("b", "b/x.py", annotated)
        assert [item.grams for item in plain] == [item.grams for item in noted]
        assert [item.name for item in plain] == ["summarise_orders"]

    def test_short_and_small_definitions_are_dropped(self) -> None:
        short = "def total(a, b):\n    c = a + b\n    d = c * 2\n    return d\n"
        small = "def one():\n    pass\n    pass\n    pass\n    return 1\n"
        assert overlap.definitions("a", "a/x.py", short) == []
        assert overlap.definitions("a", "a/x.py", small) == []

    def test_methods_are_definitions_named_by_their_class(self) -> None:
        method = "".join(
            "    " + line if line else line for line in COPIED.splitlines(keepends=True)
        ).replace("def summarise_orders(", "def summarise(self, ")
        source = "class Report:\n    kind = 1\n\n" + method
        assert [item.name for item in overlap.definitions("a", "a/x.py", source)] == [
            "Report",
            "Report.summarise",
        ]

    def test_unparseable_source_has_no_definitions(self) -> None:
        assert overlap.definitions("a", "a/x.py", "def broken(:\n    pass\n") == []
        assert overlap.definitions("a", "a/x.ts", "function broken( {\n") == []

    def test_script_and_go_definitions_follow_the_language_definitions(self) -> None:
        script = overlap.definitions("a", "a/x.ts", SCRIPT_COPY)
        go = overlap.definitions("a", "a/x.go", GO_COPY)
        assert [(item.language, item.name) for item in script + go] == [
            ("typescript", "summariseOrders"),
            ("typescript", "Ledger"),
            ("typescript", "Ledger.balance"),
            ("go", "SummariseOrders"),
            ("go", "Ledger.Balance"),
        ]

    def test_units_of_different_languages_are_never_compared(self) -> None:
        (python,) = overlap.definitions("a", "a/x.py", COPIED)
        script = overlap.Definition("typescript", "b", "b/x.ts", "f", python.grams)
        twin = overlap.Definition("python", "b", "b/x.py", "f", python.grams)
        changed = {"python": {"a"}, "typescript": {"b"}}
        cutoffs = {"python": 0.336, "typescript": 0.336}
        assert overlap.overlap_findings([python, script], changed, cutoffs, {}) == []
        (found,) = overlap.overlap_findings(
            [python, script, twin], changed, cutoffs, {}
        )
        assert (found.path, "b/x.py f" in found.message) == ("a/", True)

    def test_the_cutoff_is_per_language_and_the_evidence_lives_in_the_catalogue(
        self,
    ) -> None:
        cutoffs = overlap.measured_cutoffs()
        assert set(cutoffs) == {"python", "typescript", "go"}
        assert all(0 < cutoff <= 1 for cutoff in cutoffs.values())
        rule = next(item for item in catalogue_rules() if item["id"] == overlap.RULE)
        evidence = rule["contract"]["evidence"]
        assert set(evidence) == set(overlap.measured_cutoffs())
        assert evidence["python"]["accepted_by"] == "owner"
        assert remediations()[overlap.RULE].render().startswith("root cause: ")


@pytest.mark.parametrize("case", FIXTURE["cases"], ids=lambda case: case["name"])
def test_responsibility_overlap_from_fixture(case: dict[str, Any]) -> None:
    before = {**FIXTURE["base"], **case.get("base_extra", {})}
    files = {**before, **case["head"]}
    config = case.get("config", {})
    cutoffs = overlap.measured_cutoffs()
    bundles = {
        PurePosixPath(path).parent.as_posix()
        for path in files
        if PurePosixPath(path).name == overlap.BUNDLE_MANIFEST
    }
    changed: dict[str, set[str]] = defaultdict(set)
    definitions = []
    for path, text in sorted(files.items()):
        unit = overlap.unit_of(path, bundles, frozenset(cutoffs), config)
        if unit is None:
            continue
        definitions.extend(overlap.definitions(unit, path, text))
        if before.get(path) != text:
            changed[source_language(path)].add(unit)
    found = overlap.overlap_findings(definitions, changed, cutoffs, config)
    assert sorted((item.rule_id, item.path) for item in found) == sorted(
        tuple(row) for row in case["findings"]
    )
