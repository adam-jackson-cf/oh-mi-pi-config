# Branch and integrate

One unit = one `agent/<slug>` branch = one PR. Units target the resolved default unless the config's
`mergePolicies` name another base and method for the head prefix.
Authority and safety belong to [authority-and-safety](authority-and-safety.md).

## Main prepares the unit

1. Inspect status, diff, recent history and remotes; preserve unrelated work and secrets.
2. Identify the existing primary remote and its host. Not GitHub: stop before pushing and ask the owner.
   No remote: report the missing prerequisite; never invent one.
3. Resolve the default once with `gh repo view --json defaultBranchRef -q .defaultBranchRef.name`,
   or the primary remote's symbolic HEAD (for origin, `git symbolic-ref refs/remotes/origin/HEAD`).
   Record `<remote>` and `<default>`; never assume `main`. Use this resolution for comparisons, PR targets and recovery.
4. Read the repo's config. A missing or invalid config fails closed:
   the rails refuse commits until the owner runs `/agentrails onboard`.
5. Fetch the primary remote before creating the dedicated worktree/branch from `<remote>/<default>` (not stale local default).
   Create it at `<worktree.base>/<repo>/<slug>` (`~/worktrees/<repo>/<slug>`), where `<repo>` is the
   `origin` remote's repo name in lowercase and `<slug>` is the branch slug from `agent/<slug>`; rails refuse any other `git worktree add` target.
   Supply each task the absolute worktree and assigned file paths. Keep one writer per branch.
6. A nested Git repository change is its own named repository/unit, assigned writer, branch, PR and verification.
   Land that PR first; the parent pin-update PR depends on it and records its repository and PR URL in the description.
   Never silently omit nested changes.

## Assigned writer publishes

The assigned writer performs these steps:

1. Review the final diff and stage only intended files. Create new logical commits via `git commit`.
   Run the configured harness commit checks when applicable.
   Never disable the repo's own hooks with flags, configuration or hook-skip environment variables.
   Use the [commit vocabulary and safety rules](authority-and-safety.md#git-safety).
   CI uses `commands.ci` when declared; do not add pre-push or handoff suite runs.
2. Push the branch to the resolved GitHub primary remote, adding upstream tracking when needed.
   No routine rebase is needed; [merge-and-recover](merge-and-recover.md) owns rebase conditions.
3. Read [PR description](pr-description.md) and write the complete body. Use existing reported evidence only;
   unavailable comparable measurements are `baseline unavailable`.
4. Open the PR with `gh pr create`, a concise title, the prepared body, the resolved base and the agent branch.
   Use `--draft` when `ci.runner` is `github-actions` so a ready-only workflow waits for the qualified head.
5. Babysit the open PR. Address active review threads, changes requested, local Sol findings and enforced Jev findings.
   Push repairs, then qualify the resulting head. The PR description should carry enough concrete verification for Jev before CI.
6. Once babysitting is clean, share the PR URL and exact qualified head with main. Main continues through
   [CI and shipping](merge-and-recover.md#ci-waits-errors-and-fallbacks), using any already-started run for that head.
