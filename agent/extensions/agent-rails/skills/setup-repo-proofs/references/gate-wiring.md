# Gate wiring

| Point | Blocks |
| --- | --- |
| Installed Git hook | The local commit (or push) it runs on |
| CI job | A merge, only while host protection requires its status |
| Host setting | Merges that lack required statuses |

A claim declares its points in `proofs.toml` ([validator contract](validator-contract.md) "Schema").

The check entrypoint is the one repo command (for example `make check`) that the hook and every CI job run and canaries run through.
With no existing runner, setup adds one in the native language ([design principles](design-principles.md), principle 10) taking a CI
job name, tier selectors and fixture paths as arguments, as the checks home's entrypoint in its language pack's form ([structure and
naming](structure-and-naming.md) "Verification code"), run through the repo's package manager when it has one; a Makefile only when
the repo already depends on make, as a one-line call to it. The validator's own claim runs the shipped validator instead
([validator contract](validator-contract.md)), and a `later` point runs its own job command. `GIT.required-checks` makes the host
require every claim's CI status ([host protection](host-protection.md)), so deleting a job or the validator blocks merges.

## Events

Which tests each event runs, and where timing blocks, is [test evidence](test-evidence.md) "Tiers".

1. Commit: the installed hook runs the check entrypoint (static checks, structure, naming and placement checks on added and renamed
   paths, and the hook's tests); a nonzero exit blocks the commit.
2. Push and pull request: CI runs the check entrypoint plus CI's tests, and the validator job, on every push and pull request.
3. Merge: every required status is green on the exact head, whoever posts it.
4. Later jobs: the tests that run outside the hook and CI points run on a repository event the repository chooses (a release, a tag, a
   manual dispatch), on a schedule, or on pull requests for deferred tests whose environment only it provides, as a process
   separate from commit work. A later job blocks only what it gates (a release); its status is never a required merge status.
   A claim it enforces (`TEST.mutation-sensitivity`) names it as a `later` point.

## Scope and diff base

Every check that judges added lines or paths or compares with a base (`CODE.*`, `STRUCT.*`, `NAME.*`, `RENAME.residue`,
`TEST.placement`, `TEST.tier-selectors`, `TEST.growth.justified`, `TEST.duplicate-path`,
`TEST.coverage-ratchet`) uses one diff base: worktree and untracked changes at edit, staged changes at commit, and
`git merge-base <base> HEAD` to head in CI. `<base>` is `[scope]` `base_ref`, else the default branch, either written as a
remote-tracking ref (`origin/main`) so it resolves in CI and local clones; CI checkouts fetch full history (`fetch-depth: 0`).
The check entrypoint resolves `<base>` to a commit (`git rev-parse <base>^{commit}`) before it enters any snapshot or temporary clone,
where a remote-tracking ref does not resolve. Every check, including one that reads whole files, lists the same event's files:
the index at commit (`git ls-files --cached`, reading staged content) and the checked-out head in CI.
A tool that discovers files on disk (mypy package or `files` mode, pytest `testpaths`, a directory argument) is passed the listed files
explicitly and keeps only findings in them; a tool that cannot take a file list is a Step 2 design conflict, never silently kept.
Under `changed`, for the claims `[scope]` `claims` names, the check entrypoint gates the added, modified and renamed files against that base:
it passes them whole to file-based tools, runs package-based tools (golangci-lint, go vet, `go/analysis` checkers) on the packages holding them, and keeps
only findings in those files. `base_ref` lives only in `proofs.toml` `[scope]`, never in a tool's own new-from-rev or merge-base
option. A rule whose contract states its own scope (added lines, added paths, the dependency audit's whole repository) keeps it.
Added lines and paths come from a rename-detecting diff (`git diff -M`): a renamed file's unchanged lines are not added code.

## Structure checks

Structure, naming and test-placement checks (`STRUCT.dependency-direction`, `STRUCT.folder-placement`, `NAME.conventions`,
`TEST.placement`) read their maps from the home principle 3 gives them ([design principles](design-principles.md)).
They judge only added and renamed paths from that diff base, and only their new path segments; a run with no paths, or an
all-files flag, scans the whole repository. They exit 0 when clean, else nonzero with one error per line: `<file>: <RULE-ID>: <problem>; <fix>`.

## Hook and CI jobs

- Add one entry to the repo's tracked hook manager (pre-commit, lefthook, husky) that runs the check entrypoint on every commit,
  propagating nonzero status; the hook point's `file` is the manager config and its `ref` the entry's command. For pre-commit
  that is a `repo: local` hook in `.pre-commit-config.yaml` with `language: system`, `always_run: true` and `pass_filenames: false`;
  `[hooks]` `check` reads the installed hook (`["sh", "-c", "cat \"$(git rev-parse --git-path hooks/pre-commit)\""]`) with
  `expect = "File generated by pre-commit"`.
- With no manager, commit a native `.githooks/pre-commit` (the hook point's `file`), enabled with `git config core.hooksPath .githooks`, of this form:

```sh
#!/bin/sh
set -eu
cd "$(git rev-parse --show-toplevel)"
exec make check  # substitute the repo's check entrypoint
```

- Each CI job calls the check entrypoint with its job name (`make check` for the gate tiers, `make proofs` for the validator
  job): a tier job first installs the tools its checks use with the repository's own setup command, then runs that tier's
  selector; the proofs job does the same, installs the hook, then runs the shipped validator with `--root .` and `--base <resolved
  base commit>`, so removing or narrowing a claim fails its status. A runner registration holds only checkout, the runtime setup and
  that call; an aggregate job calls nothing. A claim's `ci` point names the workflow as its `file` and the call as its `ref`.
- A native `.githooks/pre-commit` is maintained shell, so `SHELLCHECK.*` and `SHFMT.*` apply ([tooling families](tooling-families.md)):
  a target with no other shell pins shfmt and ShellCheck at exact versions that the contributor setup and the CI setup both
  install, and the check entrypoint fails on another version. This is a Step 5 runtime decision.
- `proofs.toml` `[hooks]` holds the installation check the validator runs. Every clone that commits or runs the validator installs
  the hook, agent machines and the CI validator job included; the install command goes in the contributor documentation Step 1
  found (the README's contributor section when there is none).
- Git exports `GIT_DIR`, `GIT_INDEX_FILE` and other `GIT_*` variables to hooks. Everything the check entrypoint starts that runs Git
  in another repository (tests, canaries, scenario builders) first removes every variable whose name starts with `GIT_`; only the
  entrypoint's own staged reads of the target keep them.
- Never disable hooks with flags, configuration or skip variables. A hook alone is bypassable; only a required CI status blocks merges.

## CI

Every CI runner calls the check entrypoint on the exact SHA and posts its status; its registration names which repository and which
machine (`GATE.parity`). Run tier jobs in parallel only when their selectors' union equals the check entrypoint, with the aggregate job
`GATE.parity` specifies; the aggregate's status is the claim's `status`. GitHub Actions example:

```yaml
t1:
  runs-on: ubuntu-latest
  steps:
    - uses: actions/checkout@v4
      with: {fetch-depth: 0}
    - run: make check TIER=t1
gate:
  needs: [t1, t2, static]
  if: ${{ always() }}
  runs-on: ubuntu-latest
  steps:
    - run: |
        test "${{ needs.t1.result }}" = success
        test "${{ needs.t2.result }}" = success
        test "${{ needs.static.result }}" = success
proofs:
  runs-on: ubuntu-latest
  steps:
    - uses: actions/checkout@v4
      with: {fetch-depth: 0}
    - run: make proofs
```

Register the repository with any other CI runner as its own documentation describes. A missing registration or credential is a
blocker for the owner to provision, never a reason to switch runners.
