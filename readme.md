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
| 1 | Judged enforcement | [Agent-rails rules](agent/extensions/agent-rails/rules/) |
| 0 | Deterministic enforcement | [Agent rails](agent/extensions/agent-rails/) and the repo hook |

OMP's native provider discovers the Tier 2b user rules in [`agent/rules/`](agent/rules/)
from any working directory. They apply to every agent and consume prompt tokens only after a
trigger. The extension and agent-rails design rules trigger on `edit`, `write`, and `ast_edit`
in their respective trees. The NUC deployment rule triggers on matching assistant text and shell
commands.
Tier 2d exposes short skill descriptions in the prompt and loads skill bodies on demand.

`agent/config.yml` enables `agents-md` for canonical repository `AGENTS.md` files at main-session
startup and disables `claude-md` to avoid loading standalone `CLAUDE.md` symlinks.
The `agents` and `native` providers discover their standard skill directories.
The custom directories load `~/.agents/by-request` and give alternate `PI_CODING_AGENT_DIR`
profiles access to standard OMP skills from `~/.omp/agent/skills`.

The response-shaping extension (`~/.agents/response-shaping`, from the skills-directory repo)
supplies the completion-message rules. The agent-rails package owns the
[structure and naming reference](agent/extensions/agent-rails/references/structure-and-naming.md),
and bundles `test-guidance`, `setup-repo-proofs`, `git-tool` and `jev-actions`. The `git-tool`
runbook covers Git, PR, CI and merge authority.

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
judgment and specialist roles: `kiss`, `designer`, `operator`,
`innovation-council`, `innovation-challenger`, `innovation-gemini-challenger`,
`experiment-design`, and `experiment-peer`.

The boundaries are intentional:

- **Configuration** selects models and runtime defaults (`agent/config.yml`).
- **Agents** provide isolated execution or judgment roles (`agent/agents/`).
- **Skills** package reusable workflows (`agent/skills/`).
- **Extensions** implement runtime mechanics (`agent/extensions/`).

Agent rails activates for repositories with `.agentrails/config.json` or an owner-started
onboarding session. A repository with a config and no GitHub origin gets the fixed guards.
An invalid config blocks edits and publishing until the owner starts `/agentrails onboard`.
The fixed guards check the Git and GitHub writes `rails.yml` `gitCommand` lists (commit,
push, merge, rebase, reset, cherry-pick, revert, am, pull, update-ref, clean, restore, tag creation,
branch delete/force/move, stash drop, fetch into a local ref, worktree add/remove, `gh` PR, release,
repo, workflow and issue writes, `gh api` writes), including commands with Git global options, shell
separators and known or unknown command wrappers. They refuse what they cannot check: a shell
reading piped commands, a
variable command word, a script written in the same command, launchers and unknown programs naming
`git`, `gh`, `hub` or `omp`, inline interpreter code or script files that name them, eval cells
that start them, GitHub API writes through `curl`, gh aliases and extensions, retargeting options
and variables, and `git config` writes outside a short allowlist (a hooks path stays inside the
repository). Shell `-c`, `eval` and existing shell scripts are inspected recursively within parser
bounds; `cd` and `pushd` select the destination repository's policy, and pipeline segments keep
their own cwd. Unresolved directories fail closed for publishing. Quoted `echo` and search
arguments do not trigger the check.
The repo config's `autonomy` sets `git push`,
`gh pr create` and `gh pr merge` to `allowed` or `ask`; `ask` waits for the owner's
`$approve autonomy:<action>:<subject>` line. A `git push` to the remote's default branch is always
refused. While a repository onboards, `gh pr merge` is refused: the owner merges the bootstrap PR.
The rails force no skill reads: guidance reaches agents as the self-contained judged rules in
`agent/extensions/agent-rails/rules/` and in refusal texts. All-session handoff, including subagents,
stays blocked until failed harness `path-check` paths pass on retry. Rails run
`guardrails path-check --repo <worktree>` from the harness.
It covers edited paths plus prior failures that `git status` reports as changed or
untracked, not every repository file.
Deleted, ignored, unchanged/restored and Git-directory paths are dropped; a failed
`git status` query fails the check. Handoff runs no suite.

Rails qualify the open PR's exact head. Unresolved GitHub review threads block qualification
while they are current, and a `CHANGES_REQUESTED` decision also blocks it. Local GPT-6.1 Sol
review runs automatically through Codex CLI when `gates.localReview` is enabled, as it is by
default. Rails then run PR judgments automatically, including `structure-naming`, which
evaluates proposed naming and placement findings. Enforced findings must clear.
The decision store retains local review passes and structure-naming results across OMP
restarts. Use `/agentrails configure` for local review and `/agentrails judgments` for
individual Jev questions. When CI is enabled, the declared `ci.requiredContext` must be
`SUCCESS` on that head. A matching `mergePolicies` entry selects the merge method.
The default is rebase. Rails apply `autonomy.merge` last.

Session rails:

| Rail | Scope | Behaviour |
| --- | --- | --- |
| Turn-end obligations | Governed | Open PR (CI pending: wait), `afterMerge`, rollout; 3 asks |
| Device rollout | Governed | Only on a `$rollout` line or the `agentrails` tool's `rollout` |
| Restart review | Every repo | Extension changed: review; governed blocks Git writes until ack |
| Handoff | Every repo | `handoff` tool writes `HANDOFF.md`; next session gets it; never committed |

Judged rails run in governed repositories, except in-scope, which runs in every Git repository. They
run after the deterministic checks through `decide()`. Every
enforced judgment acts from the moment it ships; a judge failure refuses, except that an `ask` goes
through. A shadow judgment is asked and logged but never acts. Every answer, deterministic check
result and rail refusal lands in one SQLite decision store, `~/.omp/agent/agent-rails/agent-rails.db`;
`guardrails shadow-review` labels and measures what it holds.

Repository checks follow the test tiers. The repo config declares
`commands.commit` (static checks, all T1 tests and T2 seams only for affected code) and
`commands.ci` (the full T1 and T2 suite), each naming the repo's own command. In a
governed repository, each agent commit runs the enabled harness checks.
`guardrails path-check --repo <worktree>` runs first, then `guardrails check --repo <worktree>`
judges every file the staged diff adds, modifies or renames. The rails then run implementation
integrity. Git runs the repo hook,
which runs `commands.commit` once. Any finding blocks the commit. Scope exclusions come from
the config, and checks run without baselines.
`guardrails check --all` scans the whole repository only on the owner's request.
Qualify the PR head before triggering its CI run. A ready GitHub Actions PR runs CI again
on an update. For `ci-gate`, submit the newly qualified head once. Integrating existing commits
by merge, rebase, cherry-pick, revert or pull runs no harness check.
Rails block hook bypass flags and settings (`--no-verify`,
`-n`, `core.hooksPath`) on Git commands. They also block standalone executable-shell assignment,
`export`/`declare`, `unset` and `env -u` of hook-skip variables. Quoted messages are not
assignments. Inherited external shell state is outside this guarantee.

This repository's hook is `.githooks/pre-commit`, which runs exactly the config's `commands.commit`
(`bash scripts/run-ci-quality-gates.sh --tier commit`). Set up every clone with
`bash scripts/install-quality-gates.sh`: it installs the locked Bun and uv dependencies and sets
`core.hooksPath` to `.githooks`. The devcontainer's `postCreateCommand` and the GitHub Actions
workflow run it. The relative path makes every worktree that shares the clone's
`.git/config` run its own `.githooks/pre-commit`. Both gate tiers fail when `core.hooksPath` is
not `.githooks` or the hook differs from the expected text. Run the formatters with
`bash scripts/run-ci-quality-gates.sh --tier commit --fix`.

Agent-rails is an [extension package](agent/extensions/agent-rails/package.json), with runtime policy,
judged rules, plain references and bundled skills. It builds in no workflow: agents satisfy the
gates however they work.
Subagent edit paths must be absolute and cannot escape enclosing Git roots through symlinks, and
`git worktree add` targets must sit at `<worktree.base>/<repo>/<slug>` (`OMP_WORKTREE_DIR` overrides
the base). `skill://git-tool` owns Git, PR, CI and merge authority.

Native judged reply rules live inside the package and always load; the extension never changes
`ttsr.disabledRules`.

omp auto-discovers direct modules and one-level packages in `agent/extensions/`. Agent-rails is also
listed as a directory in `extensions:` so its sibling skills and rules load. Both routes resolve
the same entry file and omp de-duplicates it. A package skill keeps its bare name unless a different
skill of the same name collides.
To disable a module, add `disabledExtensions: [extension-module:<name>]`; explicitly configured
files bypass that filter, while modules expanded from configured package directories do not.

`.gitignore` is an allowlist for the canonical source kept here. Runtime and
update-managed state is ignored by default, including state that may appear
beside tracked files. Treat only the explicitly reopened paths as
repository-owned configuration; do not mistake local runtime assets for tracked
source.

## Per-repo config

A repo never depends on or mentions omp or agent-rails in tracked files. Its rails settings live
in `.agentrails/config.json` in its main checkout, kept out of git through
`<git-common-dir>/info/exclude`; linked worktrees read the main checkout's file.
`guardrails config-check` validates it strictly. Agent tools never write it. The rails are opt-in:
a repository with no config gets no rail, no rails message and none of the rails' tools
(`agentrails`, `agentrails_config`, `handoff`), which switch on only once a session reaches a
repository with a config or the owner starts onboarding one. A repository whose config is invalid
is refused with the onboarding text, naming the slug and the engine's problems.
The Python eval-kernel API in `rails_kernel.py` runs judgments and triages dependency
advisories. The extension and kernel strip the harness's `AGENT` variable from repo commands
they run.

The owner manages the config with `/agentrails`, an owner slash command that agents cannot run.
Subcommands that prompt need an interactive omp session.

| Command | Does |
| --- | --- |
| `/agentrails onboard` | Runs the setup skills; the Q&A form opens when they finish |
| `/agentrails configure` | Shows the Q&A form (autonomy, CI, gates, rules) and writes the config |
| `/agentrails merging` | Keeps, removes or adds merge policies; sets the after-merge command |
| `/agentrails judgments` | Steps through each judgment: shipped setting, log only or off |
| `/agentrails export <file>` | Writes the valid config to a file outside every Git work tree |
| `/agentrails import <file>` | Validates an exported file against the origin, then writes it |
| `/agentrails status` | Shows the config state, its problems and the onboarding draft |

| State | Path |
| --- | --- |
| Repo config | `<main checkout>/.agentrails/config.json` |
| Onboarding draft | `<git-common-dir>/agentrails/draft.json` |
| Decision store | `~/.omp/agent/agent-rails/agent-rails.db` |
| Restart reviews | `~/.omp/agent/agent-rails-reviews.json` |

## Normal workflow

1. Start from the relevant tracked policy, configuration, skill, or extension
   rather than local runtime state.
2. Route work to the appropriate role and use a skill when it supplies the
   established workflow.
3. Gather evidence, make the smallest canonical change, and complete the cutover
   instead of preserving legacy behavior.
4. Verify observable behavior at a scope proportionate to the change.
5. Keep the durable source concise and leave generated runtime state untracked.

## NUC branch (`nuc-config`)

This branch is the configuration for the Linux NUC (`adam-ai@omarchy.tailf3b31b.ts.net`).
Merge `main` into `nuc-config` to
take upstream changes while retaining these Linux settings:

- `agent/AGENTS.md` — the `~/Projects/` folder-structure rule, so work started
  remotely on the NUC (worktrees included) lands in the right category folder.
- `agent/lsp.json` and `.omp/lsp.json` — language servers are bare command names
  resolved on `PATH`, not macOS install paths. `pyright` and
  `typescript-language-server` are installed with the mise Node
  (`npm install -g pyright typescript-language-server typescript`).
  `rust-analyzer` is not installed; the server stays inactive until it is.

### Managed NUC source and runtime

`~/Projects/tools/omp-nuc-config` is the clean `nuc-config` Git checkout.
`~/.omp` is the deployed runtime, containing private authentication, sessions,
and generated telemetry configuration. Never run Git or mirror with deletion in
`~/.omp`. The source checkout stays clean; agent-introspection applies its managed
telemetry overlay only to the runtime.

`scripts/omp_config_sync.py` replaces the copy-only `~/.local/bin/omp-config-pull`
script. It locks syncs, requires a clean `nuc-config` checkout, and pulls with
`--ff-only`. It refuses local edits to tracked runtime files using stored SHA-256 hashes, then
copies source changes without `.git` and removes retired tracked
files only when their bytes match the previous deployed source revision. A locally
modified retired file stops deployment before runtime changes; preserve or resolve
that file before retrying. Untracked authentication, sessions, and local skills
remain in place. Private backups, expected runtime hashes, and the deployed revision live under
`~/.local/state/omp-config-sync` with directory mode `0700` and backup files `0600`.
Backups contain only files changed by deployment; unchanged daily runs create none.
The helper records hashes after deployment and after the managed telemetry command,
including command failure, so retries preserve expected overlay changes. Unknown
local edits stop sync; preserve them and reconcile with canonical source before retrying.
Before writing runtime files, the helper saves a private `pending.json` journal.
An interrupted deployment resumes only bytes matching the known old or intended new
source hashes. Unknown edits still stop recovery. Recovery runs before any pull and
requires source HEAD to match the journal target; restore that revision if HEAD moved.
After deployment state is saved, the journal is removed. SIGTERM permits the
managed-overlay cleanup to record hashes. SIGKILL or power loss during the external
overlay can leave unknown bytes; inspect and reconcile those files before retrying.
Corrupt state or unavailable history stops with an explicit recovery message; restore
the last deployed revision rather than adopting unknown runtime bytes.
On first use, run before updating the source manually: the pre-pull source revision
provides the retirement baseline. For an already updated source, seed
`deployment.json` in that private state directory with `{"revision":"<old-commit>"}`
using the last deployed source commit, before running the helper. Bootstrap expects
tracked runtime files to match that source commit. Inspect and reconcile any
mismatch first; only seed reviewed expected hashes for an explicitly approved
managed overlay. Never adopt unknown runtime bytes automatically.

The CLI deploys only to `~/.omp`; it is not a staging command because telemetry
configuration targets the home runtime.

Requirements: Python 3, Git, Bun **1.4.4** at
`~/.local/share/mise/installs/bun/1.4.4/bin/bun`, and
`~/.local/bin/agent-introspection`. Dependency installation uses the explicit Bun
path, adds it to `PATH`, and sets `SHARP_IGNORE_GLOBAL_LIBVIPS=1`. The repository's
OMP development dependency is **19.0.0**; keep the separately installed NUC OMP
binary at or above that version. Check with `omp --version` and update with
`mise upgrade github:can1357/oh-my-pi`. The helper does not update the OMP binary.
Restart existing OMP sessions after a successful deployment.

Install the templates from `scripts/systemd/` into `~/.config/systemd/user/`,
replace the old copy-only service if present, then run `systemctl --user daemon-reload`
and `systemctl --user enable --now omp-config-pull.timer`. The service is restricted
to Linux hostname `omarchy` and runs the versioned helper directly. Run
`systemctl --user start omp-config-pull.service` for an immediate sync and inspect
`systemctl --user status omp-config-pull.service` for completion. These are user
services. Check `loginctl show-user adam-ai -p Linger` returns `Linger=yes` so
the user manager runs after logout and reboot. Linger is already enabled on the
NUC; enable it with `loginctl enable-linger adam-ai` only if the check fails.
The service bounds subprocess runtimes and its total runtime, and retries failures
after one minute, up to three starts per hour, before the next daily timer run.
After correcting a failure that exhausted this limit, run
`systemctl --user reset-failed omp-config-pull.service`, then start the service again.

Not carried by this repository, so set up on the NUC separately:

- `~/.agents` is a Git clone of the private `adam-jackson-cf/skills-directory`
  repository, managed by the owner. It uses the read-only deploy key
  `~/.ssh/id_ed25519_skills_directory_ro` through the SSH config alias
  `github-skills-directory` (`git@github-skills-directory:adam-jackson-cf/skills-directory.git`).
  Skills not tracked there, including the NUC-only `skills/omarchy` and
  `skills/diagnose-crash` links, remain local to the NUC.
- The OpenRouter credential: `omp` resolves to the mise shim, with no wrapper.
  The key is omp's stored credential, imported from Infisical (project `dev`,
  environment dev) with `omp auth import -`; `omp token openrouter` confirms it.
  Agent Vault is retired.

## Device rollout

Run `python3 scripts/device_rollout.py` from this Mac to fetch and report local
`~/.omp` and `~/.agents` revisions (never pull either local checkout), fast-forward
clean remote `~/.agents` checkouts, and start the NUC OMP deployment service.
It also writes each device's untracked `~/.omp/ci-runners.json` from the runner
role definitions in `scripts/device-rollout-hosts.json`.
On each reachable device it also streams the judge key (`TYPESAFE_API_KEY`, for omp's
direct `typesafe` provider behind the `judge` role) from Infisical into
`omp auth import -` over stdin, and runs an `omp find` canary whose coverage fills
the `find` column. Each device that runs omp gets an `omp-version` row: `omp --version`
must equal the `@oh-my-pi/pi-coding-agent` pin in `package.json`, else the row is
`version-mismatch` and names the device's version (in both modes). Untracked remote files are
preserved; tracked changes block pulls. Use `--check` to fetch and report only, without pulls,
service starts or key provisioning. The table exits nonzero for stale, failed,
unreachable, dirty-blocked, or behind-`main` deployments, and for `find-blocked`
devices whose canary coverage is not `complete` (including `key-failed` when key provisioning fails).
Hosts, paths, the `infisical` project and environment (shared by the judge key
and the `ci-gate` runner commands), the `judgeKey` secret and the `findCanary` query live in
`scripts/device-rollout-hosts.json`.
Local rows use the registry's `local` mapping for the lowercase short hostname
(or that hostname itself when unknown), and the local device is skipped as a remote target.

The NUC OMP runtime is managed only by `~/Projects/tools/omp-nuc-config` on
`nuc-config` and `omp-config-pull.service`; this command never runs Git in its
`~/.omp`. The only file it writes there is the untracked `ci-runners.json`. If `nuc-config`
lacks `main`, sync it with a PR from `agent/nuc-sync-<date>`. The matching policy in
`/agentrails merging` selects a merge commit. Rerun the command after the PR merges.
The script never merges or pushes. Oh-mi-pi-config is not deployed to mac-cf2;
only its `~/.agents` checkout is a rollout target, so judge-key provisioning and
the find canary run only on devices that run omp.

## CI runners

The repo config's `ci` section declares what must pass, not where it runs:
`"ci": {"enabled": true, "runner": "ci-gate", "requiredContext": "nuc-ci"}`. Rails
check only that the required context is green on the exact head, whoever posts
it. The runner is a role name. Each device's untracked `~/.omp/ci-runners.json`,
written by `scripts/device_rollout.py`, maps roles to submit, wait, status and logs
commands. Push an `agent/<slug>` branch, then submit and wait:

```sh
python3 ~/.omp/scripts/ci_runner.py submit ci-gate OWNER/REPO SHA
python3 ~/.omp/scripts/ci_runner.py wait ci-gate OWNER/REPO SHA
```

Replace `SHA` with the pushed 40-character lowercase commit SHA. `status` prints
the result; `logs` prints output (`--tail N` limits it). `wait` defaults to the
role's `timeout` from the tracked role config; `--timeout` overrides it. A role
without configured `wait`/`status` commands uses a built-in GitHub poller and
needs `--context` set to the gate's `ci.requiredContext`; its timeout exits 124.
The `github-actions` role starts on push, so `submit` only reports that. A
missing role exits 2 and names the device_rollout.py command to run. A repository
missing from `scripts/ci-gate-repos.json` needs a setup PR, never a CI waiver.

### ci-gate service

The `ci-gate` role is `scripts/ci_gate.py` on the owner's Linux NUC, running
Option A clean-room CI in rootless Podman with gVisor on its KVM platform. Each job
uses a fresh checkout of the submitted SHA and isolated writable state. This repository
budgets 300 seconds for the offline CI tier, which runs full T1 and T2 and checks coverage.
Repositories in `scripts/ci-gate-repos.json` declare the gate in the checked-out commit's
`.devcontainer/devcontainer.json`, beside the image and `postCreateCommand`.

```json
"customizations": {
  "ci-gate": {
    "command": [
      "bash",
      "-c",
      "git config core.hooksPath .githooks && exec bash scripts/run-ci-quality-gates.sh"
    ],
    "context": "nuc-ci",
    "audit": ["bash", "scripts/audit-dependencies.sh"],
    "budgetSeconds": 300
  }
}
```

`command` is required. `context` names the commit status and defaults to `nuc-ci`. `audit` is
optional. The optional positive `budgetSeconds` turns a passing command into a failed gate
when its offline wall time exceeds the budget. Missing or malformed declarations produce
an `error` result on the declared context, or on `nuc-ci` when none can be read. An
agent-rails repository that routes CI to `ci-gate` keeps `ci.requiredContext` equal to that
context.

Resubmitting a running SHA does not launch another job. Successful and failed
gate results stay cached; an infrastructure `error` is retried on resubmission.
`wait` returns only after final GitHub status publication finishes. It exits 0
for success, 1 for gate failure/error or status-publication failure, and 2 when its
wait expires. Publication failures preserve the gate outcome in `result.json`,
add a `publicationError`, and print the publication error to stderr.
The runner uses two containers on the same checkout. The first has network and runs setup
followed by the declared `audit` when present. The second runs the declared `command` with
`--network=none`. This repository's NUC command sets `core.hooksPath` for each fresh checkout
before the CI tier checks the hook. A failed audit is a cached `failure` and
skips the gate command. Bootstrap or install failures before the audit are
infrastructure `error` results, so normal resubmission recreates the checkout and retries
them. A phase marker outside the checkout distinguishes them from a nonzero audit result.
When the image's `USER` is a numeric non-root user, both containers map the checkout owner
to it with `--userns=keep-id`; a named non-root user is an infrastructure `error`.

The online container mounts isolated, per-repository package caches for uv, Bun and Go
under `${XDG_CACHE_HOME:-~/.cache}/ci-gate/packages/`. Environment snapshots live in
`envs/` under the same cache root, keyed by repository, image tag, setup command and its
tracked inputs, environment paths, and tracked dependency files. On a cache hit the runner
uses `cp --reflink=auto -a` to restore the snapshot into the fresh checkout. Btrfs reflinks
make this a copy-on-write clone when the cache and checkout support reflinks.
The restored environment lets the runner skip `postCreateCommand`.
The audit runs on hits and misses. With tracked lockfiles, the runner automatically caches
newly created `.venv`, `.venv-engine`, and `node_modules` directories. Set the optional
`envCacheDirs` array to name other checkout-relative directories or pass an empty array to
disable snapshots. A cache copy failure
falls back to bootstrap or continues with the checkout already bootstrapped. Include any
required per-checkout setup outside the cached directories in the declared gate command.

Logs and atomic `result.json` files remain under
`${XDG_STATE_HOME:-~/.local/state}/ci-gate/jobs/<owner>/<repo>/<sha>/`;
checkouts are removed after completion. Results include bootstrap, audit, and offline gate
wall times, also summarized in the final commit status. Bare mirrors live under
`${XDG_DATA_HOME:-~/.local/share}/ci-gate/mirrors/`. The default `CI_GATE_SLOTS=1` gives
one job all the NUC CPUs. Higher values divide the CPUs evenly among jobs. gVisor reports
that share as the container's CPU count, so `-n auto` style parallelism fits the slot.
A job waits up to 1,800 seconds for a slot (`CI_GATE_QUEUE_TIMEOUT`, error `queue timeout`)
and then runs up to 600 seconds (`CI_GATE_TIMEOUT`, error `timeout`), so queueing never
eats the gate's own time. The status reads `Queued on NUC` until the job holds a slot, then
`Running on NUC (slot n)`. The unit's systemd `RuntimeMaxSec` is their sum plus 120 seconds,
a backstop only. The `ci-gate` role's 2,400-second wait timeout in `scripts/device-rollout-hosts.json`
covers both. Run other container work on the NUC (a trial gate for a new repository, a
benchmark) through `ci_gate.py hold -- <command>`, which holds a slot and its CPUs, so it
never competes with gates. Retained logs, results, images, and host caches need owner-managed
retention; the service never globally prunes Podman resources.

Infisical injects each allowlisted repository's `tokenEnv` into host-side fetches
and the status publisher, never the container. It names that owner's secret:
`NUC_GATE_GITHUB_TOKEN_ADAM_JACKSON_CF` or `NUC_GATE_GITHUB_TOKEN_ADAM_VERSED`.
Allowlisted public and private repositories are supported, including submissions
from SSH shells without a token. Grant the NUC identity access to each secret in
the Infisical project and environment named by the `infisical` setting of
`scripts/device-rollout-hosts.json`. Each fine-grained
GitHub token needs access to that owner's opted-in repositories (or **All
repositories**) with **Contents: read** and **Commit statuses: write** permissions. Missing credentials
leave local results intact but make publication exit nonzero. Public fetches
need no token; authenticated fetches use GitHub Basic authentication through
process-local Git configuration environment variables, never command-line
arguments or saved mirror configuration.

`CI_GATE_INFISICAL_PROJECT` and `CI_GATE_INFISICAL_ENV` are required, and `submit`
fails before creating job state when either is unset. `scripts/device_rollout.py`
writes both into each device's `ci-gate` runner commands from the registry's
`infisical` setting, which the judge key also uses; rerun it after changing the
setting. `CI_GATE_REPOS`,
`CI_GATE_GITHUB_API`, and executable overrides `CI_GATE_GIT`,
`CI_GATE_PODMAN`, `CI_GATE_SYSTEMD_RUN`, `CI_GATE_INFISICAL` support
deployment and isolated tests. Runtime flags are JSON arrays:
`CI_GATE_RUNTIME_FLAGS` defaults to
`["--runtime", "/usr/local/bin/runsc", "--runtime-flag=ignore-cgroups"]`;
`CI_GATE_BUILD_RUNTIME_FLAGS` defaults to `[]` (Podman's default build runtime).
On the NUC, rootless Podman 6.1.4 passes `--no-new-keyring` to its build runtime,
which runsc rejects. Builds run only the
repository's own Containerfile from the owner's allowlisted repositories;
gate execution stays inside gVisor. Images are cached by Dockerfile-content hash.

`.github/workflows/ci-quality-gates.yml` runs when a PR is marked ready for review,
updated, or reopened. Jobs skip draft PRs. The workflow also supports manual dispatch
and runs weekly on Monday at 04:23 UTC. Jobs cache uv and Bun downloads between runs.
The required merge context remains `nuc-ci`.
Dispatch manually from Actions → CI quality gates → Run workflow, or:

```sh
gh workflow run ci-quality-gates.yml --repo adam-jackson-cf/oh-mi-pi-config --ref main
```

## Python checks

Root `pyproject.toml` and `uv.lock` pin ruff, mypy, pytest and pytest-cov for every owned Python
file. The ruff and mypy settings mirror the harness catalogue,
`agent/extensions/agent-rails/engine/data/native-tools.json`; change both together.

```bash
uv sync --locked
uv run ruff check     # fix = true applies safe fixes; add --no-fix to report only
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
  modules marked `fast`. In-process guards from `agent/extensions/agent-rails/engine/guardrails/commands/adapters/`
  (the Bun preload and the pytest plugin) fail any T1 test that starts a process, opens a
  network connection or writes under the real home.
- T2 tests are the seams: Bun runs `tests/*-seams.test.ts`; pytest runs modules marked `seam`.
  The script fails when a pytest test lacks exactly one tier marker.

The commit tier runs the hook check, checks for unstaged files, runs the whole-repo static
checks and dependency audit, runs all T1 and the T2 frameworks reached by staged paths,
and checks paths. The CI tier checks the hook, runs all T1 and T2 with coverage, and checks
coverage and paths. T2 runs Bun and pytest sequentially so each can use the CPU allocation without
competing with the other framework. The CI tier prints wall times for T1, T2, coverage, paths, and
the full run. Coverage floors are 82% line and 83% branch.
`scripts/check_coverage.py` joins coverage.py's Python statements with Bun's TypeScript lines
and the Node V8 lines of owned scripts that a Bun test runs under Node, such as the anti-slop
oxlint plugin under the real linter, for the line floor and uses Python branches for the branch
floor. The CI image installs uv by hash and the devcontainer setup syncs the locked environment.

## Repository map

- `agent/config.yml` — model-role routing and OMP runtime defaults.
- `agent/RULES.md` — always-on guidance for main sessions and every subagent.
- `agent/AGENTS.md` — execution permission at main-session startup.
- `agent/rules/` — user-level rules for extension changes, agent-rails design, and NUC deployment.
- `agent/agents/` — the repository's custom evaluation and advisory roles.
- `agent/skills/omp-config-optimise/` — model-routing preferences and the
  evidence-driven process for re-tuning `agent/config.yml`.
- `agent/extensions/agent-rails/skills/` — the skills the extension bundles.
- `agent/extensions/agent-rails/references/` — the plain references its refusal texts cite.
- `agent/extensions/agent-rails/skills/jev-actions/` — TypeSafe Jev judgment design, threshold
  tuning and calibration.
- `agent/extensions/agent-rails/judgments/` — calibrated judgments behind `decide()`; the
  opt-in Jev Inspector route is `agent/extensions/agent-rails/inspector.env`.
- `agent/extensions/agent-rails/engine/` — harness-side checkers and the rule catalogue
  (`data/guardrail-rules.json`), run outside inspected repositories.
  Its own tests prove every rule it implements.
- `agent/extensions/agent-rails/README.md` — the extension's installation and use.
- `agent/extensions/agent-rails/lib/` — the guards, rails runtime, Git paths, the repo
  config resolver, including the Python eval-kernel API for judgments and dependency-advisory
  triage (`rails_kernel.py`).
- `agent/extensions/agent-rails/rails.yml` — the tool and command mappings the rails read: edit tools,
  path fields and the Git-write and `askFirst` command patterns.
- `agent/extensions/` — tracked runtime extensions.
- `agent/lsp.json` — LSP configuration.
- `scripts/check_paths.py` — repo-owned source allowlist and test-layout checks retained for repo CI.
  Path arguments are relative to the working directory; no arguments checks all tracked files.
- `scripts/ci_runner.py` — runs a CI runner role's submit, wait, status or logs
  command from `~/.omp/ci-runners.json`.
- `scripts/ci_gate.py` and `scripts/ci-gate-repos.json` — `ci-gate` job service and
  repository/token-name allowlist.
- `.devcontainer/` — pinned gate image and dependency installation.
- `tests/test_ci_gate.py` — isolated CLI, container, and GitHub-status contracts.
- `.gitignore` — canonical-source allowlist and runtime-state boundary.
