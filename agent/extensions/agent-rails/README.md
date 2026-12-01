# Agent rails

An omp extension that gates what agents may edit, run, commit, push and merge in each repository
that opts in. A repository opts in by having `.agentrails/config.json` in its main checkout; in any
other repository the extension does nothing.

## Install

Work from the oh-mi-pi-config checkout omp loads at `~/.omp`. Install uv, Go 1.26.10 and the Bun
version `package.json` pins in `packageManager`, then run:

```bash
bash scripts/install-quality-gates.sh
```

Restart omp sessions after the extension changes: running sessions keep the old rails.

## Use

In an omp session inside a repository with a GitHub origin, run `/agentrails onboard`: the agent
runs the setup skills and records each section. When its turn ends with every section recorded,
the Q&A form opens, preset to the recommended answers, that also asks for the budget and exemption
approvals the tests section needs, then writes `.agentrails/config.json`. A refused config shows
the form again with the engine's problems. `/agentrails configure` opens the same form: after a
cancelled first form, and later to change the answers.
The rails run from the first `/agentrails onboard` in a session; an invalid
config refuses ordinary work until the owner fixes it.

The owner types these lines in the main session to write exceptions and approvals:

```text
$approve exception <RULE> <path-glob> [check=<check>] -- <reason>
$revoke exception <RULE> <path-glob> [check=<check>]
$approve approval <budget|ratchet|skip|exemption> <target> -- <reason>
$revoke approval <kind> <target>
```

The NUC `ci-gate` runner reads nothing from this config: a repository declares its gate in
`.devcontainer/devcontainer.json` under `customizations.ci-gate` (see the repository readme).

Run the engine with `UV_PROJECT_ENVIRONMENT=<checkout>/.venv-engine uv run --project engine
guardrails --help`, as the rails do (`lib/engine-run.ts`); each subcommand has its own `--help`.

## Limits

The rails scan shell text, so obfuscated commands can evade them. Keep server-side protection: a
default-branch ruleset and a required gate status only the gate identity can post.
