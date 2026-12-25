"""One table of operations.  CLI, REST and MCP are generated from it, so they cannot drift apart."""
from __future__ import annotations

from dataclasses import dataclass, field

from .core.coordinator import Coordinator
from .core.protocol import Message
from .core.store import StoreError


@dataclass(frozen=True)
class Op:
    who: str                    # "agent": acts as one agent; "human": needs the human credential; "any": read only
    help: str
    params: dict = field(default_factory=dict)  # name -> (type, required)


S, F, I, L, B = str, float, int, list, bool
OPS: dict[str, Op] = {
    # agent operations
    "claim": Op("agent", "Claim a ready task. Returns the brief, current requirements and an isolated worktree.",
                {"task": (S, 0), "idem": (S, 0)}),
    "check_in": Op("agent", "Report progress (0 to 1) and tokens used. Returns whether to continue, read notices or "
                   "refresh first. Call it before each major step and before submitting.",
                   {"task": (S, 1), "fence": (I, 1), "progress": (F, 0), "tokens": (F, 0), "at_gate": (B, 0)}),
    "refresh": Op("agent", "Merge verified work into your worktree and get the diff and current requirements.",
                  {"task": (S, 1), "fence": (I, 1)}),
    "submit": Op("agent", "Submit finished work. The merged result is tested; only that decides whether it is done.",
                 {"task": (S, 1), "fence": (I, 1), "summary": (S, 0), "idem": (S, 0)}),
    "release": Op("agent", "Give a task back.", {"task": (S, 1), "fence": (I, 1)}),
    "propose": Op("agent", "Propose an engineering decision. Reports any conflicting proposal.",
                  {"topic": (S, 1), "choice": (S, 1), "evidence": (L, 0)}),
    "observe": Op("agent", "Record something you saw, with the component version you saw it at.",
                  {"text": (S, 1), "component": (S, 0), "version": (I, 0), "event_time": (F, 0), "cause": (S, 0)}),
    "send": Op("agent", "Send a structured message to another agent or to 'human'.",
               {"recipient": (S, 1), "purpose": (S, 1), "body": (S, 1), "task": (S, 0), "state_versions": (dict, 0),
                "requirement_versions": (dict, 0), "depends_on": (L, 0), "evidence": (L, 0), "uncertainty": (F, 0),
                "expires": (F, 0), "parent": (S, 0), "idem": (S, 0)}),
    "inbox": Op("agent", "Receive messages that are due. Repeats are possible until you ack.", {}),
    "ack": Op("agent", "Acknowledge a message.", {"message": (S, 1)}),
    "escalate": Op("agent", "Ask the human a question that agents may not settle.", {"question": (S, 1)}),
    # human operations
    "create_project": Op("human", "Create a project from a local Git repository.",
                         {"name": (S, 1), "goal": (S, 0), "source": (S, 0)}),
    "set_requirement": Op("human", "Set or revise a requirement.", {"key": (S, 1), "text": (S, 1)}),
    "add_agent": Op("human", "Register an agent.", {"agent_id": (S, 1), "provider": (S, 1), "skills": (L, 0)}),
    "add_task": Op("human", "Add a task.",
                   {"task": (S, 1), "title": (S, 1), "brief": (S, 0), "check": (S, 0), "prereqs": (L, 0),
                    "components": (L, 0), "reqs": (L, 0), "skill": (S, 0), "effort": (F, 0), "priority": (I, 0)}),
    "settle": Op("human", "Settle a conflicting decision.", {"topic": (S, 1), "decision": (S, 1)}),
    "answer": Op("human", "Answer an escalation.", {"escalation": (S, 1), "answer": (S, 1)}),
    "approve": Op("human", "Approve a consequential action.", {"action": (S, 1), "target": (S, 1)}),
    "promote": Op("human", "Copy verified work to a branch in the harness clone. Needs an approval. Never pushes.",
                  {"branch": (S, 1)}),
    "recover": Op("human", "Release work whose owner disappeared.", {}),
    # read only
    "status": Op("any", "Everything the dashboard shows.", {}),
    "events": Op("any", "The event log.", {"after": (I, 0), "limit": (I, 0)}),
}


def call(co: Coordinator, op: str, project: str, args: dict, agent: str | None = None, human: bool = False) -> dict:
    """Validate and run one operation for an already authenticated caller."""
    spec = OPS.get(op)
    if spec is None:
        raise StoreError("not_found", f"unknown operation {op}")
    if spec.who == "human" and not human:
        raise StoreError("not_authorized", f"{op} needs the human credential")
    if spec.who == "agent" and not agent:
        raise StoreError("not_authorized", f"{op} must be called as an agent")
    extra = set(args) - set(spec.params)
    if extra:
        raise StoreError("bad_request", f"unknown arguments: {', '.join(sorted(extra))}")
    a = {}
    for k, (typ, req) in spec.params.items():
        v = args.get(k)
        if v is None:
            if req:
                raise StoreError("bad_request", f"missing argument {k}")
            continue
        if typ is F and isinstance(v, int) and not isinstance(v, bool):
            v = float(v)
        if not isinstance(v, typ) or (typ is I and isinstance(v, bool)):
            raise StoreError("bad_request", f"{k} must be {typ.__name__}")
        a[k] = v
    if op == "send":
        idem = a.pop("idem", None)
        return co.mail.send(project, Message(sender=agent, **a), idem=idem)
    if op == "inbox":
        return {"messages": co.mail.receive(project, agent)}
    if op == "ack":
        return co.mail.ack(project, agent, a["message"])
    if op == "observe":
        return co.observe(project, agent, **a)
    if op == "escalate":
        return co.escalate(project, agent, a["question"])
    if op == "events":
        return {"events": co.store.events(project, a.get("after", 0), min(a.get("limit", 500), 2000))}
    if op == "add_agent":
        return co.add_agent(project, a["agent_id"], a["provider"], a.get("skills"))
    fn = getattr(co, op)
    return fn(project, agent, **a) if spec.who == "agent" else fn(project, **a)
