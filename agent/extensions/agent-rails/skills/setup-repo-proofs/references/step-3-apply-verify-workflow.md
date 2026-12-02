# Wire controls and verify end-to-end

1. Land approved native configs and tool pins. Keep each setting in one place. Use the
   existing check entrypoint or add a small dispatcher for the two tiers. Apply only
   approved findings fixes and preserve pre-existing changes.
2. Install the hook and document how new clones install it. Run `--tier commit` on
   the staged change and exercise the real hook through a test commit in an isolated
   Git checkout. Verify the exit status, selectors and measured local T1 time.
3. Wire the approved CI host. For a local container runner, configure
   `.devcontainer/devcontainer.json` and the runner's ready-time submission and status
   reporting. For GitHub Actions, configure the Draft-to-Ready
   `.github/workflows/ci.yml` job. Exercise the chosen host on an authorized test PR
   or intended PR, with a pinned clean checkout and the real `--tier ci` entrypoint.
   Capture tested revision, counts, coverage, audit and elapsed time against budget.
4. Apply the approved branch settings and query the host to verify the required
   status and source. Optionally render the code structure skill and verify its links.
5. Report the commands, revisions, exit statuses and any unexercised points. Mark
   the setup incomplete if either tier fails or the required status cannot be verified.
