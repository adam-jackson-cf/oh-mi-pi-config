---
name: "{{skill_name}}"
description: "Use when adding, moving, renaming or restructuring code, folders or modules in {{repo_name}}."
---

# Task

## Precedence

- `{{check_command}}` enforces the structure and naming rules a check can judge, and wins over any text,
  this skill's and the instruction files' alike. Fix what it reports; never restate, weaken or bypass it.
- This repository's instruction files (`AGENTS.md`, `CLAUDE.md`) and its other agent skills take precedence over the rest
  of this skill; this skill fills the gaps they leave.
- The `Repository decisions` below record this repository's choices and override this skill's other sections;
  they never override a check.

## Repository facts

- Layer (code tier) order and owners: `{{layout_config}}`.
- Entry points: {{entry_points}}.
- Run-time data: {{runtime_data}}.
- Glossary: {{glossary}}.

## Placement

- Group code by owner (capability or domain), never by technical kind (`models/`, `services/`, `handlers/`);
  one folder is one ownership unit.
- These are not kind folders: dependency tiers, catalogue folders of same-kind items addressed by name, and folders a
  language, framework or tool fixes by name (`cmd/`, `internal/`, `__tests__/`, a skill's `references/`).
  Group by owner inside them.
- Test, fixture and test-support placement are outside this skill; the repository's testing guidance owns them.
- Kind folders are not owners: new behaviour (retry, caching) gets a source-root capability folder.
- Files jointly implementing one concept go in a folder named for it (`audit/`).
- Merge units with overlapping responsibilities into one owner; no near-duplicates.
- Data operators or users edit (definitions, settings, templates) lives in a root folder outside the code package.
- Data the code loads from its own package at run time (SQL, schemas, bundled templates) sits inside that package,
  so it ships with it.
- Test data (fixture files, golden files) is not run-time data; the testing guidance places it.
- A CLI or API entry point is the package's interface and lives in its top code tier.
- A finished-product consumer (dashboard, report tool) gets its own root folder and is never imported.
- Reference another part by explicit path, never via search order, shadowing or a fallback location.
- Every instance of one kind shares one layout; older instances change only in a restructure.

## Naming

- A name covers everything its folder holds; rename the folder when its contents outgrow it.
- Use one name per concept across code, flags, config fields, docs and tests.
- Siblings share one pattern (`one-shot-verify`, `define-build-verify`); keep mechanism names.

## Versions

- Version only what must be reproduced or compared; name the current version in one place.
- Never edit a measured version; a change is a new version.

## Restructuring

- When a rule-correct home needs existing code moved, use the matching-role folder and state the mismatch.
- Move one concept per step, with no behaviour change in the move.
  Update every import of a moved unit, tests included, in the same step.
- Each step leaves build and tests passing, without re-export shims.
  Delete migration scaffolding once its callers have moved.

## Repository decisions

{{repository_decisions}}
