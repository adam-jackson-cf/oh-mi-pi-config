# Proofs

Load the API with `%load <extension>/lib/rails_kernel.py`; `help(freeze)`, `help(prove)` and
`help(structure_review)` give the arguments.

## Merge sequence

1. `base = git merge-base origin/<default> HEAD`. Never `origin/<default>` itself: once the default
   branch moves it is no longer an ancestor of the head, and freeze refuses it.
2. `frozen = freeze(worktree, "<git-common-dir>/omp-manifests/<slug>.json", proofs, slug, base=base)`;
   any other manifest path is refused. A repository whose `tests.verification_surface` is
   `{"none": true}`, or a PR with no behaviour change, freezes `proofs=[]`.
3. `prove(repo, base, head, frozen, objective, target_ref="origin/<default>")` on the exact PR head;
   `parent` must equal that merge-base.
4. `await structure_review(repo, base, head, target_ref="origin/<default>")` when `gates.structureReview`
   holds.
5. Merge with the method the merge refusal or `mergePolicies` names, and `--match-head-commit <head>`.

## Proof rules

- A proof is an outcome test or a deterministic lever journey for one user-facing behaviour, linked
  from its feature-map entry; never a live paid or LLM call or T3 exploration.
- Assert the broken or newly requested outcome, never an infrastructure failure, and never weaken a
  proof to make it red.
- Proof commands defeat result caches (`go test -count=1`).
- A regression found later sets `parent` to the defective commit.
- A behaviour the plan did not name gets a map entry and an outcome test, then a re-freeze with
  `previous=` and every earlier proof, before the PR opens.
- A lost manifest is the `manifest` field of its head's `prove()` result.
