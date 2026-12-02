# Merge and recover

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

- GitHub Actions. Run `gh pr ready <number>` to trigger `ready_for_review` for a draft PR. Pushing a fix to a ready PR emits
  `synchronize` and runs Actions on the new SHA. During multi-commit repairs, use `gh pr ready <number> --undo` to return to draft,
  then run `gh pr ready <number>` when the new head is qualified.
- ci-gate. The NUC daemon polls enrolled PRs. Submit the qualified head if it has no run.
- Reuse any existing run. Confirm the configured context is successful on the qualified head.

With CI disabled, proceed once babysitting is clean and the PR is ready.

### Declared CI contract

The repository config names `ci.runner` and `ci.requiredContext`. For `ci-gate`, use the standalone client on PATH
with the pushed 40-character SHA. The daemon publishes the commit status asynchronously. Check that GitHub shows
the configured context as `SUCCESS` on the exact head before merging.

```sh
ci-gate submit OWNER/REPO SHA
ci-gate wait OWNER/REPO SHA
ci-gate status OWNER/REPO SHA
ci-gate logs OWNER/REPO SHA
```

For `github-actions`, watch with `gh pr checks <number> --watch`. Use
`gh pr view <number> --json headRefOid,statusCheckRollup` to confirm the head and the required context.

- Pending or in progress. Keep watching the existing run.
- Wait timeout, publication error or unreachable runner. Inspect the same run's status and logs, then escalate the infrastructure failure.
- A red check. Read its logs, repair the change, and babysit the new head. For Actions, use the ready or draft flow above.
- A provider that never started jobs. Read the check annotations and escalate with that evidence.
- An existing repository-documented fallback must publish the required context as `SUCCESS` for the exact head.

## Ship

1. Confirm the open PR still points to the qualified head. If it changed, restart babysitting.
2. Run the merge by itself. After the attempt, read `gh pr view <number> --json state,mergeCommit` and confirm `MERGED` and a merge commit.
3. Run any configured after-merge command. Remove the merged worktree and delete the branch the agent created.

## Recover a red default branch

1. Pause dependent PRs. Preserve CI logs and identify the landed range.
2. Revert the range on a fresh `agent/revert-<slug>` branch from the fetched current target. Escalate uncertain attribution or unsafe reverts.
3. Ship the revert through the same qualifiers. Provide the durable fix in a separate PR with regression coverage.
