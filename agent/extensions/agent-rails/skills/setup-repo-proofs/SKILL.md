---
name: "setup-repo-proofs"
description: "Use when designing and wiring repository-native verification, commit checks and budgeted clean-room CI for a Git repository"
hide: true
disable-model-invocation: true
---

# Workflow

Supporting references: [design principles](references/design-principles.md), [language packs](references/language-packs.md),
[tooling families](references/tooling-families.md), [structure and naming](references/structure-and-naming.md),
[test evidence](references/test-evidence.md), [test runner integration](references/test-adapter.md),
[dependency audit](references/dependency-audit.md), [gate wiring](references/gate-wiring.md),
[host protection](references/host-protection.md), [agent guidance](references/agent-guidance.md)

### Step 0: Set target, stack and CI host

- Where this skill is silent, use judgement: keep existing content, make no irreversible write, ask the user once when the choice changes the outcome, and state the choice in the result.
- Establish the checkout, language packs, setup modes, exclusions and proposed CI host.
- Workflow: [references/step-0-target-workflow.md](references/step-0-target-workflow.md)

### Step 1: Inventory existing controls and measure baseline

- Trace native controls to their enforcement points and record findings and timings from check-only runs.
- Workflow: [references/step-1-inventory-workflow.md](references/step-1-inventory-workflow.md)

### Step 2: Approve verification design and CI contract

- Present one proposal covering tool changes, the shared entrypoint, hook, CI host, trigger and budget, coverage, rollout and branch protection.
- **STOP**: Obtain the owner's approval of the proposal before changing the target or its host settings.
- Workflow: [references/step-2-approval-workflow.md](references/step-2-approval-workflow.md)

### Step 3: Wire controls and verify end-to-end

- Apply the approved changes and verify the installed hook, clean-room job and required status.
- Workflow: [references/step-3-apply-verify-workflow.md](references/step-3-apply-verify-workflow.md)

## Output

### Result Format

- Target, stack, owned paths, exclusions and rollout scope.
- Existing controls and baseline findings, test timings and CI timings.
- Approved native configs, commands, budgets, coverage floor, trigger and required status.
- Applied paths, end-to-end results and unresolved gaps, with setup marked complete or incomplete.
