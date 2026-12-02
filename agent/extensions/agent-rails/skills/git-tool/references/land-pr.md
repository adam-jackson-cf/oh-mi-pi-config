# Land a PR

Use [merge and recover](merge-and-recover.md) for the configured merge method, review and CI
requirements. Read [authority and safety](authority-and-safety.md) before Git writes.
Apply the repository's agent-rails policy and any landing limits supplied with the job.

The owner sets `landing.mode` in `/agentrails merging`. In `"local"` mode (the default), the
foreground session lands the PR. In `"remote"` mode, prepare the PR and submit it with
`pr-lander submit` or `/land` from its checkout. A returned job in `queued`, `running`, or
`merged` state satisfies the foreground landing obligations for that head. If you push a
new head afterward, submit it again with `pr-lander submit --force` when replacing an
existing job. The worker always lands locally.

Remote landing requires a valid, owner-approved `.agentrails/config.json` provisioned on
the NUC at `~/.config/pr-lander/agentrails/<owner>__<repo>.json`. If the repository requires
agent-rails and the worker finds it inactive or without a valid configuration, the worker
must stop and report `blocked` before attempting any Git writes.

For a local landing without a supplied `max_rounds`, use three rounds.

1. If agent-rails asks you to review a revision, review it and call
   `agentrails({acknowledge: true})` before proceeding.
2. Inspect the PR state, base, head, review decision, active review threads and required checks.
   If already merged, verify the merge commit and report the result. If closed without a merge, report `blocked`.
3. When a rebase is required, fetch `origin/<base>` and rebase the PR branch onto it.
   Abort the rebase and report `blocked` on non-trivial conflicts or design ambiguity.
   Push rewritten history only with the authority described in [merge and recover](merge-and-recover.md).
4. Follow the [CI procedure](merge-and-recover.md#ci-waits-errors-and-fallbacks) for the configured
   runner (`ci-gate` or GitHub Actions) and the current 40-hex head. Reuse an existing run, trigger
   an absent run when appropriate, and confirm the required checks on that exact head. Resolve
   actionable review, CI and rail findings with commits through the live hooks.
   Never use `--no-verify` or `--admin`.
   Reinspect the PR after a head change. Count each qualification and repair pass as one round,
   stop after `max_rounds`, and report `blocked` if requirements remain unmet.
5. Once the exact head qualifies, run the configured merge method by itself.
   Let agent-rails enforce merge policy, reviews, judged rails and exact-head CI.

   ```sh
   gh pr merge <pr> --<method> --delete-branch --match-head-commit <exact-40-hex-sha>
   ```

   Verify the merged state and merge commit and follow the configured post-merge steps.
   If the head changes before the merge, requalify it within the remaining rounds.
6. In headless mode, finish with a single unformatted line in the following format. Use the
   actual number of rounds, `blocked` for unmet requirements or required human input, and
   `failed` for an execution failure that cannot be recovered within the job.

   ```text
   PR_LANDER_RESULT: {"outcome":"merged","summary":"PR merged and verified","blocker":null,"rounds":1}
   ```
