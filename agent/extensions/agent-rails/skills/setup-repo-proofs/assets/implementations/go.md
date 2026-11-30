# Go implementations

These are the Go counterparts of the [Python implementations](python.md): a shipped validator, `go/analysis` checkers and a test-report adapter.
They are reference implementations to adapt and own as ordinary repo code, never drop-in files.

## Tools module

Merge them into one tools module of their own (the checks home, `gate/` by default, with one `go.mod`;
[structure and naming](../../references/structure-and-naming.md) "Verification code"): copy `go-validator/` to
`<tools module>/validator/` and the contents of `go-checks/` (`cmd/`, `internal/`, `placeholder/`, `productmocks/`, `testreport/`)
to the module root, so the product's module graph never gains their dependencies (`github.com/BurntSushi/toml`, `golang.org/x/tools`).
Rewrite the checks' `proofschecks/...` imports to the merged module path and pin its Go version to the repo's toolchain
(Go 1.25 or later, which `golang.org/x/tools` requires).
The dependency audit covers that module's `go.sum`.

## Validator

`go-validator/` is a port of `scripts/validate_rule_coverage.py` that follows the [validator contract](../../references/validator-contract.md).
Run it from the repo root as `go -C gate run ./validator --root ..` through the check entrypoint; the validator claim's `ci`
`ref` is that entrypoint call in the workflow.
For the conformance run, build it with `go -C gate build -o <candidate root>/proofs-validator ./validator` and pass that
absolute path. `go test ./...` in the module runs its Go-only tests; the skill's conformance run proves the shared behaviour.

## Test tiers

Count top-level tests from `go test -list '^Test'`; a build-tagged tier is its tagged listing minus the untagged one, run with `-run`.
Pass every tier tag to golangci-lint (`run.build-tags`) and `go vet -tags`, so tagged test files are linted with the rest.

## Checkers

| Rule | Implementation | Run |
| --- | --- | --- |
| `CODE.no-placeholder-bodies` | `go-checks/placeholder`: a function whose whole body panics with placeholder text | `proofschecks ./...` |
| `CODE.no-product-mocks` | `go-checks/productmocks`: a mock library imported outside `_test.go` and support packages | `proofschecks ./...` |
| `STRUCT.dependency-direction` | golangci-lint `depguard` rules written from the approved `[structure]` tiers | golangci-lint |
| `SECURITY.dependency-audit` | `osv-scanner` over every lock the inventory lists | the audit checker |
| `TEST.*` run reports | `go-checks/testreport`: `go test -json` events to a JUnit report per tier | `go test -json ./... \| testreport` |

`go-checks/cmd/proofschecks` runs both analyzers through `multichecker` and exits nonzero with `<file>:<line>: <rule>: <problem>; <fix>`
per finding. The analyzers report whole packages; the check entrypoint you write keeps only findings on added lines, as the contract scope requires.
`testreport` turns a failed package with no failed test, such as a build failure, into one failed case, so the failure is never lost.
`CODE.no-comments`, naming and placement judge changed paths and lines in every language; write them in the repo's
language from the catalogue contract, as the Python implementations do. The rendered revive settings enable neither `exported` nor
`package-comments`, so neither `go-checks/` nor `go-validator/` ships doc comments; add them only where the target's own revive config enforces one.
Each checker's tests run its analyzer over parsed `testdata` fixture files through `internal/fixture`, without type checking, so a
fixture may import a mock library the module does not require and no in-repo stub of it is needed; the same fixtures serve as canary
input. Add a canary per rule through the check entrypoint.
