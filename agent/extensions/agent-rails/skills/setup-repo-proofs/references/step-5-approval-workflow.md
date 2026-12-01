# Change approval

## Objective

Make the owner's scope, tier, path and ownership decisions the boundary before any target write beyond `.proofs/` and its exclude entry.

## Required actions

1. Present an action matrix, one row per control: action ID, rule IDs, current owner, proposed owner, audience, operation (`keep`,
   `merge`, `replace` or `add`), exact paths, dry-run change count, findings per scope by fix class, recommended landing state,
   verification, risk and the effect on a contributor's local commit (what it runs, what it needs installed, any tool it puts on `PATH`).
   `keep` leaves a control as it is; `merge` or `replace` is the `grow` change to that checker; `add` introduces a
   new repo control. An `agent-made` control the owner removed at Step 2 shows as operation `add`, its paths listing the removed
   control as a delete in the same change. No row introduces a second authority for a rule an existing or planned checker holds.
2. Explain every command and its discovered source (make target, hook entry, CI job, required status), each enforcement point and
   whether it blocks deterministically, owner-only paths (the dependency-audit exception file and any other path only the owner
   changes), each looser value a kept tool config holds ([tooling families](tooling-families.md)), each Step 4 regression with its route, scope exclusions,
   `proofs.toml` values and the consequence of every replacement or exception, including whether a
   current hook, CI workflow, config or developer document would be removed or changed. State the runtime every shipped control
   needs in each place it runs and why: a dependency Step 0 found, no native option, or the owner's approval with its reason.
3. For existing repositories, request an explicit operation for each conflicting practice, including a tier mechanism named
   for speed alone, each existing deferral ([test evidence](test-evidence.md)), each T3 job's trigger, and each instruction
   that asks for a record in human documentation (a ledger, changelog or decision log) when a source or practice is adopted.
   Check each test's proposed tier (T1, T2, a T3 tag or `deferred`) against [test evidence](test-evidence.md) "Tiers" before presenting it.
   For a greenfield repository, propose a minimal central runner and only the stack-relevant rules; use only the CI provider Step 0
   recorded.
4. Show the complete Step 2 mapping, the Step 4 views, the structure-only coverage result and every `pending` decision with its recommended default. A rule
   still blocked by a missing implementation or proof stays blocked; never offer a passing path by relabelling it. Show owner-only decisions still `pending`
   first, each with a concrete scenario and its recommendation: the scope, the tier, shipped-control runtimes, exceptions, not-applicable rules other than
   an `absent`-glob one, each control's `behaviour` and `refactor` fix classes and landing state, looser kept tool values, regression routes, the
   dependency audit's drafted exception entries, and risk acceptance. List decisions approved at Step 2 as approved,
   unless Step 4 changed their evidence, and the remaining pending decisions as one bundle of recommended defaults, one line each. Show the Step 6 units
   in order: the `GIT_*` fix when Step 1 flagged one; the skeleton (`proofs.toml`, the validator, the hook entry, the CI validator job); then one unit
   per control in build order, each with its config or checker, `grow` change, claim, canaries, fix classes and landing state; host protection last.
5. Offer two tiers:
   - `Minimal`: the least change that enforces every rule it enables: an installed hook and, where the repo has a CI provider, one
     CI job running the check entrypoint plus the validator job, `proofs.toml`, and fixes that clear every finding of the rules it
     enables in the chosen scope. Without host protection a CI status reports but does not block merges, and a hook alone can be
     bypassed; state that, and list the exact rule IDs Minimal leaves unenforced: `GIT.required-checks` (an approved exclusion
     instead on a host that refuses protection) plus the rules [host protection](host-protection.md) leaves
     unenforced for an unprotected branch or no CI point. This is a narrower rule set, not a relabel.
   - `Full`: every applicable rule and recommendation, including CI points with their statuses, the validator as its own CI job,
     host protection requiring every claim's status where supported ([host protection](host-protection.md)),
     and the structure guidance skill ([agent guidance](agent-guidance.md)).
     On a host that refuses protection, also list the rules it leaves unenforced in Full.
   In `adopt` mode both tiers include every `grow` change for the controls they enable; neither keeps a duplicate checker or widens
   allowlists so a duplicate passes.
6. Write each tier's candidate tree and its Step 6 units (ordered, each with its control, paths and landing state) to `state.json` `proposal` ([run
   state](run-state.md)) and run `run_state.py check`. A tier whose files differ (`proofs.toml` included) has its own candidate root, so each tier's
   settings are exact. Nothing else is written into the target before approval.
7. Ask the owner to choose a scope and tier and approve exact candidate paths,
   settings and merge/replace decisions, in one message with two questions (three when Step 4 drafted dependency-audit exception entries): the
   scope, with the Step 4 views as options and the recommended one first; and a question containing "verification setup" with options "Full with recommended
   defaults", "Minimal with recommended defaults" and "Revise". It says whether each tier includes the structure guidance skill and offers adding it to
   Minimal or dropping it from Full, naming the `SKILL.metadata` checker and canaries it adds when the repository has no other agent skills, and lists its
   [agent guidance](agent-guidance.md) notes. When both tiers hold the same paths and settings, say so and offer "Approve with recommended defaults" and
   "Revise" for that one draft. A tier answer approves the shown recommendation of every owner-only decision and every recommended default it does not
   override (an unanswered scope question takes the recommended scope), except an edit to a frozen path, which needs the owner's own words; record each as
   `approved` with the detail `<recommendation> (accepted by '<tier answer>')`. When Step 4 drafted dependency-audit exception entries, the same
   message asks the [dependency audit](dependency-audit.md) question about them. **STOP** until the owner replies; elapsed time is not approval.
8. Record approvals only as the owner stated them, in `state.json` `decisions`: the scope, budget limits, coverage floors, exclusions, exceptions (each with
   a reason and an `expires` date, recommended six months from approval), conditional-rule exclusions (`approved_by` in `proofs.toml` `[[not_applicable]]`),
   and the owner identity. A tier answer states the owner identity as the origin repository owner and approves the recommended `approved_by` values
   (`<identity>, <date>`). Record as a `blocked` decision whose `subject` is the rule ID
   (Step 7 checks against them) each rule ID the chosen tier leaves unenforced, each rule whose control is `blocked: not built`,
   and each rule of a `hold` control (with its finding count; for `TEST.coverage-floor`, the measured percentage).
   A coverage floor is never recommended below the catalogue's `minimum_floor_percent`. A repository measured below it keeps
   `TEST.coverage-floor` held; only when the owner asks for an interim floor instead does the result record a `TEST.coverage-floor`
   exception with `check = "minimum"`, the floor's file as its `path`, the measured percentage and the owner's reason, and the floor set
   to the measured percentage rounded down; never offer it as the default.
   An approved `changed` or `paths` scope lists the claims of its `land narrowed` controls in `proofs.toml` `[scope]` `claims`.
9. If the owner chooses a scope other than the recommended one, a narrower rule set, or adds or drops the structure guidance skill,
   recompute the candidate diff, findings, `proofs.toml` and proposal (re-rendering that skill per
   [agent guidance](agent-guidance.md)) while keeping the complete applicable rule set inside that scope, show the whole-repository
   total again, and ask again. A decision only about that skill's text re-renders it and shows its diff, with no new question.

## Done when

- The approved scope, tier, paths, settings, conflict decisions and rule deviations are explicit, and no decision is `pending`.
- Nothing outside the candidate root, `.proofs/` and its exclude entry has changed, and no blocker is represented as green.
