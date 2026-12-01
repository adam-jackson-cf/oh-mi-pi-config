# Test adapter

## Interface

A test framework without an adapter gets one. An adapter does only these six things; per-repo values come from native configs and `proofs.toml`.
[Language packs](language-packs.md) names each pack's selector, collect-only command, JUnit source and T1 guard.

1. **Run report.** Emit a JUnit XML report for every tier run.
2. **Tier listing.** List collected test IDs per tier without running them, using the test runner's tier selectors. Collect static
   test cases from source: each case's ID, a fingerprint of its normalised calls and assertions (literal inputs and expected values kept),
   and its behaviour name.
3. **T1 guard.** Block process creation and network connections across T1 setup, call and teardown, including swallowed errors.
4. **Source patterns.** Supply ast-grep (or equivalent) rules for the framework's mock, patch, skip, focus, retry and seed idioms.
   Owned code means the packages the package manifest declares. Also report production symbols only tests use, counting what a declared public entry
   point exports (manifest entry, `__all__`, package index re-export, a capitalised name in a Go package outside `main` and
   `internal/`) as production use.
5. **Mutation tool.** When Step 2 maps `TEST.mutation-sensitivity` as applicable, convert the pinned mutation tool's results (for Vitest, Stryker JSON
   reports) to a shared report (mutant, file, line span, status); otherwise the adapter pins no mutation tool. Unknown statuses and malformed locations
   fail; ignored, pending and tool-error mutants stay incomplete, never killed.
6. **Normalisation.** Convert the framework's JUnit dialect (durations, skip reasons, retry markers, empty-collection exit codes)
   into the shared schema inside the adapter, never in a shared checker. Durations feed only the budget checker
   ([test evidence](test-evidence.md) "Tiers"). Tier listings use stable `<relative-file>::<name>` IDs, bound collection time,
   and reject empty or duplicate collections: the pytest node ID, Vitest's full test name, bats's test name, and for Go the
   top-level test function, its file found from source since `go test -list` names no file.

## Conformance

[The conformance cases](../assets/conformance-cases.json) name an input situation, the evidence layer and the verdict every adapter must produce.

1. Write every case as a fixture test in the target framework with its expected verdict, beside the adapter's own tests.
2. Freeze the fixtures before writing the adapter: the adapter changes, the fixtures do not.
3. Run the checkers over the adapter's evidence for each fixture. Accept the adapter only when every case produces its verdict.
   Write each case in its `forms` idiom for the language pack; a `not_expressible` form passes without a fixture. Any other
   case the framework cannot express is a blocker for the owner, never a silent skip. Shared checkers' own tests use synthetic
   JUnit fixtures so they never depend on a framework.

Keep framework choices only one repo needs in that repo's own config; generalise adapter code only when a second repo uses the same
framework and every conformance case still passes. Evidence and reports go to a temporary directory outside the worktree.
