# Merge and recover

Read this runbook before merging a PR or recovering a red default branch in a governed repository.
While a repository onboards, the rails refuse `gh pr merge`: the owner merges its bootstrap PR.

Units target the default resolved in [branch-and-integrate](branch-and-integrate.md) and use rebase-merge,
never squash or merge commits, unless the config's `mergePolicies` entry for the base and head prefix names another
method; the merge rail enforces it.
Authority and approval boundaries remain in [authority-and-safety](authority-and-safety.md).

## Merge authority

- The orchestrating (main) agent owns each change from branch to merge: it checks exact-head CI, coordinates fixes
  and merges; independent units merge independently. The assigned writer waits for exact-head green CI before handing off.
- Granted in every governed repository, subject to its config's `autonomy.merge`: merge `agent/*` PRs
  once the merge contract holds on the exact head. This grant overrides recommend-before-acting for merging only.
- `autonomy.merge: ask` waits for the owner's `$approve autonomy:merge:<pr number>` line; it never permits skipping CI.

## Merge one pull request

1. Main re-reads the repo's config; a missing or invalid config fails closed.
2. Confirm the actual PR target, the current exact head and, with `ci.enabled`, required CI green on it under the
   table below. Unless `gates.structureReview` is false or a merge policy matches the PR's base and
   head prefix, load `agent/extensions/agent-rails/lib/rails_kernel.py` with `%load` in the Python
   eval kernel and call `await structure_review(repo, parent, head, target_ref=target)`. Use the
   worktree path for `repo`, the fetched target ref for `target`, and its merge-base with `head`
   for `parent`. Run the review in the same omp session that will merge.
3. Inspect `mergeStateStatus` and protection's up-to-date requirement. Rebase only for conflicts (`DIRTY`),
   or `BEHIND` when protection requires up-to-date. The assigned writer fetches the target, rebases,
   then pushes self-created `agent/*` history with `git push --force-with-lease`.
   Rewriting other history requires owner approval. A rebased head needs exact-head CI and any required structure review again.
4. Merge with `gh pr merge <number> --rebase --match-head-commit <head-sha>`, or the method the config's
   `mergePolicies` entry for the PR's base and head names; add `--auto` when required protection supports it. Rails
   refuse `--admin` and any other method.
5. After every attempt, including errors or auto-merge requests, run `gh pr view <number> --json state,mergeCommit`.
   Require `MERGED` and a non-null merge commit before reporting success. An open/queued PR is not merged; inspect state
   before retrying uncertain errors.
6. Report the merged PR/SHA. Remove the merged PR's worktree with `git worktree remove <absolute path>` and delete its
   agent-created branch; never delete a branch the agent did not create.

## CI waits, errors and fallbacks

With `ci.enabled`, the writer submits and waits for PR-head CI. Every dispatch, status and log refers to an exact SHA;
a run for an old head cannot approve a new one. The required context decides. Missing protection or a protection API
error never waives an existing gate. With `ci.enabled: false` a merge needs no CI status.

| Observed state on the PR head | Action |
| --- | --- |
| Success, required statuses published for exact SHA | Proceed |
| Pending / in progress | Writer waits |
| Wait timeout | Repeat the same wait once; then stop/escalate |
| Infrastructure error, unreachable service or publication error | Resubmit once and wait; then stop/escalate |
| CI provider unavailable (jobs never started: zero steps with a billing/quota/account annotation) | Follow the provider-unavailable rule below |
| Genuine failed/cancelled CI | Return logs to the assigned writer for repair |
| Missing / unknown required state | Stop and resolve/escalate |

Provider unavailable: read annotations once (e.g. `gh api repos/{owner}/{repo}/check-runs/<id>/annotations`); never rerun jobs as a probe.
Escalate once to the owner, keep PRs open and stop opening further dependent PRs.
Use a fallback only when the repository documents one (see [Fallback and no-CI boundary](#fallback-and-no-ci-boundary)).

Infrastructure failures are not failed CI assertion evidence. Never waive a required gate.

### Declared CI contract

The config's `ci` policy declares
`requiredContext` (the commit-status context or check-run name that must be `success`
on the exact head, whoever posts it) and `runner` (a role name). The machine config `ci-runners.json` in the omp base
directory maps each role to its submit, wait, status and logs commands; `scripts/device_rollout.py` writes it per device.
Drive CI through `scripts/ci_runner.py` in the omp base directory with the gate's runner role, the repository and the exact 40-hex SHA:

```sh
python3 <omp base>/scripts/ci_runner.py submit <runner> OWNER/REPO SHA
python3 <omp base>/scripts/ci_runner.py wait <runner> OWNER/REPO SHA --context <requiredContext> [--timeout S]
python3 <omp base>/scripts/ci_runner.py status <runner> OWNER/REPO SHA --context <requiredContext>
python3 <omp base>/scripts/ci_runner.py logs <runner> OWNER/REPO SHA [--tail N]
```

Wait defaults to the role's configured `timeout`; `--timeout` overrides it.
A role whose runner starts on push reports that submit is not needed. A role without its own wait/status commands uses
the built-in GitHub poller over the exact SHA's commit statuses and check runs; wait exits 0 on success, 124 on timeout
and non-zero on failure. A missing role means the device's machine config is not set up: run `scripts/device_rollout.py`;
that is a setup gap, never a CI waiver. Exit codes alone can be ambiguous: inspect status and logs before choosing the table action.
Require successful publication of the required context on GitHub for the exact head, not just a local successful result.

Only the declared context decides: a red or pending optional check (a third-party app, a docs preview, a non-required
workflow) never blocks.

### Fallback and no-CI boundary

A repository-specific documented fallback is autonomous merge authority only if its exact `run.headSha` is validated
and it publishes every required status. Otherwise stop/escalate the incident for owner decision; generic Actions success
alone is insufficient. A repository documents its own fallback.

A repository whose config enables `ci` has no no-CI exception: a missing required context is resolved or escalated,
never replaced by a local run.

## Recover a red default branch

1. Stop opening dependent PRs. Preserve failed CI logs and identify the responsible PR/landed range.
2. Delegate a revert to an implementation task on a fresh `agent/revert-<slug>` branch from the fetched current target.
   Revert the landed range; never reset or rewrite default. Unsafe attribution or dependent changes require owner
   escalation with evidence.
3. The revert is an ordinary PR under the same merge contract. `autonomy.merge: ask` still applies.
4. Implement the durable fix as a separate PR with regression coverage. Owner authority never permits unrelated
   changes or check bypasses.
