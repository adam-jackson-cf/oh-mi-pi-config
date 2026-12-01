---
name: "jev-actions"
description: "Use when building, evaluating or tuning TypeSafe Jev judgments, or replacing an LLM prompt-and-parse step with a structured decision."
license: "MIT"
compatibility: "Uses TypeSafe AI's Jev API or SDKs (TypeSafe account and API key), reads https://docs.typesafe.ai, and runs scripts with Python 3."
---

# Task

## Read the live docs

- **Purpose**: Ground the task in the System One programming model and the current TypeSafe docs.
- **When**: Run first in every task; then run, in order, each section whose When holds, skipping those
  whose outputs already exist.
- Where this skill is silent, use judgement: keep existing content, make no irreversible write,
  ask the user once when the choice changes the outcome, and state the choice in the result.
- Runbook: [Docs and programming model](references/docs-and-programming-model.md)

## Find the useful shape

- **Purpose**: Work back from the behavior the user wants to the judgments it needs, and choose each
  judgment's approach and template.
- **When**: When designing new judgments; a review of existing questions skips it.
- Runbook: [Design patterns](references/design-patterns.md)

## Decide a route

- **Purpose**: Settle a route's options, fallback and correct option before framing and labeling it.
- **When**: When the design-patterns table picks the Route row.
- Runbook: [Route decisions](references/route-decisions.md)

## Frame the decision

- **Purpose**: Agree what a decision does and costs, and discover its failure modes, before writing
  questions.
- **When**: When a judgment will gate behavior or judge outputs, the task writes new questions, and
  `thresholds.json` lacks some of its framing; a review or a `scores.csv` start runs only its Terms
  step.
- **STOP**: Gates question design and case collection on the user's framing answers.
- Runbook: [Framing the decision](references/framing-the-decision.md)

## Design the judgments

- **Purpose**: Write each question from its template and check it against the question rubric.
- **When**: When writing or reviewing questions; a request for only this ends here, listing later
  sections as next steps.
- Runbooks: [Question design](references/question-design.md),
  [Presentation order](references/presentation-order.md)

## Compose and integrate

- **Purpose**: Combine questions into requests, read their answers correctly, and write versioned
  integration code.
- **When**: When the request goes beyond writing or reviewing questions.
- Runbook: [Compose and integrate](references/compose-and-integrate.md)

## Build eval data

- **Purpose**: Collect and split the cases that thresholds, calibration checks and model comparisons
  depend on, each built as production builds and asks it, over enough units to label.
- **When**: Before a threshold is tuned or gates an action that cannot be undone, before
  any likelihood band or model comparison drives behavior, when a gating judgment has no cases, and
  first for reported errors with no labeled `scores.csv`.
- Runbook: [Building eval data](references/building-eval-data.md)

## Store eval files

- **Purpose**: Keep eval files where they belong, in shapes later steps and the script can read.
- **When**: When a step writes or checks `thresholds.json`, `cases.jsonl`, `labels.jsonl`,
  `questions/` or `scores.csv`.
- Runbook: [Eval data schemas](references/eval-data-schemas.md)

## Label cases

- **Purpose**: Label cases so each label measures what its question asks: the innovation council
  labels, the main agent arbitrates blind, and only accepted labels count.
- Runbook: [Labeling cases](references/labeling-cases.md)

## Tune thresholds

- **Purpose**: Tune each threshold for precision against its target, 0.75 unless the user sets a
  higher one; below 0.75 held-out precision, a judgment needs the user's recorded override.
- **When**: When a number from a Jev answer gates behavior.
- Runbook: [Threshold tuning](references/threshold-tuning.md)

## Check calibration

- **Purpose**: Decide whether to read a probability as a likelihood, and whether to recalibrate it.
- **When**: When code reads a probability itself: likelihood bands, escalation bands, weights or
  displayed likelihoods.
- Runbook: [Calibration check](references/calibration-check.md)

## Analyze errors

- **Purpose**: Turn measured errors into the next fix.
- **When**: After a new scoring run on dev, when threshold tuning reports ranking `fails`, and first
  when the user reports errors and a labeled `scores.csv` exists.
- **STOP**: Gates each further fix pass on the user's accept-or-fix answer, and any fix for a policy
  gap or undefined term on the user's definition.
- Runbook: [Error analysis](references/error-analysis.md)

## Add an escalation band

- **Purpose**: Send uncertain answers to a fallback judge only where measurement supports it.
- **When**: Before uncertain Jev answers are sent to a fallback judge.
- Runbook: [Escalation band](references/escalation-band.md)
