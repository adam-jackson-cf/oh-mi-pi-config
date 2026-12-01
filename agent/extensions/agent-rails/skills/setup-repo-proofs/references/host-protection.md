# Host protection

`GIT.required-checks` (conditional on host support): protect the resolved default branch, require every claim's CI status, and
enable auto-merge and rebase-merge where supported. The `host` claim's query (for example
`gh api repos/<owner>/<name>/branches/<default>/protection`) names the origin repository; the validator runs it with
`--live-host-query` and requires every status in its output. `Branch not protected` means protection is unset; Step 6 sets it.
A host that cannot protect the branch (for example a free private GitHub repository) is an approved `[[not_applicable]]` exclusion
whose `host = true` command evidence expects the plan-refusal text (GitHub: `Upgrade to GitHub Pro or make this repository public
to enable this feature`), never a bare status code or a fabricated success. Any other refusal (`Must have admin rights to
Repository`) is a credential blocker for the owner.
Without host protection (a refusing host, or a tier that sets none), no CI status blocks merges: Step 5 records `GATE.self-check`
and every rule whose claim's only point is `ci` as left unenforced, and the result reports each as a blocker. With no CI point,
the same holds for every `local_ci` rule, `GATE.self-check` included.

Control files are `proofs.toml`, the validator, CI workflow files, the check entrypoint, the hook config and every owner-only
path (the dependency-audit exception file included). Agents never edit them or the branch protection, except in a change the
owner approved at Step 5 or Step 6, and they write exception entries only as the owner approved them. Required statuses gate
these changes, not human review: every claim's CI status and the validator's own status (`GATE.self-check`) block a merge
that breaks a claim, and the validator's `--base` comparison blocks one that removes or narrows a claim unless the same change
adds an approved `[[not_applicable]]` exclusion or a `check = "claim"` exception for it
([validator contract](validator-contract.md)).
The skill never writes `CODEOWNERS` entries or requires code-owner review.
