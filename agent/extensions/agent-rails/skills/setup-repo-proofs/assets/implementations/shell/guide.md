# Shell implementations

Reference implementations to adapt and own as ordinary repo code, never drop-in files. The contract is
`../../guardrail-rules.json`; each pack under `assets/implementations/` has the same shape ([Python](../python/guide.md),
[Go](../go/guide.md), [TypeScript](../typescript/guide.md)).

## Layout

`gate/` and `tests/gate/` are already in the shell form of the checks home ([structure and
naming](../../../references/structure-and-naming.md) "Verification code"). Copy them to the target's repository root (or into
an existing checks home), keeping each responsibility folder:

- `gate/shell-quality/`: the checkers below, in Bash with POSIX `awk`.
- `tests/gate/shell-quality/`: each checker's Bats tests, with fixtures in `fixtures/<control>/<scenario>/`.

Write `gate/check.sh`, the check entrypoint, which calls each checker. They need Bash 4+ and Git.

## Validator

Shell cannot parse TOML, so a shell-only repository ships the [Python](../python/guide.md) validator at `gate/proof/validator.py`
(standard library only), or the [Go](../go/guide.md) one at `gate/proof/validator/` when the repository already has a Go toolchain
(design principle 10). The check entrypoint calls it like any other checker.

## Checkers

| Rule | Implementation | Run |
| --- | --- | --- |
| `CODE.no-placeholder-bodies` | `shell-quality/placeholder.sh`: a body of only `:`, `true` or a placeholder message | `placeholder.sh --exclude '<glob>'` |
| `CODE.no-product-mocks` | none: shell has no mock library; a fake command on `PATH` is judged by `TEST.no-self-mocking` | |
| `TEST.coverage-floor`, `TEST.coverage-ratchet` | `python_quality/coverage.py` with `--pack shell` (Python pack checker) | `python -m gate.python_quality.coverage floor --repo-root . --pack shell [--report <file>]`; `python -m gate.python_quality.coverage ratchet --repo-root . --pack shell --base <commit>` |
| `TEST.*` run reports | Bats's own `--report-formatter junit`; no adapter code | the check entrypoint per tier |

Each checker exits 0 when clean and nonzero with `<file>:<line>: <rule>: <problem>; <fix>` per finding. With no paths it reads
`git ls-files '*.sh' '*.bash'`. The checkers report whole files; the check entrypoint keeps only findings on added lines, as each
contract's scope requires. ShellCheck and shfmt settings come from the catalogue's tool rows through
`scripts/propose_tool_configs.py`.

## Tests

`bats tests/gate/shell-quality` from the pack root (Bats, `bats-core`, installed
separately) runs every checker's tests against its fixtures; the same fixtures serve as
canary input. Add a canary per rule through the check entrypoint.

## Adapting

Pass the target's test, support and fixture globs with `--exclude`, read from `proofs.toml`, never written in a checker's source.
The only comment the files carry is a scoped `# shellcheck disable=` directive, which `CODE.no-comments` exempts.
Bundled exclusions, the same rule in every pack: dependency and tool-cache folders (`.git/`, `node_modules/`) are skipped at any depth, and build
output (`build/`, `dist/`, `.build/`) only at the repository root, since a nested folder of that name can be source.
A tracked symlink is never followed, so code outside the repository is never judged.
