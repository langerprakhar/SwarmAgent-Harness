"""Agent-to-agent message format, validation and an unreliable-transport model."""
from __future__ import annotations

import random
import uuid
from dataclasses import asdict, dataclass, field

from .store import Store, StoreError

PURPOSES = ("fact_request", "fact_reply", "change_notice", "handoff", "evidence_request", "evidence",
            "proposal", "objection", "status", "escalation")
MAX_BODY = 8000


@dataclass
class Message:
    sender: str
    recipient: str
    purpose: str
    body: str
    task: str | None = None
    state_versions: dict[str, int] = field(default_factory=dict)        # component -> version the sender saw
    requirement_versions: dict[str, int] = field(default_factory=dict)  # requirement -> revision the sender saw
    depends_on: list[str] = field(default_factory=list)                 # message ids that must be read first
    evidence: list[str] = field(default_factory=list)                   # event ids
    uncertainty: float = 0.5
    expires: float | None = None
    parent: str | None = None
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:16])

    def to_dict(self) -> dict:
        return asdict(self)


def validate(store: Store, project: str, m: Message) -> None:
    def bad(code: str, why: str):
        raise StoreError(code, why)

    if m.purpose not in PURPOSES:
        bad("bad_message", f"unknown purpose {m.purpose}")
    if not isinstance(m.body, str) or not m.body.strip() or len(m.body) > MAX_BODY:
        bad("bad_message", f"body must hold 1 to {MAX_BODY} characters")
    if not 0 <= m.uncertainty <= 1:
        bad("bad_message", "uncertainty must be between 0 and 1")
    if m.expires is not None and m.expires <= store.clock():
        bad("bad_message", "message is already expired")
    for who in (m.sender, m.recipient):
        if who != "human" and not store.one("SELECT id FROM agents WHERE project=? AND id=?", project, who):
            bad("not_found", f"unknown agent {who}")
    if m.task and not store.one("SELECT id FROM tasks WHERE project=? AND id=?", project, m.task):
        bad("not_found", f"unknown task {m.task}")
    for comp, v in m.state_versions.items():
        row = store.one("SELECT version FROM components WHERE project=? AND id=?", project, comp)
        if v > (row["version"] if row else 0):
            bad("impossible_version", f"{comp} has never reached version {v}")
    for key, rev in m.requirement_versions.items():
        row = store.one("SELECT MAX(rev) rev FROM requirements WHERE project=? AND key=?", project, key)
        if rev > ((row or {}).get("rev") or 0):
            bad("impossible_version", f"requirement {key} has no revision {rev}")
    for ev in m.evidence:
        if not store.one("SELECT id FROM events WHERE project=? AND id=?", project, ev):
            bad("unknown_evidence", f"no event {ev}")
    for ref in [m.parent, *m.depends_on]:
        if ref and not store.one("SELECT id FROM messages WHERE project=? AND id=?", project, ref):
            bad("unknown_parent", f"no message {ref}")


@dataclass
class Faults:
    """Fault injection for tests and experiments.  All zero in normal use."""
    drop: float = 0.0
    duplicate: float = 0.0
    reorder: float = 0.0
    delay: float = 0.0
    seed: int = 0

    def __post_init__(self):
        self.rng = random.Random(self.seed)


class Mailbox:
    """At-least-once delivery over a lossy channel.  Receivers deduplicate by message id."""

    def __init__(self, store: Store, faults: Faults | None = None, retry: float = 5.0):
        self.store, self.faults, self.retry = store, faults or Faults(), retry

    def send(self, project: str, m: Message, role: str = "agent", idem: str | None = None) -> dict:
        def go():
            validate(self.store, project, m)
            self.store.append(project, "message.sent", m.sender, role, m.to_dict(), cause=m.parent)
            if self.faults.delay:
                self._later(project, m.id, self.faults.rng.expovariate(1 / self.faults.delay))
            return {"id": m.id}

        request = {k: v for k, v in m.to_dict().items() if k != "id"}
        return self.store.once(project, idem, request, go)

    def _later(self, project, mid, dt):
        with self.store.tx() as c:
            c.execute("UPDATE messages SET next_try=? WHERE project=? AND id=?", (self.store.clock() + dt, project, mid))

    def receive(self, project: str, agent: str) -> list[dict]:
        """One transmission attempt for everything due and not yet acknowledged."""
        now, out, f = self.store.clock(), [], self.faults
        with self.store.tx() as c:
            due = self.store.rows("SELECT * FROM messages WHERE project=? AND recipient=? AND state IN"
                                  " ('queued','delivered') AND next_try<=? ORDER BY sent, rowid", project, agent, now)
            for m in due:
                if m["expires"] is not None and m["expires"] <= now:
                    self.store.append(project, "message.expired", "system", "system", {"id": m["id"]})
                    continue
                c.execute("UPDATE messages SET attempts=attempts+1, next_try=? WHERE project=? AND id=?",
                          (now + self.retry, project, m["id"]))
                if f.rng.random() < f.drop:
                    continue
                if m["state"] == "queued":
                    self.store.append(project, "message.delivered", "system", "system", {"id": m["id"]})
                out.append({**m["body"], "sent": m["sent"], "attempt": m["attempts"] + 1})
                if f.rng.random() < f.duplicate:
                    out.append(out[-1])
        if f.rng.random() < f.reorder:
            f.rng.shuffle(out)
        return out

    def ack(self, project: str, agent: str, mid: str) -> dict:
        m = self.store.one("SELECT recipient, state FROM messages WHERE project=? AND id=?", project, mid)
        if not m or m["recipient"] != agent:
            raise StoreError("not_found", f"{agent} has no message {mid}")
        if m["state"] != "acked":
            self.store.append(project, "message.acked", agent, "agent", {"id": mid})
        return {"id": mid, "state": "acked"}


class Deduplicator:
    """Receiver side: drop repeats and hold a message until the ones it depends on have been seen."""

    def __init__(self):
        self.seen: set[str] = set()
        self.held: dict[str, dict] = {}

    def accept(self, batch: list[dict]) -> list[dict]:
        for m in batch:
            if m["id"] not in self.seen:
                self.held[m["id"]] = m
        ready, moved = [], True
        while moved:
            moved = False
            for mid, m in list(self.held.items()):
                if all(d in self.seen for d in m.get("depends_on", [])):
                    ready.append(m)
                    self.seen.add(mid)
                    del self.held[mid]
                    moved = True
        return ready
