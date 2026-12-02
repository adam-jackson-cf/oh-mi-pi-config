# Adoption choice

## Objective

Let the owner choose how much of the approach the repository adopts, before any test run or plan.

## Required actions

1. Fill `assets/templates/adoption.md` from `inventory.md` using [placement](placement.md):
   - `option_rows`: these rows in this order, each `| <fact> | <pointer-only> | <merge> | <full> |` with that fact's own
     value per option, leaving out a row whose value is the same under all three; when every row is left out, one line
     says the three options give the same result, naming the rows:
     1. paths new, by name;
     2. paths edited, by name;
     3. runbooks gaining rules, by name;
     4. approach rules the option would copy into a second repository file (`0` under `merge`; under `full`, the rules
        human documentation states, which the runbooks copy; repetition already in the repository is not counted and
        stays, except that `full` replaces it with route lines);
     5. new locations, only when an option adds one;
     6. the task routes the index would hold;
   - the recommendation and its reason from [placement](placement.md);
   - every conflict in plain terms (the approach rule, the repository rule, what adopting it changes) with both defaults, every
     migration candidate kept in Step 1, and each optional row with its default;
   - the separate local T1 and clean-room CI wall-clock budgets and their sources, marked `default` when absent
     (at most two minutes local T1 and five minutes for the default CI target) and `enforced` when checked.
     An enforced budget is a fact, not offered for change. Include the CI host and ready-time trigger, full T1
     and T2 selection, timing evidence or gaps, and each existing deferral with its approval location;
   - each mechanism gap as a `mechanism_gap_rows` row.
   Write it to `<notes>/adoption.md`. Show no time estimate.
2. Present the filled template with its conflicts first, then this notice, filling the install command and cache folders from `inventory.md`:
   "After your choice, this skill runs the repository's test commands and checks in place. It installs dependencies with
   `<install command>` and writes caches (`<folder>` from `<cache command>`, one per cache). It changes no tracked file."
3. Ask exactly: "Choose pointer-only, merge or full, migration breadth none or exemplars, and any conflict, optional row
   or unenforced budget you want to differ from its default." **STOP** until the owner replies. Silence or elapsed time is not a choice.
4. Resume on the reply:
   - a reply naming an option takes breadth `none`, each conflict's default under that option, and each optional row's
     and unenforced budget's default for anything it does not name;
   - a question or comment that names no option: answer it and ask the action 3 question again;
   - a rejection of every option: return the rule map as the result, delete `<notes>` and end the run.
5. Record under `## Decisions` in `inventory.md` the option, the breadth, each conflict decision, each optional row and
   each budget and its source.

## Done when

- `## Decisions` holds the owner's option, breadth, conflict decisions and optional rows, or the run has ended.
