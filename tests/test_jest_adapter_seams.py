from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

sys.path.insert(
    0, str(Path(__file__).resolve().parents[1] / "agent/extensions/agent-rails/engine")
)


import pytest

from guardrails.commands.adapters.conformance import RUNTIME_EVIDENCE, load_cases
from guardrails.commands.adapters.jest.conformance import run_conformance
from guardrails.host.process import run_text

pytestmark = pytest.mark.seam

ROOT = Path(__file__).resolve().parents[1]
REPORTER = (
    ROOT / "agent/extensions/agent-rails/engine/guardrails/commands/adapters/jest"
) / "reporter.ts"


def guarded_setup(tier: str, source: str) -> dict[str, Any]:
    node = shutil.which("node")
    assert node is not None, "activate the repository's pinned Node"
    with tempfile.TemporaryDirectory(prefix="jest-setup-") as scratch:
        report = Path(scratch).resolve() / "evidence" / f"{tier}.xml"
        report.parent.mkdir()
        script = (
            "import { createRequire } from 'node:module';\n"
            "import { spawnSync } from 'node:child_process';\n"
            "import fs from 'node:fs';\n"
            f"import Reporter from {json.dumps(REPORTER.as_uri())};\n"
            "const hooks = [];\n"
            "globalThis.afterEach = hook => hooks.push(hook);\n"
            f"const reporter = new Reporter({{ rootDir: {json.dumps(scratch)} + '/repo' }}, "
            f"{{ tier: {json.dumps(tier)}, report: {json.dumps(str(report))} }});\n"
            "createRequire(import.meta.url)(reporter.setup);\n"
            + source
            + "\nconst failures = hooks.map(hook => { try { hook(); return null; } "
            "catch (error) { return error.message; } });\n"
            "console.log(JSON.stringify({ failures, events: fs.readFileSync("
            "reporter.events, 'utf8').trim().split('\\n').map(JSON.parse) }));\n"
        )
        result = run_text(
            [node, "--input-type=module", "-e", script], timeout=30, check=False
        )
    assert result.returncode == 0, result.stderr
    found: dict[str, Any] = json.loads(result.stdout.strip().splitlines()[-1])
    return found


class JestGuardSetupTests(unittest.TestCase):
    def test_t1_setup_blocks_processes_and_the_context_network_and_fails_teardown(
        self,
    ) -> None:
        found = guarded_setup(
            "t1",
            "for (const operation of [() => spawnSync(process.execPath, ['-e', '']),"
            " () => globalThis.fetch('http://127.0.0.1:9')]) {"
            " try { operation(); } catch {} }",
        )
        assert found["events"][0] == {
            "kind": "armed",
            "tier": "t1",
            "guards": ["fast-tier", "user-data"],
        }
        reasons = [item["reason"] for item in found["events"][1:]]
        assert reasons == [
            "TEST.fast-tier-isolation: blocked child_process.spawnSync",
            "TEST.fast-tier-isolation: blocked fetch",
        ]
        assert found["failures"] == ["\n".join(reasons)]

    def test_t2_setup_allows_processes_and_arms_only_the_user_data_guard(
        self,
    ) -> None:
        found = guarded_setup(
            "t2",
            "if (spawnSync(process.execPath, ['-e', '']).status !== 0) "
            "throw new Error('t2 process blocked');",
        )
        assert found["events"] == [
            {"kind": "armed", "tier": "t2", "guards": ["user-data"]}
        ]
        assert found["failures"] == [None]


class JestConformanceTests(unittest.TestCase):
    def test_every_source_and_static_case_passes_and_runtime_cases_need_jest(
        self,
    ) -> None:
        runtime = {
            case["id"] for case in load_cases() if case["evidence"] in RUNTIME_EVIDENCE
        }
        with tempfile.TemporaryDirectory() as scratch:
            results = run_conformance([], repo=Path(scratch), config={})
        assert len(results) == len(load_cases())
        for result in results:
            with self.subTest(case=result.case_id):
                assert result.passed or (
                    result.case_id in runtime
                    and result.detail.startswith("not run: Jest is not installed")
                ), result.detail


if __name__ == "__main__":
    unittest.main()
