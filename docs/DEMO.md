# Eight-minute demonstration

**Before you start.** Run `scripts/demo.sh` once so that the projects exist, and open the printed link. It takes one
to two minutes the first time. Say at the outset: *the agents here are scripts, not language models. The merges,
the tests and the learning are real.*

| Time | Show | Say |
| --- | --- | --- |
| 0:00 | Project **C. A contract changes and nobody checks**. Press Replay | Ann changes a function. Bob builds on the old version. His tests pass alone, and the merge fails. This is the conventional result |
| 1:15 | Same project, drag the slider to just after Ann's merge | Here is the stale moment. Two agents are marked out of date. Bob will break. Cyd will not. The system has to tell them apart |
| 2:00 | Project **A. Normal coordination** | A documentation change. Nobody is interrupted. A cheap test-merge confirms it |
| 2:40 | Project **D. Controller, first contract change it meets** | Bob is told to refresh at once. Point at the bars: carrying on costs more than refreshing. Cyd carries on. This knowledge came from real public repositories, so it is learned, but before today |
| 3:40 | Project **E. Controller, first hidden change of unit** | The signature is the same and the meaning differs. The estimate is about 10%, so Bob carries on. A later test-merge catches it. The system then replays Bob's work and records that the old view would have failed |
| 4:40 | Project **E. Hidden change in a module never seen before** | After eight practice projects with other modules, the estimate is 56%. Bob is told to refresh before writing anything. Cyd is still left alone. The module is new, but the kind of change is the one it practised on |
| 5:40 | Project **G. Fixed rules, nothing learned** | These are programmed, not learned. A person revised a requirement, so refreshing is compulsory. Two agents disagree about the currency, so a person must answer |
| 6:20 | **Compare runs** | Always refreshing also avoids every failure, with twice the refreshes. On the contract change our system and that simple rule tie on failures |
| 6:50 | **Evidence** | In simulation: 2.5% more work per token and 14.7% fewer failures than the best baseline. We aimed for 10% and 20%. On real code history, simple rules do as well. With 12 real agent runs, a good prompt did as well |
| 7:40 | Stay on Evidence | What is new is how the training label is obtained. The open question is where it pays. That is the proposal |

## Likely questions

- **Is this learned or scripted?** Every decision carries a tag: *learned estimate* or *fixed rule*. The task sizes
  in the demo were chosen so that the estimate changes the decision. With much larger tasks it would always refresh.
- **Why not just tell agents to check for changes?** In our small live test that worked equally well. A larger test
  is the first step of the proposal.
- **Does the simulator prove anything about real agents?** No. It compares policies under stated assumptions.
- **Which live agents were used?** Claude Haiku: 12 graded runs, and one run with three agents at once. Codex was never run live here.
