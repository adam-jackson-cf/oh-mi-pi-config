from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path
from typing import Any

import pytest

from guardrails.commands.adapters.bats.conformance import run_cases, run_conformance
from guardrails.commands.adapters.bats.dialect import DIALECT, guard_evidence
from guardrails.commands.adapters.bats.run import run_tier
from guardrails.commands.adapters.bats.syntax import vocabulary
from guardrails.commands.adapters.conformance import RUNTIME_EVIDENCE, load_cases
from guardrails.test_report.junit import parse_report

pytestmark = pytest.mark.seam

FAKE_BATS = """#!/bin/sh
while [ "$1" != "--output" ]; do shift; done
cat > "$2/report.xml" <<'XML'
<testsuites><testsuite name="total.bats" tests="3">
<testcase classname="total.bats" name="totals the basket" time="0.5"/>
<testcase classname="total.bats" name="waits on the vendor" time="0"><skipped>waiting on vendor fix</skipped></testcase>
<testcase classname="total.bats" name="writes a receipt" time="0.1"/>
</testsuite></testsuites>
XML
echo receipt > "$LIVE_HOME/receipt.txt"
"""


class BatsRunTests(unittest.TestCase):
    def test_a_t2_run_normalises_the_report_and_records_real_home_writes(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch).resolve()
            repo, home = root / "repo", root / "home"
            (repo / "tests").mkdir(parents=True)
            home.mkdir()
            (repo / "tests/total.bats").write_text(
                '@test "totals the basket" {\n  true\n}\n'
            )
            fake = root / "bats"
            fake.write_text(FAKE_BATS.replace("$LIVE_HOME", str(home)))
            fake.chmod(0o755)
            config = {
                "tests": {
                    "adapters": [
                        {
                            "name": "bats",
                            "tiers": {"t2": {"selector": "", "location": "tests"}},
                        }
                    ]
                },
                "checkers": {
                    "adapter_bats": {"command": [str(fake)]},
                    "guard_run": {"watch": ["."]},
                },
            }
            report = root / "evidence/t2.xml"
            found = run_tier(repo, config, "t2", report, home)
            parsed = parse_report(report, DIALECT)
            assert guard_evidence(report, "t2") == []
            assert [item.rule_id for item in found] == ["TEST.failure-propagation"]
        assert [(item.id, item.outcome, item.reason) for item in parsed.cases] == [
            ("tests/total.bats::totals the basket", "passed", ""),
            (
                "tests/total.bats::waits on the vendor",
                "skipped",
                "waiting on vendor fix",
            ),
            ("tests/total.bats::writes a receipt", "passed", ""),
            (
                "::guardrails::violation[0]",
                "error",
                "TEST.user-data-guard: added receipt.txt",
            ),
        ]
        assert parsed.properties["guardrails.exit_code"] == "1"

    def test_a_t1_run_is_refused_because_no_shell_test_is_t1(self) -> None:
        with (
            tempfile.TemporaryDirectory() as scratch,
            pytest.raises(ValueError, match="no shell test is T1"),
        ):
            run_tier(Path(scratch), {}, "t1", Path(scratch) / "t1.xml")


def bats_runtime_params() -> list[Any]:
    unavailable = pytest.mark.skipif(
        shutil.which("bats") is None, reason="native bats runner is absent"
    )
    unsupported = vocabulary()["not_expressible"]
    return [
        pytest.param(
            case["id"],
            marks=unavailable
            if case["evidence"] == "run-report" and case["id"] not in unsupported
            else [],
        )
        for case in load_cases()
        if case["evidence"] in RUNTIME_EVIDENCE
    ]


@pytest.mark.parametrize("case_id", bats_runtime_params())
def test_runtime_conformance(case_id: str) -> None:
    (result,) = run_conformance([case_id], config={})
    assert result.passed, result.detail


def test_missing_bats_reports_a_prerequisite(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "")
    findings = run_cases(["t1-clean"], config={})
    assert [finding.rule_id for finding in findings] == [
        "GUARDRAILS.adapter-prerequisite"
    ]
    assert "bats is not on PATH" in findings[0].message


if __name__ == "__main__":
    unittest.main()
