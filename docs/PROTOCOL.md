# Evaluation protocol

Committed before any held-out scenario, held-out seed or held-out repository label was inspected.
Anything changed afterwards is listed under "Deviations" at the end.

## Hypotheses

* **H1 (value).** A policy that learns P(harm | change, consumer) and spends coordination tokens where the
  expected rework avoided exceeds the cost completes more correct work per token than the best tuned simple
  policy under the same coordination budget.
* **H2 (labels).** Refreshing hides whether staleness would have mattered. Labels from replaying the
  pre-refresh snapshot against the change (hindsight labels) give lower downstream cost and better calibration
  than labels taken only from integrations that went ahead stale.
* **H3 (transfer).** The advantage in H1 survives on scenario shapes not used in development.

## Targets set by the project brief

* T1: at least 20% fewer coordination failures than the strongest equal-budget baseline.
* T2: at least 10% more correct work per token than the strongest baseline.

"Strongest" is decided per metric and per scenario **from the held-out data itself**, which favours the
baselines. The oracle is an upper bound and is never counted as a baseline.

## Design

* Development: scenarios D1 to D5, training seeds 0 to 29, tuning seeds 100 to 139.
  Every tunable policy got four configurations; the winner on mean correct work per million tokens is frozen
  in `results/tuned.json`.
* Held-out: scenarios H1 to H8 (`experiments/scenarios.py`), seeds 10000 to 10099.
* Every policy sees the same tasks, changes, delays, losses and hidden harms on a given seed.
  All share one token budget, one deadline, one coordination allowance and one integration gate.
* A learning policy enters each held-out project with a copy of its development-trained state and keeps
  learning inside that project only, so seeds stay independent.
* Statistic: paired difference per seed, 95% percentile bootstrap (10,000 resamples), and the exact list of
  scenarios won, tied and lost. A tie is an interval that contains zero.

## Primary metrics

1. Correct tasks per million tokens (all tokens, including coordination and rework).
2. Coordination failures: failed integration gates caused by staleness, plus escaped wrong results.

Secondary: correct tasks, escaped errors, rework, coordination tokens, waiting time, makespan, needless
refreshes, Jain fairness, Brier score.

## Natural-history study

* 18 public Python repositories, split by hash of the name into 9 development and 9 held-out.
* Commits are visited in hash order. The run stops on **elapsed time**, never on the labels seen.
* A break counts only if it reproduces on a second run.
* The label is executable: does a test module written against the parent commit still pass once the commit's
  library changes are applied?

## Live-agent study

* Real model agents on a real repository, graded by hidden tests they never see. Small by design; it checks
  that the harness works end to end and shows what the failures look like. It cannot support claims about rates
  unless its interval says so.

## What would count against the proposal

* If version checks or speculative verification match it, the report says so and the claim narrows.
* If the oracle itself cannot reach T1 or T2 over the best baseline, the target is out of reach for *any*
  coordination policy in that setting, and the report gives the headroom.

## Deviations

1. `python-tabulate` (development split) was dropped after five commits because its older test suites hang until
   the timeout and stalled the miner. That leaves 17 repositories, 8 development and 9 held-out. The reason was
   running time; its five commits had one harmful pair in 36.
2. **Second round.** On H1 to H8 the frozen policy (`cfac`) lost to central orchestration: 2.0% less correct work
   per token and 23% more coordination failures, pooled. The first-round result stands and is reported. Diagnosis:
   serialising coupled tasks avoids staleness, while `cfac` only reacts to it. The policy gained learned placement
   (`cfac_sched`): the harm rate it has learned also decides which ready task to start and when to leave an agent
   idle. It was tuned on D1 to D5 only, with four configurations like every other policy.
   * Added baselines, because a reviewer would ask for them: serialising plus speculative verification
     (`serial_verify`), serialising plus version checks (`serial_version`), and a serialising oracle as a new bound.
   * Confirmation set: scenarios C01 to C12, drawn at random by `experiments/scenarios.py:confirm` with a fixed
     seed, and new seeds 50000 to 50059. This paragraph and the code were committed before the set was run.
   * Makespan is reported next to the primary metrics, because waiting is invisible to a per-token metric.
   * Ablations use the confirmation set and remove one part of `cfac_sched` at a time.
