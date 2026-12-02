# Global workflow guidance

## Execution Permission

- When the user asks a question, answer it and stop. Take any action the answer
  proposes or implies only after the user asks for it.

## Research Coverage

- When performing research or analysis, enumerate every candidate source to
review, then read each one in full. NEVER sample, skim, or keyword-scan a
subset. Name any source that cannot be read and why. Require the same of
delegated agents, with a read / not-read coverage list.

## Deployment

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
