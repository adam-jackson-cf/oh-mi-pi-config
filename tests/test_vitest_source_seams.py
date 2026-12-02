from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any

import pytest

from guardrails.commands.adapters.vitest import lint
from guardrails.host.process import run_text

pytestmark = pytest.mark.seam

REPO_CONFIG: dict[str, Any] = {
    "tests": {
        "public_entry_points": {"shop": ["shop/core.ts:checkout"]},
        "adapters": [{"name": "vitest", "tiers": {"t1": {"location": "tests"}}}],
        "layout": {"test_file_patterns": ["*.test.ts", "*.spec.tsx"]},
    }
}


class VitestInventoryTests(unittest.TestCase):
    def test_inventory_scope_waivers_and_no_target_writes(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder)
            run_text(["git", "init", "-q", str(repo)], check=True, timeout=30)
            paths = ["shop/core.ts", "tests/case.test.ts"]
            for path, source in zip(
                paths,
                ["export function checkout() {}", "vi.mock('../shop/core');"],
                strict=True,
            ):
                destination = repo / path
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_text(source)
            before = {path: (repo / path).read_bytes() for path in paths}
            found = lint.lint(repo, REPO_CONFIG, [])
            assert [item.rule_id for item in found] == ["TEST.no-self-mocking"]
            repo_config = {
                **REPO_CONFIG,
                "exceptions": [
                    {
                        "rule": "TEST.no-self-mocking",
                        "path": "tests/*",
                        "reason": "Owner-approved boundary replacement",
                        "approvedBy": "example-owner",
                        "approvedAt": "2026-11-24T09:00:00Z",
                    }
                ],
            }
            assert lint.lint(repo, repo_config, []) == []
            assert before == {path: (repo / path).read_bytes() for path in paths}


if __name__ == "__main__":
    unittest.main()
