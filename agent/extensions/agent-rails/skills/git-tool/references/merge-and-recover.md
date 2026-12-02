# Merge and recover

Use this runbook for governed repositories. The owner merges the bootstrap PR while onboarding.
[Branch and integrate](branch-and-integrate.md) resolves the base and [authority and safety](authority-and-safety.md) governs Git writes.

## Babysit the open PR

1. Read the PR's state, base and head. Open GitHub Actions PRs as drafts while iterating.
   The default merge method is rebase. A matching `mergePolicies` entry selects the method for its base and head prefix.
2. Resolve review threads that are active and obtain a fresh review when the decision is `CHANGES_REQUESTED`.
3. Address automatic local GPT-6.1 Sol findings when `gates.localReview` is enabled. Push the fix to produce a new head.
4. Clear enforced Jev PR judgments for completion evidence, duplication, library reimplementation and structure/naming.
   Supply actual verification in the PR description before running CI. Shadow judgments are review records.
5. Check `mergeStateStatus` and the base protection. Rebase for conflicts, or when protection requires the branch up to date.
   Use `--force-with-lease` only for history the agent owns and has authority to rewrite. Start babysitting again for any new head.

## CI waits, errors and fallbacks

After babysitting clears, record the 40-hex final head. With CI enabled, wait for the configured `requiredContext` on that SHA.

| Runner | Trigger once for the qualified head | Wait for the existing run |
| --- | --- | --- |
| GitHub Actions | `gh pr ready <number>` for the draft | `gh pr checks <number> --required --watch`, then verify the configured context and SHA |
| ci-gate | `ci_runner.py submit ci-gate OWNER/REPO SHA` | `ci_runner.py wait ci-gate OWNER/REPO SHA --context CONTEXT` |

GitHub Actions workflows using this contract run on `ready_for_review` for drafts and ignore draft iterations.
If the PR was already ready and a run exists for the same head, watch that run.
With CI disabled, proceed once babysitting is clean and the PR is ready.

### Declared CI contract

The repository config names `ci.runner` and `ci.requiredContext`. The machine's `ci-runners.json` in the omp base
directory maps runner roles to commands. `scripts/device_rollout.py` installs that mapping per device.
For ci-gate, use the omp base directory and the repository's exact final head.

```sh
python3 <omp base>/scripts/ci_runner.py submit ci-gate OWNER/REPO SHA
python3 <omp base>/scripts/ci_runner.py wait ci-gate OWNER/REPO SHA --context CONTEXT
python3 <omp base>/scripts/ci_runner.py status ci-gate OWNER/REPO SHA --context CONTEXT
python3 <omp base>/scripts/ci_runner.py logs ci-gate OWNER/REPO SHA
```

- Pending or in progress. Keep watching the existing run.
- Wait timeout, publication error or unreachable runner. Inspect the same run's status and logs, then escalate the infrastructure failure.
- A red check. Read its logs, repair the change, and babysit the new head before triggering its first run.
- A provider that never started jobs. Read the check annotations and escalate with that evidence.
- An existing repository-documented fallback must publish the required context as `SUCCESS` for the exact head.

## Ship

1. Verify the qualifiers in order. Use an explicit configured merge method and an exact head match. Confirm the PR is open and
   its current head and review hygiene are clean. Require local review and enforced judgments to clear, then verify required CI.
2. Merge autonomously if `autonomy.merge` is `allowed`. If it is `ask`, wait for the owner's `$approve autonomy:merge:<number>` line.
3. Run the merge by itself.

   ```sh
   gh pr merge <number> --rebase --match-head-commit <head-sha>
   ```

   Use `--merge` for a matching merge-commit policy. The rails refuse `--admin`.
4. After the attempt, read `gh pr view <number> --json state,mergeCommit`. Confirm `MERGED` and a merge commit before reporting shipment.
5. Run any configured after-merge command. Remove the merged worktree and delete the branch the agent created.

## Recover a red default branch

1. Pause dependent PRs. Preserve CI logs and identify the landed range.
2. Revert the range on a fresh `agent/revert-<slug>` branch from the fetched current target. Escalate uncertain attribution or unsafe reverts.
3. Ship the revert through the same qualifiers. Provide the durable fix in a separate PR with regression coverage.
