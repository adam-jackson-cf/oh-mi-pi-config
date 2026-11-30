# Compare rules statically

## Objective

Record, from files alone, which approach rules the repository states, contradicts or lacks, and how its tests practise them.

## Required actions

1. For each area in [suite-signals](suite-signals.md), run the searches it names and record under `## <area>` in
   `inventory.md` each value found, its `path:line` evidence and the counts the area asks for, or `none found` with
   the searches run. Read files and search only; run no test, install or build command in this step.
2. Read every rule in the runbook templates under `assets/templates/installed/references/` and the index template's
   `Every task` section. Mark each rule `enforced`, `stated`, `contradicted` or `missing` as [placement](placement.md) defines,
   checking every file `## Homes` lists as stating testing rules. A rule a `proofs.toml` claim or an enforced check (an installed
   hook, a CI job whose status branch protection requires, or a host setting, that runs it and fails on breaking it; a lint
   config counts only through one of these) holds is `enforced`. A claim or check holds a rule only when its check
   tests every prohibition or requirement in that rule's bullet (cite the check's `path:line`); a tier-selector claim holds
   no design rule. A rule an enforced check contradicts is a mechanism gap (cite the check). Cite the repository `path:line`
   for each enforced, stated or contradicted rule.
3. Write the rule map under `## Rule map`: one row per rule group with its enforced, stated, contradicted and missing rule counts,
   the practice verdict of each suite-signals area judged against it, and one line of evidence.
4. Record under `## Conflicts` each contradicted rule, except one [placement](placement.md) records as a mechanism gap:
   the approach rule, the repository rule with `path:line`, and the defaults [placement](placement.md) gives under each
   option. A helper a migration would need that a repository rule forbids (for example a shared fake) is a conflict too,
   as is each instruction that asks for a record in human documentation (a ledger, changelog or decision log) when a
   source, rule or practice is adopted.
5. Record under `## Runbooks` each runbook template with its install condition from [placement](placement.md), the
   evidence that meets it or the searches that do not, and each optional row.
6. Record under `## Migration candidates` the ranked patterns, counts and exemplars from suite-signals.
   Keep at most one exemplar per pattern and at most three in total, taking the highest-ranked patterns.
7. Record under `## Tier facts` each repository tier mechanism, the selection it gives, the tier and tag it maps to,
   whether that tier has a complete command, each tier's budget and its source, each existing deferral and any record of
   deferral approvals as [tiers](tiers.md) defines them, every scheduled workflow, every test file no tier selects, and
   each mechanism gap, including each contradiction placement records as one (its approach rule and the gate it would change).

## Done when

- Every suite-signals area holds values with evidence, or `none found` with the searches run.
- `inventory.md` holds the rule map, conflicts, runbooks, migration candidates and tier facts, each with entries or `none`.
- The target is unchanged.
