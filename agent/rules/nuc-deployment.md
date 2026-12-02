---
repeatMode: once
condition:
  - '(?i)(?:device_rollout|omp-config-pull|codex-omarchy-nuc|\bomarchy\b|/\.omp(?:[\s/),;|&]|\\?["''`]))'
scope: [text, tool:bash]
---

# NUC deployment

Never run Git in or copy into the NUC's `~/.omp`. After a PR merges to `main`, run
`scripts/device_rollout.py`. It starts `omp-config-pull.service`, which deploys the
NUC's `~/.omp` directly from `main` with the `hosts/omarchy/` overlay.

Restart OMP sessions on each device after rails or extension changes so they load the update.
