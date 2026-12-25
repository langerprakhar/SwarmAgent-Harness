# ShareWave-Agents

Several coding agents work on one repository. One of them changes something. Should the others stop and refresh, or carry on?

ShareWave runs the agents in separate Git worktrees, tests every merge, and learns when an agent's old view actually matters. It works with Claude Code, Codex, or anything that speaks MCP or REST.

**Status: research prototype.** In simulation it does 2.5% more correct work per token than the strongest baseline, with 14.7% fewer coordination failures. The goals were 10% and 20%. On real code history it does not beat simple rules, and in 12 live runs a plain prompt did as well.

## Try it

You need Git and Python 3.11 or newer. No model or account is used.

```bash
scripts/install.sh     # Linux, macOS, WSL
scripts/demo.sh        # runs 14 small scripted projects, then prints a dashboard link
```

On Windows, run `powershell -File scripts\install.ps1`. It installs inside WSL. Only the Linux path has been tested.

The demo agents are scripts, not language models. The Git merges, the tests and the learning are real.

## Use it on your repository

1. Copy `examples/project.toml`, point `source` at your repository and describe the tasks. Give each task a `check` command, because a task counts as done only when its check passes on the merged code.
2. Load it and start your agents:

```bash
.venv/bin/sharewave load my-project.toml
.venv/bin/sharewave run my-project      # starts `claude` or `codex` with your own sign-in; this spends your quota
.venv/bin/sharewave serve               # dashboard on this machine
```

ShareWave works in its own clone. Nothing is pushed. `promote` copies verified work to a branch in that clone, and only after you `approve` it.

To connect another agent yourself, give it `sharewave mcp PROJECT AGENT` as an MCP server, or a token from `sharewave token agent --project PROJECT --agent AGENT` for the REST API. An adapter for a new command-line agent is one class in `sharewave/agents.py`.

## Before you run code you do not trust

Checks run with no network, limited memory and time, and an empty environment, using Linux namespaces. This is not a container: a check can still read files your user can read. Run the whole harness in a virtual machine for untrusted code. On macOS the network is not cut off. `sharewave doctor` shows what applies on your machine.

The agents themselves run with their own permissions and network access.

If you serve beyond your own machine, put TLS in front. Tokens travel in the clear otherwise.

## Commands

| Command | What it does |
| --- | --- |
| `demo`, `serve`, `doctor` | Demonstration, dashboard and REST API, machine check |
| `load`, `run` | Create a project from TOML, drive its agents |
| `mcp`, `token` | Connect other agents |
| `replay`, `export` | Rebuild state from the event log and compare; write the log as JSON lines |
| `bench` | Turn a STALE-bench, CooperBench or ParallACT instance into a project |
| `status`, `events`, and one per operation | Everything the API can do; see `sharewave --help` |

## Where things are

| Path | Contents |
| --- | --- |
| `sharewave/core` | Event log, messages, worktrees, merge gate |
| `sharewave/policy` | The learned policy and the baselines |
| `sharewave/sim` | Simulator |
| `sharewave/bench` | Code-history miner and benchmark loaders |
| `experiments`, `results` | Studies and their raw output |
| `docs/FORMAL.md` | Problem definition, algorithm, what can be proved |
| `docs/ARCHITECTURE.md` | How the runtime works and how it fails safely |
| `docs/PROTOCOL.md` | Evaluation plan, committed before the results, with every deviation |
| `docs/REPORT.md`, `docs/NOVELTY.md` | Findings and claims ledger, related work |
| `docs/DEMO.md` | Eight-minute demonstration script |

Run the tests with `.venv/bin/python -m pytest`.
