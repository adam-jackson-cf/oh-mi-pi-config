# Language packs

## Objective

Give each supported language pack (Python, TypeScript and JavaScript, Go, shell) one concrete mechanism per evidence need, so a
repository in any pack adapts a named tool instead of inventing one. A repository's existing mechanism wins
([design principles](design-principles.md), principle 2); these are the defaults when it has none.

## Test evidence

- **Tier selectors** (`TEST.tier-selectors`; [test evidence](test-evidence.md)), with the collect-only listing each one feeds:
  - Python: pytest markers registered in the pytest config; `pytest --collect-only -q -m "<expression>"` lists node IDs.
  - TypeScript: Vitest projects or test-name tags; `vitest list --json --project <tier>`. Jest: projects; `jest --listTests`
    lists files, and the static test-case collector names their tests. Bun: one test root per tier; collect statically.
  - Go: build tags (`//go:build boundary`); a tagged tier is `go test -list '^Test' -tags <tag> ./...` minus the untagged listing.
  - Shell: Bats tags (`# bats test_tags=boundary`, Bats 1.8+) run with `--filter-tags`; collect `@test` names and their tags statically.
- **Run reports** (adapter action 1, [test adapter](test-adapter.md)): pytest `--junitxml=<file>`; Vitest `--reporter=junit
  --outputFile=<file>`; Jest `jest-junit`; Bun `--reporter=junit --reporter-outfile=<file>`; Go `go test -json` through the
  [Go](../assets/implementations/go/guide.md) `testevidence/testreport`; Bats `--report-formatter junit --output <dir>`.
  Each adapter normalises its dialect: pytest records xfail as a skip with type `pytest.xfail`, Bats has no skip reason
  beyond the `skip` argument, and Go needs `testreport` to keep a skip's own reason.
- **T1 guard** (`TEST.t1-isolation`, adapter action 3). The guard records each violation and fails the test at teardown, so a
  caught error still fails:
  - Python: a `sys.addaudithook` hook, active only while a T1 test runs, that raises and records on `subprocess.Popen`,
    `os.system`, `os.exec`, `os.posix_spawn`, `os.spawn` and `socket.connect`.
  - TypeScript: a Vitest or Jest setup file that replaces `node:child_process` `spawn`, `exec`, `execFile`, `fork` and their
    `spawnSync`, `execSync` and `execFileSync` forms, `net.Socket.prototype.connect` and `globalThis.fetch` with recording
    throwers for T1 files; the process canary uses a synchronous call as well as an asynchronous one.
  - Go: no in-process hook exists. Guard T1 statically (a T1 test file and the packages it imports outside the standard
    library's pure packages import neither `os/exec` nor `net`, `net/http` or `syscall`) and run the T1 listing with networking
    removed where the host allows it (`unshare --net` on Linux). A T1 need neither covers is an owner blocker.
  - Shell: every Bats test runs commands, so no shell test is T1; Bats tests are `boundary` at minimum.
- **Self-mocking idioms** each adapter's source patterns cover: the `forms` of each case in
  [the conformance cases](../assets/conformance-cases.json).

## Coverage

`TEST.coverage-floor` and `TEST.coverage-ratchet` read one floor: the tool's own setting when it has one, else `proofs.toml`
`[coverage]` `floor`. A floor in both homes, or in two tool configs, is a finding.

| Pack | Floor setting | Measured by | Pragmas | Exclusion settings |
| --- | --- | --- | --- | --- |
| Python | coverage.py `fail_under` in `pyproject.toml` `[tool.coverage.report]`, `.coveragerc` `[report]`, `setup.cfg` or `tox.ini` `[coverage:report]` | `coverage report` itself | `# pragma: no cover` and every configured `exclude_lines` or `exclude_also` pattern | `omit`, `include`, `source`, `exclude_lines`, `exclude_also` |
| TypeScript | Vitest `test.coverage.thresholds.lines`, Jest `coverageThreshold.global.lines` or c8 `lines` with `check-coverage` | the test runner itself | `istanbul ignore`, `c8 ignore` and `v8 ignore` comments | Vitest `test.coverage.include`/`exclude`, Jest `collectCoverageFrom`/`coveragePathIgnorePatterns`, c8 `include`/`exclude`/`all` |
| Go | `go-test-coverage` `threshold.total` in `.testcoverage.yml`, else `[coverage]` `floor` | `go-test-coverage` itself, else the checker reading the `go test -coverprofile` profile | `// coverage-ignore` (go-test-coverage only) | `.testcoverage.yml` `exclude` |
| Shell | `[coverage]` `floor` (kcov and bashcov have none) | the checker reading kcov's `cobertura.xml` or bashcov's `coverage/.last_run.json` | `# :nocov:` and every marker a tracked file's kcov `--exclude-line` or `--exclude-region` names | kcov `--exclude-*` and `--include-*` flags in tracked files |

Each pack ships one coverage checker with two commands, run through the check entrypoint
([Python](../assets/implementations/python/guide.md), [Go](../assets/implementations/go/guide.md),
[TypeScript](../assets/implementations/typescript/guide.md); shell repositories run the Python one, as they do the validator):

- `floor --repo-root <dir> [--report <file>]` (`TEST.coverage-floor`): finds the floor; reports a missing floor, a floor in two
  homes, a floor not statically readable (a Vitest or Jest value that is not a literal), and a floor under the catalogue's
  `minimum_floor_percent` that no unexpired `TEST.coverage-floor` exception covers (with `check` unset or `minimum`). With `--report`
  (only where the tool has no floor setting) it compares the report's line coverage with the floor; a missing or unreadable report
  is a finding. CI runs it after the full T1 and T2 run; the hook never does.
- `ratchet --repo-root <dir> --base <commit>` (`TEST.coverage-ratchet`): compares the event's files with `<base>` (the check
  entrypoint's resolved commit, [gate wiring](gate-wiring.md) "Scope and diff base"): an added line holding a pragma, a lowered or
  removed floor, and an added, changed or removed exclusion setting are findings unless an unexpired `TEST.coverage-ratchet` exception whose
  `path` matches the file covers that check (`check` unset, or `pragma`, `floor` or `exclusion`).

Both read `[[exception]]` entries from `proofs.toml`, treat an exception as unexpired through its `expires` date in UTC, apply an
exception without `check` to every check of its rule, and exit 0
when clean, 1 with `<file>:<line>: <rule>: <problem>; <fix>` per finding (line 1 for a file-level finding), and 2 on a usage error.
[The conformance cases](../assets/conformance-cases.json) with these rule IDs fix the verdicts every port gives.

## Structure and code rules

- **Dependency direction** (`STRUCT.dependency-direction`): Python import-linter layers; TypeScript dependency-cruiser
  `forbidden` rules (or ESLint `import/no-restricted-paths` where ESLint is kept); Go golangci-lint `depguard`; shell has
  no imports to judge, so the rule is `[[not_applicable]]` there with a reason.
- **Fan-out** (`FANOUT.*`): Python `gate/python_quality/fanout.py`; TypeScript `OXLINT.LIMIT.max-dependencies` carries
  `FANOUT.general`, and `FANOUT.large-module` has no TypeScript tool. Go and shell have none. A rule a pack cannot carry is
  a `[[not_applicable]]` exclusion with that reason, and Step 5 shows it as unbounded fan-out the owner accepts.
- **Python-only families**: `PYQ*` (subprocess seams, dynamic imports, class size) and `PYS*` judge Python only. Go's
  subprocess rule is the forbidigo `exec.Command` row; TypeScript has no subprocess-seam or dynamic-import rule.
- **Placeholder bodies and product mocks** (`CODE.no-placeholder-bodies`, `CODE.no-product-mocks`): every pack ships a
  placeholder checker, and Python, TypeScript and Go a product-mock checker; shell has no mock library to judge.
- **JavaScript-only code**: `.js`, `.jsx`, `.mjs` and `.cjs` files bring `OXLINT.*` and, with a tracked `package.json`,
  `PRETTIER.*`; `TSC.*` applies only with TypeScript sources and is otherwise `[[not_applicable]]` with
  `{absent = ["*.ts", "*.tsx", "*.mts", "*.cts"]}`.

## Reference implementations

Each pack has one folder under `assets/implementations/` in its checks-home layout: `gate/` with the pack's checkers and validator,
checker tests in the pack's test form, and a `guide.md` with the same sections (layout, validator, checkers, tests, adapting):
[Python](../assets/implementations/python/guide.md), [Go](../assets/implementations/go/guide.md),
[TypeScript](../assets/implementations/typescript/guide.md) and [shell](../assets/implementations/shell/guide.md).
Ship the validator in the recorded implementation language ([validator contract](validator-contract.md)): Python, Go and
TypeScript ship their own; a shell-only repository ships the Python one (standard library only) under principle 10, or the Go one
when the repository already has a Go toolchain. A pack's third-party dependencies (the Go module's, the TypeScript `gate/` workspace
package's `smol-toml` and `typescript`) live in the checks home's own manifest and lock, never the product's.
