---
repeatMode: once
condition:
  - '(?i)(?:nuc-config|device_rollout|omp-config-pull|codex-omarchy-nuc|\bomarchy\b|/\.omp(?:$|[\s/),;]|\\?["''`]))'
scope: [text, tool:bash]
---

# NUC deployment

Never run Git in or copy into the NUC's `~/.omp`. Deploy changes through a PR to `nuc-config`,
then run `scripts/device_rollout.py` after it merges. The script starts
`omp-config-pull.service`, which deploys the NUC's `~/.omp` from `nuc-config`.

Restart OMP sessions on each device after rails or extension changes so they load the update.
