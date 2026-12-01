# Measure and plan

## Objective

Show the full cost of enforcing every applicable rule, per control and per rollout scope, on the unfixed target, and plan the landing
before changing the target.

## Required actions

1. Render every candidate file under the temporary candidate root and compare it with its target counterpart using Git diff or
   equivalent exact file comparison. Count creates, edits, deletes, added/deleted lines and files with unresolved merge conflicts.
2. List each scope's files with `python3 <skill>/scripts/list_scope.py --repo <temporary clone> <mode> [--exclude <glob> ...]`
   (expect exit 0; exit 2 means a bad repo, ref or path):
   - `whole` for the whole repository minus evidenced exclusions;
   - `changed --base <ref>` for new and changed code relative to the recorded base ref (`--new-paths` for naming and structure rules,
     which judge only added and renamed paths); the clone lacks the target's uncommitted work, so also list `changed` on the
     target (read-only) and report its extra paths;
   - `paths <path> ...` for the paths the request or the owner named; with none named, report that this view awaits paths at Step 5.
3. Run every built control in check-only mode against the unfixed clone, or with caches redirected outside the target, reusing the
   Step 2 design counts for tools whose configs have not changed since. Count findings by rule ID, control and path, then partition
   them by scope using the action 2 lists. Report candidate artefacts (findings on candidate-only paths or caused by a vocabulary
   change in the candidate config) apart from findings in the target's code. `keep` controls run through the repo's own check
   entrypoint; report that command's result with them. Run the candidate structure, naming and placement checks over the candidate
   added and renamed paths and report their findings separately. Mark an estimate `unknown` where safe execution or a candidate
   checker is unavailable, never zero.
4. Class each finding's fix, sized per control and scope (files, lines, findings):
   - `mechanical`: formatting, import order, a rename, an added type;
   - `behaviour`: an error that was ignored is now returned, a changed signature, message or exported symbol, a deletion, an edit to
     an excluded or frozen path;
   - `refactor`: a restructure to meet a limit (complexity, size, fan-out) beyond a local edit.
   Removing existing comments (a `CODE.no-comments` scope wider than added lines) is one `behaviour` class: list the comments holding
   rationale, each with a recommended destination (its package's README section, or deletion). Flag every fix that edits an excluded
   or frozen path or a path a frozen record pins.
5. Trial the fixes no scope can narrow (the dependency audit's upgrades) in the clone, then rerun the Step 1 baseline commands.
   Record each regression (a check or test that passed in the baseline and now fails) with the fix that caused it, and route it per
   [dependency audit](dependency-audit.md) "Responding to findings".
6. Produce the views from the same complete rule mapping: whole repository, new/changed code, and selected paths. The whole-repository
   view is always shown, and no view uses a file of waived findings ([design principles](design-principles.md), principle 5).
   Recommend a scope from these views and say why, and recommend each control's landing state:
   - `land`: its gated files reach zero findings with the fix classes recommended for approval;
   - `land narrowed`: the rule runs at full strictness on the gated files of a `changed` or `paths` scope (its claim is listed in
     `[scope]` `claims`), the whole-repository run stays red, and its `refactor` or `behaviour` fixes are follow-on work;
   - `hold`: built and proven, landing once its fixes are ready; meanwhile its rules are `blocked`.
   A rule whose contract states its own whole-repository scope (the dependency audit) is `land` or `hold`, never narrowed.
   One unit's fixes can change another's narrowed scope (shfmt reformatting every script puts every script in ShellCheck's
   `changed` set): in landing order, apply the fixes each earlier unit lands with on a scratch branch of the clone (every planned
   fix class, a `behaviour` or `refactor` fix drafted there as planned; none for a `hold` unit, and not a `land narrowed` unit's
   follow-on fixes), rerun the action 2 `changed` lists and each later control's narrowed run there, and set its landing state from
   that rerun. A fix to be landed that cannot be drafted makes each later control whose gated files it would add, rename or edit
   `unknown` in its estimate and `hold` in its landing state. Report each such interaction with the units, paths and finding counts it changed.
   When the recommended scope differs from the Step 0 draft, update the `scope` decision before Step 5.
7. Rerun the Step 3 structure-only validator command (exit 0 prints `proofs STRUCTURE_ONLY`; exit 1 lists every
   missing rule, unbound claim and malformed entry). Report its output as planning evidence, never as proof.
8. Make `TEST.budget.t1-time`'s `baseline_runs_min` idle measure runs of the hook's T1 tests on the owner's machine and recommend the
   slowest run's T1 wall clock plus 20%, rounded up to a whole second, as that machine's limit; with no idle run possible the rule stays
   `blocked` and the result names the measure command.
   Measure the coverage baseline for `TEST.coverage-floor` ([test evidence](test-evidence.md) "Coverage"): run CI's full T1 and T2 tests
   with the coverage tool on the unfixed clone, over owned files only, and record the whole-repository percentage in the contract's metric,
   the files under the catalogue's `minimum_floor_percent` sorted by uncovered lines, and each existing pragma and exclusion setting. At or
   above the minimum, recommend `land` with the floor at the minimum. Below it, recommend `hold`: the checker and its canaries are
   built and proven, the rule stays `blocked` with the measured percentage as its finding, and the work to reach the minimum (the
   uncovered lines per file) is reported with the other fix work. Tests that cannot run make the measurement `unknown`, never zero.
   In a linked worktree of the temporary clone, add an untracked file that violates a rule, then commit one change the candidate gate
   accepts through the candidate hook from that worktree: the commit succeeds, and the clone's refs, branches and Git config are unchanged afterwards.
   Run the candidate hook and CI jobs' entrypoint calls with the owner's own `PATH` as well as the candidate environment, and report
   each tool that resolves in only one of them. Estimate setup dependencies and added local/CI runtime from measured commands when
   possible. Label measured values separately from estimates and state cache and platform assumptions.
9. For each view, report missing implementations, failing canaries, unresolved existing-rule conflicts and the work needed to reach
   zero findings. Include the full-plan total even when a narrower rollout or rule set is recommended.
10. Keep candidate files, the draft `proofs.toml` and command output in the candidate root, and write the views, fix classes,
    regressions, landing states and costs to `state.json` `dry_run`, then run `run_state.py check`.
    Do not run fix mode, apply fixes to target code or stage files beyond the action 5 trial and the action 6 replay, both in the clone.

## Done when

- Whole-repository and scoped findings by control and fix class, file and line counts, regressions, costs, confidence and unknowns are visible.
- The owner can compare full adoption with a new/changed-code or selected-path rollout, and Minimal with Full, without hidden rule omissions.
