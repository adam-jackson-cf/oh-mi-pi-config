# Placeholders

## Objective

Fill the installed skill's placeholders from the inventory.

## Guidance

Placeholders take values from `inventory.md`, one line each, describing the repository as the plan leaves it.
A fact the inventory lacks is omitted, never filled with a claim that something is absent: drop its clause from a line
holding several facts, and the whole line when it holds no other fact. A placeholder's own fallback below is an
instruction, not an absence claim, and applies instead.

- `skill_name`: `testing-approach`, or an earlier install's name. `index_path`: the index's path from the repository
  root as [placement](placement.md) Homes resolved it. `repo_name`: from the remote URL, else the Git root folder.
- `tier_map` and deferral bullets: as [tiers](tiers.md) defines.
- `entry_points`: `<package>: <interface>` per package, what it exports and the commands it installs.
- `layout`, `fixtures`, `support`: paths and file patterns; `fixtures` is shared setup tests request, never test data;
  test-data folders sit beside the tests that load them.
- `inputs_pattern`: how production code receives time, randomness, IDs and processes, with a real example, then
  `; tests pass <helper>` per helper; fallback, also when code reads them directly: `parameters with production defaults, such as a clock argument`.
- `naming_example`: a repository test name that states behaviour, condition and outcome.
- `coverage`: native metric, enforced floor and config, including any approved interim floor and its review date.
  Record a missing floor as a mechanism gap. `timeout_config`: the hang timeout and its owning config.
- `evasion_approvals`: the native config that records test IDs, or a `Repository decisions` bullet.
  `identity_artefacts`: repository-configured or documented identity-bearing paths.
- `local_checks`: the installed commit-tier entrypoint or resolved static checks, dependency audit, full T1 and affected T2.
  Include the strict local T1 budget from the tier map and identify the hook and installation command when present.
- `merge_checks`: the observed ready-time CI host, trigger, command for full T1 and T2, coverage floor and audit, and
  the measured and reported CI wall-clock budget. `scheduled_checks`: observed T3 jobs limited to post-merge,
  schedules or release tags. When enforcement is missing or different, record the gap and describe actual commands.
- `fix_command`: `only through <command>`; fallback `none is documented, so run checks without fixing`.
- `boundary_launch`, `property_library`, `golden_files`: only with their runbook. The launch call T2 tests use, with its
  environment, timeout and any `[surface]` lever command and journey file pattern; the property library in use;
  golden folders with `<verify command>; regenerate with <command>`,
  or without a regenerate command `<verify command>; no regeneration command is documented, so ask the user before adding one`;
  when a check requires a change record for changed goldens, then `; record each change in <path> as <entry form>`.
- `route_<task>`: the repository files and headings holding that task's stated rules, as `<path> (<heading>)`, then the
  installed runbook as a Markdown link whose text is its path from the repository root and whose target is relative to
  the index (`references/<runbook>.md` at the default home), joined by `, then `. With neither, its route line is
  removed from the index.
- `repository_decisions`: one bullet per declined rule or optional row, conflict decision, mechanism gap, rejected plan row,
  deferral or owner fact from an earlier install,
  with its reason, then `- Installed by this skill: <path> (<heading>), ...` naming every installed file and merged heading.
