from __future__ import annotations

from pathlib import Path

from guardrails.commands.adapters import contract
from guardrails.foundation.findings import Finding
from guardrails.test_report.junit import Dialect

DIALECT = Dialect(name="bats", requires_exit_code=True)
RERUN = "rerun the tier with guardrails adapter bats run"


def guard_evidence(report: Path, tier: str) -> list[Finding]:
    return contract.guard_evidence(report, tier, DIALECT, RERUN)
