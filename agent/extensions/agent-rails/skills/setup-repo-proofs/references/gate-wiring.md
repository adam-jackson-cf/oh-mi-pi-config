# Gate wiring

## Option A clean-room CI

Use one check-only repository entrypoint. A failed command fails its tier. Keep
shared selectors, pins and audit configuration in their native homes.

| Tier | Trigger | Checks |
| --- | --- | --- |
| `--tier commit` | Installed Git commit hook | Static checks (lint, formatting, types, structure and naming), dependency audit, full T1 within its local wall-clock budget, affected T2 |
| `--tier ci` | Once when a PR head is ready | Full T1, full T2, enforced coverage floor, dependency audit |

Use change impact from the staged diff for T2, including transitive consumers and
changed test infrastructure. Run full T2 if impact cannot be determined. Ensure
commit checks read staged content only: refuse unstaged edits to tracked paths,
check an exported index snapshot, or use a hook manager that stashes unstaged
work, and verify with a partially staged change. Preserve existing required static
checks in CI where they already run. T3 runs only post-merge, on a schedule or on
release tags, outside required PR statuses.

## Clean checkout and trigger

- **Local container runner.** Pin the image and tools in
  `.devcontainer/devcontainer.json` or the image definition it points to. On PR
  readiness, submit the exact head to the runner (for example `ci-gate`) and publish
  its result to that revision. Use a fresh checkout and isolated writable state.
- **GitHub Actions.** Open the PR as draft. Configure `.github/workflows/ci.yml` with
  `pull_request: {types: [ready_for_review, synchronize, reopened]}` and
  `if: github.event.pull_request.draft == false` on the job (or run on
  `ready_for_review` and return to draft during iteration). Use a pinned job
  environment and action revisions. Keep the default PR merge checkout for native
  check-run status so the required check attests to the exact revision GitHub
  evaluates, or explicitly publish a commit status on the tested head SHA and
  require that status in branch protection. When `changed` rollout or diff-scoped
  checks run in CI, fetch full history (`fetch-depth: 0`) or fetch the approved
  base ref with enough ancestry to resolve the merge-base. Keep the required job
  unconditional for matching ready events so a skipped check cannot stand in for
  execution. Use locked dependency installation on either host.
- Keep the PR in draft during iteration. After a head change on a ready PR,
  synchronize runs or explicitly resubmit the new head on the local runner.
  A failed run may be retried for infrastructure recovery. An earlier revision's
  success cannot satisfy the new revision. Keep the required job name stable.

## Wall-clock budgets

Measure full T1 locally (default maximum two minutes unless the owner approves a
measured local limit). Measure clean-room CI from runner execution start (after
slot/queue wait ends) through environment setup, tests, coverage and audit,
excluding queue time. Where a host runner wraps the container (such as a local
container runner), record host-level phase timings so container startup and
bootstrap are visible alongside test execution. Report elapsed wall time and the
owner-approved maximum even when a check fails. A five-minute CI target is the
starting point. Exceeding the agreed budget fails the gate. Use a separate
positive timeout to stop hangs.
