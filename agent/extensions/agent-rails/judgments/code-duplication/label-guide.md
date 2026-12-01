# code-duplication label guide

Version `@1`. Each case is one code-proposed pair of repository definitions: a definition and an
existing one the code index places near it or with the same body after renaming.

A labeller sees the case's state, this guide and read access to the repository at the case's
commit; never a Jev score, the proposer's measurements, the sampling stratum or another label.
Give 1 when the question's condition holds, else 0, the rule ID and a one-sentence reason that
cites the state or source. `abstain` with a reason when the state and source cannot decide.

## Rules

- D1 `same_operation`:
  - Yes: Read side by side, both take the same kind of input and produce the same result or effect
    for the same purpose; names, comments, code style, error text, logging, default values and step
    order may differ, as may whether the steps are written as a loop, a recursion or a library call.
    This includes one definition handling an extra input case the other lacks while sharing every
    other step.
  - No: The two do different work that shares vocabulary, data or structure: one reads or parses
    what the other validates or writes, one sums records the other filters, or one returns a value
    the other only checks. This includes two definitions that share only boilerplate, such as
    argument checks, logging set-up or a registration pattern, two definitions bound to different
    contracts, such as a different unit, owner or third-party API each must match, and one
    definition that calls or wraps the other.
  - Read both items side by side from their signatures, docstrings and bodies; open the source
    when the bounded body is cut off. Names and shared vocabulary decide nothing on their own.

## Worked examples

Illustrations of the boundary, not cases from any repository.

- 1: two functions that each turn a title into a lower-case, hyphen-joined URL name, one with a
  regular expression and one by splitting on whitespace.
- 1: two retry helpers that re-run a call after failure with doubling delays, one as a loop and one
  recursively, with different log text.
- 0: a function that reads a config file into a dict beside one that checks a dict against a schema:
  shared vocabulary, different work.
- 0: two functions that loop over the same records where one sums an amount field and the other
  keeps records with an active status.
