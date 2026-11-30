# Candidate implementation

## Objective

Build complete, runnable target-stack controls and prove each with canaries outside the target checkout. No fix to target code is made here.

## Required actions

1. Work in a temporary clone of the target under the candidate root. Reuse target tools only where their pinned version and
   configuration express the catalogue semantics; otherwise prepare a pinned tool or parser-based checker in the candidate tree.
   Never overwrite established values or invent approvals. Build in the Step 2 order, the skeleton first, and commit each control as
   its own commit when its check-only run over the unfixed clone finds nothing. Scope stays `whole` and fixes wait for Step 6, so a
   control with findings cannot pass the hook: never commit it, add fixes or loosen it. Keep its files uncommitted in its own linked
   worktree of the clone, prove its canaries and unit tests there through the check entrypoint with fixture paths, and leave its
   findings for Step 4 to measure; Step 6 commits it in its unit with its fixes. Before work splits across agents or clones, settle
   the shared contract by committing a stub checker at the checks home ([structure and naming](structure-and-naming.md) "Verification code") through the
   clone's full existing gate, so the repo's own
   rules for new files (the Step 1 baseline list) are known; name the helper modules a checker may import. Join parallel work by
   rebase, rerunning the hook on every commit, never by cherry-pick outside it. Check every proposed move against the candidate
   rules before recommending it. Commit candidate work through the candidate hook once it is installed in the clone and the clone
   passes it, before that through the clone's existing hook, never with hooks disabled ([design principles](design-principles.md),
   principle 4).
2. Propose native tool configs per [tooling families](tooling-families.md) into `<candidate root>/proposed`.
3. Write each checker in the implementation language Step 2 recorded, adapting the reference for that language
   ([Python](../assets/implementations/python/guide.md), [Go](../assets/implementations/go/guide.md),
   [TypeScript](../assets/implementations/typescript/guide.md), [shell](../assets/implementations/shell/guide.md)); another language maps
   the catalogue semantics to its own. Empty allowlists grant nothing.
4. In `grow` and `adopt` work, run each candidate checker and the repo's existing checker on the same clone. Sort every finding
   one reports and the other passes:
   - the repo checker lacks the rule, scopes it narrower, baselines it or misses files: add the fix to that control's `grow` change;
   - the repo checker's own exception or setting accepts the code: the repo checker is the authority, so drop the candidate setting.
   Zero findings on both sides shows no gap but not coverage; coverage comes from Step 2's rule-ID evidence.
   Draft each `grow` change in the repo's own style inside the files it changes; a file it adds goes in the checks home,
   with tests for every added rule.
5. Draft `proofs.toml` in the candidate tree per the [validator contract](validator-contract.md) schema, `[scope]` `whole` until Step 5
   chooses: the skeleton first, then one claim per control,
   its enforcement points and canaries, the validator's own claim, the `[hooks]` check, approved exclusions and exceptions (each exception with its
   recommended `expires`), and only the settings tables with no native home. Fill only values with evidence. Pending exclusions and approvals stay in
   `state.json` `decisions` until Step 5, so the structure-only run lists those rules as missing.
6. Write the structure, naming and test-placement checks per [gate wiring](gate-wiring.md) "Structure checks", inside the same
   enforcement points as every other check.
7. Prepare test-evidence checks per [test evidence](test-evidence.md): normalised run reports and collect-only test IDs per tier,
   a budget checker with per-machine limits, diff-aware growth and duplicate checks, and isolation, mocking, evasion and seed source
   patterns; a framework with no adapter gets one per [test adapter](test-adapter.md). Checkers and the processes they start write
   nothing into the repo tree, including bytecode and caches.
8. Draft the enforcement wiring per [gate wiring](gate-wiring.md): a check-only runner with tier selectors, one hook entry, the CI
   jobs calling the check entrypoint, and the validator as its own CI job. Draft host settings for `GIT.required-checks` with a live
   readback plan per [host protection](host-protection.md).
9. For every applicable rule, prepare compliant and violating fixtures: the intended checker accepts the positive and rejects the
   negative, naming the rule ID. Cover valid/forbidden edges, correct/wrong destinations and names, below/over budget reports,
   named/generic test names, distinct/duplicate fingerprints, matched/divergent entrypoints, working/bypassed hook failures
   and protected/unprotected host settings. A rule that needs a base ref or repo-wide state gets a canary command that builds that
   scenario in a temporary repository from the fixture and runs the checker through the check entrypoint there. A checker's unit tests
   read the same fixtures, so each rule has one set of proof inputs, and its canary still runs through the check entrypoint. Keep each control's
   fixtures beside the checker tests that load them, in the language pack's form ([structure and naming](structure-and-naming.md)), unless
   the repository's own placement checks name another destination (the one their diagnostic names). Record that pattern at its
   principle 3 home ([design principles](design-principles.md)) and exclude it from every checker's routine scan as one
   evidenced fixture glob; prove each violating canary still fails when passed
   explicitly (a tool's forced exclusion must not pass it silently). Rules whose limits need Step 5 approval (budgets) stay
   blocked until then. Never exercise a canary by weakening real protection.
10. Plan to ship `proofs.toml` and the validator in the recorded implementation language ([validator contract](validator-contract.md)),
    never the catalogue. Render the candidate files into the temporary clone, then run
    `python3 <skill>/assets/implementations/python/gate/proof/validator.py --root <temporary clone> --proofs <candidate root>/proofs.toml
    --catalog <skill>/assets/guardrail-rules.json --structure-only` against the draft. Never invent CI execution, fixture invocation
    or host settings.
11. Draft contributor commands where [gate wiring](gate-wiring.md) puts the install command, separate from application-user guidance.
    Identify superseded checks and config to remove, including files that exist only for agent tooling or this setup (never the structure
    guidance skill; an `agent-made` control only when Step 2 recorded its removal). Exclude only evidenced generated, vendored or fixture paths.
12. Render the structure guidance skill, its pointer and its link per [agent guidance](agent-guidance.md) into the candidate
    tree of each tier that includes it (Step 5 action 6), and run its rendering checks there; Step 4 counts them only in that tier.

## Done when

- Every applicable ID has a runnable candidate and positive/negative proof inputs, or is `blocked: not built` as accepted at Step 2.
- Each committed control has zero findings in the clone; each control with findings is proven in its own worktree, uncommitted.
- All candidates, proposals and the draft `proofs.toml` stay under the candidate root; the clone holds no edit to target code beyond the
  controls; the only target changes are `.proofs/` and its exclude entry.
