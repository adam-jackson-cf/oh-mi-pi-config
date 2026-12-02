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
