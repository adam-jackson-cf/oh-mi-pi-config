# library-reimplementation label guide

Version `@1`. Each case pairs a repository definition with a standard-library or direct-dependency
API the code index places near it; the API contributes its signature and docstring, no body.

A labeller sees the case's state, this guide and read access to the repository at the case's
commit; never a Jev score, the proposer's measurements, the sampling stratum or another label.
Give 1 when the question's condition holds, else 0, the rule ID and a one-sentence reason that
cites the state or source. `abstain` with a reason when the state and source cannot decide.

## Rules

- L1 `reimplements_library_api`:
  - Yes: The definition's body applies the steps the API's signature and docstring describe, for the
    same purpose, written by hand instead of calling the API; names, error text and default values
    may differ. This includes a hand-written version that adds only a default value, an argument
    check or a different error message around those same steps.
  - No: The definition does work the API does not document, such as further steps before or after
    the API's operation or a different result shape; the API's docstring names a different purpose
    that only shares vocabulary with the definition; or the definition's body calls the API itself.
    This includes an API whose signature matches the definition's while its docstring describes a
    different operation.
  - Read both items side by side from their signatures, docstrings and bodies; open the source
    when the bounded body is cut off. Names and shared vocabulary decide nothing on their own.

## Worked examples

Illustrations of the boundary, not cases from any repository.

- 1: a hand-written generator that yields successive fixed-size tuples from an iterable beside
  itertools.batched.
- 1: a loop that splits a filename at its last dot to get the extension beside
  pathlib.PurePath.suffix, with a custom error for empty names.
- 0: a function that parses JSON text and then checks fields against a domain schema beside
  json.loads: it does more than the API.
- 0: a function whose body calls the API and only renames its result: it reuses the API.
