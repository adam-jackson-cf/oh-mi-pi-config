from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(
    0, str(Path(__file__).resolve().parents[1] / "agent/extensions/agent-rails/engine")
)


import pytest

from guardrails.commands.adapters.conformance import load_cases
from guardrails.commands.adapters.javascript import lint
from guardrails.commands.adapters.owned_source import Source
from guardrails.context.config.adapter_declarations import installed
from guardrails.context.config.section_schema import CHECKER_SECTIONS
from guardrails.foundation.source import tree
from guardrails.foundation.source.modules import ScriptResolver

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = (
    ROOT / "agent/extensions/agent-rails/engine/guardrails/commands/adapters/jest"
) / "fixtures"
CONFIG = {
    "tests": {
        "public_entry_points": {"shop": ["shop/core.ts:publicApi"]},
        "adapters": [{"name": "jest", "tiers": {"t1": {"location": "tests"}}}],
    }
}


def jest_findings(source: str, path: str = "tests/case.test.ts") -> list[str]:
    from guardrails.commands.adapters.jest.lint import JEST

    scope = "tests" if lint.is_test(path, CONFIG, "jest") else "production"
    rules = [rule for rule in lint.load_patterns() if rule.scope == scope]
    files = {"shop/core.ts": "export function publicApi() { return 1; }"}
    owned = lint.Owned(("shop",), {}, ScriptResolver(set(files), files.__getitem__))
    loaded = Source(path, source, tree.parse(path, source))
    return sorted(
        item.rule_id for item in lint.file_findings(loaded, rules, owned, JEST)
    )


class JestAdapterTests(unittest.TestCase):
    def test_the_jest_adapter_is_installed_with_its_checker_section(self) -> None:
        assert installed("jest")
        assert "adapter_jest" in CHECKER_SECTIONS
        from guardrails.commands.adapters import jest

        parser = jest.parser()
        choices = next(
            action.choices for action in parser._actions if action.dest == "action"
        )
        assert set(choices or {}) == {
            "lint",
            "tiers",
            "junit-args",
            "guard-evidence",
            "affected",
            "mutation-tool",
            "mutation-report",
            "conformance",
        }

    def test_jest_idioms_for_evasion_and_self_mocking_are_findings(self) -> None:
        header = "import { test, expect, jest } from '@jest/globals';\n"
        for body, rule in (
            ("jest.retryTimes(2);\ntest('a', () => {});", "TEST.no-evasion"),
            ("test.failing('a', () => {});", "TEST.no-evasion"),
            ("xit('a', () => {});", "TEST.no-evasion"),
            ("fit('a', () => {});", "TEST.no-evasion"),
            ("jest.mock('../shop/core');", "TEST.no-self-mocking"),
        ):
            with self.subTest(body=body):
                assert jest_findings(header + body) == [rule]
        assert jest_findings(header + "test('a', () => { expect(1).toBe(1); });") == []

    def test_every_conformance_case_has_a_frozen_jest_fixture(self) -> None:
        from guardrails.commands.adapters.conformance import (
            companion_fixture,
            companions,
            fixture_case,
        )

        for case in load_cases():
            with self.subTest(case=case["id"]):
                names = [
                    fixture_case(case["id"]),
                    *(companion_fixture(case, role) for role in companions(case)),
                ]
                for name in names:
                    assert (FIXTURES / f"{name}.ts.txt").is_file()

    def test_name_patterns_select_statically_collected_tests(self) -> None:
        from guardrails.commands.adapters.jest import tiers

        arguments, pattern = tiers.name_pattern(
            tiers.selector_arguments("--selectProjects fast -t 'basket totals'")
        )
        assert arguments == ["--selectProjects", "fast"]
        with tempfile.TemporaryDirectory() as scratch:
            repo = Path(scratch)
            (repo / "tests").mkdir()
            (repo / "tests/basket.test.ts").write_text(
                "describe('basket', () => {\n"
                "  test('totals prices', () => {});\n"
                "  test('starts empty', () => {});\n"
                "});\n"
            )
            listed = [str(repo / "tests/basket.test.ts")]
            assert tiers.listed_ids(repo, listed, pattern) == [
                "tests/basket.test.ts::basket > totals prices"
            ]
            with pytest.raises(ValueError, match="array of paths"):
                tiers.listed_ids(repo, {}, None)


if __name__ == "__main__":
    unittest.main()
