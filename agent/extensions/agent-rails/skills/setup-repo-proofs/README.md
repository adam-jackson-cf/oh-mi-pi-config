# setup-repo-proofs

## Overview

Sets up verification a repository enforces on its own, then proves every rule works.
The repository ends up owning its hooks, CI jobs, tool configs, checkers, a `proofs.toml` and a validator.
A rule counts only when a hook, a required CI status or a host setting runs it and blocks on failure, and a canary proves it.

How a run goes:

1. Inventory what the repository already enforces, record a baseline run, and map every catalogue rule to one owning control.
2. The owner accepts the design: check command, CI jobs, tiers and the order controls are built in.
3. Build and prove each control outside the repository, then measure its findings on the unfixed code.
4. The owner approves scope, tier, fix classes and exact paths.
5. A skeleton lands first (`proofs.toml`, the validator, the hook, the CI validator job), then one unit per control with its fixes.
6. Every rule is proven, and setup reports `complete` or `incomplete` with the reasons.

Principles:

- The repository owns every control, and each value has one home: its native config, else `proofs.toml`.
- Existing checkers grow; a second copy of a rule never runs beside them.
- Controls use the target's own language: a Go repository gets Go checkers and the Go validator port.
- No baselines: scope narrows which files are gated, never which rules apply.
- The Full tier also installs a structure guidance skill (`assets/templates/installed/SKILL.md`) for the repository's agents.
  It enforces nothing.
- Run it before test-guidance, which then treats `proofs.toml` as settled.

| Path | What it holds |
| --- | --- |
| `assets/guardrail-rules.json` | The rule catalogue |
| `assets/templates/` | The `proofs.toml` template, the structure guidance skill and its pointer (`agents/root-section.md`) |
| `assets/conventions/` | Language, tooling and house-style packs |
| `assets/implementations/` | One folder per language pack in its checks-home layout: checkers, validator, tests and a `guide.md` |
| `assets/validator-conformance.json`, `assets/conformance-cases.json` | Cases every validator port and test adapter must pass |
| `scripts/` | Inventory, rule-evidence, scope, tool-config, run-state and validator-conformance scripts |

**Requirements.** To run the skill: Git and Python 3.11+ (standard library only) for the bundled scripts and the Python validator the skill runs,
and `gh` (optional) for branch protection. Nothing else is installed to run it.

To run or test a language pack's reference implementation, only for a target that uses that pack
(each pack's `guide.md` lists the same):

| Pack | Run the checkers and validator | Run their tests |
| --- | --- | --- |
| Python | Python 3.11+, standard library only | `python3 -m unittest`, standard library only |
| Go | Go 1.25+; `golang.org/x/tools` and `github.com/BurntSushi/toml` come through the pack's `go.mod` | `go test ./...` |
| TypeScript | Node 22.18+ and `npm install` in the pack's `gate/` (`typescript`, `smol-toml`) | `node --test`, no extra package |
| Shell | Bash 4+, `awk` and Git; the validator is the Python or Go one | Bats (`bats-core`) |

Tools the skill proposes for a target (Ruff, mypy, oxlint, golangci-lint, ShellCheck, shfmt, osv-scanner) are pinned and installed in
that target through its own package manager, never by the person running the skill.

## When to use it

- A repository needs a verification baseline, new or alongside its existing lint, test and CI.
- You want to see the cost of whole-repository adoption against a changed-code or selected-path rollout before committing.

## Example prompts

- "Use `setup-repo-proofs` to assess this Python repository and show the dry run before editing."
- "Use `setup-repo-proofs` on this TypeScript repository, gating only new changes against `main` at first."
- "Use `setup-repo-proofs` to merge equivalent checks into our CI and show which rules cannot be enforced yet."

## References

- Steps: [0 target](references/step-0-target-and-safety-workflow.md), [1 inventory](references/step-1-inventory-workflow.md),
  [2 mapping](references/step-2-rule-mapping-workflow.md), [3 candidates](references/step-3-candidate-implementation-workflow.md),
  [4 dry run](references/step-4-dry-run-workflow.md), [5 approval](references/step-5-approval-workflow.md),
  [6 apply](references/step-6-apply-workflow.md), [7 verify](references/step-7-verify-workflow.md)
- Supporting: [design principles](references/design-principles.md), [validator contract](references/validator-contract.md),
  [tooling families](references/tooling-families.md), [structure and naming](references/structure-and-naming.md),
  [test evidence](references/test-evidence.md), [test adapter](references/test-adapter.md), [dependency audit](references/dependency-audit.md),
  [gate wiring](references/gate-wiring.md), [host protection](references/host-protection.md), [run state](references/run-state.md),
  [agent guidance](references/agent-guidance.md)
