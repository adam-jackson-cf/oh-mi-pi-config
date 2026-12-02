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
the Q&A form opens, preset to the recommended answers (autonomy, required CI, gates, code-check
rules), then writes `.agentrails/config.json`. A refused config shows the form again with the
engine's problems. `/agentrails configure` opens the same form: after a cancelled first form, and
later to change the answers. Onboarding writes no merge policies and no judgment overrides:
`/agentrails merging` manages the merge policies and after-merge command, and
`/agentrails judgments` steps through each judgment's questions with what this machine logged.
A measured fast-tier budget needs no approval; raising one does, and the owner's yes to the
agent's `tests` rewrite records it.
The rails run from the first `/agentrails onboard` in a session; an invalid
config refuses ordinary work until the owner fixes it.

Before a Git commit, the extension runs the enabled staged path and harness checks, then
implementation integrity. The repository's pre-commit hook runs `commands.commit`.
If the hook reports `SECURITY.dependency-audit` findings, load `lib/rails_kernel.py` in the
Python eval kernel. Call `dependency_audit_findings(repo)` to collect the advisories and
`await triage_advisories(found, evidence)` with the cited evidence for each advisory.

Merges require an open PR with clean GitHub reviews, a local GPT-6.1 Sol review when enabled,
clean enforced Jev PR judgments, and the configured CI context green on the exact head when enabled.
The matching merge policy sets the method. The default method is rebase.

The owner types these lines in the main session to write exceptions and approvals:

```text
$approve exception <RULE> <path-glob> [check=<check>] -- <reason>
$revoke exception <RULE> <path-glob> [check=<check>]
$approve approval <budget|skip|exemption> <target> -- <reason>
$revoke approval <kind> <target>
```

The standalone NUC service configures gates in `repos.toml` and uses the repository's devcontainer
to provision the environment. For `ci-gate`, run `ci-gate submit OWNER/REPO SHA` and
`ci-gate wait OWNER/REPO SHA`. Use `ci-gate status OWNER/REPO SHA` and `ci-gate logs OWNER/REPO SHA`
to inspect the run. For `github-actions`, use `gh pr checks <number> --watch` and confirm the
required context on the exact head.

Run the engine with `UV_PROJECT_ENVIRONMENT=<checkout>/.venv-engine uv run --project engine
guardrails --help`, as the rails do (`lib/engine-run.ts`); each subcommand has its own `--help`.

## Limits

The rails scan shell text, so obfuscated commands can evade them. Keep server-side protection: a
default-branch ruleset and a required gate status only the gate identity can post.
