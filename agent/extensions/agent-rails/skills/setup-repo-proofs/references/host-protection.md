# Host protection

1. Identify the protected default branch and current rules, including required
   statuses, their expected sources and who can bypass them.
2. Require the chosen clean-room CI job status. For a local container runner, require
   the status it posts for the tested PR head and select its publishing application
   as the expected source where supported. For GitHub Actions, use a unique, stable
   job name. Preserve other required checks.
3. Enable rebase merge and auto-merge where approved and supported. If branch
   rules require a fresh base, plan for updating the PR and testing its new revision
   before merging. Check any existing merge queue requirement against the chosen
   ready-time trigger and resolve incompatible event requirements in Step 2.
4. Query the live rules after applying them. Verify that a failing, pending or
   missing result blocks merge and that the successful required status belongs to
   the revision under review. Report branch protection as unverified when host
   permissions or an authorized test PR are unavailable.

See [GitHub's protected branch documentation](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches).
