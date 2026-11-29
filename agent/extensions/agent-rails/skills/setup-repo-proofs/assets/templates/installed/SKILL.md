---
name: "{{skill_name}}"
description: "Use when adding, moving, renaming or restructuring code, folders or modules in {{repo_name}}."
---

# Task

## Precedence

- This repository's instruction files take precedence; this skill fills the gaps they leave.
- `{{check_command}}` enforces the structure and naming rules a check can judge.
  Fix what it reports; never restate, weaken or bypass it.
- The `Repository decisions` below record this repository's choices and override the sections above them.

## Repository facts

- Tier order and owners: `{{layout_config}}`.
- Entry points: {{entry_points}}.
- Run-time data: {{runtime_data}}.
- Glossary: {{glossary}}.

## Placement

- Group by owner (capability or domain), never by technical kind; one folder is one ownership unit.
- Kind folders are not owners: new behaviour (retry, caching) gets a source-root capability folder.
- Files jointly implementing one concept go in a folder named for it (`audit/`).
- Merge units with overlapping responsibilities into one owner; no near-duplicates.
- Run-time data (definitions, configuration, templates) lives in a root folder outside the code package.
- A CLI or API entry point is the package's interface and lives in its top tier.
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
