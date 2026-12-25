# ShareWave-Agents research report


In simulation, a coordinator that learns when an agent’s old view matters did 2.5% more correct work per token than the strongest baseline, with 14.7% fewer coordination failures. Both numbers miss the targets of 10% and 20%. On real code history the learned rule only tied simple rules, and with real agents a plain prompt did as well.

## Question and hypotheses

The question is when a coding agent should stop and refresh its view of a project that others are changing. Refreshing too often wastes tokens. Refreshing too rarely produces work that passes alone and fails after merging.

Three hypotheses and two targets were written down and committed before any held-out result was seen.

| Hypothesis | Verdict |
| --- | --- |
| H1. Weighing learned harm against cost does more correct work per token than the best tuned simple policy | Failed in round one. Supported in simulation in round two, by a small margin, after a redesign |
| H2. Labels from replayed tests teach better than labels from failures alone | Supported against outcome-only labels in simulation and on code history. An agent’s own report did as well in one setting |
| H3. The advantage carries over to unseen situations | Partly. It held on 12 random simulated scenarios. It did not hold on unseen repositories, where simple rules tied or won |

| Target from the brief | Best pooled result against the strongest baseline | Met |
| --- | --- | --- |
| At least 20% fewer coordination failures | 14.7% fewer (interval 9.7 to 18.8) | No |
| At least 10% more correct work per token | 2.5% more (interval 1.9 to 3.0) | No |

## Method

The coordinator keeps an append-only event log. When verified work lands, each changed file gets a new version and each changed function gets a kind: documentation, addition, internal, optional argument, signature or removal.

Before each big step an agent checks in, and the coordinator takes the option with the least expected token cost.

| Option | What it costs | When it wins |
| --- | --- | --- |
| Carry on | Chance of harm × rework if the merge fails | Harm is unlikely, or the task is small |
| Test-merge | One test run, plus a refresh if it fails | Work exists that can be tested |
| Read the notice | One short model call, with some errors | The change is small and hard to classify |
| Refresh | Reloading context, plus early rework | Harm is likely and the task is large |

The chance of harm comes from an online Bayesian logistic model over the kind of change, whether the consumer names what changed, whether the dependency was declared, and the size.

**Where the training labels come from.** A refresh normally hides the answer: once an agent has refreshed, nobody learns whether the old view would have failed. ShareWave saves the state from before the refresh and later runs that agent’s tests with the change merged in. The label exists whatever was decided. If nothing had been written yet, the finished work is run against the old version instead.

**Placement.** The second version also uses the learned harm rate to choose which ready task to start, and to leave an agent waiting when a likely conflict is in progress.

**Fixed rules come first.** A revised human requirement always forces a refresh, an open question to a human always blocks, and only a passing test on the merged code completes a task. The learner cannot override these.

## Simulated evidence

Everything in this section comes from a synthetic simulator. It says nothing directly about real coding agents.

### Round one: the first version lost

On 8 held-out scenarios with 100 seeds each, the first version did 2.0% less correct work per token than serial scheduling with a model judge (interval 1.7 to 2.4), and had 23.3% more coordination failures. It only reacted to conflicts, while serial scheduling avoided them. That result stands. Placement was added afterwards and tuned on development scenarios only.

### Round two: the redesign won by a little

Twelve new scenarios were drawn at random, with 60 new seeds each. Values are the redesigned policy relative to each alternative, averaged over scenarios, with 95% bootstrap intervals. All policies had the same token budget.

| Alternative | Correct work per token | Coordination failures |
| --- | --- | --- |
| Serial schedule, model judges | +2.5% (1.9 to 3.0) | −14.7% (−18.8 to −9.7) |
| Serial schedule, test-merge | +4.3% (3.8 to 4.9) | −9.3% (−13.2 to −4.3) |
| Our first version | +4.6% (4.0 to 5.2) | −26.0% (−29.2 to −22.1) |
| Push notices, model judges (CoAgent style) | +7.0% (6.3 to 7.7) | −27.0% (−30.3 to −22.6) |
| Refresh on a timer | +7.2% (6.5 to 7.8) | −53.0% (−55.3 to −50.6) |
| Test-merge often | +8.4% (7.8 to 9.1) | −27.2% (−30.7 to −23.7) |
| Decision ledger, top matches | +8.5% (7.8 to 9.2) | −50.0% (−52.2 to −47.4) |
| No coordination | +9.1% (8.4 to 9.8) | −69.7% (−71.1 to −68.2) |
| Refresh on contract changes | +9.4% (8.7 to 10.2) | −56.4% (−58.4 to −54.3) |
| Serial schedule, refresh always | +10.1% (9.4 to 10.8) | −8.5% (−13.1 to −3.0) |
| Prompted to check | +14.6% (13.8 to 15.4) | −23.6% (−27.1 to −19.2) |
| Refresh on every change | +15.9% (15.1 to 16.7) | −25.5% (−29.0 to −21.6) |
| Random refreshes, matched rate | +18.2% (17.4 to 19.0) | −69.7% (−71.0 to −68.3) |
| Shared memory | +26.6% (25.6 to 27.6) | −15.7% (−20.8 to −9.5) |

A broadcast baseline ran out of tokens and finished far less work, so it is left out of the table.

Three cautions apply.

- **Best baseline per scenario.** Against whichever baseline did best in each scenario, work per token was reliably higher in 6 of 12 and tied in 6. Failures were reliably lower in 1, tied in 8 and higher in 3.
- **Fewer tasks finished.** The policy finished 0.9% fewer correct tasks than serial scheduling with a model judge (interval 0.5 to 1.4). It gains by spending fewer tokens.
- **Slower.** Projects took 907 units of simulated time against 888, because agents wait more.

### There is little left to gain in this setting

A serial scheduler that is told which changes will do harm gains only 0.6% to 9.7% over the best simple rule across 16 conditions. It passes 5% only when changes are very frequent. This is a strong reference, not a proven maximum: in one of the 12 random scenarios it lost to our policy.

A firm bound comes from the token accounts. Coordination and rework together take 18.5% of the tokens of the strongest baseline. Removing all of both would raise work per token by 23% at most. Reaching 10% means removing about half of it.

### Which parts matter

| Part removed | Effect of having it on work per token | Effect on failures |
| --- | --- | --- |
| Limiting who is considered affected | +6.9% | −13.5% |
| Learned placement | +4.6% | −26.0% |
| Weighing costs | +3.8% | −47.0% |
| Both cheap checks | +2.5% | −18.5% |
| Skill matching | +2.4% | no clear effect |
| Memory between projects | +2.2% | +6.0% |
| Learning the harm rate | +2.1% | +23.1% |
| Model judge | +0.9% | no clear effect |
| Kind of change | no clear effect | +6.5% |
| Dependency signal | no clear effect | no clear effect |
| Conflict signal | −0.4% | no clear effect |
| Budget pacing | −0.5% | +7.2% |
| Learning rework costs | −0.7% | +6.1% |

Learning saves tokens by accepting more failures. Three parts, the conflict signal, budget pacing and learned rework costs, made results slightly worse and should be removed in the next version.

### Replayed labels against other labels

With only refresh and carry on available, replayed labels gave 4.1% to 4.9% more work per token than labels from failures alone, but with 70% more failures. With the cheap checks available the gain fell to under 1% and failures fell by 36% to 39%. Asking the agent afterwards whether the refresh mattered did as well as replay once cheap checks were available.

## Real code history

We took 678 commits from 17 public Python repositories and ran the previous version’s test files against each commit’s library changes. Every test file is a real consumer whose view is exactly one change old. Only 69 of 8,882 pairs broke (0.8%), and 56 commits (8%) broke at least one test file.

| Most serious change the test file faced | Test files | Broken | Share |
| --- | --- | --- | --- |
| Documentation or comments only | 926 | 0 | 0.0% |
| Something new added | 251 | 0 | 0.0% |
| Same signature, different inside | 6,179 | 39 | 0.6% |
| New optional argument | 241 | 2 | 0.8% |
| Signature changed | 420 | 9 | 2.1% |
| Something removed | 865 | 19 | 2.2% |

More than half of the breaks came from changes that left every signature alone. A rule that only watches interfaces cannot see them.

### The learned rule did not beat simple rules

The 9 repositories in this test were not used in development. The table shows mean cost, where 1.00 is the cost of refreshing every time.

| If a break costs | Never refresh | Refresh when the changed name appears in the consumer | Learned rule, still learning | Learned rule against the best simple rule |
| --- | --- | --- | --- | --- |
| 3 refreshes | 0.03 | 0.18 | 0.03 | +2% (0 to 4) |
| 10 refreshes | 0.09 | 0.20 | 0.09 | +2% (−11 to 17) |
| 30 refreshes | 0.27 | 0.24 | 0.25 | +2% (−17 to 23) |
| 100 refreshes | 0.91 | 0.40 | 0.55 | +37% (4 to 84) |
| 300 refreshes | 2.72 | 0.85 | 0.77 | +10% (−28 to 80) |

The model ranks risky changes well (area under the curve 0.84 while learning, 0.80 when only transferred). It overstates the risk on new repositories: it predicts 4.7% on average and 0.9% happens. Without learning on the new repository it is 43% to 133% worse than the best simple rule.

### Replayed labels avoid a trap

Starting with no history, at a loss of 30 refreshes, a learner fed only by observed failures refreshed every time and never recovered (cost 1.00). With 10% random exploration it reached 0.41. With replayed labels it reached 0.25 to 0.26.

### A correction made during the study

The first labels counted 131 breaks. Eleven were documentation-only changes, which cannot break a test, so we looked closer. Some test suites build test names from the clock, and names that vanished between runs had been counted as failures. All 109 commits with a reported break were run again under a stricter rule, leaving 69. The conclusions about the learned rule did not change.

## Real agents and real change pairs

### Twelve live runs

Claude Haiku agents each added a feature to the open-source library TinyDB. While each one worked, a scripted change landed in the code it relied on. Two of the four changes were harmful and two were harmless. Hidden tests graded the merged result.

| Group | Correct after merging | Passed its own tests alone | Mean tokens | Mean seconds |
| --- | --- | --- | --- | --- |
| No coordination | 2 of 4 | 4 of 4 | 46,858 | 13.1 |
| Prompted to check for changes | 4 of 4 | 4 of 4 | 48,788 | 22.6 |
| ShareWave runtime | 4 of 4 | 4 of 4 | 49,605 | 28.9 |

- **The failure is real.** Both harmful cases passed alone and failed once merged.
- **The prompt tied the system.** ShareWave skipped both harmless changes, while the prompted agents synchronised every time. That saved about 1,000 tokens on harmless cases and cost about 2,700 more on harmful ones.
- **Four runs per group support no claim about rates.** About 45,000 tokens of each run are fixed overhead.

The agents ran as Claude Code subagents and used the ShareWave command line. They did not run through the Claude Code adapter. No Codex run took place.

### Three live agents at once

In one further run, three Claude Haiku agents worked at the same time. Ann turned a cache property into a method, Bob built on that cache, and Cyd wrote an unrelated export.

- Cyd was told to carry on, and finished on the first try.
- For Bob the system estimated a 35% chance of harm and asked him to read the notice instead of forcing a refresh. He submitted his old version anyway, and the merge gate rejected it. After a refresh he fixed it and passed.
- The merged result passed all 274 tests and both hidden tests.

The gate caught the mistake, but the coordination decision was the weaker one. Bob had working code, so a test-merge or a refresh would have avoided the failed submission. This is one run and has no comparison group. Its full trace is in the repository.

### Django pairs from STALE-bench

We replayed 24 randomly chosen pairs of real Django changes through the runtime, using the benchmark’s reference patches and Django’s own tests. No model was involved. Two pairs could not run because a patch did not apply. In all 22 others, the second change still passed its tests after merging on top of the first.

This agrees with the benchmark’s own finding of one case in 834 runs. Our model predicted a 17% chance of harm on average for these pairs, which is far too high. We did not check whether the second change broke the first one’s tests.

## Claims ledger

### Implemented and verified by tests

- Durable event log, rebuild from the log, crash recovery, leases that shut out a lost worker, and submissions that can be repeated safely.
- Messages that tolerate delay, loss, reordering, duplicates and contradiction.
- Separate Git worktrees, a merge gate that runs tests, learned placement, and no writes to the source repository.
- Role-based authority: agents cannot change human requirements or approve their own promotion.
- Command line, REST with bearer tokens, MCP server, dashboard, replay and export.
- Replayed labels in both directions.

### Implemented but only partly verified

- The Claude Code and Codex adapters pass contract tests with stand-in programs. Neither has completed a live run, because this environment had no signed-in command line for either.
- CooperBench and ParallACT loaders build projects. Their official graders need Docker, which was not available.
- The installer was run on Linux only. The macOS and Windows paths are untested.
- Test isolation uses Linux namespaces and resource limits. It is not a container or a virtual machine, and on macOS there is no network isolation.

### Supported by statistics, in simulation only

- The redesigned policy does slightly more correct work per token than every baseline tested, pooled over 12 random scenarios.
- It has fewer coordination failures than every baseline in the table, pooled the same way.
- Learned placement, cost weighing and limiting recipients each contribute.

### Supported on real code history

- One-change-old views rarely break existing tests in these 17 libraries.
- Replayed labels beat outcome-only labels when learning starts from nothing.

### Not supported

- A 20% cut in failures or a 10% gain in work per token.
- Any advantage over simple rules on unseen repositories.
- Any advantage over a plain prompt with real agents.

### Unverified novelty

- We found no earlier work that trains a synchronisation policy for coding agents on replayed tests. Several close papers were read only in part, so this is a search result, not a proof.

## Limitations and next steps

- **The simulator favours us.** Its authors also wrote the policy, and harm depends on the same features the model reads.
- **Tests stand in for consumers.** The history study uses existing tests. Agents writing new code may be hurt more often, or less.
- **Labels are as good as the tests.** A break that no test catches is recorded as harmless.
- **Baselines are our own versions.** They follow the ideas in the published papers and are not the authors’ code.
- **The live evidence is tiny.** It has 12 graded runs and one three-agent run, with one model and one library.
- **The redesign followed a loss.** Round two used new scenarios and seeds, but the design was chosen after seeing round one fail.
- **History stopped on time.** Mining ended at 678 commits when time ran out, not at a planned sample size.

The next step is a live study large enough to separate the harness from a plain prompt, on tasks where interference is common. The proposal document sets out the plan.

## Reproducing the results

| Step | Command |
| --- | --- |
| Install | scripts/install.sh |
| Demonstration and dashboard | scripts/demo.sh |
| Tests | .venv/bin/python -m pytest |
| Simulations | python -m experiments.run, with main, confirm, ablate, labels, headroom or sweep |
| Tables and intervals | python -m experiments.analyze |
| Code history study | python -m experiments.history\_study |
| Django pairs | python -m experiments.benchmarks path/to/STALE-bench |

The repository holds the raw rows for every simulated run and the frozen protocol with its list of deviations.
