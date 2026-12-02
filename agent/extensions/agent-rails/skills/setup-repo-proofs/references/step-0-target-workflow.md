# Set target, stack and CI host

1. Resolve the Git root, current branch, base ref and worktree status. Record pre-existing
   changes and keep them out of the apply plan unless the owner includes them.
2. Identify the maintained Python, TypeScript/JavaScript, Go and shell roots, including
   maintained executable scripts. In mixed stacks choose a pack for each root. Treat a
   new root or control as greenfield and an established one as brownfield.
3. Identify generated, vendored, fixture and frozen paths by origin. Record exact
   exclusions and propose whole-repository or changed-code rollout for the owned paths.
4. Identify the proposed CI host. Choose a local container runner such as `ci-gate`,
   or remote GitHub Actions with a Draft-to-Ready trigger. Check that the runner can
   publish a required status for the tested revision. Carry unresolved choices into
   Step 2 with their impact on cost or enforcement.

Pass the root, base, protected work, packs, modes, exclusions, candidate rollout and
proposed CI host to [inventory](step-1-inventory-workflow.md).
