# Apply and verify

## Objective

Write the approved rows into the target and show that the suite, the stated commands and every route still work.

## Required actions

1. Write each approved row as its exact text, keeping uncommitted changes in edited files. When a planned file changed
   since Step 0, apply the row to its current text and list the file in the result. Leave unrelated work, protected paths
   and unapproved rows untouched.
2. Verify the rows:
   - when a helper, exemplar or design change row was applied: run each tier's
     collect-only listing, full T1, affected and full T2, and the static checks with the installed commands.
     Compare with `## Baseline`;
   - otherwise: run each local T1, affected T2 and static command the installed index states,
     once, with result caching disabled, and compare with `## Baseline` when it holds results.
   Keep ready-time CI on its normal trigger. Use a current CI report if available and disclose when CI was not run.
   Never execute T3 tests.
3. Fix a failure an applied row caused inside that row's files. When the fix needs a file or location outside the plan,
   show it and ask exactly "Apply these changes outside the plan: <files>?" **STOP** until the owner replies; on rejection
   remove the failing row and every row that depends on it, restoring their files, and report them.
   Never offer a file that placement `Not installed` covers (a gate, hook or CI job, a script they call, their test
   selection); remove the failing row instead.
   A failure also present in `## Baseline`, or without a baseline a failing test in a file no row changed, is reported, not fixed.
4. Check that every route and pointer resolves to an existing file and heading,
   no installed line outside the `Repository decisions` mechanism-gap bullets holds an `enforced` rule or one an enforced check
   contradicts (Step 1 cites each), the symlink resolves, no rendered guidance file (index, runbooks, pointer and rule text) contains `{{`, no adopted rule
   appears in two files this
   run wrote or edited, and no installed line contradicts another (for example a decision forbidding what a stated command does;
   reword the decision, or record a mechanism gap when only a command change resolves it).
   When the repository defines a lint or check for its agent skills, run it on the installed skill.
   Exercise the repository’s local check entrypoint if it exists and has not already run in action 2.
   Report each failure a written path causes.
5. Never stage, commit or push.
6. Delete `<notes>` as the last action, unless the owner asked to keep it.

## Done when

- The result lists `git status --porcelain=v1 --untracked-files=all` and `git diff --stat` for the target, the
  verification results beside the baseline, and each route check.
- Under breadth `none`, the result lists the migration candidates as follow-up tasks for the installed skill.
- The result lists each mechanism gap from `## Tier facts` as a follow-up for the repository's owner.
