---
name: "git-tool"
description: "Use when taking Git actions, opening or landing PRs, or recovering a red default branch"
hide: true
disable-model-invocation: true
---

# Task

The repo config and the owner's grant govern publication. Agents merge qualified PRs by default.
The owner merges the bootstrap PR while a repository onboards. Default-branch pushes are always refused.

## Authority and safety

Read [authority and safety](references/authority-and-safety.md) before Git writes.
Where this skill is silent, use judgement: keep existing content, make no irreversible write,
ask the user once when the choice changes the outcome, and state the choice in the result.
Start with status, diff and log. Preserve unrelated work and secrets.
Ask before rewriting history you did not create, deleting someone else's branch, or pushing to another remote.

## Branch and integrate

Use one `agent/<slug>` branch and worktree per PR. Commit through the repo hook and write the PR body
using [PR description](references/pr-description.md). Open a draft when GitHub Actions is the runner.
Follow [branch and integrate](references/branch-and-integrate.md).

## Babysit, trigger CI once, then ship

Use [land a PR](references/land-pr.md) for the bounded local or headless landing loop.
With `landing.mode: "remote"`, submit the ready PR to the NUC with `pr-lander submit` or `/land`.
With `landing.mode: "local"` (the default), complete the steps below in the current session.

1. Babysit the open PR until GitHub reviews, local GPT-6.1 Sol review and enforced Jev judgments are clean.
   Fix findings and recheck the new head after each push.
2. With GitHub Actions, mark the final draft ready and watch with `gh pr checks <number> --watch`.
   With ci-gate, use `ci-gate submit OWNER/REPO SHA` if polling has yet to start a run, then
   `ci-gate wait OWNER/REPO SHA`. Confirm the declared context on that SHA.
3. Merge with the configured method and an exact head match, verify the merged state, and clean up the worktree
   and agent-created branch. Follow [merge and recover](references/merge-and-recover.md) for the full contract and recovery.
