# Run state

A setup spans several sessions (units land and merge one by one), so the run keeps its working state in the target's
`.proofs/` folder, excluded from Git. No gate, checker or CI job reads it; anything enforcement needs lives in a native config or
`proofs.toml`. Temporary clones, candidate code, fixtures, tool caches and command output stay in the candidate root outside the checkout.

## Commands

- `python3 <skill>/scripts/run_state.py init --repo <target>` (Step 0; expect exit 0): creates `.proofs/` with its agent guard,
  appends `/.proofs/` to the Git exclude file when absent, and starts `state.json`; `"resumed": true` means one already existed.
- `python3 <skill>/scripts/run_state.py check --repo <target>` after each step writes its keys (expect exit 0; exit 1 lists each problem).
- `python3 <skill>/scripts/run_state.py finish --repo <target>` (Step 7; expect exit 0): it fails on any `pending` decision or
  placeholder, then deletes `inventory`, `dry_run` and `proposal` and prints the kept keys, the `blocked` decisions whose
  `subject` is a catalogue rule ID (`blocked_rules`), every other `blocked` decision (`blocked_other`), every unit not
  `landed`, every unit with `open_work` above 0, and `status`: `complete` when there are none, else `incomplete`.

## `state.json`

One JSON object with `"schema": 1`. Each step writes only its own keys; any step adds to `decisions`, where a new or re-confirmed
decision replaces any entry with the same `subject`, whatever its status. The rollout scope's subject is `scope`.

| Key | Step | Content |
| --- | --- | --- |
| `target` | 0 | Git root, base ref or `null`, stack and runtime evidence, OS, CI provider, protected paths, candidate root |
| `scope` | 0 | The scopes offered and exclusion candidates with origin evidence |
| `modes` | 0 | `greenfield`, `adopt` and `extend` as they apply |
| `inventory` | 1 | `inventory_controls.py` output, each control's status, rule-ID evidence, gaps and the `baseline` result per check and test |
| `map` | 2 | Per control: outcome, rule IDs, implementation language, rule-ID evidence, value homes, build order, blockers |
| `dry_run` | 4 | Per scope: findings by rule, control, path and fix class, regressions, landing states, costs, estimates, unknowns |
| `proposal` | 5 | `scope` (`mode`, `base_ref`, `paths`), then `minimal` and `full`, each a candidate `root`, `paths` and ordered `units` (control, paths,
landing state) |
| `decisions` | 0-6 | Entries of `subject`, `status` (`pending`, `approved`, `blocked`), `detail` and `date` (`YYYY-MM-DD`) |
| `units` | 6 | Each unit in landing order: `control`, `status` (`planned`, `landed` or `held`), `open_work` (open findings), PR URL or commit, merge state |

A decision raised before Step 5 is `pending`, its `detail` the draft or recommended value, and the owner answers it at Step 5,
except a design decision answered at the Step 2 checkpoint, recorded `approved` and asked again at Step 5 only when Step 4
changed its evidence;
an `approved` detail is the owner's words; a `blocked` detail names what the chosen tier cannot land and why.
A value is evidenced or `unknown`; placeholders (`TBD`, `TODO`, `n/a`, `<...>`) are never written.
A rerun inventories the repo fresh and re-derives each prior `pending` decision at the step that raised it: it replaces the entry
with the same `subject` when the evidence still supports it and deletes it when it no longer does, so each subject has one entry.
Other prior decisions are re-confirmed with the owner at Step 5.
Step 6 moves each lasting decision to a tracked home (`proofs.toml`, a native config or `CODEOWNERS`).
