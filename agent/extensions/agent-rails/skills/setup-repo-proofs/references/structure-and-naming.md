# Structure and naming

A path shows its owner and dependency direction; a name says what a thing holds or does, with one name per concept.
The catalogue contracts (`STRUCT.*`, `NAME.*`, `RENAME.residue`) define each check, including the
child-repeats-parent tokens and the event scope ([gate wiring](gate-wiring.md) "Structure checks").
[House style](../assets/conventions/house-style.json) holds the banned words, casing patterns, `v<N>` patterns and catalogue plurals;
the [language and tooling packs](../assets/conventions/) hold ecosystem casing, fixed names, test layout and the agent-skill layout.
These rules fill in what the maps and patterns a structure checker reads must say.
Judgment no check can make lives in the installed structure guidance skill ([agent guidance](agent-guidance.md)).

## Structure

- Tiers are folders: contracts, shared types and parsing low; entry points high. Import only from lower tiers.
  Rule: `STRUCT.dependency-direction`.
- Code two siblings need moves to the lowest tier both read, never imported across. Rule: `STRUCT.sibling-isolation`.
- A part lives under its one owner; a second reader moves it to a shared lower tier. Rule: `STRUCT.single-owner-placement`.
- Tests follow the language pack's placement; test data (fixture files, golden files) sits beside the tests loading it, and
  shared fixtures and support code sit under the declared `[layout]` folders. Rule: `TEST.placement`.
- An agent-skill folder's path map is the tooling pack's `agent_skill_layout`, never a hand-set subset. Rule: `STRUCT.folder-placement`.
- Generated output and run artifacts live outside the checkout or behind ignored links. Rule: `STRUCT.folder-placement`.
- A package's own run-time data (files it loads from its folder) maps to that package's owner;
  operator- or user-edited data maps to a root folder. Rule: `STRUCT.folder-placement`.
- Instruction files (`AGENTS.md`, `CLAUDE.md`) may sit in any folder, test roots included; placement checks never flag them.
  Rule: `STRUCT.folder-placement`.
- Never create an empty folder for a planned layout; it arrives with its first file. Rule: `STRUCT.folder-placement`.
- Greenfield placement applies from the first file; brownfield additions never require existing code to move.
  Rule: `STRUCT.folder-placement`.

## Verification code

- Setup's checkers, check entrypoint and shipped validator form one owner, the checks home: an existing checker package, else
  `gate/` at the repository root in the implementation language Step 2 recorded; never the product package or a flat scripts
  folder. A runtime principle 10 adds for what the native language cannot parse (the validator in a shell-only repository) lives
  in the same checks home under its responsibility. Rule: `STRUCT.folder-placement`.
- Inside it, one sub-package per responsibility named for the rules it owns (structure, language quality, test evidence,
  dependency, proof, in the pack's form below); code two responsibilities read sits at the checks home root.
  Rule: `STRUCT.sibling-isolation`.
- The check entrypoint is the one file the hook, CI and canaries name; it calls every other runnable checker.
  Rule: `STRUCT.folder-placement`.
- A checker module is named for what it judges, never with a `check-` or `check_` prefix. Rule: `NAME.conventions`.
- Each control's fixtures sit in `fixtures/<control>/<scenario>/` beside the checker tests that load them; in Go the checker
  package is the control, so they sit in its `testdata/<scenario>/`.
  Rule: `TEST.placement`.
- Each language pack's form (checks home; entrypoint; responsibility and module names; checker tests, `<tests>` its placement `root`):
  - Python: a `gate/` package; `gate/__main__.py`, run as `python -m gate`; `python_quality/`, `test_evidence/`,
    `lock_parity.py`; `<tests>/gate/<responsibility>/test_<module>.py`.
  - Go: a `gate/` tools module with its own `go.mod`; `gate/cmd/check/main.go`, other mains in `cmd/<name>/`; `goquality/`,
    `testevidence/`, `lockparity/lock_parity.go`; `<module>_test.go` beside each package.
  - TypeScript: a `gate/` workspace package; `gate/main.ts`, run by its `check` script; `typescript-quality/`,
    `test-evidence/`, `lock-parity.ts`; `<module>.test.ts` beside the module.
  - Shell: a `gate/` folder; `gate/check.sh`; `shell-quality/`, `test-evidence/`, `lock-parity.sh`;
    `<tests>/gate/<responsibility>/<module>.bats`.
  - A repository whose tests of that language sit elsewhere (TypeScript under `<tests>`, Python beside code) mirrors the
    checks home there instead. Rule: `TEST.placement`.
- A brownfield checker outside the checks home stays where it is unless the owner approves moving it as a `refactor`
  decision; every file setup adds follows this section. Rule: `STRUCT.folder-placement`.

## Naming

- Folder and module names are singular nouns for their concept or tier (`capability`, `engine`), in the pack's casing.
  A pack with no `file` or `directory` casing (TypeScript, shell, Go files) imposes none: the target's naming patterns come from
  the casing its existing files of that language share, recorded at Step 5 as the check's setting. Rule: `NAME.conventions`.
- Plurals name only a catalogue of same-kind items addressed by name (house-style `catalogue_plurals`). Rule: `NAME.conventions`.
- No grab-bag or status words (house-style `banned_words`); shared code goes in the lowest tier, named for its content.
  Rule: `NAME.conventions`.
- Name by behaviour, never version, date or ticket (`test_base_comparison`, not `test_policy4`). Rule: `NAME.conventions`;
  test files: `NAME.test-files`.
- Dates only name time-ordered records such as decisions and reviews. Rule: `NAME.conventions`.
- Never version code modules; versions exist only as `<name>/v<N>` (house-style `versioning`). Rule: `NAME.conventions`.
- A pack's `directory` casing applies only to directories holding its `package_marker` when it declares one, or holding the pack's
  files when it sets `package_files`. Its fixed files and
  folders are names naming checks never flag; none is required to exist. Rule: `NAME.conventions`.
- A file matching a pack's `test_like_patterns` but none of its `test_patterns` is a near-miss test name; the fix names the matching
  `test_patterns` form. Rule: `NAME.test-files`.
- Code files use the language pack's casing; non-code asset ids use house-style `asset_id` casing. Rule: `NAME.conventions`.
- Greenfield naming applies from the first file: every initial path is new. Rule: `NAME.conventions`.
- A rename changes every use in one change with no old-name alias, retiring the whole renamed name (`gate_effort`), not each word.
  Rule: `RENAME.residue`.
