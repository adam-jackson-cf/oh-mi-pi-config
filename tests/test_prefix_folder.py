"""Committed repositories for the STRUCT.prefix-folder check."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from typing import Any

import pytest

from guardrails.commands.structure_naming import prefix_folder
from guardrails.foundation.findings import Finding, catalogue_rules, remediations
from guardrails.foundation.inventory import matches_any
from guardrails.foundation.source import tree
from guardrails.foundation.source.tree import parse

pytestmark = pytest.mark.fast

FIXTURE = json.loads(
    (
        Path(__file__).resolve().parent / "fixtures/structure/prefix-folder.json"
    ).read_text()
)


TEST_LAYOUT = {"tests": {"layout": {"test_file_patterns": ["test_*.py", "*_test.py"]}}}


def prefixes(paths: list[str], added: set[str]) -> list[str]:
    return [
        found["prefix"]
        for found in prefix_folder.groups(sorted(paths), added, TEST_LAYOUT, "python")
    ]


class PrefixGroupTests(unittest.TestCase):
    def test_an_added_member_groups_siblings_sharing_a_leading_token(self) -> None:
        paths = [
            "src/shop/grading/coverage_offline.py",
            "src/shop/grading/coverage_store.py",
            "src/shop/grading/prefix_grade.py",
            "src/shop/grading/prefix_store.py",
            "src/shop/readers.py",
        ]
        added = {
            "src/shop/grading/coverage_offline.py",
            "src/shop/grading/prefix_grade.py",
        }
        found = prefix_folder.groups(paths, added, TEST_LAYOUT, "python")
        assert [item["prefix"] for item in found] == ["coverage", "prefix"]
        for item, producer in zip(
            found, ["coverage_offline", "prefix_grade"], strict=True
        ):
            source = f"src/shop/grading/{producer}.py"
            store = f"src/shop/grading/{item['prefix']}_store.py"
            assert item["folder"] == "src/shop/grading"
            assert item["members"] == sorted([source, store])
            assert item["added_or_moved"] == [source]

    def test_a_prefix_naming_the_folder_is_skipped_but_a_child_folder_is_not(
        self,
    ) -> None:
        paths = [
            "src/shop/grading/coverage/records.py",
            "src/shop/grading/coverage_offline.py",
            "src/shop/grading/coverage_store.py",
            "src/shop/gradings/grading_producer.py",
            "src/shop/gradings/grading_store.py",
        ]
        added = {
            "src/shop/grading/coverage_offline.py",
            "src/shop/gradings/grading_producer.py",
        }
        assert prefixes(paths, added) == ["coverage"]

    def test_tests_init_modifiers_short_tokens_and_skipped_folders_make_no_group(
        self,
    ) -> None:
        paths = [
            "src/shop/test_coverage.py",
            "src/shop/test_prefix.py",
            "src/shop/coverage_test.py",
            "src/shop/prefix_test.py",
            "src/shop/__init__.py",
            "src/shop/init_store.py",
            "src/shop/base_reader.py",
            "src/shop/base_writer.py",
            "src/shop/io_reader.py",
            "src/shop/io_writer.py",
            "src/shop/tests/audit_writer.py",
            "src/shop/tests/audit_store.py",
            "src/shop/.cache/audit_writer.py",
            "src/shop/.cache/audit_store.py",
            "src/skill/SKILL.md",
            "src/skill/audit_writer.py",
            "src/skill/audit_store.py",
            "src/shop/conftest.py",
            "src/shop/conftest_store.py",
        ]
        assert prefixes(paths, set(paths)) == []

    def test_the_leading_name_token_is_the_prefix(self) -> None:
        paths = ["src/shop/cross_mode.py", "src/shop/cross_mode_metrics.py"]
        (found,) = prefix_folder.groups(
            paths, {"src/shop/cross_mode_metrics.py"}, TEST_LAYOUT, "python"
        )
        assert found["prefix"] == "cross"
        assert found["members"] == paths

    def test_single_member_and_partial_words_do_not_make_a_group(self) -> None:
        paths = [
            "src/shop/prefix_grade.py",
            "src/shop/prefixed_store.py",
            "src/shop/standalone.py",
        ]
        assert prefixes(paths, set(paths)) == []

    def test_an_unrelated_addition_does_not_activate_an_existing_group(self) -> None:
        paths = [
            "src/shop/grading/coverage_offline.py",
            "src/shop/grading/coverage_store.py",
            "src/shop/grading/unrelated.py",
        ]
        assert prefixes(paths, {"src/shop/grading/unrelated.py"}) == []


class PrefixFolderScoreTests(unittest.TestCase):
    def test_a_pair_score_weights_each_relationship_and_caps_co_change(self) -> None:
        weights = prefix_folder.contracts()["python"]["weights"]
        features = {
            "import_edge": 1.0,
            "shared_reader": 0.0,
            "co_change": 0.5,
            "prefix_is_domain_word": 1.0,
        }
        assert prefix_folder.pair_score(features, weights) == 0.625
        assert prefix_folder.pair_score({**features, "co_change": 3.0}, weights) == 0.75

    def test_domain_words_come_from_docstrings_and_class_names(self) -> None:
        source = (
            '"""Audit\\nevents."""\n\n\nclass InvoiceDrafts:\n'
            "    def total(self):\n        f'''Ledger {self}'''\n"
            "        class Nested:\n            '''Rebate.'''\n"
        )
        words = prefix_folder.domain_words("m.py", prefix_folder.parsed("m.py", source))
        assert {"audit", "event", "invoice", "draft", "nested", "rebate"} <= words
        assert not {"nevent", "ledger"} & words

    def test_script_domain_words_come_from_comments_and_type_names(self) -> None:
        source = (
            "// Audit trail\n/** Invoice drafts */\nexport class LedgerBook {}\n"
            "interface RebateRule { a: number }\ntype OrderLine = { x: 1 };\n"
            "const value = 'Shipment';\n"
        )
        words = prefix_folder.domain_words("m.ts", prefix_folder.parsed("m.ts", source))
        assert {"audit", "trail", "invoice", "draft", "ledger", "book"} <= words
        assert {"rebate", "rule", "order", "line"} <= words
        assert "shipment" not in words
        script = "// Audit\nclass LedgerBook {}\n"
        assert prefix_folder.domain_words(
            "m.js", prefix_folder.parsed("m.js", script)
        ) == {"audit", "ledger", "book"}

    def test_the_cutoff_and_weights_are_per_language(self) -> None:
        contracts = prefix_folder.contracts()
        assert 0 < contracts["python"]["cluster_score_cutoff"] < 1
        assert set(contracts["python"]["weights"]) == set(prefix_folder.FEATURES)
        assert contracts["typescript"]["weights"] == contracts["python"]["weights"]
        assert 0 < contracts["typescript"]["cluster_score_cutoff"] < 1
        assert "go" not in contracts
        assert prefix_folder.measured() == ["python", "typescript"]

    def test_the_owner_evidence_lives_in_the_catalogue(self) -> None:
        rule = next(
            item for item in catalogue_rules() if item["id"] == prefix_folder.RULE
        )
        assert set(rule["contract"]["evidence"]) == set(prefix_folder.measured())
        assert remediations()[prefix_folder.RULE].render().startswith("root cause: ")


class ImportGraphTests(unittest.TestCase):
    def test_imports_resolve_to_the_nearest_owned_module(self) -> None:
        sources = {
            "pkg/__init__.py": "",
            "pkg/util.py": "",
            "pkg/sub/__init__.py": "",
            "pkg/sub/util.py": "",
            "pkg/sub/main.py": (
                "import util\nfrom ..... import nothing\n"
                "import pkg.util.missing.deeper\nimport nowhere.at.all\n"
                "from pkg import util as u\nfrom pkg.sub import *\n"
            ),
            "a/x/helpers.py": "",
            "a/y/helpers.py": "",
            "a/x/run.py": "import x.helpers\n",
            "c/helpers.py": "",
            "c/use.py": "import helpers\n",
            "tools/helpers.py": "",
            "b/main.py": "import helpers\n",
        }
        trees: dict[str, tree.SgNode | None] = {
            path: parse(path, text) for path, text in sources.items()
        }
        trees["broken.py"] = None
        graph = prefix_folder.python_links(trees)
        assert {
            path: sorted(found) for path, found in graph.edges.items() if found
        } == {
            "a/x/run.py": ["a/x/helpers.py"],
            "b/main.py": ["tools/helpers.py"],
            "c/use.py": ["c/helpers.py"],
            "pkg/sub/main.py": [
                "pkg/sub/__init__.py",
                "pkg/sub/util.py",
                "pkg/util.py",
            ],
        }
        assert "broken.py" not in graph.edges
        assert prefix_folder.domain_words("broken.py", None) == set()

    def test_a_docstring_cpython_cannot_decode_skips_the_file(self) -> None:
        texts: dict[str, str | None] = {
            "pkg/__init__.py": "",
            "pkg/order_a.py": '"""\\x"""\nimport pkg.order_b\n',
            "pkg/order_b.py": '"""Orders."""\nimport pkg.order_a\n',
            "pkg/order_c.py": None,
        }
        evidence = prefix_folder.evidence_of("python", texts, [])
        assert evidence.graph.edges == {
            "pkg/__init__.py": set(),
            "pkg/order_b.py": {"pkg/order_a.py"},
        }
        assert evidence.words["pkg/order_a.py"] == set()
        assert evidence.words["pkg/order_b.py"] == {"order"}

    def test_script_imports_resolve_relative_and_tsconfig_paths(self) -> None:
        texts = {
            "web/tsconfig.json": (
                '{\n  // paths\n  "compilerOptions": {"baseUrl": ".", '
                '"paths": {"@shop/*": ["src/shop/*"]}}\n}\n'
            ),
            "web/src/shop/order-store.ts": "export const store = 1;\n",
            "web/src/shop/orderView.tsx": (
                "import { store } from './order-store';\n"
                "import type { Line } from '@shop/line';\nimport React from 'react';\n"
            ),
            "web/src/shop/line.ts": "export type Line = { a: 1 };\n",
            "web/src/app.js": "const view = require('./shop/orderView.js');\n",
            "web/src/broken.ts": "export const = ;\n",
        }
        evidence = prefix_folder.evidence_of("typescript", texts, [])
        assert {
            path: sorted(found) for path, found in evidence.graph.edges.items() if found
        } == {
            "web/src/app.js": ["web/src/shop/orderView.tsx"],
            "web/src/shop/orderView.tsx": [
                "web/src/shop/line.ts",
                "web/src/shop/order-store.ts",
            ],
        }
        assert "web/src/broken.ts" not in evidence.graph.edges
        assert "web/tsconfig.json" not in evidence.words


class ScriptGroupTests(unittest.TestCase):
    def test_script_imports_follow_extends_and_skip_invalid_escapes(self) -> None:
        texts = {
            "tsconfig.base.json": (
                '{"compilerOptions": {"paths": {"@shop/*": ["web/src/shop/*"]}}}'
            ),
            "web/tsconfig.json": '{"extends": "../tsconfig.base.json"}',
            "web/src/shop/line.ts": "export type Line = 1;\n",
            "web/src/shop/view.ts": "import type { Line } from '@shop/line';\n",
            "web/src/shop/bad.ts": "const x = require('./\\u{110000}');\n",
        }
        evidence = prefix_folder.evidence_of("typescript", texts, [])
        assert {
            path: sorted(found) for path, found in evidence.graph.edges.items() if found
        } == {"web/src/shop/view.ts": ["web/src/shop/line.ts"]}
        assert evidence.graph.edges["web/src/shop/bad.ts"] == set()
        assert "tsconfig.base.json" not in evidence.words

    def test_script_stems_split_at_separators_and_case_boundaries(self) -> None:
        assert prefix_folder.script_name_tokens("userProfile-store.service") == [
            "user",
            "profile",
            "store",
            "service",
        ]
        assert prefix_folder.script_name_tokens("HTTPClient") == ["httpclient"]

    def test_script_siblings_group_by_their_leading_token(self) -> None:
        paths = [
            "src/shop/orderStore.ts",
            "src/shop/order-view.tsx",
            "src/shop/order.test.ts",
            "src/shop/order_main.py",
            "src/shop/order_view.py",
            "src/orders/orderLine.ts",
            "src/orders/order-view.ts",
        ]
        (found,) = prefix_folder.groups(paths, set(paths), TEST_LAYOUT, "typescript")
        assert (found["folder"], found["prefix"], found["members"]) == (
            "src/shop",
            "order",
            ["src/shop/order-view.tsx", "src/shop/orderStore.ts"],
        )


@pytest.mark.parametrize("case", FIXTURE["cases"], ids=lambda case: case["name"])
def test_prefix_clusters_from_fixture(case: dict[str, Any]) -> None:
    before = {**FIXTURE["base"], **case.get("base_extra", {})}
    files = {**before, **case["head"]}
    config = case.get("config", {})
    paths = sorted(
        path
        for path in files
        if not matches_any(path, prefix_folder.excluded_paths(config))
    )
    added = set(files) - set(before)
    commits = [set(FIXTURE["base"]), set(case.get("base_extra", {})), set(case["head"])]
    found: list[Finding] = []
    for language in prefix_folder.measured():
        texts = {path: files[path] for path in prefix_folder.owned(paths, language)}
        evidence = prefix_folder.evidence_of(language, texts, commits)
        cutoff = prefix_folder.contracts()[language]["cluster_score_cutoff"]
        found.extend(
            prefix_folder.finding(cluster, cutoff)
            for cluster in prefix_folder.clusters(
                paths, added, evidence, config, language
            )
            if cluster["score"] >= cutoff and not prefix_folder.exempt(cluster, config)
        )
    assert sorted((item.rule_id, item.path) for item in found) == sorted(
        tuple(row) for row in case["findings"]
    )


class UnsupportedLanguageTests(unittest.TestCase):
    def test_go_and_shell_have_no_candidates_because_the_rule_does_not_apply(
        self,
    ) -> None:
        repo, head = Path("."), "unused"
        for language in ("go", "shell"):
            assert prefix_folder.cluster_candidates(repo, head, language, {}) == []
        with pytest.raises(ValueError, match="no definition for rust"):
            prefix_folder.cluster_candidates(repo, head, "rust", {})
