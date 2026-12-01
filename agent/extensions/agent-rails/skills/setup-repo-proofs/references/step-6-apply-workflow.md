# Approved application

## Objective

Land the approved skeleton and units, each with only its approved fixes, keeping unrelated target work intact and leaving one authority per rule.

## Required actions

1. Recheck target Git status and the approved base ref. Use an isolated worktree or equivalent reversible checkout when unrelated
   work or overlapping edits exist. Re-run the Python validator (`proof/validator.py`) with `--structure-only` from the current skill on the approved
   candidate; when the skill changed since Step 5 and the candidate no longer passes, fix it and show the owner the difference.
   Commit each change linearly (rebase, never a merge commit) through the hook the target has installed at that point, never with
   hooks disabled ([design principles](design-principles.md), principle 4); the skeleton installs the candidate hook and is committed
   through it. When Step 1 flagged a hook that
   leaks `GIT_*` variables, the first change fixes it, proven from a linked worktree with refs, branches and Git config unchanged. Bring new
   default-branch work in before each unit lands and rerun its checks; when the default branch already holds an earlier run's units,
   rebase onto it and land only what differs. A decision found during apply (an edit to an excluded
   or frozen path, a fix outside an approved `behaviour` class) goes to the owner in the Step 5 format with the question "Approve
   this edit, or drop it?"; **STOP** until the owner replies; "drop" removes the edit from that unit and counts its finding in
   the unit's `open_work`; a whole-repository rule's finding keeps its unit held.
2. Apply only approved paths from `state.json` `proposal` for the chosen tier. Merge surgically, or replace only by the
   owner's decision. Remove approved superseded runner and hook policies instead of retaining duplicate authorities; where nothing can
   be removed, record why the added contract has no predecessor. Never remove an owning checker in favour of a duplicate.
3. Land the Step 5 units in order, each through the hook with green checks and tests for every added rule:
   - the `GIT_*` fix, when Step 1 flagged one;
   - the skeleton: `proofs.toml` with `[hooks]`, `[scope]` and the validator's own claim, the shipped validator, the hook entry and the CI
     validator job; `[scope]` stays `whole` until the first `land narrowed` unit sets the approved mode, and each such unit adds its claim
     to `claims`;
   - one unit per control: its config or checker, its `grow` change, its claim and canaries, and the fixes for the approved gated files.
     Prepare those fixes now in the clone, only in the approved classes and without weakening protection, then re-measure. A fix that would
     edit a frozen record (Step 0) or a path it pins is never the recommendation: prepare one that leaves that path unchanged (keep the called
     signature and handle the error inside the callee), and offer the edit only as an option the owner names in their own words. Never
     rewrite ADRs. Removing existing comments runs the tests after removal and fixes the code a comment kept a linter quiet for.
   - host protection, last (action 8).
   A unit lands without a further question only when its re-measure shows zero findings in its gated files, no regression against the
   Step 1 baseline and no edit outside the approved paths and classes; otherwise ask the action 1 question. A `hold` unit does not land.
   Units that share a file land in order, each rebased on the one before. A target with a hosting remote lands each unit as its own PR,
   else as its own local commit. Track each unit in `state.json` `units` ([run state](run-state.md)).
4. Pin tools and install only approved dependencies through the target's package manager; the manifest and lock-file changes that
   installation produces are part of the approved install. Put each value at its native home
   ([design principles](design-principles.md), principle 3); no enforcement value lives in `.proofs/` or outside the repo.
5. Save the approved `proofs.toml` at the repo root in the skeleton; each unit adds its claim. Write approval fields only as the owner stated them.
6. Wire the hook, CI, validator and later-job points the chosen tier includes per [gate wiring](gate-wiring.md).
   When a tier's selector or command changes, update every instruction file and installed agent skill that states the old
   one in the same change, as an approved Step 5 path. List each installed agent-skill line that states a rule a new claim now
   enforces in the result as a follow-up to refresh that skill.
   The Full tier wires a hook, and a CI point where Step 0 recorded a CI provider, even in a documentation-only repository.
7. Ship the validator in the checks home's `proof` responsibility (Python `gate/proof/validator.py`, Go `gate/proof/validator/`,
   a TypeScript port `gate/proof/validator.ts`) unless Step 5 approved another path; every reference uses it.
   Never ship the catalogue or anything from `.proofs/`. The repo's own formatter may reformat it; after
   formatting, run `python3 <skill>/scripts/check_validator_conformance.py -- <shipped validator command>` (expect exit 0;
   [validator contract](validator-contract.md)). Include budget, growth and duplicate checks in the appropriate runner tiers.
8. In the host-protection unit, once every claim's CI status exists, configure approved protection on the resolved default branch
   to require every claim's CI status;
   enable auto-merge and rebase-merge where the host supports them. Record the read-back query as the `host` claim and run it live.
   Handle a refusal per [host protection](host-protection.md). Never change protection to make a canary pass.
9. Install positive and negative canaries and checker tests near their owner, in the language pack's form
    ([structure and naming](structure-and-naming.md) "Verification code"), fixtures beside them, as ordinary repo code. Edit contributor and
    application-user documentation only at the Step 5 approved paths, separately; write the structure guidance skill, its pointer
    and its link only when the chosen tier includes it ([agent guidance](agent-guidance.md)); ledgers, changelogs and decision logs
    change only where the owner approved that entry. No written file names a path outside the repository. Inspect the
    change for out-of-scope edits, secrets and generated output before publication, and follow the existing Git and PR
    authorization; do not infer merge permission from this skill.

## Done when

- Changes match the approved matrix and tier, preserve unrelated work and remove superseded authorities.
- The skeleton and every approved unit have landed, or each held unit and unbuilt control is a named blocker.
