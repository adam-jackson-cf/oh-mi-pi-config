# Tiers

Map the repository's native runner selectors and commands to these design tiers.

| Tier | Design | When it runs |
| --- | --- | --- |
| T1 (untagged) | Isolated, in-process outcome and property cases with in-memory state | Full suite locally, at commit, and in clean-room CI |
| T2 (`boundary`) | Offline process, build, transport, seam or journey | Affected tests at commit, full suite in clean-room CI |
| T3 (`live`, `exploratory`, `mutation`, `load`) | Live dependencies, exploration, mutation or load | Post-merge, scheduled or release-tag only, never merge-blocking |

Select affected T2 from the staged change and transitive consumers. Run full T2
when impact is unclear. At PR readiness, the chosen local container runner or
GitHub Actions runs one clean, pinned CI job per ready revision. The job runs full
T1 and T2, enforces the coverage floor and runs the dependency audit.

## Budgets and deferrals

- Use a strict local full-T1 wall-clock budget of at most two minutes by default,
  or an owner-approved measured local budget. Record any enforced per-test limit.
  Without one, more than 100 ms in a T1 test is a cue to profile its setup and work.
- Record the separate owner-approved CI wall-clock budget, with a default target
  of at most five minutes. CI measures and reports elapsed time from job start
  through pinned environment setup and all checks, excluding queue time, and fails
  over the agreed limit. A job, invocation or per-test hang timeout is separate.
- Read enforced limits first and documented limits second. Where neither exists,
  show defaults as proposed guidance and report missing enforcement as a mechanism
  gap. Fix the cost of slow tests without changing their design tier.
- An owner-approved deferral keeps the test's design tier. Record its ID or path,
  reason, cost or missing prerequisite, later run or return plan, and review date
  in the installed skill's `Repository decisions` or native runner config. Report
  any deferral that excludes tests from full T1 or T2 CI as a mechanism gap.
  Never use code comments as the approval record.

## Installed tier map

- For each tier, state the repository's mechanism (marker, filename, tag or
  folder), selector, command, trigger and applicable budget with its source.
  Include both affected and full selectors for T2. Only list commands with
  evidence, and scope any repository-specific exclusions explicitly.
- A speed-only tag that affects selection, overlapping selectors, unselected
  tests, missing complete commands and deviations from the ready-time CI contract
  are mechanism gaps. State what the repository runs today and record each gap as
  an owner follow-up. Keep enforcement and collection changes outside this skill.
- Give every deferral a `Repository decisions` bullet or refer to its exact
  native config entry. Include the later run when one exists.
