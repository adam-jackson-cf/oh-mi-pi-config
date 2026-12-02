from __future__ import annotations

import unittest

import pytest

from guardrails.commands.adapters.bats.conformance import run_conformance
from guardrails.commands.adapters.conformance import RUNTIME_EVIDENCE, load_cases
from guardrails.context.config.adapter_declarations import installed
from guardrails.context.config.section_schema import CHECKER_SECTIONS

pytestmark = pytest.mark.fast

SUITE = """# bats file_tags=shop
# bats test_tags=boundary
@test "totals the basket" {
  run total 1 2
  [ "$output" = 3 ]
}

@test "starts empty" {
  run total
  [ "$output" = 0 ]
}
"""


class BatsAdapterTests(unittest.TestCase):
    def test_the_bats_adapter_is_installed_without_a_t1_tier(self) -> None:
        assert installed("bats")
        assert "adapter_bats" in CHECKER_SECTIONS
        from guardrails.commands.adapters.bats import tiers

        with pytest.raises(ValueError, match="no shell test is T1"):
            tiers.tier_spec({}, "t1")

    def test_tests_collect_with_their_names_tags_and_fingerprints(self) -> None:
        from guardrails.commands.adapters.bats.cases import collect
        from guardrails.commands.adapters.bats.syntax import parse

        script = parse(SUITE)
        assert [(test.name, sorted(test.tags)) for test in script.tests] == [
            ("totals the basket", ["boundary", "shop"]),
            ("starts empty", ["shop"]),
        ]
        collected = collect("tests/total.bats", SUITE)
        assert list(collected.behaviours) == [
            "tests/total.bats::totals the basket",
            "tests/total.bats::starts empty",
        ]
        first, second = (case.fingerprint for case in collected.cases)
        assert first != second
        renamed = collect("tests/total.bats", SUITE.replace("# bats test_tags", "#"))
        assert renamed.cases[0].fingerprint == first

    def test_filter_tags_select_like_bats(self) -> None:
        from guardrails.commands.adapters.bats.tiers import selected, tag_filters

        filters = tag_filters(["--filter-tags", "boundary,shop", "--filter-tags=live"])
        assert filters == [["boundary", "shop"], ["live"]]
        assert selected(frozenset({"boundary", "shop"}), filters)
        assert selected(frozenset({"live"}), filters)
        assert not selected(frozenset({"boundary"}), filters)
        assert selected(frozenset({"shop"}), [["!boundary"]])
        assert not selected(frozenset({"boundary"}), [["!boundary"]])
        assert selected(frozenset(), [])


@pytest.mark.parametrize(
    "case_id",
    [case["id"] for case in load_cases() if case["evidence"] not in RUNTIME_EVIDENCE],
)
def test_source_conformance(case_id: str) -> None:
    (result,) = run_conformance([case_id], config={})
    assert result.passed, result.detail


if __name__ == "__main__":
    unittest.main()
