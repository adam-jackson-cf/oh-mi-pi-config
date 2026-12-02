from __future__ import annotations

import json
from pathlib import Path

from guardrails.commands.adapters import contract
from guardrails.foundation.findings import Finding
from guardrails.test_report.junit import Dialect

DIALECT = Dialect(name="jest", requires_exit_code=True)
RERUN = "rerun Jest with the adapter's junit-args"
REPORTER = Path(__file__).with_name("reporter.ts")


def junit_arguments(tier: str, report_path: str) -> list[str]:
    if tier not in contract.TIER_GUARDS:
        raise ValueError(f"unknown Jest tier {tier!r}")
    report = Path(report_path).resolve()
    report.parent.mkdir(parents=True, exist_ok=True)
    entry = report.with_name(report.name + ".reporter.cjs")
    options = json.dumps({"tier": tier, "report": str(report)})
    entry.write_text(
        f"const Reporter = require({json.dumps(str(REPORTER.resolve()))}).default;\n"
        "module.exports = class extends Reporter {\n"
        f"  constructor(globalConfig) {{ super(globalConfig, {options}); }}\n"
        "};\n",
        encoding="utf-8",
    )
    return ["--reporters", str(entry), "--ci"]


def guard_evidence(report: Path, tier: str) -> list[Finding]:
    return contract.guard_evidence(report, tier, DIALECT, RERUN)
