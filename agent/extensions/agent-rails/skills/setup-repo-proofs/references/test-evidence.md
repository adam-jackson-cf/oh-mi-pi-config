# Test evidence

Test rules read normalised evidence, never console text: a JUnit run report per tier and collect-only test IDs per tier.
The catalogue's `TEST.*` and `SURFACE.*` contracts define each check. Per-repo values (tier selectors, coverage floors, ownership
areas, layout, per-machine budgets) live at their principle 3 home ([design principles](design-principles.md)).
A test framework without an adapter gets one per [test adapter](test-adapter.md).

## Tiers

- Tier by what a test drives, then cost; never by duration alone. Untagged is T1.
- T1 (in-memory, `TEST.t1-isolation`).
- T2 (`boundary`): seam, integration and journey tests driving a local process, build, transport or loopback seam, mapped
  to ownership areas; unknown changed-code ownership selects all T2. Local tools are T2 however costly.
- T3, outside the hook and CI points, one later job per tag (first that fits): `live` (a service outside the machine),
  `exploratory` (non-deterministic), `mutation`, `load`. No T3 tests, no T3 job.
- The hook runs every T1 test except deferred ones and the T2 tests the change affects; CI runs the full T1 and T2 suite except deferred T2 tests.
  Budget timing (`TEST.budget.*`) blocks only at the hook; CI never measures or reports test timing.
- `deferred`: a T1 test over its approved limit after a speed-up fix, a T2 test over a limit the repo documents, or a T2 test
  needing a service, container or credential the hook or a required CI job lacks keeps its tag and adds `deferred`.
  A deferred T1 runs with T2 in CI, a deferred T2 on a later job (for an environment need, one that provides it).
  Its reason, and the limit it breaks or the environment it needs and the point that lacks it, live only in the `reason` of the
  owner-approved `proofs.toml` `[[exception]]` whose `path` is the test ID or its file, never in a comment. A T1/T2-by-design test only a
  release or on-demand job runs is an existing deferral, not T3.
- `TEST.tier-selectors`: `deferred` has its own selector; the runner config declares the tags; hook and CI commands hold the selection expression; no checker's
  source holds either. Reuse the repo's mechanism (markers, projects, build tags, Bats tags, a package map a gate reads;
  [language packs](language-packs.md)), else the tags
  above; a speed-only name (`slow`, `fast`) is a Step 5 conflict over the name. Until
  Step 5 decides, the draft tiers each such test by what it drives, and the pending decision's default replaces the marker with those tags.
- An existing mixed-tier file (`TEST.tier-selectors`) takes the highest tier any of its tests needs (T2 when one starts a process).
- `TEST.placement`, `NAME.test-files`: new tests sit with their owner (feature or code area). A required
  folder-per-tier layout is a Step 5 conflict; nothing moves.
- Golden file: a stored file a test loads as expected output (snapshots); `proofs.toml` `[golden]` names their `globs` and the
  `change_record` file `TEST.golden-change-record` reads.

## Budgets, growth and duplicates

- Limits stay provisional until the repo's first measure run confirms them; an unmeasured limit an instruction states is only a
  provisional seed. A documented T2 limit stays where it is; T2 has no blocking budget.
- A hang timeout (per test, package or invocation) or a CI job timeout is never a budget.
- Measure on an idle machine: a measure run made while another build, test or indexing job runs is not a baseline. Measure T1 wall clock apart from summed
  parallel durations. An overrunning test gets a speed-up fix, never a tier move;
  one still over is deferred only with owner approval, and budget checkers skip deferred tests.
- Growth and duplicate checks compare against the recorded base ref and detect added files and cases, including parameter rows.
  Fingerprints normalise local names in call paths and assertions and keep literal inputs, expected values and
  parameter rows, so cases on two sides of a threshold stay distinct; never rely on filename similarity alone.

## Coverage

- `TEST.coverage-floor`: one floor home holds a floor of at least the catalogue's `minimum_floor_percent` (95) for owned code, and CI's
  full T1 and T2 run fails below it. The hook never measures coverage: it runs only the affected tests, so its percentage means nothing.
- Step 4 measures the starting percentage. A repository below the minimum holds the rule `blocked` until its tests reach it; an interim
  floor is an owner-requested `TEST.coverage-floor` exception with `check = "minimum"` and an `expires` date, never the default.
- `TEST.coverage-ratchet` guards the floor and what it measures: an added pragma, a lowered or removed floor and an added or changed
  exclusion setting each need an unexpired `TEST.coverage-ratchet` exception naming the file and the check.
- Reach the floor with outcome or property tests or by deleting unreachable code, never with exclusions or pragmas.
  [Language packs](language-packs.md) "Coverage" names each pack's floor setting, report, pragmas, exclusion settings and checker.

## Verification surface

- A product that starts a process users drive (server, UI, daemon, interactive tool) gets a lever: one command performing launch,
  doctor, drive, evidence and cleanup, with per-instance ports and data in gitignored or temporary directories, killing only its
  own process group and keeping the evidence directory. `proofs.toml` `[surface]` names its command and arguments.
- A doctor failure prints the declared marker; a journey that meets it fails with that marker, never skips, and reports
  read the marker as blocked infrastructure, never as a product defect.
- Feature-map documents link the outcome tests or journeys that prove them. Journeys are deterministic T2 files that drive the
  product through the lever.
- A repo with no runnable app records an owner-approved `SURFACE.*` exclusion and proves outcomes with T1 tests instead.
