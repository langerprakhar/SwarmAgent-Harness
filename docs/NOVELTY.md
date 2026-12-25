# ShareWave-Agents novelty audit


Most of the original idea already exists. Adaptive topologies, relevance judging, version guards, stale-state benchmarks and learned routing all have 2026 papers. What remains is narrow: learning when to synchronise from replayed tests, so that refreshing never hides the training label.

## Not claimed as new

| Idea | Already shown by |
| --- | --- |
| Parallel agents’ changes can pass alone and fail together | [STALE](https://arxiv.org/abs/2609.25396), [CooperBench](https://arxiv.org/abs/2601.13295), and [Crystal](https://www.cs.ubc.ca/~rtholmes/papers/fse_2011_brun.pdf) for human developers in 2011 |
| Telling agents about each other’s changes and letting a model judge relevance | [CoAgent](https://arxiv.org/abs/2606.15376) |
| Most stale state is harmless, so guard only what matters | [Stale Does Not Mean Unsafe](https://arxiv.org/abs/2609.29522) |
| A small learned router for stale state | [Stale Does Not Mean Unsafe](https://arxiv.org/abs/2609.29522), trained offline |
| Changing who talks to whom during a task | [DyTopo](https://arxiv.org/abs/2602.06039), [MANTA](https://arxiv.org/abs/2607.28527), [ACTS](https://arxiv.org/abs/2610.25851) |
| Weighing the value of a message against its cost | [SeqComm-DFL](https://arxiv.org/abs/2604.08944) and earlier work on communication in Dec-POMDPs |
| Predicting which changes break which tests | [Predictive Test Selection](https://arxiv.org/abs/1810.05286) |
| Merging early in the background to find conflicts | [Crystal](https://www.cs.ubc.ca/~rtholmes/papers/fse_2011_brun.pdf) |
| Using an executed counterfactual to say which cause mattered | [Attributing Agent Failures](https://arxiv.org/abs/2611.05650), as a reporting standard |

## Competitors: method and evidence

Numbers are the authors’ own. They come from different tasks and cannot be compared with each other or with ours.

| Work | Research problem | Algorithm | Evaluation | Strongest reported result | Limits | Overlap with ShareWave |
| --- | --- | --- | --- | --- | --- | --- |
| [ParallACT](https://arxiv.org/abs/2611.00314) | Parallel agents with dependent goals | A messaging layer between running agents, compared with sharing setups | 155 code-editing instances | Contradictory goals: 62% with an oracle message, 16% unaware, 32% with synchronised sharing | About a third of messages are never read | High. Same failure, no learned decision |
| [STALE](https://arxiv.org/abs/2609.25396) | Silent semantic merge failures | Benchmark plus one-message repair | 417 Django pairs and constructed cases | Constructed cases fail 97% of the time; one oracle message recovers 82% | Only 1 of 834 natural runs showed interference | High. Our history study agrees that natural harm is rare |
| [CLASHarness](https://arxiv.org/abs/2610.19128) | Agents sharing one computer | Benchmark | 600 rounds, 15 models | Best model reaches 28.7% | Computer use, not code | Low |
| [MANTA](https://arxiv.org/abs/2607.28527) | Which team structure to use | Mutates the topology | Several reasoning and coding sets | 74.0 against 68.2 for ADAS | Does not model old information | Medium. We adapt timing, not topology |
| [DyTopo](https://arxiv.org/abs/2602.06039) | Who should talk to whom each round | Matches what agents need and offer | Reasoning and coding sets | +6.2 points on average | Memory only grows; nothing expires | Medium |
| [ACTS](https://arxiv.org/abs/2610.25851) | Topology under a token cost | Value-based multi-agent reinforcement learning | Reasoning and coding sets | +3.2 and +6.2 points, about 15% fewer tokens | Does not model old information | Medium. Shares the cost-aware goal |
| [CoAgent](https://arxiv.org/abs/2606.15376) | Concurrency control for agents | Serial order, push notices, model judges relevance | 10 runs per cell | Close to serial correctness, 1.4× faster, 1.15× tokens | About 5% of judgements wrong; no learning | Very high. It is one of our baselines |
| [ARIA](https://arxiv.org/abs/2610.20780) | Repairing runs that go wrong | Learned runtime repair | Several agent benchmarks | Not restated here | No explicit model of old information | Medium |
| [SWE-Shift](https://arxiv.org/abs/2610.32196) | Requirements and evidence that change midway | Benchmark | 120 scenarios, 17 systems | Best system falls from 67.4% to 24.8% when conditions shift | Single agent | Medium. Notices help by 6 to 9 points |
| [AgentDescent](https://github.com/Birfy/agentdescent) | Improving prompts and skills in parallel | Asynchronous merging with a bound on staleness | Repository description only | Not verified | Optimises prompts, not shared code | Medium |
| [Fresh at Decision, Stale at Action](https://arxiv.org/abs/2610.18126) | Decisions that go out of date | A decision ledger with text-matching lookup | Controlled agent tasks | Indirect cases rise from 50 to 93 | Lookup is not learned | High. It is one of our baselines |
| [Stale Does Not Mean Unsafe](https://arxiv.org/abs/2609.29522) | Separating harmless from harmful staleness | Predicate guards and a small offline router | Controlled agent tasks | Harmless blocks fall from 94.6% to 0% | Not online; not labelled by replay | Very high. The closest in concept |
| [NP-Bench](https://arxiv.org/abs/2610.07261) | Conflicts between coding agents | Proactive scheduling | Abstract only | 9 of 9 against 1 of 9; conflicts 13 to 0 | Read in abstract only | High for our placement step |

## Competitors: information and communication

| Work | Main assumption | What each agent can see | When it communicates | How old or conflicting information is treated |
| --- | --- | --- | --- | --- |
| ParallACT | Agents run at the same time and can be interrupted | Its own workspace and messages | When agents choose to | Left to the agents |
| STALE | Two changes to one base | Its own snapshot | Never, or one message | Measured at merge |
| CLASHarness | One shared desktop | The live screen | Not the focus | Measured as clashes |
| MANTA, DyTopo, ACTS | Work proceeds in rounds | Messages routed by the topology | Each round, as the topology allows | Not modelled |
| CoAgent | A serial order of agents exists | Its own state plus pushed notices | On every conflicting write | A model judges each notice |
| ARIA | Failures can be seen while running | The run so far | When a repair fires | Not explicit |
| SWE-Shift | One agent; the world changes | Evidence that may be old | Notices, as a control | Measured |
| AgentDescent | Changes can be merged later | Its own copy | On merge | A limit on how old a change may be |
| Fresh at Decision | Decisions are recorded | Its own context plus the ledger | On lookup | Matching decisions are shown again |
| Stale Does Not Mean Unsafe | Preconditions can be written down | State with versions | Before acting | Blocks only when a condition is broken |
| **ShareWave** | Work has runnable tests | A workspace at a known version, plus notices | At check-ins, when it is worth the cost | Learned chance of harm; fixed rules for human requirements |

## Older foundations

- **Dec-POMDPs and communication.** Deciding whether to communicate at a cost under partial observation is a classic decentralised control problem (Goldman and Zilberstein). Our formal model is a special case.
- **Multi-agent reinforcement learning.** Learning when and what to communicate under partial observation is well studied. ACTS brings it to language-model agents.
- **Age and value of information.** Work on [semantic communication](https://arxiv.org/abs/2406.14594) and related measures already says that age alone is a poor guide and that the effect on decisions matters.
- **One-sided feedback.** When one action hides the outcome, a greedy learner can get stuck. This is “apple tasting” ([recent treatment](https://arxiv.org/abs/2306.06250)). Replay removes the problem by observing the outcome under both actions.
- **Task scheduling and optimistic concurrency.** Leases, version checks and avoiding conflicting work at the same time come from databases and distributed systems.
- **Consensus and conflict resolution.** We do not vote. A conflict between agents goes to tests or to a human.

## The narrowest claim left

> ℹ️ A coding-agent runtime can learn online when to resynchronise from labels made by replaying the state before a refresh against the change it had not seen. The label does not depend on the decision, so the learner needs no exploration and does not get stuck.

A second, empirical contribution stands beside it: measurements of how rarely an old view breaks real code, and of how little even an informed scheduler gains. Both suggest caution about how much coordination can help.

The claim would fall if any of these were shown:

- Earlier work trains a synchronisation or notification policy from re-executed tests.
- Asking the agent whether a refresh mattered works as well in practice. In simulation it already does once cheap checks exist.
- A fixed rule, such as “refresh when the changed name appears in your code”, matches it across settings. On our code history it does.

## Gaps in this audit

- **ADAPT was not identified with certainty.** Several papers use similar names, among them [AdaptOrch](https://arxiv.org/abs/2602.16873). Which one was meant is an open question.
- **Read in part.** Several papers in the table were read as web copies that stopped before their appendices.
- **Abstract or description only.** [DriCo](https://arxiv.org/abs/2612.20517), which learns coordination from drift, NP-Bench and AgentDescent. DriCo should be read in full before any submission.
- **Found but not read.** [Communication-mode selection](https://arxiv.org/abs/2612.32102), [When Should an Agent Refresh](https://arxiv.org/abs/2611.01429), [online feature refreshing under constraints](https://arxiv.org/abs/2612.18345), [cost-aware speculative execution](https://arxiv.org/abs/2606.07846), [gated counterfactual memory](https://arxiv.org/abs/2612.36782) and [contextual counterfactual credit](https://arxiv.org/abs/2603.06859). The second and the last two could overlap with the claim.
- **Mostly preprints from 2026.** Few had been peer reviewed when this was written.
