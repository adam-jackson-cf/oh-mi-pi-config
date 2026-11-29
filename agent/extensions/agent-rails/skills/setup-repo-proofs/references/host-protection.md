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

Owner review: `CODEOWNERS` entries naming the owner for `proofs.toml`, the validator, CI workflow files,
the check entrypoint, the hook config and every owner-only path
(the dependency-audit exception file included), written only when the owner approved those entries and the owner identity at Step 5.
It blocks only when host protection requires code-owner review, which Step 6 sets when Step 5 approved it and recorded a reviewing identity other
than the pull request author (the `host` claim's `expect` then includes `"require_code_owner_reviews":true`); without that, report owner
review as a blocker and treat no path as protected. A pull request's author cannot approve it, so for a single owner Step 5 records
whether the owner reviews from a separate identity or owner review stays a blocker. Once protected, agents never edit owner-only
paths or their protection, except to write exception entries the owner approved, in a pull request the owner reviews.
