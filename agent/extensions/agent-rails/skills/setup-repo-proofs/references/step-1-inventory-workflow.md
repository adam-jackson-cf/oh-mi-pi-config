# Existing control inventory

## Objective

Capture what the target actually enforces, separately from what it only documents or proposes,
with rule-ID evidence for every claim.

## Required actions

1. Run `python3 <skill>/scripts/inventory_controls.py --repo <target> [--exclude <glob> ...]` with the Step 0 exclusion candidates
   (expect exit 0; exit 2 means not a Git work tree).
   It prints JSON: make targets, hook managers and `core.hooksPath`, pre-push hooks, CI workflow jobs, default-branch
   required checks, tool configs (including a config a hook or CI command passes by flag), language file counts, lock files, manifests
   and excluded counts. Add `--offline` when `gh` is unavailable.
   A required-check query that fails is `unknown`, never "no required checks".
   Confirm each Step 0 runtime from `languages`, manifests and locks; code this setup would ship is never that evidence.
2. Inventory root and nested AGENTS files, agent skills with their activation triggers and linked references, system rules,
   user-level guidance and any other instruction surfaces accessible under target policy. Files inside a Git submodule or
   vendored source are context only. Record every instruction or installed skill that states test tiers, tier commands,
   budgets or deferrals, with its path and line, so Step 6 updates it when a selector or command changes.
   For [agent guidance](agent-guidance.md), record the agent skills folder and any location an instruction file names for it,
   sections whose headings name structure, layout or architecture, whether `CLAUDE.md` or `.claude/` exists, any earlier install,
   each CLI, API or app entry point path,
   the root folders holding operator- or user-edited data,
   the package folders holding data their package loads at run time, and any glossary path an instruction file names.
3. Separate documentation for application users from contributor/developer documentation.
   Mark mixed files and identify the owning source for each repeated rule.
4. Read tracked formatter, linter, type checker, package/lock, hook, test, CI, release and bespoke-check configuration.
   Record the exact command and trigger that runs each check. Do not treat a config file as active unless an invoked command reads it.
5. List test layers and evidence: unit, integration, seam, journey, smoke, coverage, timeouts, fixtures and CI matrix.
   Record where each per-repo value already lives (principle 3 of [design principles](design-principles.md)).
   When a `proofs.toml` exists, record its claims, exclusions, exceptions and settings, and rerun its validator.
   For coverage, record the coverage tool and its config, the command and CI job that measure it, the report it writes, any floor
   with its home ([language packs](language-packs.md) "Coverage") and each existing pragma and exclusion setting with its count.
6. Run `python3 <skill>/scripts/find_rule_evidence.py --repo <target> --catalog <skill>/assets/guardrail-rules.json [--exclude <glob> ...]`
   (expect exit 0).
   It prints, per catalogue rule, the tracked lines naming its ID or its tool identifier (a `PLR0904` select), or no hits.
   A hit is evidence only when it sits in a checker or config an enforcement point runs; record that source line, else `absent`.
   For each bespoke checker, also record the rule IDs it owns (the owning control is the unit; an ID prefix is naming only), the
   enforcement chain that runs it (for example hook
   to make target to script), how it lists files and its origin: the first commit that added it
   (`git log --diff-filter=A --format='%h %an %s' -- <path>`), marked `agent-made` when an earlier agent tool or setup run made it
   (its commit message, trailer, run-state folder or file names say so).
7. Flag checker gaps: a hook whose commands run Git in another repository without first removing `GIT_*` variables; a checker that lists
   anything but the event's files ([gate wiring](gate-wiring.md) "Scope and diff base"): at commit the index (`git ls-files --cached`, staged
   content), so one that walks the disk or judges untracked or unstaged files is a gap, and in CI the checked-out head; one that follows
   symlinks out of the repo, scans a narrower scope than claimed, or that no deterministic point (installed hook, required CI status) runs. Record any
   baseline (a file of waived findings) each checker or tool applies, with its finding count; a
   baselined finding is an open finding.
8. Map the third-party boundary (principle 7): dependencies the code imports, the owned adapter each is reached through,
   vendored or generated paths with origin evidence, and every in-repo stub, copy or shim of third-party code. Record whether each
   checker and type checker reaches third-party code and how it excludes it, owned code importing a third party outside its adapter,
   tests replacing a third party rather than an owned interface, tests that runtime-patch an owned adapter instead of passing a
   substitute in, and upstream workarounds outside an adapter.
9. Map the dependency audit: every lock file and manifest the inventory lists, with its ecosystem and the audit that covers it
   (source line) or `absent`, and for a manifest the lock that pins it. Record as a gap each way the audit misses the
   `SECURITY.dependency-audit` contract, and any exception file with the checker that reads it.
10. Mark each discovered control `active`, `manual`, `proposed`, `stale` or `unverified`. `active` needs a deterministic point
    that runs the control and blocks on failure (principle 6). Distinguish tracked assets from dirty or untracked work.
11. Capture rule conflicts, duplicated ownership, tool-config drift and unsupported platforms with file references and observed
    command results. Avoid reading protected content or printing secrets.
12. Record the baseline: in a clean clone under the candidate root, run the existing check entrypoint and test suite and record pass
    or fail per check and per test ID to `state.json` `inventory` `baseline`. Record the checks home ([structure and naming](structure-and-naming.md)
    "Verification code"), each existing checker outside it, and the existing rules a new file there must pass (structure, naming, subprocess or import rules),
    so Step 3 builds against them. Step 4 compares with this baseline.
13. Present an inventory table: audience, owner, enforcement mode, source, invocation trigger, stack applicability and current proof.
    Write it to `state.json` `inventory` and run `run_state.py check --repo <target>` (expect exit 0).

## Done when

- Each existing control has an owner and trigger, or is explicitly marked unverified.
- Every catalogue rule ID has a repo source line or `absent`; every lock file and manifest names its audit or is `absent`.
- User-facing guidance and developer practice are separated, and contradictions are visible before new controls are designed.
- The baseline result per check and per test ID is recorded.
