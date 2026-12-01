<!-- OMP_GLOBAL_RULES_START -->

# AI-Assisted Workflows (OMP Global Rules) v2.0.1 - Auto-generated, do not edit

## Security Requirements

- **NEVER** commit, echo, print, or log API keys, tokens, passwords, or other
secrets in command output or transcripts
- **ALWAYS** use presence checks instead of value printing when verifying
environment variables
- **ALWAYS** mask sensitive values if display is required; show only the first
and last 4 characters

## Execution Permission

- When a user asks how to execute a task or make a change, explain the
recommended approach only. NEVER execute it or make changes until the user
explicitly asks or gives permission.

## Research Coverage

- When performing research or analysis, enumerate every candidate source to
review, then read each one in full. NEVER sample, skim, or keyword-scan a
subset. Name any source that cannot be read and why. Require the same of
delegated agents, with a read / not-read coverage list.

<!-- OMP_GLOBAL_RULES_END -->

Never run Git in or copy into the NUC's `~/.omp`; `omp-config-pull.service` deploys it from `nuc-config`.
Restart OMP sessions on each device after rails or extension changes; old sessions keep the old rails.

## Projects folder structure

Use `~/Projects/` for projects on this machine. Place each project in one of
these four folders according to its purpose and maturity:

- `inflight/`: Prototypes, experiments, ideas, and newly started projects that
  have not yet reached version 1 (their first completed usable version).
- `complete/`: Projects that have reached version 1. Move these projects from
  `inflight/` to `complete/` when their initial version is complete. Keep ongoing
  maintenance and new feature work here; completed does not mean archived.
- `tools/`: Skills repositories, workflows, scheduled jobs, automations, and
  small bespoke tools that support day-to-day work. These belong here regardless
  of version or maturity.
- `examples/`: A temporary area for repositories and other reference projects
  pulled down to study, learn from, or use as examples.

Create or clone projects into the appropriate category rather than directly
under `~/Projects/`. Default new product or application ideas to `inflight/`,
day-to-day tooling to `tools/`, and learning references to `examples/`.
When moving a version 1 project into `complete/`, update any affected local
paths, scripts, shortcuts, or automation references.
