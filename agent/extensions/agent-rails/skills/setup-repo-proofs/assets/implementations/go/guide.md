# Go implementations

Reference implementations to adapt and own as ordinary repo code, never drop-in files. The contract is
`../../guardrail-rules.json`; each pack under `assets/implementations/` has the same shape ([Python](../python/guide.md),
[TypeScript](../typescript/guide.md), [shell](../shell/guide.md)).

## Layout

`gate/` is already the Go form of the checks home ([structure and naming](../../../references/structure-and-naming.md)
"Verification code"): one tools module with the module path `gate`, so the product's module graph never gains its dependencies
(`github.com/BurntSushi/toml`, `golang.org/x/tools`, `gopkg.in/yaml.v3`). Copy it to the target's repository root (or into an existing checks home):

- `goquality/placeholder`, `goquality/productmocks`: `go/analysis` checkers, run together by `cmd/goquality`.
- `testevidence/testreport`: the test-report adapter, run by `cmd/testreport`.
- `testevidence/coverage`: the coverage floor and ratchet checkers, run by `cmd/coverage`.
- `proof/validator`: the shipped validator.
- `internal/fixture`: the fixture loader the checker tests share.

Each package's tests sit beside it, with fixtures in its `testdata/<scenario>/`. Write `cmd/check`, the check entrypoint, which
calls the other mains. Rewrite the `gate/...` imports to the target's module path and pin the Go version to the repo's toolchain
(Go 1.25 or later, which `golang.org/x/tools` requires). The dependency audit covers the module's `go.sum`.

## Validator

`proof/validator` is a port of the [Python](../python/guide.md) validator that follows the [validator
contract](../../../references/validator-contract.md). Run it from the repo root as `go -C gate run ./proof/validator --root ..`
through the check entrypoint; the validator claim's `ci` `ref` is that entrypoint call in the workflow. For the conformance run,
build it with `go -C gate build -o <candidate root>/proofs-validator ./proof/validator` and pass that absolute path. The CI validator job passes `--base <resolved base commit>` (see [gate wiring](../../../references/gate-wiring.md) "Scope and diff base").
`go test ./...` in the module runs its Go-only tests; the skill's conformance run proves the shared behaviour.

## Checkers

| Rule | Implementation | Run |
| --- | --- | --- |
| `CODE.no-placeholder-bodies` | `goquality/placeholder`: a function whose whole body panics with placeholder text | `goquality ./...` |
| `CODE.no-product-mocks` | `goquality/productmocks`: a mock library imported outside `_test.go` and support packages | `goquality ./...` |
| `STRUCT.dependency-direction` | golangci-lint `depguard` rules written from the approved `[structure]` tiers | golangci-lint |
| `TEST.coverage-floor` | `testevidence/coverage`: the Go coverage floor, from `.testcoverage.yml` or a `proofs.toml` floor with its coverage report | `coverage floor --repo-root .` |
| `TEST.coverage-ratchet` | `testevidence/coverage`: the floor, pragma and exclusion ratchets against the base commit | `coverage ratchet --repo-root . --base <commit>` |

`cmd/goquality` runs both analyzers through `multichecker` and exits nonzero with `<file>:<line>: <rule>: <problem>; <fix>` per
finding. The analyzers report whole packages; the check entrypoint keeps only findings on added lines, as each contract's scope
requires. `testreport` turns a failed package with no failed test, such as a build failure, into one failed case, so the failure
is never lost, and keeps a skip's own reason as its message.

## Tests

`go test ./...` in `gate/` runs each package's tests. Each checker's tests run its analyzer over parsed `testdata/<scenario>/`
files through `internal/fixture`, without type checking, so a fixture may import a mock library the module does not require; the
same fixtures serve as canary input. Add a canary per rule through the check entrypoint.

`testevidence/coverage` builds a temporary git repository from each `testdata/<scenario>/base` and `head` and drives `coverage.Run` through its public command interface.

## Adapting

Count top-level tests from `go test -list '^Test'`; a build-tagged tier is its tagged listing minus the untagged one, run with
`-run`. Pass every tier tag to golangci-lint (`run.build-tags`) and `go vet -tags`, so tagged test files are linted with the rest.
Pass the target's support packages to `productmocks` with `-productmocks.support <prefixes>`, read from `proofs.toml`, never
written in its source.
The rendered revive settings enable neither `exported` nor `package-comments`, so the module ships no doc comments; add them only
where the target's own revive config enforces one.
Bundled exclusions come from the Go tool itself: `./...` skips `vendor/`, `testdata/` and folders starting with `.` or `_` at any
depth, which is the same rule the other packs apply to dependency and tool folders; Go has no build-output folder.
