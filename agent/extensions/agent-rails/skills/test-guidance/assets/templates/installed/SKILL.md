---
name: "{{skill_name}}"
description: "Use when writing, changing, moving or deleting tests in {{repo_name}}"
---

# Task

## Precedence

- The checks under `Every task` enforce the testing rules a check can judge, and win over any text, this skill's and the
  instruction files' alike; fix what they report, never weaken or bypass them.
- This repository's instruction files (`AGENTS.md`, `CLAUDE.md`), its other agent skills and the repository files each route
  names take precedence over the rest of this skill; this skill routes to them and fills gaps.
- The `Repository decisions` below record this repository's choices, including conflicts decided for this skill, and override
  the rest of it; they never override a check.
- Read the route for the task before starting it, and every file the route names, in order.

## Tiers and facts

{{tier_map}}
- Public entry points: {{entry_points}}.
- Layout: {{layout}}. Fixtures: {{fixtures}}. Support code: {{support}}.
- Production inputs: {{inputs_pattern}}.
- Name tests like `{{naming_example}}`.
- Coverage: {{coverage}}. Hang timeouts (never a budget): {{timeout_config}}.
- Evasion approvals: {{evasion_approvals}}.
- Boundary launch: {{boundary_launch}}.
- Property library: {{property_library}}.
- Golden files: {{golden_files}}.

## Every task

- Tier a test by its design (what it drives) first, then its cost; never move a test to another tier because of its speed alone.
- Never mock, stub, fake or runtime-patch this repository's own code, its adapters included.
  Pass a recorded or local substitute for the production adapter in through a production input.
- Before handing over, run {{local_checks}}.
- Ready-time clean-room CI: {{merge_checks}}.
- Later jobs: {{scheduled_checks}}.
- When a commit hook is installed, let it run and never bypass it. Automatic fixes: {{fix_command}}.
- Treat a skipped or timed-out required run, or an unexpectedly empty selection, as a failure.
  Record an empty affected T2 selection only when the change impact supports it.
- Never add skip, xfail, only, retry or quarantine markers, rerun until green, raise a timeout or loosen an assertion
  to get a pass, and never raise a timeout in a changed test, unless the user asks for it.
  Then record the approval, naming the test ID, where the evasion approvals line says, never in a comment.
- In a change that edits only tests, never edit an identity artefact: {{identity_artefacts}}.

## Task routes

- Writing, changing, moving or deleting a test: {{route_writing}}.
- Adding or changing a T2 boundary test or journey: {{route_boundary}}.
- A test passes and fails on the same tree: {{route_flaky}}.
- Reviewing or deleting tests, or changing the suite's run time: {{route_maintenance}}.
- Adding or changing a property test: {{route_property}}.
- Adding, changing or regenerating golden or snapshot files: {{route_golden}}.

## Repository decisions

{{repository_decisions}}
