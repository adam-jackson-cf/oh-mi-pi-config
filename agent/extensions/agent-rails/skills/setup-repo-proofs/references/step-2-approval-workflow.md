# Approve verification design and CI contract

Present one plan with the affected paths, measured baseline, expected impact and remaining gaps.

- For each applicable rule group name the native tool, its config and its enforcement point.
  Use greenfield defaults or keep and grow brownfield controls. Record guidance-only
  rules and why other rules are inapplicable or blocked. Identify repository changes
  needed for findings and separate them from the wiring changes.
- Name one check entrypoint with `--tier commit` and `--tier ci`, the hook installation
  command, its check-only behavior and the affected T2 selection and fallback.
- Name the CI host, pinned environment, ready-time trigger and required status.
  Specify who submits the run and how to reverify a changed head or retry a failed job.
  State a strict local T1 budget and a separate owner-approved CI wall-clock budget,
  based on measured evidence. State measurement boundaries and failure behavior.
- Approve `whole` or `changed` rollout for static, naming and structure checks, with the
  base ref and exclusions. Specify the native coverage metric and floor, or an interim
  enforced floor with a review date for brownfield adoption. Keep T1 and T2 selection
  independent of rollout scope.
- Specify default branch protection, required status source, rebase and auto-merge
  settings, and whether to install the optional code structure guidance.
- When migrating a repository set up by an earlier custom manifest/validator gate,
  include a single cutover plan: transfer still-needed checks and exceptions to
  native tool configs, switch branch protection to the new required status, and
  retire the superseded manifest, validator scripts, canaries and old CI job
  together so merges never stall on a retired status.

Request one explicit owner decision on the plan. Apply only the approved paths and host
settings. Carry any declined item into the result as an open gap where applicable.
