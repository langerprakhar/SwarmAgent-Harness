"""Durable project state: an append-only event log plus projections, in one SQLite file.

Every mutation is one transaction that appends an event and updates the projections, so a
crash leaves either both or neither.  `rebuild()` recomputes the projections from the log.

Three times are kept apart on purpose:
  event_time        when the fact became true, as claimed by its source
  recorded_at       when this store learned it (ordering authority is `seq`, not a clock)
  observed_version  which version of the state the source was looking at

Authority is enforced here, below every interface, because agent input is untrusted.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator

HUMAN, AGENT, VERIFIER, SYSTEM = "human", "agent", "verifier", "system"
ROLES = (HUMAN, AGENT, VERIFIER, SYSTEM)

# event type -> roles allowed to create it
AUTHORITY: dict[str, tuple[str, ...]] = {
    "project.created": (HUMAN,), "goal.set": (HUMAN,), "requirement.set": (HUMAN,),
    "approval.granted": (HUMAN,), "escalation.resolved": (HUMAN,),
    "task.added": (HUMAN, SYSTEM), "task.reprioritized": (HUMAN, SYSTEM),
    "agent.registered": (HUMAN, SYSTEM),
    "task.claimed": (AGENT, SYSTEM), "task.heartbeat": (AGENT,), "task.released": (AGENT, SYSTEM, HUMAN),
    "task.submitted": (AGENT,), "attempt.failed": (AGENT, SYSTEM, VERIFIER),
    "observation.recorded": (AGENT, SYSTEM, VERIFIER), "decision.proposed": (AGENT, HUMAN),
    "decision.settled": (HUMAN, VERIFIER, SYSTEM),
    "component.changed": (VERIFIER, SYSTEM), "artifact.recorded": (AGENT, VERIFIER, SYSTEM),
    "outcome.established": (VERIFIER,),  # a claim of completion is never an outcome
    "message.sent": ROLES, "message.delivered": (SYSTEM,), "message.acked": (AGENT, HUMAN),
    "message.expired": (SYSTEM,),
    "coordination.decided": (SYSTEM,), "coordination.labelled": (SYSTEM, VERIFIER),
    "view.synced": (AGENT, SYSTEM), "policy.saved": (SYSTEM,), "escalation.opened": (SYSTEM, AGENT, VERIFIER),
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS events(
  seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL, project TEXT NOT NULL, type TEXT NOT NULL,
  actor TEXT NOT NULL, role TEXT NOT NULL, event_time REAL NOT NULL, recorded_at REAL NOT NULL,
  observed_version INTEGER, cause TEXT, payload TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ev_project ON events(project, seq);
CREATE TRIGGER IF NOT EXISTS ev_no_update BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT,'events are immutable'); END;
CREATE TRIGGER IF NOT EXISTS ev_no_delete BEFORE DELETE ON events BEGIN SELECT RAISE(ABORT,'events are immutable'); END;
CREATE TABLE IF NOT EXISTS idem(project TEXT, key TEXT, fingerprint TEXT, result TEXT, PRIMARY KEY(project, key));
"""
PROJECTIONS = {
    "projects": "id TEXT PRIMARY KEY, name TEXT, goal TEXT, created REAL, version INTEGER DEFAULT 0",
    "requirements": "project TEXT, key TEXT, rev INTEGER, text TEXT, author TEXT, seq INTEGER, PRIMARY KEY(project,key,rev)",
    "agents": "project TEXT, id TEXT, provider TEXT, skills TEXT, PRIMARY KEY(project,id)",
    "tasks": """project TEXT, id TEXT, title TEXT, spec TEXT, skill TEXT, prereqs TEXT, components TEXT, reqs TEXT,
        effort REAL, state TEXT, owner TEXT, lease REAL, fence INTEGER DEFAULT 0, attempts INTEGER DEFAULT 0,
        progress REAL DEFAULT 0, tokens REAL DEFAULT 0, priority INTEGER DEFAULT 0, PRIMARY KEY(project,id)""",
    "components": "project TEXT, id TEXT, version INTEGER, PRIMARY KEY(project,id)",
    "changes": """project TEXT, id TEXT, component TEXT, version INTEGER, kind TEXT, symbols TEXT, size REAL,
        source TEXT, seq INTEGER, commit_sha TEXT, summary TEXT, PRIMARY KEY(project,id)""",
    "views": "project TEXT, task TEXT, component TEXT, version INTEGER, PRIMARY KEY(project,task,component)",
    "decisions": """project TEXT, id TEXT, topic TEXT, choice TEXT, author TEXT, evidence TEXT, state TEXT,
        seq INTEGER, PRIMARY KEY(project,id)""",
    "messages": """project TEXT, id TEXT, sender TEXT, recipient TEXT, purpose TEXT, task TEXT, body TEXT, state TEXT,
        sent REAL, attempts INTEGER DEFAULT 0, next_try REAL, delivered REAL, expires REAL, PRIMARY KEY(project,id)""",
    "outcomes": "project TEXT, task TEXT, attempt INTEGER, passed INTEGER, evidence TEXT, seq INTEGER, PRIMARY KEY(project,task,attempt)",
    "approvals": "project TEXT, action TEXT, target TEXT, seq INTEGER, PRIMARY KEY(project,action,target)",
    "escalations": "project TEXT, id TEXT, question TEXT, state TEXT, answer TEXT, seq INTEGER, PRIMARY KEY(project,id)",
    "policy": "project TEXT PRIMARY KEY, state TEXT",
}


class StoreError(Exception):
    """A request the store refuses. `code` is stable across CLI, REST and MCP."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class Store:
    def __init__(self, path: str | Path, clock: Callable[[], float] = time.time):
        self.path, self.clock = str(path), clock
        self._local = threading.local()
        with self.tx() as c:
            c.executescript(SCHEMA)
            for t, cols in PROJECTIONS.items():
                c.execute(f"CREATE TABLE IF NOT EXISTS {t}({cols})")

    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "c", None)
        if c is None:
            c = sqlite3.connect(self.path, timeout=30, isolation_level=None)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA synchronous=FULL")
            self._local.c, self._local.depth = c, 0
        return c

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """Serializable write transaction; nested use joins the outer one."""
        c = self.conn()
        if self._local.depth:
            self._local.depth += 1
            try:
                yield c
            finally:
                self._local.depth -= 1
            return
        c.execute("BEGIN IMMEDIATE")
        self._local.depth = 1
        try:
            yield c
            if c.in_transaction:
                c.execute("COMMIT")
        except BaseException:
            if c.in_transaction:
                c.execute("ROLLBACK")
            raise
        finally:
            self._local.depth = 0

    # ---------------------------------------------------------------- writing
    def append(self, project: str, type: str, actor: str, role: str, payload: dict, *,
               event_time: float | None = None, observed_version: int | None = None,
               cause: str | None = None) -> dict:
        if type not in AUTHORITY:
            raise StoreError("unknown_event", f"unknown event type {type}")
        if role not in AUTHORITY[type]:
            raise StoreError("not_authorized", f"role '{role}' may not create '{type}'")
        with self.tx() as c:
            if type != "project.created" and not c.execute("SELECT 1 FROM projects WHERE id=?", (project,)).fetchone():
                raise StoreError("not_found", f"no project {project}")
            now = self.clock()
            ev = {"id": uuid.uuid4().hex[:16], "project": project, "type": type, "actor": actor, "role": role,
                  "event_time": now if event_time is None else event_time, "recorded_at": now,
                  "observed_version": observed_version, "cause": cause, "payload": payload}
            cur = c.execute(
                "INSERT INTO events(id,project,type,actor,role,event_time,recorded_at,observed_version,cause,payload)"
                " VALUES(?,?,?,?,?,?,?,?,?,?)",
                (ev["id"], project, type, actor, role, ev["event_time"], now, observed_version, cause,
                 json.dumps(payload, sort_keys=True)))
            ev["seq"] = cur.lastrowid
            self._apply(c, ev)
            return ev

    def once(self, project: str, key: str | None, request: Any, fn: Callable[[], dict]) -> dict:
        """Run `fn` at most once per idempotency key; a retry gets the first answer back."""
        if not key:
            return fn()
        fp = json.dumps(request, sort_keys=True, default=str)
        with self.tx() as c:
            row = c.execute("SELECT fingerprint, result FROM idem WHERE project=? AND key=?", (project, key)).fetchone()
            if row:
                if row["fingerprint"] != fp:
                    raise StoreError("idempotency_conflict", f"key {key} was used for a different request")
                return json.loads(row["result"])
            res = fn()
            c.execute("INSERT INTO idem VALUES(?,?,?,?)", (project, key, fp, json.dumps(res)))
            return res

    # ------------------------------------------------------------ projections
    def _apply(self, c: sqlite3.Connection, e: dict) -> None:
        p, d, t, seq = e["project"], e["payload"], e["type"], e["seq"]
        J = json.dumps
        if t == "project.created":
            c.execute("INSERT INTO projects VALUES(?,?,?,?,0)", (p, d["name"], d.get("goal", ""), e["recorded_at"]))
        elif t == "goal.set":
            c.execute("UPDATE projects SET goal=? WHERE id=?", (d["goal"], p))
        elif t == "requirement.set":
            c.execute("INSERT INTO requirements VALUES(?,?,?,?,?,?)", (p, d["key"], d["rev"], d["text"], e["actor"], seq))
        elif t == "agent.registered":
            c.execute("INSERT OR REPLACE INTO agents VALUES(?,?,?,?)", (p, d["id"], d["provider"], J(d.get("skills", []))))
        elif t == "task.added":
            c.execute("INSERT INTO tasks(project,id,title,spec,skill,prereqs,components,reqs,effort,state,priority)"
                      " VALUES(?,?,?,?,?,?,?,?,?,'todo',?)",
                      (p, d["id"], d["title"], J(d["spec"]), d.get("skill"), J(d.get("prereqs", [])),
                       J(d.get("components", [])), J(d.get("reqs", [])), d.get("effort", 40000), d.get("priority", 0)))
        elif t == "task.reprioritized":
            c.execute("UPDATE tasks SET priority=? WHERE project=? AND id=?", (d["priority"], p, d["task"]))
        elif t == "task.claimed":
            c.execute("UPDATE tasks SET state='running',owner=?,lease=?,fence=?,attempts=attempts+1,progress=0"
                      " WHERE project=? AND id=?", (d["agent"], d["lease"], d["fence"], p, d["task"]))
            c.execute("DELETE FROM views WHERE project=? AND task=?", (p, d["task"]))
            for k, v in d["view"].items():
                c.execute("INSERT INTO views VALUES(?,?,?,?)", (p, d["task"], k, v))
        elif t == "task.heartbeat":
            c.execute("UPDATE tasks SET lease=?,progress=?,tokens=tokens+? WHERE project=? AND id=?",
                      (d["lease"], d["progress"], d.get("tokens", 0), p, d["task"]))
        elif t == "task.released":
            c.execute("UPDATE tasks SET state='todo',owner=NULL,lease=NULL WHERE project=? AND id=?", (p, d["task"]))
        elif t == "task.submitted":
            c.execute("UPDATE tasks SET state='submitted' WHERE project=? AND id=?", (p, d["task"]))
        elif t == "outcome.established":
            n = c.execute("SELECT COUNT(*) FROM outcomes WHERE project=? AND task=?", (p, d["task"])).fetchone()[0]
            c.execute("INSERT INTO outcomes VALUES(?,?,?,?,?,?)", (p, d["task"], n + 1, d["passed"], J(d["evidence"]), seq))
            c.execute("UPDATE tasks SET state=? WHERE project=? AND id=?",
                      ("done" if d["passed"] else "running", p, d["task"]))
        elif t == "component.changed":
            c.execute("INSERT OR REPLACE INTO components VALUES(?,?,?)", (p, d["component"], d["version"]))
            c.execute("INSERT INTO changes VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                      (p, e["id"], d["component"], d["version"], d["kind"], J(d.get("symbols", {})), d.get("size", 0),
                       e["actor"], seq, d.get("commit"), d.get("summary", "")))
        elif t == "view.synced":
            for k, v in d["view"].items():
                c.execute("INSERT INTO views VALUES(?,?,?,?) ON CONFLICT DO UPDATE SET version=MAX(version,excluded.version)",
                          (p, d["task"], k, v))
        elif t == "decision.proposed":
            c.execute("INSERT INTO decisions VALUES(?,?,?,?,?,?,?,?)",
                      (p, e["id"], d["topic"], d["choice"], e["actor"], J(d.get("evidence", [])), "proposed", seq))
        elif t == "decision.settled":
            c.execute("UPDATE decisions SET state='rejected' WHERE project=? AND topic=?", (p, d["topic"]))
            c.execute("UPDATE decisions SET state='settled' WHERE project=? AND id=?", (p, d["id"]))
        elif t == "message.sent":
            c.execute("INSERT INTO messages VALUES(?,?,?,?,?,?,?,?,?,0,?,NULL,?)",
                      (p, d["id"], d["sender"], d["recipient"], d["purpose"], d.get("task"), J(d), "queued",
                       e["recorded_at"], e["recorded_at"], d.get("expires")))
        elif t == "message.delivered":
            c.execute("UPDATE messages SET state='delivered',delivered=? WHERE project=? AND id=? AND state='queued'",
                      (e["recorded_at"], p, d["id"]))
        elif t == "message.acked":
            c.execute("UPDATE messages SET state='acked' WHERE project=? AND id=?", (p, d["id"]))
        elif t == "message.expired":
            c.execute("UPDATE messages SET state='expired' WHERE project=? AND id=?", (p, d["id"]))
        elif t == "approval.granted":
            c.execute("INSERT OR REPLACE INTO approvals VALUES(?,?,?,?)", (p, d["action"], d["target"], seq))
        elif t == "escalation.opened":
            c.execute("INSERT INTO escalations VALUES(?,?,?,'open',NULL,?)", (p, e["id"], d["question"], seq))
        elif t == "escalation.resolved":
            c.execute("UPDATE escalations SET state='resolved',answer=? WHERE project=? AND id=?", (d["answer"], p, d["id"]))
        elif t == "policy.saved":
            c.execute("INSERT OR REPLACE INTO policy VALUES(?,?)", (p, d["state"]))
        c.execute("UPDATE projects SET version=? WHERE id=?", (seq, p))

    def rebuild(self) -> None:
        with self.tx() as c:
            for t in PROJECTIONS:
                c.execute(f"DELETE FROM {t}")
            for r in c.execute("SELECT * FROM events ORDER BY seq").fetchall():
                self._apply(c, {**dict(r), "payload": json.loads(r["payload"])})

    # ---------------------------------------------------------------- reading
    JSON_COLS = {"spec", "prereqs", "components", "reqs", "skills", "symbols", "evidence", "body", "payload"}

    def rows(self, sql: str, *args) -> list[dict]:
        out = []
        for r in self.conn().execute(sql, args).fetchall():
            d = dict(r)
            for k in self.JSON_COLS & d.keys():
                if isinstance(d[k], str):
                    d[k] = json.loads(d[k])
            out.append(d)
        return out

    def one(self, sql: str, *args) -> dict | None:
        r = self.rows(sql, *args)
        return r[0] if r else None

    def events(self, project: str, after: int = 0, limit: int = 500) -> list[dict]:
        return self.rows("SELECT * FROM events WHERE project=? AND seq>? ORDER BY seq LIMIT ?", project, after, limit)

    def snapshot(self) -> dict:
        return {t: self.rows(f"SELECT * FROM {t} ORDER BY 1,2" if "," in PROJECTIONS[t] else f"SELECT * FROM {t}")
                for t in PROJECTIONS}
