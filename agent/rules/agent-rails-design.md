---
repeatMode: once
condition: ['.*']
scope:
  - 'tool:edit(**/agent/extensions/agent-rails/**)'
  - 'tool:write(**/agent/extensions/agent-rails/**)'
  - 'tool:ast_edit(**/agent/extensions/agent-rails)'
  - 'tool:ast_edit(**/agent/extensions/agent-rails/**)'
---

# Agent rails: agent rules

Follow these when changing agent-rails, its skills, `guardrails`, the rails or the repo config
schema. A change that conflicts with one needs the owner's explicit decision first.

- Enforce in this order: deterministic code, then a Jev decision from a fixed action set, then agent
  instructions only for what neither can decide.
- Give each `.agentrails/config.json` section exactly one writer. Extension code writes the config
  only through `lib/config-writer.ts`; `lib/trust.ts` refuses every agent write.
- Check and design only code the repository owns; exclude third-party code at the boundary with
  origin evidence. When changing scope, typing or adapter code, see principle 7 in
  [Design principles](skill://setup-repo-proofs/references/design-principles.md).
- Local Sol reviews PRs automatically. Quality checkers run at commit. The repository hook runs
  `commands.commit` once. Repo tests prove repo checkers; guardrails tests prove harness checkers.
- Commit checks judge the whole staged diff, every path, segment and definition it adds or
  modifies. A finding on a file the change did not touch reports only what the change introduced. A
  full-repository scan (`check --all`) runs only on the owner's request; the dependency audit alone
  checks every lock file at each commit and CI run.
- Put language facts (extensions, test patterns, entry modules, adapter vocabularies) in
  `engine/data/`, read through `foundation/conventions.py`, never in code.
- A rule's limit goes in its catalogue `contract.limits`.
