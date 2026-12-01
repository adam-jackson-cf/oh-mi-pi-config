# TypeScript implementations

Reference implementations to adapt and own as ordinary repo code, never drop-in files. The contract is
`../../guardrail-rules.json`; each pack under `assets/implementations/` has the same shape ([Python](../python/guide.md),
[Go](../go/guide.md), [shell](../shell/guide.md)).

## Layout

`gate/` is already the TypeScript form of the checks home ([structure and naming](../../../references/structure-and-naming.md)
"Verification code"): one workspace package named `gate` with its own `package.json` and `package-lock.json`, so the product's
dependency graph never gains its dependencies (`typescript` for the compiler API, `smol-toml`). Copy it to the target's repository
root (or into an existing checks home) and add it to the workspace:

- `typescript-quality/`: the checkers below, run together by `typescript-quality/main.ts`.
- `proof/validator.ts`: the shipped validator.

Each module's tests sit beside it as `<module>.test.ts`, with fixtures in `typescript-quality/fixtures/<control>/<scenario>/`.
Write `gate/main.ts`, the check entrypoint, run by the package's `check` script, which calls the other entry files. Node 22.18 or
later runs the `.ts` files directly; they use only erasable syntax. The dependency audit covers the package's lock.

## Validator

`proof/validator.ts` is a port of the [Python](../python/guide.md) validator that follows the [validator
contract](../../../references/validator-contract.md). Run it from the repo root as `node gate/proof/validator.ts --root .` through
the check entrypoint; the validator claim's `ci` `ref` is that entrypoint call in the workflow; the CI validator job adds
`--base <resolved base commit>`, so a removed or narrowed claim fails it. Its own tests cover only the TOML decoder's typing;
the skill's conformance run (`scripts/check_validator_conformance.py -- node <path>/validator.ts`) proves the shared behaviour.

## Checkers

| Rule | Implementation | Run |
| --- | --- | --- |
| `CODE.no-placeholder-bodies` | `typescript-quality/placeholder.ts`: a function whose whole body throws a placeholder Error | `node main.ts` |
| `CODE.no-product-mocks` | `typescript-quality/product-mocks.ts`: a mock library or `jest`/`vi` mock call in product code | `node main.ts` |
| `STRUCT.dependency-direction` | dependency-cruiser `forbidden` rules written from the approved `[structure]` tiers | dependency-cruiser |
| `TEST.*` run reports | the runner's own JUnit reporter (Vitest, `jest-junit`, Bun); no adapter code | the check entrypoint per tier |
| `TEST.coverage-floor` | `typescript-quality/coverage-floor.ts` (settings read by `coverage-configs.ts`): the line floor in Vitest (under `test.coverage`), Jest, c8 or `proofs.toml` is at least 95 | `node coverage.ts floor [--repo-root DIR]` |
| `TEST.coverage-ratchet` | `typescript-quality/coverage-ratchet.ts` (base content read by `coverage-git.ts`): no added pragma, lowered floor or changed exclusion without an exception | `node coverage.ts ratchet [--repo-root DIR] --base COMMIT` |

`typescript-quality/main.ts [--repo-root DIR] [--exclude GLOB]... [PATH]...` checks the given paths, or every tracked TypeScript
and JavaScript file, and exits nonzero with `<file>:<line>: <rule>: <problem>; <fix>` per finding. The checkers report whole
files; the check entrypoint keeps only findings on added lines, as each contract's scope requires. tsc and oxlint settings come
from the catalogue's tool rows through `scripts/propose_tool_configs.py`.

## Tests

`npm test` (`node --test`) in `gate/` runs every module's tests; the checker fixtures serve as canary input. Add a canary per rule
through the check entrypoint.

## Adapting

Pass the target's test, support and fixture globs with `--exclude`, read from `proofs.toml`, never written in a checker's source.
The files carry no comments or JSDoc, which `CODE.no-comments` blocks. Detection is static: renamed imports and computed module
names are not resolved, as the catalogue's `limits` state.
Bundled exclusions, the same rule in every pack: dependency and tool-cache folders
(`.git/`, `node_modules/`, `.turbo/`, `.next/`) are skipped at any depth, and build
output (`build/`, `dist/`, `.build/`) only at the repository root, since a nested folder of that name can be source.
A tracked symlink is never followed, so code outside the repository is never judged.
