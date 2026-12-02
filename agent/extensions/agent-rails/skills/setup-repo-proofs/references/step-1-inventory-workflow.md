# Inventory existing controls and measure baseline

1. Read target instructions and trace the existing commit hook, check entrypoint and
   CI jobs to the commands and native configs they use. Check tool pins, test runners,
   tier selectors, coverage settings, lockfiles and host protection. Record which
   controls run automatically, manually or only exist as documentation.
2. Use `python3 <skill>/scripts/inventory_controls.py --repo <root>` for an inventory.
   Pass `--offline` when host access is unavailable and `--exclude` for scoped exclusions.
   Use `find_rule_evidence.py` for candidate indexed evidence and `list_scope.py` to
   enumerate Git-owned paths. Inspect the invocations before calling any rule enforced.
3. Run existing native commands in check-only mode on the unfixed tree. Use an isolated
   copy when a command writes outputs or depends on a clean checkout. Keep timings
   comparable by recording revisions, machine or runner, tool versions and scope.
   Capture exit status, findings, collected counts, coverage, full T1 duration, and
   affected and full T2 durations where available. Record CI wall-clock time from the
   existing run or an isolated rehearsal, including pinned environment setup.
4. If proposing new configs, render them outside the checkout and dry-run in an isolated
   copy. Compare whole and changed scope findings. Record unavailable prerequisites and
   missing timing evidence without treating them as passing results.

Bring the baseline and candidate impact to [approval](step-2-approval-workflow.md).
