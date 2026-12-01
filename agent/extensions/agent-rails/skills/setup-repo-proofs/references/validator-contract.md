# Validator contract

`proofs.toml` records what the repository claims to verify and how each claim is enforced and proven; the shipped validator proves
those claims from the repo alone. This file is the one description of that schema and the validator's interface.
[The conformance cases](../assets/validator-conformance.json) fix the behaviour and every diagnostic's wording; a port passes them all.

## Implementations

- Python: the [Python implementations](../assets/implementations/python/guide.md) `gate/proof/validator.py`, run as
  `python3 <path>/validator.py`; standard library only, Python 3.11+. The skill runs this file itself.
- Go: the [Go implementations](../assets/implementations/go/guide.md) `gate/proof/validator/`, run as
  `go -C gate run ./proof/validator --root <path back to the repo root>` or its built binary.
- TypeScript: the [TypeScript implementations](../assets/implementations/typescript/guide.md) `gate/proof/validator.ts`, run as
  `node gate/proof/validator.ts --root .`.
- Shell, or another language: the Python or Go validator under principle 10 ([language packs](language-packs.md)
  "Reference implementations"), else a port in the implementation language Step 2 recorded. A case the language cannot express is a
  blocker for the owner, never a silent skip; a behaviour only one language has (how its TOML decoder types values) is tested in
  that port's own test idiom, never added to the shared cases. A port's third-party dependency (a TOML parser) lives in the checks
  home's own manifest and lock, never the product's, and the dependency audit covers that lock.

Prove a port with `python3 <skill>/scripts/check_validator_conformance.py -- <validator command>`, naming the validator by absolute
path or a command on `PATH` (each case runs in a temporary directory); expect exit 0 and `conformance ok: <n> cases`.
It needs Git and a POSIX `sh`.

## Interface

- Arguments: `--root <repo>` (required), `--proofs <file>` (default `<root>/proofs.toml`), `--catalog <catalogue.json>`,
  `--base <commit>`, `--structure-only`, `--live-host-query`. Any other argument is a usage error.
- `--catalog` is for skill runs: every catalogue ID matches exactly one claim pattern or exclusion, an `always` rule is never
  excluded, and each covering claim has the point its `evidence_kind` needs. The shipped validator runs without it.
- `--base <commit>` (CI validator job) reads the proofs file at that commit by its logical path (never a symlink's target)
  and, in every mode, fails each `rules` pattern no current claim holds (`<pattern>: claim removed since base`;
  narrowing `A.*` to `A.x` removes it) unless a `[[not_applicable]]` entry or an unexpired `check = "claim"` exception matching
  the proofs file names it; an absent file compares nothing. Errors also: `base: commit not found: <commit>`,
  `base: cannot read proofs file: <message>`, `base: proofs file is outside the root`.
- `--structure-only` checks every field and path without running canaries or the hook check; command-evidence exclusions
  still run, and host queries run only with `--live-host-query`: planning evidence, never proof.
- Exit 0 prints `proofs PASS`, `proofs PASS_WITH_APPROVED_EXCLUSIONS` (any `[[not_applicable]]`) or `proofs STRUCTURE_ONLY`, each
  followed by `: <n> claims, <n> exclusions`, preceded by `proofs HOST_NOT_QUERIED: <ids>` when host checks were not run live.
- Exit 1 prints every error, sorted, one per line as `proofs FAIL: <error>` on standard error. Each error starts with its owner
  (claim id, `validator`, `hooks`, the excluded rule, `exception[<n>]`); file-level errors (unknown key, schema, scope,
  dependency_audit, no claims) start with that key, and catalogue-coverage errors with the rule ID or pattern; an unparsable file reports
  `cannot read proofs file: <name>: <parser message>`, the parser message being the language's own.
- Exit 2: the root is not a directory (`proofs FAIL: target root is missing`) or the arguments are invalid.
- It writes nothing, follows symlinks only inside the root and runs every command with the root as its working directory and
  without its caller's `GIT_*` variables.

## Schema

Start from [the template](../assets/templates/proofs.toml) and replace every example value. Paths are repo-relative; commands are
argv arrays. Only these top-level keys are allowed:

- `schema = 1`.
- `[scope]`: `mode` `whole`, `changed` with `base_ref` (a remote-tracking ref such as `origin/main`), or `paths` with repo-relative `paths` and no `..` segment.
  `changed` and `paths` need `claims`, a nonempty array of `[[claim]]` ids: the narrowed mode applies only to those claims, and every
  other claim is gated on the whole repository. `whole` takes no `claims`; any other `[scope]` key is an error.
- `[hooks]`: `check` (argv proving the hook manager is installed in this clone) and the `expect` text it prints.
  Required when any claim has a `hook` point.
- `[[claim]]`, one per control (a tool, a checker, the test runner): a unique `id`; `rules`, catalogue IDs or family patterns
  ending in `*`; `control`, existing implementation paths. A claim with problems still counts as claiming its rules.
  - `[[claim.enforced_by]]`: `point` (`hook`, `ci` or `later`), the point `file` and the `ref` text in it that invokes the
    control. The `ref` is one line with no surrounding whitespace and must occur on a line that is not comment-only (first
    non-blank characters `#` or `//`), at token boundaries: the character before it is not `[A-Za-z0-9_-]`, and the text after it
    starts with neither `[A-Za-z0-9_-]` nor `.` or `/` followed by `[A-Za-z0-9_]` (`scripts/x.sh` matches `sh scripts/x.sh "$@"`,
    never `scripts/x.sh-renamed`). A `ci` point's file is the CI runner's registration (a workflow) and its `ref` the check
    entrypoint call there; it names its `status`. A `later` point is a later job's workflow file and names no status. The
    catalogue's required `evidence_kind` sets the point a covering claim needs: `local_ci` a `ci` point, `git_hook` a `hook`
    point, `later_job` a `later` point, `host_query` a host query.
  - `[[claim.canary]]`: an argv `command` containing `{fixture}`, run through the check entrypoint; existing `passing` and
    `violating` paths; the `expect` text the violating run prints (the exact text the pinned tool prints); optional integer
    `timeout_seconds` (1-120, default 60) and `rule`. `{fixture}` is replaced by the fixture's absolute path.
    The passing run exits 0; the violating run exits nonzero and prints `expect`.
    A tool claim needs one canary; a repo checker needs one per bespoke rule it enforces, naming it in `rule`. The validator's own
    claim runs the shipped validator command with `--root {fixture}`: each fixture is a complete repository the validator accepts on
    its own (a `proofs.toml` with `[hooks]` when a claim names a hook point, and one claim covering `GATE.self-check` whose
    control, `ci` point and canary files exist), and the violating fixture differs only in an `enforced_by` `ref` its file lacks.
  - The validator's own claim covers `GATE.self-check`; its `ci` point's `ref` is the workflow's check entrypoint call that runs the
    shipped validator (which runs the native port on a non-Python target). When any claim has a `ci` point, a claim covering
    `GATE.self-check` must have one too (`validator: no claim with a ci point covers GATE.self-check`); Step 7 confirms its `ref` runs
    the shipped validator.
  - A host claim replaces `control`, `enforced_by` and canaries with `[claim.host]`: an argv `command` naming
    `repos/<origin owner>/<origin name>/` of the GitHub origin and nonempty `expect` strings. With `--live-host-query` it exits 0
    and prints every `expect`; for `GIT.required-checks` its output names every `ci` status in double quotes.
- `[[not_applicable]]` (conditional rules only): `rule`, a concrete `reason`, `approved_by` as the owner stated it, and one
  `evidence` form: `{absent = [globs]}` that `git ls-files --cached --exclude-standard` must not match (the index only: commit-time
  checks judge it, and untracked files never reach CI); `{path, contains}` for what a file declares;
  or `{command, expect}`, a read-only probe run on every validation, with `host = true` when it queries
  the host (it then runs only with `--live-host-query`).
- `[[exception]]`: an owner-approved exception for a repo checker: `rule`, `path` (a glob, or the test ID `<file>::<name>` for a
  rule that judges individual tests), `reason`, `approved_by`, `expires` (a quoted `YYYY-MM-DD` date; the validator fails once the
  UTC date passes it) and optional `check` (one sub-check; unset covers every check).
  A deferral is a `TEST.tier-selectors` exception whose `path` is the deferred test's ID or its file; its `reason` names the job
  that runs it and the budget it breaks or the environment it needs and the point that lacks it.
  Third-party tool suppressions stay in the tool's config.
- Settings with no native home, each a table read only by the repo checker that needs it; omit any the target does not use:
  `[structure]` (tiers, import package, source root, owners, ownership areas), `[layout]` (support and fixtures folders, test file
  patterns; never a list of owned names tests may patch),
  `[test_budget]` (approved limits per machine), `[python_quality]` (the settings the Python reference
  checkers read), `[surface]`
  (the lever's command, doctor marker and directory arguments, the feature map path, the journey pattern), `[identity_artefacts]`
  (path to the reason test-only work never changes it), `[golden]` (golden-file globs and the change-record file), `[coverage]`
  (`floor`, only for a tool with no floor setting, such as kcov) and
  `[dependency_audit]` (`excluded`, an array of `{path, origin}` tables: an exact repo-relative lock path, with no `*?[`, no `..`
  and no leading `/`, and a nonempty `origin`; the validator checks only this shape).
