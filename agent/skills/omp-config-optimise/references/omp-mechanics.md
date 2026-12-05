# OMP routing mechanics (verified)

Each item was observed on OMP 18.x on 2026-09-28. Re-verify when OMP updates;
the docs live at `omp://models.md`, `omp://settings.md`,
`omp://task-agent-discovery.md`, `omp://tools/task.md`, `omp://prewalk.md`,
`omp://vibe-mode.md`, `omp://advisor-watchdog.md`, `omp://magic-keywords.md`.

## Model and effort resolution

- `modelRoles.<role>` holds `provider/model[:effort]`. Custom agents reach a
  role through frontmatter `model: ["@role"]`.
- Task model precedence: `task.agentModelOverrides[agent]` → agent frontmatter
  `model` → parent session model.
- **A role's `:effort` suffix beats frontmatter `thinkingLevel`.** Verified by
  spawning an agent with frontmatter `low` and role `:high`; the child session recorded
  `thinkingLevel: high`. Keep effort only in `config.yml`.
- `defaultThinkingLevel` governs the main session. `auto` asks the `judge`
  role per prompt and can resolve up to `providers.autoThinkingMaxEffort`,
  which only accepts `xhigh|max`, so `auto` cannot be capped at medium. A
  medium cap therefore needs `defaultThinkingLevel: medium`.
- `ultrathink` raises effort for one turn only when thinking is `auto`.
- **`:off` is not "no reasoning" on `openai-codex/gpt-6-luna`.** It omits the
  effort field, so the server default applies: probes emitted encrypted
  reasoning and 65–110 output tokens, matching `medium`. `:minimal` clamps to
  `low`, the lowest reachable effort, which emitted zero reasoning on the same
  probes. Probe any new model the same way before trusting `:off`.
  `openai-codex/gpt-6.1-terra` differs: `:off` emitted 5 output tokens (answer only, no
  reasoning) on OMP 18.13.1, 2026-10-27; OpenAI documents `none` for Terra.

## Tasks and workflows

- `task.maxRecursionDepth` defaults to `1` on OMP 19.4.1 (changed from `2` on
  18.x) and is pinned to `1` in `agent/config.yml`: the main session can spawn
  subagents, and subagents have `task` stripped and `spawns` cleared at
  `depth >= maxRecursionDepth`. Same-agent self-recursion is also blocked by
  `PI_BLOCKED_AGENT`. Depth-2 peer spawning (`innovation-council`,
  `experiment-design`) requires `task.maxRecursionDepth: 2` or launching peers
  from the main session.
- `task.maxConcurrency` defaults to `32` and is set to `8` in `agent/config.yml`
  to mechanically cap concurrent subagents.
- `task.enableEffort` exposes per-spawn `effort: lo|med|hi` mapped onto the
  resolved model's lowest/middle/highest effort, clamped by `task.maxEffort`.
  The clamp is global, so a low `maxEffort` also caps council spawns.
- `tier.subagent` defaults to `"inherit"`, so subagents copy the parent's live
  `/fast` tiers; `agent/config.yml` sets it to `"none"` so background subagents
  use standard tier even when the parent runs priority.
  `task.agentServiceTierOverrides[agent]` (unset here) would override it per agent.
- `find.enabled` accepts `"auto" | "on" | "off"` (set to `"off"` in
  `agent/config.yml`). Setting `"off"` removes the session `find` tool from
  the built-in tool surface while leaving the `omp find` CLI command (used by
  `scripts/device_rollout.py`) unaffected.
- `compaction.keepRecentTokens` defaults to `20000` and is set to `48000` in
  `agent/config.yml`; `compaction.prepare` uses it as the recent-token retention
  floor for `soft` and speculative compaction. OMP 19.4.1 exposes no separate
  retention-floor setting for `handoff` or `shake` (remote v2 uses
  `compaction.v2RetainedMessageBudget`, default `64000`).
- Bundled agents without a role alias in their frontmatter (e.g. `reviewer`) ignore a same-named
  `modelRoles` entry and inherit the parent model. Route them with
  `task.agentModelOverrides[agent]: "@<role>"` (verified 2026-09-28).
- `task.agentPrewalk` / `prewalk.*`: start on one model, hand off to `@smol`
  at the first edit after a todo exists.
- `/vibe`: `fast` = bundled `sonic` (`@smol`), `good` = bundled `task`
  (`@task`); route through `task.agentModelOverrides`.
- Eval `agent()` / `workpool()` build run-time DAGs; magic keywords
  `orchestrate`, `workflowz`, `jevify` inject workflow contracts for a turn.
- `--plan-yolo` plans read-only, then switches to `--plan-yolo-into` (default
  `@smol`) to implement.

## Advisor

- This setup runs no advisor: `advisor.enabled` unset, no `modelRoles.advisor`.

## Files and runtime

- `agent/agents/` is a tracked directory in this repo; OMP loads agents from it directly.
- New tracked agents or skills need a `.gitignore` allowlist entry.
- Restart OMP after changing config, agents, skills, or extensions; running
  processes keep stale state. Task and eval preflight reload settings per
  spawn, but the main session's model and thinking are fixed at startup.
- Headless trials: `omp -p ... < /dev/null`. Without closed stdin, print mode
  waits on input and hangs when launched from another process.
