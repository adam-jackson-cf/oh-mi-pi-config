# Target and safety boundary

## Objective

Establish a safe, reproducible target, its rollout scope and the setup modes before analysis.

## Required actions

1. Run `git rev-parse --show-toplevel` and `git status --porcelain=v1` in the target.
   Stop with a clear reason if it is not a Git repository.
2. Record the base ref or its absence, tracked and untracked work, protected paths, chosen language/runtime stack,
   operating system and CI provider (a tracked CI config's provider; with none, the origin host's built-in CI, such as GitHub
   Actions for a GitHub origin; with no origin, none). Verify user-supplied stack choices against source and lock-file evidence.
   Record each runtime the target already depends on (product, toolchain such as pinned scanners, maintained code) with its
   evidence ([design principles](design-principles.md), principle 10).
3. Record the rollout scope as the `pending` decision `scope`, whose `detail` is the draft scope: the scope or paths the request names, else
   `whole` (every Git-owned file). The other scopes are `changed` (files added or changed since a base ref;
   ask for the base ref only when it cannot be resolved) and `paths` (owner-selected repo-relative paths).
   Step 4 measures every scope and recommends one; the owner chooses at Step 5. No fix lands before that choice; Step 4 drafts fixes only in the clone,
   for its trial and replay.
4. Record candidate scope exclusions only for generated, vendored and fixture paths, and for frozen study or evaluation records
   principle 9 protects (frozen: a digest pins it, or a tracked instruction file or its own README declares it unchanged), each
   with origin evidence. Pass each to every script that takes `--exclude`; the scripts report excluded counts separately.
   Third-party code is outside the owned-code boundary (principle 7).
   An excluded path is not judged but is still read: it counts as a caller, importer and fixture reader, and a fix that would edit
   an excluded or frozen path, or a path a frozen record pins, is a Step 5 decision.
5. Identify agent instructions and access restrictions before reading files.
   Never inspect secret files or protected paths without their required authorization; verify environment variables by presence only.
6. Run `python3 <skill>/scripts/run_state.py init --repo <target>` (expect exit 0) per [run state](run-state.md); with `"resumed": true`
   treat the existing `state.json` only as prior decisions to re-confirm.
   Select a temporary candidate root outside the target checkout for clones, candidate code, fixtures and command output.
   Steps 0-5 make no other target writes, package installations, formatter fixes, Git staging or CI changes; tools that Steps 2-4
   need are installed only into an environment under the candidate root, and formatter fixes apply only to candidate copies.
7. Record whether the target has an existing hook, gate runner, test suite, type checker, linter or documentation ownership rule.
   Existing files remain owned by the target until the owner chooses keep, merge or replace.
8. Record every setup mode that applies; modes can overlap:
   - `greenfield`: the target has no verification checks yet;
   - `adopt`: existing checkers or configurable tools enforce, or could hold, catalogue rule families;
   - `extend`: established controls exist and only a missing part is added, such as a verification surface.
9. Write `target`, `scope` and `modes` to `state.json` and run `run_state.py check --repo <target>` (expect exit 0).

## Done when

- Git root, stack evidence, runtime dependencies, CI provider, base ref or its absence, the pending scope decision, exclusion
  candidates, protected paths, modes and unrelated work are recorded in `state.json`.
- Candidate work has a separate temporary root, and the only target changes are the `.proofs/` folder and its exclude entry.
