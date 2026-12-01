# Rule contract mapping

## Objective

Translate every catalogue rule into an exact target-stack enforcement obligation with exactly one owning control, and order the build.

## Required actions

1. Read every entry in [the rule catalogue](../assets/guardrail-rules.json). It is the setup-time specification: each `contract` is
   binding semantics, never a category. `kind` is `tool`, `bespoke` or `process`; `applicability` is `always` (every stack) or
   `conditional` (applies when its construct exists: the language, a verification surface, property tests, golden files,
   mutation testing as a mutation tool the target already pins or a `mutation`-tagged later job, never a tool only setup's adapter pins);
   `evidence_kind` sets the enforcement point ([validator contract](validator-contract.md)). A contract with `languages` entries
   holds each language's semantics: implement the entry for every language the target maintains; a maintained language with no
   entry maps the shared semantics to its own, and that mapping is a Step 5 decision.
   Once a rule is enforced, its checker and canaries carry the contract; the catalogue is never copied into the target.
2. Map every ID to its target construct, checker or configuration, exact setting, scanned paths, exclusions and the deterministic
   points that run it, with each value at its native home ([design principles](design-principles.md), principle 3).
   A `conditional` exclusion needs Step 1 evidence that the construct is absent and explicit owner approval; with no mutation
   testing, `TEST.mutation-sensitivity` takes `{absent = [<the tool's config-file globs>]}`, or, for a tool configured only in a
   manifest (a Go `tool` directive, a dev dependency), a `{command, expect}` probe showing the manifest and lock name none. Language
   families apply per [tooling families](tooling-families.md) "Applying a family".
3. Map `STRUCT.dependency-direction` to a layer-edge allowlist, `STRUCT.folder-placement` to path ownership,
   `NAME.conventions` to path and symbol patterns and `TEST.placement` to owner paths, each at its principle 3 home.
   Unmapped edges and files fail; unmapped boundary-test (T2) files fail.
   Apply [structure and naming](structure-and-naming.md), and for a tier that installs the structure guidance skill,
   [agent guidance](agent-guidance.md) "Checked paths".
4. Map test-evidence rules per [test evidence](test-evidence.md): budgets to normalised run reports and recorded per-machine limits,
   growth and duplicate rules to base-ref comparisons, isolation, evasion, mocking and seed rules to adapter source patterns.
5. Map `GATE.enforced`, `GATE.parity` and `GATE.self-check` to the deterministic points the repo uses per [gate wiring](gate-wiring.md).
   Map `GIT.required-checks` per [host protection](host-protection.md).
6. For tool rules, record selector, limit, exceptions and pinned version per [tooling families](tooling-families.md).
7. Give every owning control (a tool, a checker, the test runner) exactly one outcome from Step 1's rule-ID evidence. The rule ID is the
   unit of coverage; its ID prefix is naming only, so a `TEST.*` rule an existing Python checker holds belongs to that checker:
   - `keep`: checkers a deterministic point runs already enforce every rule ID, list files from Git and apply no baseline.
   - `grow`: the repo can hold the rules (its own checker scripts, a configurable tool or its test runner), but a rule ID is absent,
     a checker applies a baseline, walks the disk, scans too narrowly or no deterministic point runs it.
     The fix is a repo change in the repo's own style, with its own tests, that adds the rules, deletes the baseline or wires the checker
     in; formerly baselined findings become that control's findings, fixed at Step 6 for the approved scope (principle 5).
     A commit-time checker that judges untracked or unstaged files is a `grow` fix to read the index, and its tests that assert the
     opposite are rewritten to prove it. A tool that discovers files on disk (mypy package mode, pytest `testpaths`) is a `grow` fix
     whose check entrypoint passes it the index-listed files ([gate wiring](gate-wiring.md) "Scope and diff base"); one that cannot take
     a file list is an action 12 design conflict with a recommended change, never kept silently. Once the change merges, it is `keep`.
   - `add`: the repo has no capability for the rules yet. Add a native tool config or a repo checker, with positive and negative fixtures.
   A control Step 1 marked `agent-made` is `keep` or `grow` unless the owner chooses to remove it at action 12;
   removal deletes that control and makes its rules `add`. Recommend `grow` for an `agent-made` control an enforcement point runs
   and that lists files from Git; recommend removal when it cannot hold its rules or exists only to serve the
   earlier agent tool, and say which.
   Record each `add` or `grow` control's implementation language: a runtime Step 0 found; another is a Step 5 decision with a reason
   (principle 10). Never offer a duplicate checker as the route when the owner declines a `grow` change (principle 2).
8. `SECURITY.dependency-audit` is always `keep` or `grow`: any repo can hold an audit. It is `keep` only when a checker run by
   the hook and CI points meets the catalogue contract for every Step 1 lock file and manifest ([dependency audit](dependency-audit.md)).
9. A baseline of waived findings in the repo's own tools (Ruff, mypy, tsc, oxlint, golangci-lint, ShellCheck) is a `grow` fix,
   never an accepted state.
10. Every Step 1 boundary finding is a `grow` fix: delete in-repo stubs, copies and shims of third-party code and any checker
    exemption for them; scope a checker that reaches third-party code to owned files; move third-party imports and upstream workarounds
    into the owned adapter, citing the upstream issue; make tests pass a substitute for the owned
    interface in through a production input, never patch it.
11. Order the build list: the skeleton (`proofs.toml`, the validator, the hook entry, the CI validator job), then each `add` and `grow`
    control in dependency order. Build every rule with a shipped implementation for the stack: a tool row of a family that applies, a
    catalogue `reference` script or a [Go implementations](../assets/implementations/go/guide.md) checker for the target's language. A rule
    may stay unbuilt only when none exists for the stack and building one exceeds this run; it is `blocked: not built` with that reason,
    listed at action 12, setup then ends `incomplete` and a rerun resumes at Step 3. Record deviations as unresolved decisions, not
    passes. Reuse existing ownership and runner policies. Existing names bind only existing files: every added path meets
    `NAME.conventions` and the checks home ([structure and naming](structure-and-naming.md) "Verification code"); moving existing
    checkers into it is a `refactor` decision at action 12, never required.
    Write the per-control outcome, rules, language, evidence, value homes and build order to `state.json` `map` and run `run_state.py check`.
12. Before Step 3 builds anything, present the verification design in one message, each item with its recommendation:
    1. the check entrypoint, the checks home with its responsibility sub-packages, and each control's implementation language;
    2. the CI jobs and where they run;
    3. the tier mechanism;
    4. each `agent-made` control: keep, grow, or remove it so its rules become `add`;
    5. the build list in order, with each control's finding counts from a check-only run of the target's existing tools and the configs
       `propose_tool_configs.py` proposes, in a temporary clone under the candidate root (Step 3 reuses it), and `unknown` for a control
       that needs a new checker; counts are evidence only, and which fixes land is decided at Step 5;
    6. each existing gate behaviour that conflicts with a skill rule (for example a commit-time check that judges untracked files),
       with the recommended `grow` change;
    7. every pending decision that changes what Step 3 builds (a rule scope wider than its contract, a fix class);
    8. each rule left `blocked: not built`, with its reason, so "Accept" covers it.

    Ask exactly: "Accept this verification design, or revise it?" **STOP** until the owner replies. "Accept" approves every
    recommendation shown; a revision updates `map` and the design is shown again. Record each answer in `state.json` `decisions`.

## Done when

- Every catalogue ID has an implementation, an evidence-backed conditional exclusion, or a blocker.
- Every control has exactly one outcome (`keep`, `grow` or `add`), every rule ID has one owning control, and the build list is ordered.
- No applicable rule is represented solely by prose, an instruction, a tool name or an untested config.
- The owner has accepted the verification design, or the run waits at action 12.
