---
name: "setup-repo-proofs"
description: "Use when establishing or extending enforceable verification controls in a Git repository for its language and runtime stack."
hide: true
disable-model-invocation: true
---

# Workflow

Supporting references: [design-principles](references/design-principles.md), [validator-contract](references/validator-contract.md),
[tooling-families](references/tooling-families.md), [structure-and-naming](references/structure-and-naming.md),
[test-evidence](references/test-evidence.md), [test-adapter](references/test-adapter.md), [dependency-audit](references/dependency-audit.md),
[gate-wiring](references/gate-wiring.md), [host-protection](references/host-protection.md), [run-state](references/run-state.md),
[agent-guidance](references/agent-guidance.md)

### Step 0: Set target and safety boundary

- **Purpose**: Establish the Git checkout, stack, draft rollout scope (whole, changed or selected paths), exclusions, setup modes and protected work.
- Where this skill is silent, use judgement: keep existing content, make no irreversible write,
  ask the user once when the choice changes the outcome, and state the choice in the result.
- Workflow: [references/step-0-target-and-safety-workflow.md](references/step-0-target-and-safety-workflow.md)

### Step 1: Inventory existing controls and record a baseline

- **Purpose**: Separate deterministically enforced checks from instructions and documentation, with rule-ID, lock-file and manifest
  evidence, and record the existing check entrypoint's result per check and per test.
- Workflow: [references/step-1-inventory-workflow.md](references/step-1-inventory-workflow.md)

### Step 2: Map every rule to its owning control

- **Purpose**: Resolve every catalogue rule to exactly one owning control, an evidenced conditional exclusion or a blocker, and order the build list.
- **STOP**: Gates the Step 3 build on the owner's acceptance of the verification design.
- Workflow: [references/step-2-rule-mapping-workflow.md](references/step-2-rule-mapping-workflow.md)

### Step 3: Build and prove candidate controls

- **Purpose**: Build the skeleton and each control's config or checker, wiring and canaries outside the target, with no fixes.
- Workflow: [references/step-3-candidate-implementation-workflow.md](references/step-3-candidate-implementation-workflow.md)

### Step 4: Measure and plan

- **Purpose**: Measure each control's unfixed findings per scope, class each fix, compare with the baseline, and recommend a scope and
  each control's landing state.
- Workflow: [references/step-4-dry-run-workflow.md](references/step-4-dry-run-workflow.md)

### Step 5: Approve scope, tier and plan

- **Purpose**: Make the owner's explicit decisions the boundary before any target write beyond `.proofs/` and its exclude entry.
- **STOP**: Gates every such target write on the owner's choice of scope and tier and approval of exact paths, fix classes and merge/replace decisions.
- Workflow: [references/step-5-approval-workflow.md](references/step-5-approval-workflow.md)

### Step 6: Land approved units

- **Purpose**: Land the skeleton, then one unit per control with its claim, canaries and the fixes for its approved gated files.
- List each installed agent-skill line a new claim now enforces as a follow-up to refresh that skill.
- Workflow: [references/step-6-apply-workflow.md](references/step-6-apply-workflow.md)

### Step 7: Prove and report completion

- **Purpose**: Reject missing, unenforced or ineffective controls with the validator, canaries and the real enforcement points, and
  report setup `complete` or `incomplete` with the reasons.
- Workflow: [references/step-7-verify-workflow.md](references/step-7-verify-workflow.md)

## Output

### Result Format

Return these sections in the terminal:

```md
# RESULT

## Target and audience
- Repository, stack, CI provider, base ref, rollout scope, setup modes, exclusions and protected paths.

## Existing controls
- Active versus manual, proposed, stale or unverified instructions, checks, tests and documentation by owner and trigger.

## Rule coverage
- Every catalogue ID: implemented (by which control), not applicable with evidence and approval, or blocked.
- Every lock file and manifest: the audit that covers it, or the fix.

## Proposed actions
- For each control: keep/merge/replace/add, target paths, rule IDs, fix classes, landing state and verification.

## Dry-run impact
- Whole-repository and scoped findings by rule and path, file and line counts, measured costs, estimates and unknowns.

## Decisions
- Explicit owner choices, or a statement that approval remains pending.

## Verification
- Commands and results, validator result, enforcement points and their parity, host protection, kept run state and unresolved gaps.

## Completion
- `complete` or `incomplete` with each reason: a control not built, a unit held, or open whole-repository work under a narrowed claim.
```

