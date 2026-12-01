# Design patterns

## Objective

Choose the judgments the application needs, the approach that combines them, and each question's
shape and template.

## Guidance

- Use this runbook when designing new judgments; a review of existing questions skips it.
- Work back from what the application will show, select, change or hand off to the judgments it
  needs, keeping the user's stack and scope.
- For an open-ended request, build the direction that best serves the goal, and list the others in
  the result; for a concrete request, build it.
- Take the first of the rows Gate to Eval judge whose signal matches each judgment; Route, not Gate,
  picks which of two or more options runs, and Gate decides only whether one step runs.
  A Route also follows [route decisions](route-decisions.md).
  Add the Face-value, Changing state, Chain or Place row on top when its signal also holds.
  Start from the named template in `assets/templates/`: `noul-condition.json`, `choice-route.json`
  or `score-dimension.json`.

| Signal | Approach | Question shape | Template |
| --- | --- | --- | --- |
| A costly or risky step should run only for some inputs | Gate | One Noul per trigger reason; "any" in code | `noul` |
| One of several handlers, tools, models or queues must run | Route | A Choice whose options say what each is for | `choice` |
| Code retrieved candidates to order, filter or keep in context | Rerank | One Noul per query and candidate, or a Score per chunk | `noul`, `score` |
| Code found candidate values or spans; one is intended | Select | A Choice over the candidates | `choice` |
| A property is graded on a scale, or reused as data | Grade | One Score per dimension; weights in code | `score` |
| Claims, fields or a summary must match supplied evidence | Verify | One Noul per claim or field | `noul` |
| Traces or outputs need a verdict per failure mode | Eval judge | One Noul per failure mode; exact checks in code | `noul` |
| The input must be flattened before it is judgeable at a glance | Face-value | Pre-process in code, then the row it reduces to | that row's |
| An agent's next step depends on fresh observations | Changing state | Fresh judgments per step; code keeps goals | that row's |
| A violation needs several conditions to hold at once | Chain | One Noul per necessary condition; "all" in code | `noul` |
| An item's fit, membership or identity among existing items | Place | One right: a Choice with its Q11 Noul; several: a Noul per pair | `choice`, `noul` |

- Worked examples: Gate [confidence routing][cr]; Route [function calling][fc], [fan-out][fo];
  Rerank [reranking][rr], [hierarchy][hc]; Select [extraction][ve], [structure][sr];
  Grade [composite][cs], [features][fd]; Verify [citations][cc], [cascades][ec].
- In Changing state, keep inferred state apart from observed facts, and check freshness first.
- Code proposes, Jev judges, code combines: code lists the candidate items, Jev answers one narrow
  question per item, and code counts, compares and aggregates. Never ask a lone Noul whether
  anything in a state of many items qualifies: it names no item, and unrelated items dilute it.
  To locate one item code cannot narrow to, tag each candidate with an ID in state and ask a
  Choice over the IDs with its Q11 Noul, within the pinned model's option and context limits and
  in passes beyond them; code acts on the located item. When several items can qualify, ask one
  Noul per item. Code always proposes pairs.
- Judge the evidence unit: ask about the smallest item whose state holds the evidence a labeller
  would cite, such as one proposed pair of passages or one file, never the container holding it,
  and let code combine the answers, for example by the maximum per container. A container-level
  question dilutes one decisive item among unrelated ones; an item merged from several occurrences,
  such as every definition of one word, is a container too. The item is one code holds whole, such
  as a symbol, file or passage, never a fragment cut from one, such as a word inside a name.
  Code proposes, and keeps its score, at the unit the rule acts on, such as the pair to merge or the
  file to move, picks the evidence units inside it, and reports each finding there.
- Keep the proposer's score: the code that proposes candidates usually measures something, such as
  a similarity, a count or a rule match. Keep it as a baseline and test combining it with Jev's
  answer in code, for example as a product; ship the combination only when it wins as an arm.
  Measure as arms: the literal rule, the written policy's observable condition applied to code
  facts with no weights or added features; the proposer's score alone; each Jev question alone; and
  each Jev question combined with the proposer. When a deterministic arm meets the target, ship the
  one closest to the written policy as a check instead of a judgment. When the condition has several
  code readings, measure each, narrowest first. Measurement decides the end state: an arm counted on
  fewer held-out flags than tuning needs may order arms but never decides it.
  Every condition in a proposer filter or Chain link traces to a clause of the written policy or an
  owner ruling; a feature that is only evidence for a clause is an optional arm, never a required
  condition.
- Score the violation itself: the answer that drives a flag must state the policy's condition, not a
  correlate of it. "Jev would place this item elsewhere" or "these share a topic" can rank well and
  still flag mostly clean cases.
- Chain: each link is a simple observable condition, such as "is this file run by a person" and
  "does it only read the package"; code asks later links only for items earlier links and code
  facts keep, and flags only when every link holds, which raises precision where "any" lowers it.
- Place or pair: choose by what the decision allows, never by a belief about which shape Jev
  reads better. Place: when exactly one code-listed alternative can be right, ask one Choice over
  them with its Q11 Noul, and let code act on the probability of the option it would act on, such
  as an alternative to the current placement. Pair: when each code-proposed pair is decided on
  its own, so none, one or several can hold, ask one question per pair of evidence units and
  combine in code, for example by the maximum. When both shapes fit, and for a policy not about
  placement, each is only an arm: compare them as [error analysis](error-analysis.md)
  describes.
- Pair questions: put both items in one state as named fields, named by role when the policy
  tells the roles apart, each holding only what the question reads. Ask the narrowest relation
  the policy turns on, never bare "same", "similar" or "related"; say which differences do not
  count, and let `false` name the near-miss, such as a shared topic. Give each part a labeller
  can observe apart its own Noul, or use a Score when the policy names a middle outcome. Code
  decides whatever it can compute from the two items, such as equality, order, distance or
  counts, and passes the result as a fact. Put in state any knowledge the relation needs, such as
  accepted variants. A relation between properties that must first be derived from the items is
  not one hop: derive them in code. Pair order follows
  [presentation order](presentation-order.md); the proposer's score stays a measured arm.
- Set each threshold from which mistake costs more, as [threshold tuning](threshold-tuning.md)
  describes; an uncertainty band needs an [escalation band](escalation-band.md) check.
- Send these to code or a reasoning model instead, saying so in the result, never routing them by
  Jev's probabilities or `confidence`:
  - a conclusion that must be reasoned from another judgment's answer inside one question; a
    judgment that needs an earlier answer only to fetch evidence, build its state or choose its
    options is a second Jev request from code, as
    [compose and integrate](compose-and-integrate.md) describes;
  - derivations such as math, dates, counts, numeric nearness, code correctness or logic, and
    exhaustive equivalence or execution tracing, such as identical results for every input; a
    relation read directly off two supplied items is a pair question and stays with Jev;
  - open-ended rankings, such as "is this worth attention", with no observable property;
  - state beyond the pinned model's limit on the [models](https://docs.typesafe.ai/models.md) page;
  - factual claims with no reference evidence in state.

[cr]: https://docs.typesafe.ai/patterns/confidence-routing.md
[fc]: https://docs.typesafe.ai/cookbooks/function_calling.md
[fo]: https://docs.typesafe.ai/patterns/fan-out.md
[rr]: https://docs.typesafe.ai/cookbooks/rerank_typesafe.md
[hc]: https://docs.typesafe.ai/cookbooks/hierarchical_classification.md
[ve]: https://docs.typesafe.ai/cookbooks/pre_parsed_value_extraction_cookbook.md
[sr]: https://docs.typesafe.ai/cookbooks/autoformat.md
[cs]: https://docs.typesafe.ai/patterns/composite-scoring.md
[fd]: https://docs.typesafe.ai/cookbooks/autoresearch_feature_discovery.md
[cc]: https://docs.typesafe.ai/cookbooks/citation_check.md
[ec]: https://docs.typesafe.ai/cookbooks/sde_cascade.md
