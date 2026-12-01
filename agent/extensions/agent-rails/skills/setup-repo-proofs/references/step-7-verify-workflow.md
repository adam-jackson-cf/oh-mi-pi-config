# Rule verification

## Objective

Prove that no applicable rule is merely named, skipped or disconnected from execution.

## Required actions

1. Run `python3 <skill>/assets/implementations/python/gate/proof/validator.py --root <worktree>
   --catalog <skill>/assets/guardrail-rules.json --live-host-query`. Expect exit 0
   printing `proofs PASS` or `proofs PASS_WITH_APPROVED_EXCLUSIONS`. On exit 1, report each error naming a rule ID Step 5 recorded as `blocked` (left
   unenforced by the chosen tier, not built, or held) as a blocker; fix every other error and rerun. Run the shipped validator with `--root` naming the
   repo root (no catalogue) the same way, and its conformance run (`python3 <skill>/scripts/check_validator_conformance.py -- <shipped validator command>`,
   expect exit 0).
2. Run positive and negative canaries for every applicable `local_ci`, `git_hook` and `later_job` ID. For `STRUCT.dependency-direction`, allow a legal
   edge and reject a reversed or unmapped edge. For `STRUCT.folder-placement`, accept an owned path and reject a misplaced or unmapped
   file. For `NAME.conventions`, accept valid path and symbol names and reject invalid ones. For `TEST.placement`, accept an owner/tier
   path and reject a misplaced test. Assert that each failure names the file and the exact corrective action.
3. Feed the real budget checker valid below-limit, exactly-at-limit and over-limit run reports; confirm missing, invalid and stale reports
   and missing measurements fail. Prove machine selection against the approved limits; an unapproved machine reports timing and prompts
   for a baseline. For `TEST.growth.justified`, accept a new test with a descriptive behaviour name and reject a generic one with the
   rename-or-remove fix. For `TEST.duplicate-path`, accept distinct fingerprints and reject a duplicate, naming both tests.
   Run the coverage checker's `floor` command over a fixture at the floor and one below it, and its `ratchet` command over an added
   pragma, a lowered floor and an added exclusion setting, each with and without its exception; confirm CI's full run measures
   coverage and fails below the floor, and that the hook does not measure it.
4. Prove `GATE.enforced` in an isolated checkout: the hook is installed, a compliant change permits the commit and a violating one blocks it with the same
   status. For every rule, whether it judges added lines, paths or whole files, a staged violation blocks and an unstaged or untracked one leaves a
   clean staged commit unblocked.
   Commit through the hook from a linked worktree and confirm refs, branches and Git config are unchanged afterwards. Prove every `GATE.parity`
   and `GATE.self-check` contract field against the actual wiring. Never test by pushing to a protected branch.
5. Test the `GIT.required-checks` claim with `--live-host-query` (credentials that can read branch protection): the query runs live
   and names every required status. Handle a refusal per [host protection](host-protection.md).
6. Run `python3 <skill>/scripts/propose_tool_configs.py --repo <worktree> --out <candidate root>/final [--exclude <glob> ...]` and expect its `proposed`
   list empty (an entry under
   an evidenced excluded path is not a finding) and every `unproposed` entry to be a looser value the owner approved at Step 5 (a `decisions` entry naming
   it); fix any other entry; compare each kept config it cannot check ([tooling families](tooling-families.md)) with the catalogue rows, including pinned
   versions. Run focused checker tests, the hook, each CI job's entrypoint call and the validator. Run the validator's canaries once more in a
   fresh clone whose `PATH` holds only the system directories and the tools the repository's own setup installs. In an isolated canary environment, confirm
   that disabling or corrupting a checker, or deleting its `ref` from a point file, makes the validator fail. Skipped, unavailable or timed-out checks are
   not passes. Observe actual CI on the final approved commit when approved. Run the dependency audit through its enforcement points; when it blocks, follow
   [dependency audit](dependency-audit.md) "Responding to findings" and never write an exception the owner has not approved.
7. For a `changed` or `paths` scope, confirm with `python3 <skill>/scripts/list_scope.py` that each claim `[scope]` `claims` names gates
   exactly the approved scope and every other claim the whole repository. Run each narrowed claim's checks over every file through the
   check entrypoint and report its findings as open work, not as passes, counted in that control's unit `open_work`.
8. Confirm `git status` shows no candidate, report or temporary output in the target and that `.proofs/` is excluded. With the change committed, run
   `git -C <worktree> diff <base> HEAD -- . > <candidate root>/final.diff` (expect exit 0), with `<base>` the base ref, or the empty tree
   `4b825dc642cb6eb9a060e54bf8d69288fbee4904` when there is none, then `grep -nE '^\+.*(setup-repo-proofs|\.proofs/|<skill>)'
   <candidate root>/final.diff` with `<skill>` as its path (expect exit 1 and no lines): every shipped file runs from the repo alone.
   When the structure guidance skill was installed, run its rendering checks ([agent guidance](agent-guidance.md)).
   Rerun the validator after repairs; compare final paths with the approved dry-run matrix. Confirm superseded contracts were
   removed or record why nothing could be removed.
9. Run `python3 <skill>/scripts/run_state.py finish --repo <target>` (expect exit 0; on exit 1 resolve each `pending` decision or
   placeholder it prints). It prints `complete`, or `incomplete` with the `blocked` decisions split into `blocked_rules` (subject a
   catalogue rule ID) and `blocked_other` (a missing CI runner credential, for example), each unit not landed and each unit with `open_work`.
   Compare action 1's missing-rule list with `blocked_rules` less each rule a `proofs.toml` claim or exclusion covers: the two are equal.
   A covered blocked rule (`GATE.self-check`, which the validator's own claim covers, when the tier sets no host protection) is reported
   as a blocker unenforced by the tier, never as missing; a `blocked_other` decision is a blocker outside the rule list.
   Return the result format with rule IDs, scope, commands and results, change counts, documentation changes,
   the kept run state it prints and every `blocked` decision as a blocker, the two lists apart.

## Done when

- Every rule the approved tier enables is implemented, invoked and proven; the `--catalog` run fails only on action 1's blockers, and its
  missing-rule list equals the `blocked_rules` no claim or exclusion covers (action 9); covered ones and `blocked_other` are reported apart.
- The result states `complete` or `incomplete` with every reason.
- The validator passes with live host queries; hook, CI and validator points, parity, host protection and approved scope pass or have
  concrete blockers.
