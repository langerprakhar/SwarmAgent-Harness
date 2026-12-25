"""Command line entry point: `sharewave --help`."""
from __future__ import annotations

import argparse
import json
import os
import sys
import tomllib
from pathlib import Path

from .core.coordinator import Coordinator, default_policy
from .core.store import StoreError
from .ops import OPS, call
from .policy.engine import Costs, ModelJudge, SpeculativeVerify, VersionCheck

POLICIES = {"cfac": default_policy, "version_check": VersionCheck,
            "speculative_verify": SpeculativeVerify, "model_judge": lambda: ModelJudge()}


def config(home: Path) -> dict:
    f = home / "config.toml"
    return tomllib.loads(f.read_text()) if f.exists() else {}


def coordinator(home: Path) -> Coordinator:
    c = config(home)
    return Coordinator(home, POLICIES[c.get("policy", "cfac")](), lease=c.get("lease_seconds", 900.0),
                       costs=Costs(**c.get("costs", {})))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="sharewave", description="Coordinate coding agents that share a repository.")
    ap.add_argument("--home", type=Path, default=Path(os.environ.get("SHAREWAVE_HOME", ".sharewave")))
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("serve", help="start the REST API and dashboard")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8790)
    p.add_argument("--results", type=Path, default=Path("results"))
    p = sub.add_parser("token", help="issue an API token (shown once)")
    p.add_argument("role", choices=["human", "agent"])
    p.add_argument("--project")
    p.add_argument("--agent")
    p = sub.add_parser("mcp", help="speak MCP on stdio for one agent")
    p.add_argument("project")
    p.add_argument("agent")
    p = sub.add_parser("run", help="run registered agents until no task is ready")
    p.add_argument("project")
    p.add_argument("--model", action="append", default=[], metavar="PROVIDER=MODEL")
    p = sub.add_parser("load", help="create a project from a TOML file")
    p.add_argument("file", type=Path)
    p = sub.add_parser("bench", help="list a public benchmark's instances, or turn one into a project")
    p.add_argument("name", choices=["stale-bench", "cooperbench", "parallact"])
    p.add_argument("root", type=Path, help="local checkout of the benchmark")
    p.add_argument("--create", metavar="INSTANCE", help="download the base commit and create a project")
    p.add_argument("--project", default="bench")
    p = sub.add_parser("replay", help="rebuild all projections from the event log and check they match")
    p = sub.add_parser("export", help="write a project's event log as JSON lines")
    p.add_argument("project")
    p.add_argument("file", type=Path)
    sub.add_parser("doctor", help="show what this machine can do")
    sub.add_parser("demo", help="run the three-agent demonstration").add_argument("--out", type=Path)
    for name, op in OPS.items():
        p = sub.add_parser(name.replace("_", "-"), help=op.help)
        p.set_defaults(op=name)
        p.add_argument("project")
        if op.who == "agent":
            p.add_argument("--agent", required=True)
        for k, (typ, req) in op.params.items():
            flag = "--" + k.replace("_", "-")
            if typ is bool:
                p.add_argument(flag, action="store_true", default=None, dest=k)
            elif typ in (list, dict):
                p.add_argument(flag, type=json.loads, required=bool(req), dest=k, metavar="JSON")
            else:
                p.add_argument(flag, type=typ, required=bool(req), dest=k)
    a = ap.parse_args(argv)
    try:
        return dispatch(a)
    except StoreError as e:
        print(json.dumps({"error": {"code": e.code, "message": str(e)}}), file=sys.stderr)
        return 2


def dispatch(a) -> int:
    show = lambda x: print(json.dumps(x, indent=2, default=str))
    if a.cmd == "doctor":
        from .agents import ADAPTERS
        from .sandbox import isolation
        show({"network isolation for tests": isolation(),
              "agents installed": {k: v().available() for k, v in ADAPTERS.items()},
              "note": "installed does not mean signed in; `run` reports a signed-out agent as unavailable"})
        return 0
    if a.cmd == "demo":
        from .demo import run_demo
        show(run_demo(a.out))
        return 0
    co = coordinator(a.home)
    if getattr(a, "op", None):
        op = OPS[a.op]
        args = {k: getattr(a, k) for k in op.params if getattr(a, k) is not None}
        # Local shell access to the state directory is the human credential here; agents get MCP or a bound token.
        show(call(co, a.op, a.project, args, getattr(a, "agent", None), human=True))
    elif a.cmd == "serve":
        import uvicorn

        from .api import Tokens, build
        if a.host not in ("127.0.0.1", "localhost", "::1"):
            print("Listening beyond this machine. Put TLS in front: tokens travel in the clear otherwise.", file=sys.stderr)
        t = Tokens(co.home).issue("human")
        print(f"Dashboard: http://{a.host}:{a.port}/#token={t}", flush=True)
        uvicorn.run(build(co, a.results), host=a.host, port=a.port, log_level="warning")
    elif a.cmd == "token":
        from .api import Tokens
        if a.role == "agent" and not (a.project and a.agent):
            raise StoreError("bad_request", "an agent token needs --project and --agent")
        print(Tokens(co.home).issue(a.role, a.project, a.agent))
    elif a.cmd == "mcp":
        from .mcp_server import build as mcp_build
        mcp_build(co, a.project, a.agent).run("stdio")
    elif a.cmd == "run":
        from .agents import ADAPTERS, run_fleet
        models = dict(m.split("=", 1) for m in a.model)
        fleet = {}
        for ag in co.store.rows("SELECT * FROM agents WHERE project=?", a.project):
            if ag["provider"] in ADAPTERS:
                fleet[ag["id"]] = ADAPTERS[ag["provider"]](model=models.get(ag["provider"]))
        if not fleet:
            raise StoreError("bad_request", "no registered agent uses a live provider")
        log = run_fleet(co, a.project, fleet)
        show(log)
        return 0 if all(x["ok"] for x in log) else 1
    elif a.cmd == "load":
        d = tomllib.loads(a.file.read_text())
        pid = d["project"]["id"]
        src = d["project"].get("source")
        co.create_project(pid, d["project"].get("name", pid), d["project"].get("goal", ""),
                          str((a.file.parent / src).resolve()) if src else None)
        for k, v in d.get("requirements", {}).items():
            co.set_requirement(pid, k, v)
        for x in d.get("agents", []):
            co.add_agent(pid, x["id"], x["provider"], x.get("skills"))
        for x in d.get("tasks", []):
            co.add_task(pid, x.pop("id"), x.pop("title"), **x)
        show({"project": pid, "tasks": len(d.get("tasks", []))})
    elif a.cmd == "bench":
        from .bench.adapters import LOADERS, checkout, create
        every = LOADERS[a.name](a.root)
        if not a.create:
            for i in every:
                print(f"{i.id}\t{i.source}\tgrading: {i.grader}")
            return 0
        inst = next((i for i in every if i.id == a.create), None)
        if inst is None:
            raise StoreError("not_found", f"no instance {a.create}")
        show({"project": a.project, "tasks": create(co, a.project, inst, checkout(inst, a.home / "bench" / a.project)),
              "grading": inst.grader})
    elif a.cmd == "replay":
        before = co.store.snapshot()
        co.store.rebuild()
        same = {t: before[t] == v for t, v in co.store.snapshot().items() if t != "messages"}
        show({"events": co.store.one("SELECT COUNT(*) n FROM events")["n"], "matches": same})
        return 0 if all(same.values()) else 1
    elif a.cmd == "export":
        after, n = 0, 0
        with open(a.file, "w") as f:
            while batch := co.store.events(a.project, after):
                for e in batch:
                    f.write(json.dumps(e) + "\n")
                after, n = batch[-1]["seq"], n + len(batch)
        show({"events": n, "file": str(a.file)})
    return 0


if __name__ == "__main__":
    sys.exit(main())
