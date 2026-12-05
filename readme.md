# OMP Control Plane

This repository is the owner's curated control plane for Oh My Pi (OMP): a
small, explicit source of truth for how OMP plans, routes, reviews, and
completes work. It is an orientation document for maintainers, not an
installation guide or an exhaustive reference.

## Design

OMP loads guidance and enforcement in five tiers:

| Tier | Scope | Source |
| --- | --- | --- |
| 4 | Always on for the main session and every subagent | [Global rules](agent/RULES.md) |
| 3 | Main-session startup | [Execution permission](agent/AGENTS.md) and repository `AGENTS.md` |
| 2 | Progressive disclosure | Scoped rules, agent definitions, and skills |
| 1 | Judged enforcement | Standalone Agent Rails package |
| 0 | Deterministic enforcement | Agent Rails and the repo hook |

OMP's native provider discovers the Tier 2b user rules in [`agent/rules/`](agent/rules/)
from any working directory. They apply to every agent and consume prompt tokens only after a
trigger. The extension rule triggers on `edit`, `write`, and `ast_edit` in its tree.
The NUC deployment rule triggers on matching assistant text and shell commands.
Tier 2d exposes short skill descriptions in the prompt and loads skill bodies on demand.

`agent/config.yml` enables `agents-md` for canonical repository `AGENTS.md` files at main-session
startup and disables `claude-md` to avoid loading standalone `CLAUDE.md` symlinks.
The `agents` and `native` providers discover their standard skill directories.
The custom directories load `~/.agents/by-request` and give alternate `PI_CODING_AGENT_DIR`
profiles access to standard OMP skills from `~/.omp/agent/skills`.

The response-shaping extension (`~/.agents/response-shaping`, from the skills-directory repo)
supplies the completion-message rules.

`agent/config.yml` routes work through named `modelRoles`, so model choice
follows the job rather than ad hoc selectors. It also defines runtime defaults
such as edit diagnostics, task LSP, checkpoints, compaction, and managed skill
locations.

Routing follows the owner's standing preferences, recorded with the process
for revisiting them in `agent/skills/omp-config-optimise/`: Claude Opus 5.5
orchestrates and plans at medium reasoning or below; Claude Haiku 5.5 at high
reasoning implements delegated work; Claude Sonnet 5.5 designs; GPT-6.1 Sol
reviews; GPT-6 Luna handles simple actions. Apart from Haiku, high reasoning is
reserved for the `innovation-council` (Fable-led, with GPT-6 Astra and Gemini 4
Neon challengers) and `experiment-design` (Fable-led, Astra and Opus peers).

The `agy-cli.ts` extension registers the `agy` provider. It runs `agy -p` under the
user's own `agy` sign-in, so each device needs `agy` installed
(`curl -fsSL https://antigravity.google/cli/install.sh | bash`) and one interactive
`agy` login. agy runs its own file and shell tools, outside omp's rails.

## Ownership boundaries

OMP supplies bundled agents; this repository deliberately does not shadow them
locally. Its tracked custom-agent surface in `agent/agents/` is limited to
judgment and specialist roles: `kiss`, `designer`, `operator`, `verifier`,
`innovation-council`, `innovation-challenger`, `innovation-gemini-challenger`,
`experiment-design`, and `experiment-peer`.

The boundaries are intentional:

- **Configuration** selects models and runtime defaults (`agent/config.yml`).
- **Agents** provide isolated execution or judgment roles (`agent/agents/`).
- **Skills** package reusable workflows (`agent/skills/`).
- **Extensions** implement runtime mechanics (`agent/extensions/`).

## Agent Rails

The standalone repository owns the OMP adapter, judgment policy, rules, skills, and installer.
[adam-jackson-cf/agent-rails](https://github.com/adam-jackson-cf/agent-rails)

Clone it at `~/Projects/tools/agent-rails` and run `bash scripts/install.sh` from that checkout.
The `extensions:` entry in `agent/config.yml` points to the package root. OMP loads the adapter
from the manifest and discovers the sibling `skills/` and `rules/` directories.

[The compatibility shim](agent/extensions/agent-rails/index.ts) forwards older profiles to
`src/adapters/omp/index.ts` in the standalone checkout. Set `AGENT_RAILS_ROOT` to override
the shim's checkout path. The shim reports a session-start warning if the adapter is missing.
The standard profile disables the auto-discovered shim to register the adapter only once.
For a profile using the shim, leave that module enabled and use the legacy path for the adapter.

## Quality gates

This repository's hook is `.githooks/pre-commit`, which runs exactly the config's `commands.commit`
(`bash scripts/run-ci-quality-gates.sh --tier commit`). Set up every clone with
`bash scripts/install-quality-gates.sh`: it installs the locked Bun and uv dependencies and sets
`core.hooksPath` to `.githooks`. The `ci-gate` service runs it through its
`post_create` command. The relative path makes every worktree that shares the clone's
`.git/config` run its own `.githooks/pre-commit`. Both gate tiers fail when `core.hooksPath` is
not `.githooks` or the hook differs from the expected text. Run the formatters with
`bash scripts/run-ci-quality-gates.sh --tier commit --fix`.

`.gitignore` is an allowlist for the canonical source kept here. Runtime and
update-managed state is ignored by default, including state that may appear
beside tracked files. Treat only the explicitly reopened paths as
repository-owned configuration; do not mistake local runtime assets for tracked
source.

## Normal workflow

1. Start from the relevant tracked policy, configuration, skill, or extension
   rather than local runtime state.
2. Route work to the appropriate role and use a skill when it supplies the
   established workflow.
3. Gather evidence, make the smallest canonical change, and complete the cutover
   instead of preserving legacy behavior.
4. Verify observable behavior at a scope proportionate to the change.
5. Keep the durable source concise and leave generated runtime state untracked.

## Device rollout

Run `python3 scripts/device_rollout.py` to fetch and report local `~/.omp` and `~/.agents`
revisions, fast-forward clean remote `~/.agents` checkouts, and start the NUC OMP deployment
service. On mac-cf3, mac-cf2, and codex-omarchy-nuc, the rollout fast-forwards the clean
`~/Projects/tools/agent-rails` checkout to `origin/main` and runs `bash scripts/install.sh` after
an update. A failed install is retried on the next apply. A missing checkout is reported as
`not-cloned` and the rollout continues with the other components.
On each reachable device it also streams the judge key (`TYPESAFE_API_KEY`, for omp's
direct `typesafe` provider behind the `judge` role) from Infisical into
`omp auth import -` over stdin, and runs an `omp find` canary whose coverage fills
the `find` column. Each device that runs omp gets an `omp-version` row: `omp --version`
must equal the `@oh-my-pi/pi-coding-agent` pin in `package.json`, else the row is
`version-mismatch` and names the device's version (in both modes). Untracked remote files are
preserved; tracked changes block pulls. Use `--check` to fetch and report only, without pulls,
installer runs, service starts or key provisioning. The table exits nonzero for stale, failed,
unreachable, or dirty-blocked deployments, and for `find-blocked`
devices whose canary coverage is not `complete` (including `key-failed` when key provisioning fails).
Hosts, paths, the judge key's `infisical` project and environment, the `judgeKey`
secret name, and the `findCanary` query live in
`scripts/device-rollout-hosts.json`.
Local rows use the registry's `local` mapping for the lowercase short hostname
(or that hostname itself when unknown), and the local device is skipped as a remote target.

The fleet deploys from `main`. After a PR merges, the rollout starts the NUC's
[`omp-config-pull.service`](scripts/systemd/omp-config-pull.service) and checks that
`deployment.json` records the `origin/main` revision. The
[`omp-config-pull.timer`](scripts/systemd/omp-config-pull.timer) also runs it daily.
The service runs [`scripts/omp_config_sync.py`](scripts/omp_config_sync.py) from
`~/Projects/tools/oh-mi-pi-config`, a separate source checkout on `main` that tracks
`origin/main`. Never run Git in or copy directly into the NUC's `~/.omp`.

`hosts/<hostname>/` supplies each host's overlay. The sync script uses the lowercase short
hostname and installs that overlay relative to the runtime root. An overlay file takes
precedence over a base file at the same path. For example,
`hosts/omarchy/agent/rules/projects-folder.md` is installed as
`agent/rules/projects-folder.md` on the NUC. The `hosts/` tree itself is excluded from
deployment. Installed overlay files use the same hash checks, private backups, and retirement
rules as base files.

Judge-key provisioning and the find canary run on the invoking device and the NUC.

## CI runners

Agent-rails reads the repository's `ci.runner` and `ci.requiredContext` and
requires that context to pass on the PR's exact head. This repository uses
`ci-gate` with the required context `nuc-ci`.

### Standalone ci-gate

The NUC daemon runs allowlisted GitHub revisions in a clean room and publishes
their commit statuses. Install the standalone client with
`bash scripts/install-client.sh` from the service repository and add
`~/.local/bin` to PATH. The daemon polls this repository's PRs automatically.
If the pushed head has no run, submit it using the full 40-character Git SHA.
[adam-jackson-cf/ci-gate](https://github.com/adam-jackson-cf/ci-gate)

```sh
ci-gate submit OWNER/REPO SHA
ci-gate wait OWNER/REPO SHA
ci-gate status OWNER/REPO SHA
ci-gate logs OWNER/REPO SHA
```

After the job passes, confirm that GitHub shows `nuc-ci` as successful on that
SHA. The daemon publishes the commit status asynchronously.

[adam-jackson-cf/ci-gate](https://github.com/adam-jackson-cf/ci-gate) owns the
image spec at `containers/oh-mi-pi-config/Containerfile`. Its `repos.toml` defines
the `post_create` setup, gate command, dependency audit, and 300-second
`budget_seconds` for this repository. When the service restores an environment snapshot, its gate
command configures `core.hooksPath` before running
`bash scripts/run-ci-quality-gates.sh --tier ci`. The CI tier runs T1 and T2,
checks coverage, and reports timing.

### GitHub Actions

For repositories that configure `github-actions`, run `gh pr ready <number>`
if the PR is a draft. Watch with `gh pr checks <number> --watch` and use
`gh pr view <number> --json headRefOid,statusCheckRollup` to confirm the
required check passed on the exact head.

## Python checks

Root `pyproject.toml` and `uv.lock` pin ruff, mypy, pytest and pytest-cov for every owned Python
file.

```bash
uv sync --locked
uv run ruff check
uv run ruff format --check
uv run mypy
bash scripts/run-test-tier.sh t1   # or t2
```

`scripts/run-ci-quality-gates.sh` runs `ruff check`, `ruff format --check` and `mypy` over the
whole repository in the commit tier, with `--locked` so a stale `uv.lock` fails the gate.

## Test tiers

`scripts/run-test-tier.sh t1|t2` runs one tier with Bun and pytest:

- T1 tests start no process, open no network, write no real home and drive no real Git,
  worktree or container. Bun runs `tests/*.test.ts` except `*-seams.test.ts`; pytest runs
  modules marked `fast`.
- T2 tests are the seams: Bun runs `tests/*-seams.test.ts`; pytest runs modules marked `seam`.
  The script fails when a pytest test lacks exactly one tier marker.

The commit tier runs the hook check, checks for unstaged files, runs the whole-repo static
checks and dependency audit, runs all T1 and the T2 frameworks reached by staged paths,
and checks paths. The CI tier checks the hook, runs all T1 and T2 with coverage, and checks
coverage and paths. T2 splits the available CPUs across Bun and pytest when both run in parallel.
The CI tier prints wall times for T1, T2, coverage, paths, and
the full run. Coverage floors are 82% line and 83% branch.
`scripts/check_coverage.py` joins coverage.py's Python statements with Bun's TypeScript lines
and the Node V8 lines of owned scripts that a Bun test runs under Node, such as the anti-slop
oxlint plugin under the real linter, for the line floor and uses Python branches for the branch
floor. The manual Orca desktop assessment harness is outside CI coverage. The CI image installs
uv by hash and the `post_create` command syncs the locked environment.

## Repository map

- `agent/config.yml` — model-role routing and OMP runtime defaults.
- `agent/RULES.md` — always-on guidance for main sessions and every subagent.
- `agent/AGENTS.md` — execution permission at main-session startup.
- `agent/rules/` — user-level rules for extension changes and NUC deployment.
- `agent/agents/` — the repository's custom evaluation and advisory roles.
- `agent/skills/omp-config-optimise/` — model-routing preferences and the
  evidence-driven process for re-tuning `agent/config.yml`.
- `agent/extensions/agent-rails/` — the OMP compatibility shim.
- `agent/extensions/` — tracked runtime extensions.
- `agent/lsp.json` — LSP configuration.
- `scripts/check_paths.py` — repo-owned source allowlist and test-layout checks retained for repo CI.
  Path arguments are relative to the working directory; no arguments checks all tracked files.
- `.gitignore` — canonical-source allowlist and runtime-state boundary.
