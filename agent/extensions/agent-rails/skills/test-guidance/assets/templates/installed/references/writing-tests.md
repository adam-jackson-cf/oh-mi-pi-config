# Writing tests

Read this when writing, changing, moving or deleting a test.

## Tiers and assertion owners

- Choose a test's tier from its design first, what it drives, then check its cost fits that tier.
  Speed alone never moves a test: a fast boundary test stays T2, and a slow in-process test is a T1 test to fix.
- T1 (untagged) exercises outcomes through public entry points with isolated in-memory state.
  Use unique temporary directories for file behavior. Keep processes, network, real clocks and sleeps out of
  setup, execution and teardown. Run the full tier locally and at commit under a strict wall-clock budget
  (default at most two minutes, or an owner-approved measured local limit). Profile individual tests over
  100 ms when the repository has no per-test guidance.
- T2 (`boundary`) exercises offline processes, builds, transports, seams and journeys. Run affected T2 at
  commit, with full T2 as the fallback when impact is unclear. Run full T1 and full T2 in pinned clean-room
  CI once per ready PR revision. CI runs the coverage floor and dependency audit and measures and reports
  elapsed wall time against the approved budget (default target at most five minutes). Hang timeouts are separate.
- T3 runs only post-merge, on schedules or on release tags, and never blocks merges. Use `live` for external
  services, `exploratory` for nondeterministic runs, `mutation` for mutation testing and `load` for soak,
  stress or performance. Use the first tag in that order when several apply.
- Fix test cost before considering a deferral. An owner-approved deferral keeps the design tier. Record
  the test ID, reason, cost or prerequisite, later run or return plan, and review date in `Repository decisions`
  or native runner config. Keep approval records out of comments. Report a deferral that makes required
  selection incomplete as a mechanism gap.
- Give each assertion one owner. T1 owns the exact values of each input class; a T2 test asserts what crosses the boundary,
  with one representative value per path; a T3 test asserts trends or thresholds. A T1 and a T2 test of one value are not duplicates.
- Add a T2 journey only when the outcome crosses a process, build or UI boundary that no existing T2 test proves.
  A new rule behind an existing boundary gets T1 cases; when an injected clock or runner lets T1 test the wiring, add no T2 case.
- On a move, move its fixtures and test data too, into the homes the skill's layout and fixtures lines name, and delete
  the superseded copy.

## Choosing cases

- Start from the requirement. Name the user path and a realistic input for each case; drop impossible cases.
- Write one case per behaviour and per input class that changes the outcome. Each side of a threshold is its own class:
  test just below it and exactly at it.
- Cover user-reachable errors, side effects and preserved neighbours. For an adapter, cover success, failure, timeout and malformed replies;
  for a gate or checker, prove both acceptance and refusal.
- Extend an existing scenario before adding one. Prefer no new test to a bad test.
- Never write wiring-only cases (asserting only that one part called another, with no observable outcome), fake echoes,
  tests of private details, or tests that pin only a fixed value or changed text.
- For a bug, cover representative members of the failure class and report whether existing tests protected the broken rule.
- Show each new or changed behaviour's test failing on the pre-change code, then passing after the change.
  A test added for behaviour the code already has cannot fail before; show it failing against a deliberate temporary break
  of that behaviour, then undo only that break.

## Writing outcome tests

- Drive the public entry point (anything a package exports, including exported types and fields) with realistic inputs.
  Call internals only through it (property tests excepted); copy the import path sibling tests use for the same name.
  If a changed area's entry point is unclear, ask the user which interface its callers use, and never test a guessed
  private function.
- Derive the expected value from the requirement, never from the implementation.
- Imagine two edits: a harmless refactor must leave the test green, and breaking the claimed behaviour must fail it.
  Rewrite or delete a test that fails either check.
- Assert returns, records, exit codes, files, messages and errors callers branch on (by type or stable code).
  Never assert private state or call counts. When only a message tells two errors apart, match its stable part and report the gap.
  When a lint rule requires `match=` for a broad exception type, match the error's stable part.
- Share a recorded or local substitute for an external boundary through the support code like any helper.
  It implements the production adapter's interface and reaches the code through a production input;
  never copy one substitute into each test that needs it.
- Supply time, randomness, IDs, process runners and external clients through production inputs. An input with a production default
  is a production input; adding one is a design change to justify in the PR. Never add test-only flags, variables or hooks to production code.
  Code nothing in production calls and no declared entry point exports (manifest entry, `__all__`, package index
  re-export, a capitalised name in a Go package outside `main` and `internal/`) is unused: report it instead of adding inputs to it.
- Count fixed steps instead of sleeping. For a threshold the change touches, cover the step before it and the step at it;
  drive injected clocks with values exact in binary (integers, halves, quarters).
- Put a positive timeout on every process call and wait, on the object that waits, not only on the test.
- Keep files in a unique temporary directory. A test that touches user files points HOME and XDG directories at a temporary
  directory in its own fixture; no test may change a file under the real home directory.
- Reach coverage floors only with outcome or property cases or by deleting unreachable code; add no exclusions or no-cover pragmas.
  T1-only gaps do not prove code dead.
- Record a known uncovered defect by its issue ID in the pull request body or the issue, never as a code comment or a skip
  or xfail marker, and never by running it without an assertion.

## Names and placement

- Name each test for behaviour, condition and outcome; check the name matches what the test asserts.
- File names mirror the module or feature they test without repeating their folder's name
  (`tests/billing/test_refunds.py`, never `tests/billing/test_billing_refunds.py`) and carry no ticket, version or date tokens. Follow sibling tests.
- Group test files by feature or owning code area; one folder may hold every tier. Each file has one tier: tag a T2 or
  T3 file as the skill's tier lines show, leave T1 files untagged, and check placement with the runner's collect-only listing.
- Create a folder with its first file, never as empty scaffolding.
