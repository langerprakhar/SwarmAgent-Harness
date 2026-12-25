# Architecture

```
 agents (Claude Code, Codex, scripts)      people
        | MCP / REST / CLI                   | CLI / REST / dashboard
        +------------------+-----------------+
                           v
                  ops.py: one table of operations, checks role and arguments
                           v
   coordinator.py  -- asks --> policy/engine.py: fixed rules, then expected cost
        |      |                       ^
        |      +-- repo.py: private clone, one worktree per attempt, integration branch
        |                              | labels from replayed tests
        v                              |
   store.py: SQLite event log --> projections (tasks, views, changes, messages, policy)
```

## One task from start to finish

1. `claim` leases a ready task and creates a worktree at the current integration commit. The versions the agent
   can see are recorded as its view. If every ready task overlaps files that others are editing and such overlaps
   have hurt before, the claim is refused for now.
2. `check_in` compares the view with the present. A revised human requirement forces a refresh. Otherwise the
   policy picks carry on, test-merge, read the notice, or refresh.
3. `refresh` saves a snapshot, replays it against each unseen change to make labels, then merges verified work.
4. `submit` merges the work with the integration branch in a scratch tree and runs the check there. If it passes,
   the branch moves forward by compare-and-swap, new component versions are published and notices go out.
5. Labels update the model, and the model is saved in the event log.

## How it fails safely

| Failure | What happens |
| --- | --- |
| Agent crashes | The lease expires and the task is offered again. A new fence number shuts out the old worker |
| Coordinator crashes | Every state change is one SQLite transaction. State is rebuilt from the log; `sharewave replay` checks this |
| Message delayed, repeated, reordered or lost | Delivery is at least once with acknowledgement and retry; repeats are dropped by id. Messages are hints: correctness comes from versions and the merge gate |
| Same request sent twice | Idempotency keys return the first result |
| Agents contradict each other | Both proposals stay visible. Evidence is counted by independent source, so agents quoting one source are one voice. Tests or a human decide |
| Agent claims success wrongly | The claim is recorded and ignored. Only the merged test run completes a task |
| Agent tries to change a requirement | Refused by role in the store, below every interface |

## Fixed and learned

| Fixed by rule | Learned from outcomes |
| --- | --- |
| Human requirements, prerequisites, open questions | Chance that a change breaks a given consumer |
| Completion only by passing tests | Share of work lost when a break is found late or early |
| Promotion only after approval | How much to avoid starting beside overlapping work |

## Interfaces

`ops.py` is the only list of operations. The CLI, the REST API and the MCP server are generated from it.

- REST: `GET /api/projects`, `GET /api/study`, `GET /api/{project}/status`, `GET /api/{project}/events`, and
  `POST /api/{project}/{operation}`. Every request needs a bearer token. Tokens are stored as hashes, and an agent
  token works for one agent in one project.
- MCP: `sharewave mcp PROJECT AGENT` on standard input and output. It offers agent operations only.
- Dashboard: one page that rebuilds its view from the event log. The replay slider uses the same code as the live
  view. Text from agents is inserted as text, never as markup.

## Limits

- One machine. SQLite and local Git; no distributed deployment.
- Change analysis understands Python. Files in other languages are merged and tested, but produce no change
  notices.
- Test isolation is described in the README. It is not a container.
- `REST` and `MCP` callers trust the machine that holds the state directory. Anyone who can write there can act as
  the human.
