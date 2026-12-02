# Structure and naming label guide

Version `@6`. Each case is one code-proposed file or name pair, built exactly as
`lib/structure-naming.ts` builds it: `kind-candidates` and `consumer-candidates` propose files and
`name-pairs` proposes pairs. A labeller sees the case's state, the questions it is labelled for and
this guide; never Jev's scores, the sampling stratum or another labeller's label. For each question
give 1 when the violation the question asks about is present, else 0, the rule ID that decided it
and a one-sentence reason that cites the state. A `same_thing` labeller reads the source at the
pair's commit.
`abstain` with a reason is allowed when the state cannot decide; it never counts.

## Rules per question

Each rule quotes the question's criteria in [questions.json](questions.json).

- T1 `technical_kind_grouping` (one code-proposed file in a technical-kind folder, asked as the
  `own_capability` question; shadow mode):
- Yes: The file serves one capability or domain: the symbols in `file` model, call or serve that
    capability's records or workflow, and every importer in `importers` sits in that one capability.
    This includes a record type in a technical-kind `folder`, such as `models`, whose only importers
    sit in one capability's folders, and a file in a `services` folder whose functions run steps of
    one capability's workflow and whose importers sit only in that capability.
- No: The file is shared by several owners or has no domain of its own: a shared contract or type
    whose `importers` sit in several capabilities, such as a base record class or an event schema; a
    generic helper with no domain, such as string, path, retry or logging helpers; code in a
    repository that is one capability as a whole, such as a single-purpose tool whose every module
    serves the same job; or the kind folder's own infrastructure, such as a base class or registry
    that the other files in `folder` build on.
  - The council's guide for the labelled files is
    [questions/technical_kind_grouping@4c0679065dfc0ffd22fcf232d69fe3990387e0881b46eca8520b663ed2b7338c.md](questions/technical_kind_grouping@4c0679065dfc0ffd22fcf232d69fe3990387e0881b46eca8520b663ed2b7338c.md).
- H1 `home_folder` (one code-proposed changed file with its current folder and the folder the code
  index places nearest it; label the correct option key, `current` or `alternative`; shadow mode):
  - current: `file` serves the capability shown in `folders.current`: its symbols model, call or run
    the records or workflow that the members listed there define, or `file` and those members are
    both generic mechanics such as string, path, retry or logging helpers. This includes a helper
    with a generic-sounding name whose signatures use records, constants or rules defined by the
    members of `folders.current`. Not for a file that only shares a file name, class shape or
    vocabulary with those members while its own records belong to `folders.alternative`.
  - alternative: `file` serves the capability shown in `folders.alternative`: its symbols model,
    call or run the records or workflow that the members listed there define, or `file` and those
    members are both generic mechanics such as string, path, retry or logging helpers. This includes
    a helper with a generic-sounding name whose signatures use records, constants or rules defined
    by the members of `folders.alternative`. Not for a file that only shares a file name, class
    shape or vocabulary with those members while its own records belong to `folders.current`.
- H2 `home_folder_fits` (the same file; 1 when either listed folder is its home, else 0):
  - Yes: One listed folder's members define the records or workflow that `file`'s symbols model or
    run, or `file` is generic mechanics and one listed folder holds generic mechanics. This includes
    a file whose name matches the members of one folder while its records belong to the other.
  - No: `file` serves several capabilities at once, such as symbols that model the records of two
    unrelated capabilities in one file, or its symbols belong to a capability neither listed folder
    holds. This includes a file whose symbols are only re-exports or configuration with no records
    or workflow of its own.
  - Label H2 first; when H2 is 0, label H1 `abstain` with the reason "no listed folder fits".
- N1 `same_thing` (one name per concept, asked per name pair in both orders):
  - Yes: Both names denote one thing in this repository: every use of one could be renamed to the
    other without changing meaning, and no owner, contract, mechanism, unit or third-party API sets
    them apart. This covers an alias binding used interchangeably with its target, a retired name
    still used for the renamed thing, and a constant whose name uses a different term from the value
    it holds where the two terms mean the same thing.
  - No: The names denote different things a reader must keep apart: a limit or target and the
    component that enforces it; an adapter and the external object it wraps; the two members of a
    pair, such as rows and columns; equal values with different roles, such as a timeout and a retry
    count that both hold 30; or one name is a third-party API name the code must match.
  - The council's guide for the labelled pairs is
    [questions/same_thing@2e2ce79b96ecbd3845dd3ca5c7199d94a9154a02b6b45a929aa0a6b5abf8cf39.md](questions/same_thing@2e2ce79b96ecbd3845dd3ca5c7199d94a9154a02b6b45a929aa0a6b5abf8cf39.md).

- C1 `consumer_placement` (one code-proposed runnable file, asked as the `kind` Choice in two
  option orders; a finding is mean P(`finished_tool`) at or above the threshold):
- `finished_tool`: A dashboard, report tool or operator console that people run to view or operate
    on what the package produces: it loads the package's results, runs or stored data and shows them
    as pages, tables, charts, a printed report or interactive commands.
- `package_cli`: The package's own command-line or server entry point: it parses subcommands or
    serves requests that start the package's main job, such as running, building or serving what the
    package does.
- `support_script`: A fixture generator, test executable, migration, build or packaging script: it
    prepares test data, runs tests, changes a schema or builds a release for the developers of the
    package.
- `library`: Code other code is meant to import: classes and functions that callers use, with at
    most a small demo or self-check under a main guard.
  - The council's guide for the labelled files is
    [questions/consumer_placement@31be02f8c00a9c93816db0777cfcf5fa4e66536b4f0e3838db201f92f9592038.md](questions/consumer_placement@31be02f8c00a9c93816db0777cfcf5fa4e66536b4f0e3838db201f92f9592038.md).

## Shared rules

- X1. Deterministic checks own banned words, versions or dates, ecosystem casing, a child repeating
  its parent, plurals, test placement and import direction: these never make a label 1.
- X2. Judge only the supplied revision; a rename or commit message is not proof of either name.
- X3. Missing or truncated evidence (`evidence_limits`) is not evidence of absence. When the state
  cannot decide, abstain with the reason instead of guessing.
- X4. A mechanism name is the name of the mechanism the folder implements (`process_checks`
  implementing process-compliance checks); keeping it is never an N1 finding by itself.
- X5. Runtime data inside code, entry modules below a package's top tier and code repeated
  across folders are deterministic checks (STRUCT.runtime-data-placement,
  STRUCT.entry-point-placement, STRUCT.overlapping-responsibilities), not questions; they never
  make a label 1.

## Worked examples

- T1, label 1: `src/pages/`, `src/api/` and `src/utils/types.ts` for runs beside a `quality/`
  feature folder holding the same roles.
- T1, label 0: `harness/` holding one harness definition and the per-harness extraction keyed off
  it.

## Cases and sampling

- Cases come from first-parent history of raidar, scout, enaible-analyzers and oh-mi-pi-config:
  one row per introduced unit, from the commit that introduced it (`base` = first parent).
- Jev scored every case once; per question the labelled sample is the 60 highest scores, 30 drawn
  at random between the 90th percentile and that cut, and 30 drawn at random below the 90th
  percentile. `thresholds.json` records each stratum's population for weighted estimates.
- The tuning unit is `<repo>:<folder>`, recorded as `unit_rule`.
- `same_thing` cases are 160 code-proposed pairs sampled across 7 repositories plus 40 synthetic
  pairs; their tuning unit is the repository.

## Labels

- First pass: Claude labels every sampled question blind. The innovation council then reviews the
  complete label set in batches, blind to scores; Claude arbitrates each disagreement blind to
  scores and records `confirmed: individual` and `blind: true` (provenance `arbiter`).
- Each decision's version key hashes `{question, state, model}` (compact sorted-key JSON).
  A yes means the named violation is present. Every yes blocks merge.
