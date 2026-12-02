# setup-repo-proofs

## Overview

Set up repository-native lint, type, structure, test and CI controls. Inventory existing
enforcement, measure the baseline, approve the design once, then wire and verify it.

The commit hook and clean-room CI invoke one repository entrypoint. The commit tier runs
static checks, the dependency audit, full T1 within its local budget and affected T2.
Clean-room CI runs once when the PR is ready and runs full T1, full T2, the coverage
floor and the dependency audit in a pinned environment. The owner chooses the CI host
and wall-clock budget. Existing tools and configs grow in place.

Start with the [workflow](SKILL.md). The [rule catalogue](assets/guardrail-rules.json)
and [convention packs](assets/conventions/) inform the design. The
[test evidence examples](assets/conformance-cases.json) help interpret test findings.
The optional [code structure template](assets/templates/installed/SKILL.md) records
repository-specific design guidance.

Git and Python 3.11+ run the bundled inventory, scope, evidence and config proposal
helpers. The target supplies its own check tools and runner.

## When to use it

- A repository needs its first checks, commit hook or ready-time CI job.
- An existing repository needs a measured, scoped rollout with its native tools.

## Example prompts

- “Assess this Python repository and show me the check-only baseline.”
- “Wire changed-code verification and a ready-time CI run into our TypeScript repo.”
- “Grow the existing Go checks and keep GitHub Actions as our CI host.”
