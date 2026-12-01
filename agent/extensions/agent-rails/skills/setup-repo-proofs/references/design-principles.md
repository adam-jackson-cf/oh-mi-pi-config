# Design principles

Every setup decision follows these principles. A choice that conflicts with one needs the owner's explicit decision first.

## Principles

1. **The repo stays independent.** Every control lives in and runs from the target repository: its checkers, tool configs,
   hooks, CI jobs, `proofs.toml` and validator. Anyone can clone, build, test and run its checks without this skill or any agent
   tooling. Setup run state in `.proofs/` is never read by a check.
2. **Grow the repo's controls; never duplicate them.** Where the repo can hold a control (its own checkers, linters, test runner or
   CI gate), add the missing rules to it. Never run a second copy of a rule beside an owning control, even while a change is pending,
   and never as the route when the owner declines that change. Every claim that a control covers or lacks a rule cites source
   evidence, rule ID by rule ID. The owning control is the authority, unless an earlier agent tool or setup run made it and the owner removes it
   (Step 2): never reshape code to satisfy a duplicate copy.
3. **Each value has one repo-owned home.** Roots, exclusions, allowlists, tiers, budgets, floors and exceptions live in the native
   config that uses them (tool, test-runner, coverage or hook config, CI workflow, package manifest, or the map file an
   existing repo checker already reads); a value with none of these (structure maps for a new checker, ownership areas, layout,
   per-machine budgets) lives in `proofs.toml`, and none lives in a checker's source or an external location. Never restate a value
   in a second file. Defaults grant nothing: an unset allowlist approves no path, an unset scope covers every maintained root.
4. **Required means required.** No optional checks, skipping defaults, fallbacks, compatibility shims or tolerance of old formats.
   A cutover migrates every caller and deletes superseded fields and code. Failures are fixed, never answered by softening a check:
   never skip, loosen or bypass a gate, test or protection (`--skip`, `--no-verify`), and ask the owner before changing or
   abandoning the task after a failure.
5. **Gates block without baselines.** A file of waived findings is never an accepted state. Whole-repository scope is the default draft
   and the measured dry run sets the recommendation;
   an approved `changed` or `paths` rollout narrows which files are gated for the claims `[scope]` `claims` names, never which applicable
   rules must exist; every other claim gates the whole repository, and the remaining findings stay reported as open work. Placement never requires moving
   existing code.
6. **Enforcement is deterministic.** A control is enforced only when an installed hook, a CI job whose status host protection
   requires, a host setting,
   or for a `later_job` rule a later job that blocks what it gates (a release), runs it and blocks on failure ([gate wiring](gate-wiring.md),
   [host protection](host-protection.md)).
   Agent instructions, contributor docs and CI jobs whose status nothing requires never count as enforcement; they are `manual`.
   No control requires a human review; a required status blocks merges, not a reviewer.
7. **Verify and design only the code the repository owns.** Installed packages, vendored copies, generated clients and toolchains
   are excluded at the boundary, each by name with origin evidence; a vendored copy the repo edits is owned code.
   - Checkers list owned files from Git for the event: the index (`git ls-files --cached`) at commit and the checked-out head in CI,
     so untracked files are never judged; anything a checker's derived scope cannot cover is a failure, not a skip.
   - Never keep in-repo copies, generated stubs or shims of third-party code to satisfy a rule, or exempt them from checkers.
     A dependency upgrade never requires regenerating files in the repo.
   - Owned code reaches a third party through an owned adapter; structure, naming and complexity rules judge that interface.
   - Tests substitute the owned adapter interface at the third-party boundary, never the third party itself and never other owned
     code (`TEST.no-self-mocking`). Pass the substitute in through a production input; never runtime-patch owned code, adapters
     included. Adapter tests prove how the repo uses the third party, never its own behaviour.
     Coverage and test integrity measure owned code.
   - Fix a wrong call in owned code; keep a workaround for an upstream fault inside its adapter, citing the upstream issue.
8. **Deterministic first; proof means outcome tests.** Use a deterministic check wherever possible and reviewer judgment only where
   none can work. A control is proven by tests that accept valid input and reject a violation. Every failing check names the file
   (and line where it has one), the rule ID and a concrete fix (the corrective edge, name, destination, setting or command);
   a finding without a fix is a checker defect.
9. **History keeps its wording.** ADRs and frozen, digest-pinned study or evaluation records are never rewritten by setup.
10. **Shipped controls use the target's native language.** Checkers, the check entrypoint, hooks, CI scripts and the shipped
    validator use a runtime the target already depends on (its product, toolchain or maintained code). Another runtime ships only
    when no native language can carry the mechanism (a shell- or docs-only repository, a language without the parsing a rule needs;
    then Python with the standard library only, or Go when the repository already has a Go toolchain)
    or when the owner approves it at Step 5 with a recorded reason. A language family applies because the target maintains code
    in that language, never because setup shipped some; the one exception is a native shell hook setup ships,
    which brings in `SHELLCHECK.*` and `SHFMT.*`. The skill's own scripts stay in Python and run from the skill.
