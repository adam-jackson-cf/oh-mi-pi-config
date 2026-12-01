# Presentation order

## Objective

Keep an order code could change without changing the meaning, such as a Choice's options or the
two items of a pair the policy treats alike, from deciding the answer (Q20).

## Guidance

- Build the order in code by a rule that cannot follow the answer, such as a stable ID, never
  rank, cost or current value; evals and production use the same rule.
- Once per question version, score `dev` again in another order: a Choice's options reordered
  as a second question in the same request, a pair's items swapped in a second request. Keep
  role names; never swap roles the policy tells apart, such as answer and reference. Confirm
  the order sent differs, since a serializer that sorts keys undoes it.
- Map both answers to the same item, then report how often the acted-on decision flips and the
  mean shift of the gate number, beside the same figures for the repeat runs
  [error analysis](error-analysis.md) requires.
- Flips within the repeat runs': ship the one order. Above: remove wording that reads one way
  and re-check; if flips stay, average the gate number over the orders as a new question
  version, re-tune, and keep it only when it beats one order as an arm, counting its requests.
- A Score's levels keep their order.
