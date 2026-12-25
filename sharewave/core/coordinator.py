"""The live runtime.  CLI, REST, MCP and the agent runner are thin layers over this class."""
from __future__ import annotations

import json
import random
import shlex
import sys
import threading
from pathlib import Path

from ..bench.astdiff import KINDS, describe_change, identifiers
from ..policy.engine import CONTINUE, JUDGE, REFRESH, VERIFY, Change, Context, Costs, Decision, HindsightFreshness, Policy
from ..policy.model import HarmModel
from ..sandbox import run
from .protocol import Faults, Mailbox, Message
from .repo import INTEGRATION, Repo
from .store import AGENT, HUMAN, SYSTEM, VERIFIER, Store, StoreError

SEVERITY = {k: i for i, k in enumerate(KINDS)}


PRIOR = Path(__file__).resolve().parent.parent / "policy" / "prior.json"


def default_policy() -> HindsightFreshness:
    """The proposed policy, started from harm rates learned on real development histories."""
    p = HindsightFreshness(pace=2.0, schedule=True, wait_above=0.05)
    if PRIOR.exists():
        p.model = HarmModel.loads(PRIOR.read_text())
        p.rate = [0.027, 5.0]  # 15 of 547 named changes did harm in the same histories
    return p


class Coordinator:
    def __init__(self, home: str | Path, policy: Policy | None = None, lease: float = 900.0,
                 faults: Faults | None = None, clock=None, costs: Costs | None = None):
        self.home = Path(home)
        self.home.mkdir(parents=True, exist_ok=True)
        self.store = Store(self.home / "state.db", **({"clock": clock} if clock else {}))
        self.mail = Mailbox(self.store, faults)
        self.policy = policy or default_policy()
        self.lease, self.costs = lease, costs or Costs()
        self.rng = random.Random(0)
        self.gate = threading.Lock()  # one integration at a time in this process; update-ref guards across processes

    # ------------------------------------------------------------ setup (human)
    def create_project(self, project: str, name: str, goal: str = "", source: str | None = None,
                       actor: str = "human") -> dict:
        if not project.replace("-", "").replace("_", "").isalnum():
            raise StoreError("bad_request", "project ids use letters, digits, - and _")
        if self.store.one("SELECT id FROM projects WHERE id=?", project):
            raise StoreError("exists", f"project {project} already exists")
        if source:
            self.repo(project).init(source)
        self.store.append(project, "project.created", actor, HUMAN, {"name": name, "goal": goal})
        return {"project": project}

    def repo(self, project: str) -> Repo:
        return Repo(self.home / "projects" / project)

    def set_requirement(self, project: str, key: str, text: str, actor: str = "human", role: str = HUMAN) -> dict:
        with self.store.tx():
            row = self.store.one("SELECT MAX(rev) rev FROM requirements WHERE project=? AND key=?", project, key)
            rev = ((row or {}).get("rev") or 0) + 1
            self.store.append(project, "requirement.set", actor, role, {"key": key, "rev": rev, "text": text})
        return {"key": key, "rev": rev}

    def add_agent(self, project: str, agent: str, provider: str, skills: list[str] | None = None) -> dict:
        self.store.append(project, "agent.registered", "human", HUMAN,
                          {"id": agent, "provider": provider, "skills": skills or []})
        return {"agent": agent}

    def add_task(self, project: str, task: str, title: str, brief: str = "", check: str | None = None,
                 prereqs: list[str] | None = None, components: list[str] | None = None,
                 reqs: list[str] | None = None, skill: str | None = None, effort: float = 40000,
                 priority: int = 0) -> dict:
        for p in prereqs or []:
            self.task(project, p)
        self.store.append(project, "task.added", "human", HUMAN,
                          {"id": task, "title": title, "spec": {"brief": brief, "check": check},
                           "prereqs": prereqs or [], "components": components or [], "reqs": reqs or [],
                           "skill": skill, "effort": effort, "priority": priority})
        return {"task": task}

    def approve(self, project: str, action: str, target: str, actor: str = "human", role: str = HUMAN) -> dict:
        self.store.append(project, "approval.granted", actor, role, {"action": action, "target": target})
        return {"approved": [action, target]}

    # ------------------------------------------------------------ lookups
    def task(self, project: str, task: str) -> dict:
        t = self.store.one("SELECT * FROM tasks WHERE project=? AND id=?", project, task)
        if not t:
            raise StoreError("not_found", f"no task {task}")
        return t

    def _held(self, project: str, agent: str, task: str, fence: int) -> dict:
        """The caller must hold the current lease.  A stale worker is refused by its old fence number."""
        t = self.task(project, task)
        if t["owner"] != agent or t["fence"] != fence or t["state"] not in ("running", "submitted"):
            raise StoreError("lease_lost", f"{agent} no longer holds {task}; stop and claim again")
        return t

    def tree(self, project: str, t: dict) -> Path | None:
        p = self.repo(project).trees / f"{t['id']}-{t['fence']}"
        return p if p.exists() else None

    def requirements(self, project: str) -> list[dict]:
        return self.store.rows("SELECT r.* FROM requirements r JOIN (SELECT key, MAX(rev) m FROM requirements WHERE"
                               " project=? GROUP BY key) x ON r.key=x.key AND r.rev=x.m WHERE r.project=? ORDER BY r.key",
                               project, project)

    # ------------------------------------------------------------ work ownership
    def recover(self, project: str) -> dict:
        """Bring the project back to a consistent state after a crash.  Safe to run at any time."""
        released = []
        with self.store.tx():
            now = self.store.clock()
            for t in self.store.rows("SELECT * FROM tasks WHERE project=? AND state IN ('running','submitted')", project):
                if t["lease"] is not None and t["lease"] < now:
                    self.store.append(project, "attempt.failed", "system", SYSTEM,
                                      {"task": t["id"], "agent": t["owner"], "reason": "lease expired"})
                    self.store.append(project, "task.released", "system", SYSTEM, {"task": t["id"]})
                    released.append(t["id"])
        return {"released": released}

    def claim(self, project: str, agent: str, task: str | None = None, idem: str | None = None) -> dict:
        def go():
            a = self.store.one("SELECT * FROM agents WHERE project=? AND id=?", project, agent)
            if not a:
                raise StoreError("not_found", f"unknown agent {agent}")
            done = {t["id"] for t in self.store.rows("SELECT id FROM tasks WHERE project=? AND state='done'", project)}
            opts = [t for t in self.store.rows("SELECT * FROM tasks WHERE project=? AND state='todo'", project)
                    if set(t["prereqs"]) <= done and task in (None, t["id"])]
            if not opts:
                raise StoreError("nothing_ready", "no task is ready to claim")
            clash = {t["id"]: self._interference(project, t) for t in opts} if task is None else {}
            cap = self.policy.wait_above
            if clash and cap is not None and all(clash[t["id"]] > cap * t["effort"] for t in opts):
                raise StoreError("nothing_ready", "every ready task overlaps work in progress; try again when it lands")
            best = max(opts, key=lambda t: (t["priority"], -round(clash.get(t["id"], 0.0) / t["effort"], 3),
                                            t["skill"] in a["skills"], -t["attempts"]))
            view = {c["id"]: c["version"] for c in self.store.rows("SELECT * FROM components WHERE project=?", project)}
            view |= {"req:" + r["key"]: r["rev"] for r in self.requirements(project)}
            fence = best["fence"] + 1
            self.store.append(project, "task.claimed", agent, AGENT,
                              {"task": best["id"], "agent": agent, "lease": self.store.clock() + self.lease,
                               "fence": fence, "view": view})
            return {"task": best["id"], "fence": fence}

        self._load(project)
        with self.store.tx():
            self.recover(project)
            got = self.store.once(project, idem, ["claim", agent, task], go)
        t = self.task(project, got["task"])
        r = self.repo(project)
        wt = str(r.worktree(t["id"], got["fence"])) if r.clone.exists() else None
        keys = set(t["reqs"])
        return {**got, "title": t["title"], "brief": t["spec"]["brief"], "check": t["spec"]["check"], "worktree": wt,
                "requirements": [q for q in self.requirements(project) if not keys or q["key"] in keys]}

    def release(self, project: str, agent: str, task: str, fence: int) -> dict:
        self._held(project, agent, task, fence)
        self.store.append(project, "task.released", agent, AGENT, {"task": task})
        return {"released": task}

    def _interference(self, project: str, t: dict) -> float:
        """Expected rework from starting `t` now, beside what others are editing at this moment."""
        need, direct, shared = set(t["components"]), 0, 0
        if not need or not getattr(self.policy, "schedule", False):
            return 0.0
        for o in self.store.rows("SELECT * FROM tasks WHERE project=? AND state IN ('running','submitted')", project):
            tree = self.tree(project, o)
            edited = self._edited(self.repo(project), tree) if tree else set()
            direct += bool(need & edited)
            shared += len(need & set(o["components"]) - edited)
        return self.policy.interference(t["effort"], direct, shared)

    def _edited(self, r: Repo, tree: Path) -> set[str]:
        dirty = r.git("status", "--porcelain", "-uall", cwd=tree).stdout.splitlines()
        return {*self._own_files(r, tree), *(l[3:] for l in dirty)}

    # ------------------------------------------------------------ staleness
    def pending(self, project: str, t: dict) -> list[Change]:
        """Changes newer than what this task last saw, described from the consumer's side."""
        r, tree = self.repo(project), self.tree(project, t)
        ids: set[str] = set()
        if tree:
            for f in self._edited(r, tree):
                p = tree / f
                if f.endswith(".py") and p.is_file() and p.stat().st_size < 1_000_000:
                    ids |= identifiers(p.read_text(errors="replace"))
        ids |= identifiers(t["spec"]["brief"] or "")
        split = {d["topic"] for d in self.conflicts(project)}
        out = []
        for c in self.store.rows(
                "SELECT c.*, COALESCE(v.version,0) seen, e.event_time FROM changes c JOIN events e ON e.id=c.id"
                " LEFT JOIN views v ON v.project=c.project AND v.task=? AND v.component=c.component"
                " WHERE c.project=? AND c.version>COALESCE(v.version,0) ORDER BY c.seq", t["id"], project):
            syms: dict[str, str] = c["symbols"] or {}
            hit = {s: k for s, k in syms.items() if s.split(".")[-1] in ids}
            kind = max((hit or syms or {"": c["kind"]}).values(), key=lambda k: SEVERITY.get(k, 2))
            out.append(Change(c["id"], c["component"], kind, c["size"], bool(hit), c["component"] in t["components"],
                              c["component"] in split, c["event_time"]))
        return out

    @staticmethod
    def _base(r: Repo, tree: Path) -> str:
        return r.git("merge-base", INTEGRATION, "HEAD", cwd=tree).stdout.strip()

    def _own_files(self, r: Repo, tree: Path) -> list[str]:
        return r.git("diff", "--name-only", "--no-renames", self._base(r, tree), "HEAD", cwd=tree).stdout.splitlines()

    def conflicts(self, project: str) -> list[dict]:
        """Topics with two or more live, differing proposals."""
        by: dict[str, list[dict]] = {}
        for d in self.store.rows("SELECT * FROM decisions WHERE project=? AND state='proposed' ORDER BY seq", project):
            by.setdefault(d["topic"], []).append(d)
        return [{"topic": k, "options": [self._support(project, d) for d in v]}
                for k, v in by.items() if len({d["choice"] for d in v}) > 1]

    def _support(self, project: str, d: dict) -> dict:
        """Count independent roots of evidence.  Agents that cite one source are one voice."""
        roots = set()
        for e in d["evidence"]:
            seen = set()
            while e and e not in seen:
                seen.add(e)
                row = self.store.one("SELECT cause FROM events WHERE project=? AND id=?", project, e)
                if not row or not row["cause"]:
                    break
                e = row["cause"]
            roots.add(e)
        return {**d, "independent_sources": len(roots)}

    def check_in(self, project: str, agent: str, task: str, fence: int, progress: float = 0.0,
                 tokens: float = 0.0, at_gate: bool = False) -> dict:
        """The agent reports in; the engine decides whether it should coordinate before going on."""
        t = self._held(project, agent, task, fence)
        self._load(project)
        self.store.append(project, "task.heartbeat", agent, AGENT,
                          {"task": task, "lease": self.store.clock() + self.lease, "tokens": tokens,
                           "progress": max(0.0, min(1.0, progress))})
        revised = [q for q in self.requirements(project)
                   if (not t["reqs"] or q["key"] in t["reqs"]) and q["rev"] > self._seen(project, task, "req:" + q["key"])]
        pend = self.pending(project, t)
        if revised:  # human requirements outrank any estimate
            d = Decision(REFRESH, ["req:" + q["key"] for q in revised] + [c.id for c in pend],
                         "a human requirement was revised", hard=True)
        else:
            done = max(t["tokens"] + tokens, progress * t["effort"])
            judged = {i for e in self.store.rows(
                "SELECT payload FROM events WHERE project=? AND type='coordination.decided' AND"
                " json_extract(payload,'$.task')=? AND json_extract(payload,'$.fence')=?", project, task, fence)
                for i in e["payload"]["considered"]}
            kids = self.store.rows("SELECT prereqs FROM tasks WHERE project=? AND state!='done'", project)
            ctx = Context(agent, task, t["effort"], done, sum(task in k["prereqs"] for k in kids), pend,
                          [c for c in pend if c.id not in judged], at_gate,
                          bool(t["spec"]["check"] and self.tree(project, t) and progress > 0.3), self.costs,
                          authority_conflict=bool(self.store.one(
                              "SELECT id FROM escalations WHERE project=? AND state='open'", project)))
            d = self.policy.decide(ctx, self.rng)
        verified, why = self.speculate(project, t) if d.action == VERIFY else (None, "")
        ev = self.store.append(project, "coordination.decided", "coordinator", SYSTEM, {
            "agent": agent, "task": task, "fence": fence, "action": d.action, "targets": d.targets, "reason": d.reason,
            "hard_rule": d.hard, "p_harm": d.p_harm, "expected_cost": d.values, "considered": [c.id for c in pend],
            "verified": verified, "policy": self.policy.name, "labels_seen": getattr(getattr(self.policy, "model", None), "n", None),
            "features": {c.id: {"component": c.component, "kind": c.kind, "referenced": c.referenced,
                                "declared": c.declared, "size": c.size} for c in pend}})
        res = {"decision": ev["id"], "action": d.action, "reason": d.reason, "hard_rule": d.hard, "p_harm": d.p_harm}
        if d.action == VERIFY:
            res["verified"] = verified
            res["action"] = REFRESH if verified is False else CONTINUE
            res["reason"] = {True: "merged tests still pass", None: why}.get(verified, "merged tests fail: " + why[-600:])
        if res["action"] == JUDGE:
            res["notices"] = [self.notice(project, i) for i in d.targets]
        if res["action"] == REFRESH:
            res["next"] = "call refresh before you continue"
        return res

    def _seen(self, project, task, comp) -> int:
        v = self.store.one("SELECT version FROM views WHERE project=? AND task=? AND component=?", project, task, comp)
        return v["version"] if v else 0

    def notice(self, project: str, change: str) -> dict:
        c = self.store.one("SELECT * FROM changes WHERE project=? AND id=?", project, change)
        if not c:
            raise StoreError("not_found", f"no change {change}")
        return {k: c[k] for k in ("id", "component", "version", "kind", "symbols", "summary", "source")}

    def refresh(self, project: str, agent: str, task: str, fence: int) -> dict:
        """Merge verified head into the worktree and move the task's view forward."""
        t = self._held(project, agent, task, fence)
        r, tree = self.repo(project), self.tree(project, t)
        pend = self.pending(project, t)
        conflicts, diff = [], ""
        if tree:
            snap = r.snapshot(tree, f"snapshot of {task} before refresh")
            head = r.head()
            self._label(project, t, pend, snap)
            base = r.merge_base(snap, head)
            diff = r.diff(base, head)
            conflicts = r.merge_into(tree, head)
        reqs = [q for q in self.requirements(project) if not t["reqs"] or q["key"] in t["reqs"]]
        view = {c["id"]: c["version"] for c in self.store.rows("SELECT * FROM components WHERE project=?", project)}
        self.store.append(project, "view.synced", agent, AGENT,
                          {"task": task, "view": view | {"req:" + q["key"]: q["rev"] for q in reqs}})
        return {"changes": [self.notice(project, c.id) for c in pend], "requirements": reqs,
                "merge_conflicts": conflicts, "diff": diff[:20000]}

    # ------------------------------------------------------------ evidence
    def _test(self, tree: Path, cmd: str) -> tuple[bool, str]:
        res = run(shlex.split(cmd.replace("{python}", sys.executable)), tree, timeout=180,
                  env={"PYTHONPATH": f"{tree}:{tree / 'src'}"})
        return res.code == 0, res.out[-3000:]

    def speculate(self, project: str, t: dict) -> tuple[bool | None, str]:
        """Test the task's current state merged with verified head, in a throwaway worktree.

        None means no conclusion: the work does not pass on its own yet, so a failure says nothing
        about the changes it has not seen.
        """
        r, tree, check = self.repo(project), self.tree(project, t), t["spec"]["check"]
        snap = r.snapshot(tree, f"snapshot of {t['id']}")
        ok, why = self._merged_ok(r, snap, r.head(), check, f"spec-{t['id']}-{t['fence']}")
        if ok or why.startswith("merge conflict"):
            return ok, why
        alone = r.scratch(f"alone-{t['id']}", snap)
        try:
            return (False, why) if self._test(alone, check)[0] else (None, "your own check does not pass yet")
        finally:
            r.drop(alone)

    def _merged_ok(self, r: Repo, snap: str, other: str, check: str, name: str) -> tuple[bool, str]:
        tmp = r.scratch(name, snap)
        try:
            bad = r.merge_into(tmp, other)
            return (False, "merge conflict in " + ", ".join(bad)) if bad else self._test(tmp, check)
        finally:
            r.drop(tmp)

    def _label(self, project: str, t: dict, pend: list[Change], snap: str) -> None:
        """Hindsight labels: replay the pre-refresh snapshot against each pending change.

        The label exists whether the policy refreshed or went ahead, which is what removes the
        selection effect.  A snapshot whose own check fails carries no information and is skipped.
        """
        check = t["spec"]["check"]
        if not check or not pend:
            return
        r = self.repo(project)
        base = r.git("merge-base", snap, r.head()).stdout.strip()
        if not r.changed(base, snap):
            return  # nothing written yet: a passing replay would be vacuous.  Reverse replay covers this case
        alone = r.scratch(f"alone-{t['id']}", snap)
        try:
            if not self._test(alone, check)[0]:
                return
        finally:
            r.drop(alone)
        verdict: dict[str, bool] = {}
        commit = {c.id: self.store.one("SELECT commit_sha s FROM changes WHERE project=? AND id=?", project, c.id)["s"]
                  for c in pend}
        for c in pend:
            sha = commit[c.id]
            if not sha:
                continue
            if sha not in verdict:
                verdict[sha] = not self._merged_ok(r, snap, sha, check, f"replay-{t['id']}")[0]
            harmed = verdict[sha]
            # One commit can touch many files but the replay judges it as a whole.  When it did harm and
            # some of its changes are named by the consumer, only those are blamed; the rest stay unlabelled.
            peers = [x for x in pend if commit[x.id] == sha]
            if harmed and not c.referenced and any(x.referenced for x in peers):
                continue
            self.policy.learn(c, harmed, "hindsight")
            self.store.append(project, "coordination.labelled", "replay", SYSTEM,
                              {"task": t["id"], "change": c.id, "harmed": harmed, "source": "hindsight",
                               "features": {"kind": c.kind, "referenced": c.referenced, "declared": c.declared,
                                            "size": c.size}}, cause=c.id)
        self._save(project)

    def _label_reverse(self, project: str, t: dict, final: str) -> None:
        """Labels for changes the agent picked up before it had anything to replay.

        The finished work, written for the new version, is run against the old version of that one
        component.  If it breaks, old and new are incompatible for this consumer, so staying stale would
        have hurt.  New symbols are skipped: needing something new is not the same as having been broken.
        """
        check = t["spec"]["check"]
        if not check:
            return
        r = self.repo(project)
        claim = next(e["payload"]["view"] for e in reversed(self.store.rows(
            "SELECT payload FROM events WHERE project=? AND type='task.claimed' ORDER BY seq", project))
            if e["payload"]["task"] == t["id"] and e["payload"]["fence"] == t["fence"])
        known = {e["payload"]["change"] for e in self.store.rows(
            "SELECT payload FROM events WHERE project=? AND type='coordination.labelled'", project)
            if e["payload"]["task"] == t["id"]}
        seen: dict[str, dict] = {}
        for e in self.store.rows("SELECT payload FROM events WHERE project=? AND type='coordination.decided'", project):
            if e["payload"]["task"] == t["id"]:
                seen |= e["payload"]["features"]
        learned = False
        for c in self.store.rows("SELECT * FROM changes WHERE project=? ORDER BY seq", project):
            f = seen.get(c["id"])
            if not f or c["id"] in known or c["version"] <= claim.get(c["component"], 0) or not c["commit_sha"] \
                    or f["kind"] == "added" or c["source"] == t["id"]:
                continue
            old = r.show(c["commit_sha"] + "^", c["component"])
            if old is None:
                continue
            tmp = r.scratch(f"reverse-{t['id']}", final)
            try:
                f_old = tmp / c["component"]
                if not f_old.parent.resolve().is_relative_to(tmp.resolve()) or f_old.is_symlink():
                    continue  # agent-made links must not steer a write out of the scratch tree
                f_old.parent.mkdir(parents=True, exist_ok=True)
                f_old.write_text(old)
                harmed = not self._test(tmp, check)[0]
            finally:
                r.drop(tmp)
            self.policy.learn(Change(c["id"], c["component"], f["kind"], f["size"], f["referenced"], f["declared"]),
                              harmed, "hindsight")
            learned = True
            self.store.append(project, "coordination.labelled", "replay", SYSTEM,
                              {"task": t["id"], "change": c["id"], "harmed": harmed, "source": "reverse replay",
                               "features": f}, cause=c["id"])
        if learned:
            self._save(project)

    def submit(self, project: str, agent: str, task: str, fence: int, summary: str = "",
               idem: str | None = None) -> dict:
        """Integration gate.  The agent's claim is recorded; only the merged test run decides."""
        if idem:
            row = self.store.one("SELECT result FROM idem WHERE project=? AND key=?", project, idem)
            if row:
                return json.loads(row["result"])
        t = self._held(project, agent, task, fence)
        r, tree = self.repo(project), self.tree(project, t)
        if tree is None:
            raise StoreError("bad_request", "this project has no repository to integrate into")

        def go():
            with self.gate:
                self.store.append(project, "task.submitted", agent, AGENT, {"task": task, "summary": summary[:2000]})
                snap = r.snapshot(tree, f"{task}: {summary[:200] or t['title']}")
                pend, head = self.pending(project, t), r.head()
                tmp = r.scratch(f"gate-{task}", head)
                try:
                    bad = r.merge_into(tmp, snap)
                    ok, why = (False, "merge conflict in " + ", ".join(bad)) if bad else (
                        self._test(tmp, t["spec"]["check"]) if t["spec"]["check"] else (True, "no check configured"))
                    new = r.git("rev-parse", "HEAD", cwd=tmp).stdout.strip()
                finally:
                    r.drop(tmp)
                self._label(project, t, pend, snap)
                if not ok and pend:
                    self.policy.observe_rework("late", self.costs.late_rework)
                with self.store.tx():
                    self._held(project, agent, task, fence)  # the lease may have expired during the tests
                    if ok:
                        r.advance(head, new)
                        self._publish(project, task, agent, head, new, summary)
                    self.store.append(project, "outcome.established", "gate", VERIFIER,
                                      {"task": task, "passed": ok, "evidence": {
                                          "command": t["spec"]["check"], "commit": new if ok else snap, "base": head,
                                          "stale_changes": [c.id for c in pend], "log": why[-1500:]}})
                if ok:
                    self._label_reverse(project, t, new)
                return {"passed": ok, "log": why[-1500:], "stale_changes": len(pend)}

        res = go()
        if idem:
            self.store.once(project, idem, ["submit", agent, task, fence], lambda: res)
        return res

    def _publish(self, project, task, agent, old, new, summary):
        """Turn an integrated commit into versioned component changes and notify live dependents."""
        r = self.repo(project)
        for f in r.changed(old, new):
            if not f.endswith(".py"):
                continue
            mc = describe_change(r.show(old, f), r.show(new, f))
            kinds = mc.kinds or {"<module>": "internal"}
            row = self.store.one("SELECT version FROM components WHERE project=? AND id=?", project, f)
            ev = self.store.append(project, "component.changed", "gate", VERIFIER, {
                "component": f, "version": (row["version"] if row else 0) + 1, "symbols": kinds, "commit": new,
                "kind": max(kinds.values(), key=lambda k: SEVERITY[k]), "size": len(r.diff(old, new, f)) / 4,
                "summary": f"{task}: {summary[:200]}"})
            for o in self.store.rows("SELECT * FROM tasks WHERE project=? AND state='running' AND id!=?", project, task):
                if f in o["components"] and o["owner"]:
                    m = Message(agent, o["owner"], "change_notice",
                                f"{f} changed: " + ", ".join(f"{s} ({k})" for s, k in list(kinds.items())[:12]),
                                task=o["id"], state_versions={f: ev["payload"]["version"]}, evidence=[ev["id"]],
                                uncertainty=0.0)
                    self.mail.send(project, m)
            # the author already has this version
            self.store.append(project, "view.synced", agent, AGENT, {"task": task, "view": {f: ev["payload"]["version"]}})

    # ------------------------------------------------------------ decisions and people
    def propose(self, project: str, agent: str, topic: str, choice: str, evidence: list[str] | None = None) -> dict:
        ev = self.store.append(project, "decision.proposed", agent, AGENT,
                               {"topic": topic, "choice": choice, "evidence": evidence or []})
        clash = [c for c in self.conflicts(project) if c["topic"] == topic]
        return {"id": ev["id"], "conflict": clash[0] if clash else None}

    def observe(self, project: str, actor: str, text: str, component: str | None = None, version: int | None = None,
                event_time: float | None = None, cause: str | None = None, role: str = AGENT) -> dict:
        ev = self.store.append(project, "observation.recorded", actor, role, {"text": text[:8000], "component": component},
                               event_time=event_time, observed_version=version, cause=cause)
        return {"id": ev["id"]}

    def settle(self, project: str, topic: str, decision: str, actor: str = "human", role: str = HUMAN) -> dict:
        self.store.append(project, "decision.settled", actor, role, {"topic": topic, "id": decision})
        return {"settled": decision}

    def escalate(self, project: str, actor: str, question: str) -> dict:
        return {"id": self.store.append(project, "escalation.opened", actor, AGENT, {"question": question[:4000]})["id"]}

    def answer(self, project: str, escalation: str, answer: str, actor: str = "human", role: str = HUMAN) -> dict:
        self.store.append(project, "escalation.resolved", actor, role, {"id": escalation, "answer": answer})
        return {"resolved": escalation}

    def promote(self, project: str, branch: str) -> dict:
        """Copy verified work to a named branch inside the harness clone.  Needs a human approval on record."""
        if not self.store.one("SELECT seq FROM approvals WHERE project=? AND action='promote' AND target=?", project, branch):
            raise StoreError("approval_required", f"a human must approve promoting to {branch}")
        r = self.repo(project)
        r.git("branch", "-f", branch, INTEGRATION)
        return {"branch": branch, "commit": r.head(), "repository": str(r.clone), "pushed": False}

    # ------------------------------------------------------------ learned state
    def _load(self, project: str) -> None:
        if not isinstance(self.policy, HindsightFreshness):
            return  # always reread: another process may have learned something since
        row = self.store.one("SELECT state FROM policy WHERE project=?", project)
        if row:
            s = json.loads(row["state"])
            self.policy.model = HarmModel.loads(s["model"])
            self.policy.shares = s["shares"]
            self.policy.rate = s.get("rate", self.policy.rate)

    def _save(self, project: str) -> None:
        if isinstance(self.policy, HindsightFreshness):
            self.store.append(project, "policy.saved", "coordinator", SYSTEM, {"state": json.dumps(
                {"model": self.policy.model.dumps(), "shares": self.policy.shares,
                 "rate": self.policy.rate})})

    def status(self, project: str) -> dict:
        p = self.store.one("SELECT * FROM projects WHERE id=?", project)
        if not p:
            raise StoreError("not_found", f"no project {project}")
        q = lambda t, extra="": self.store.rows(f"SELECT * FROM {t} WHERE project=? {extra}", project)
        dec = self.store.rows("SELECT id, seq, recorded_at, payload FROM events WHERE project=? AND"
                              " type='coordination.decided' ORDER BY seq DESC LIMIT 60", project)
        tasks = q("tasks")
        stale = {t["id"]: [vars(c) for c in self.pending(project, t)] for t in tasks if t["state"] == "running"}
        return {"project": p, "requirements": q("requirements", "ORDER BY key, rev"), "agents": q("agents"),
                "tasks": tasks, "components": q("components"), "changes": q("changes", "ORDER BY seq DESC LIMIT 60"),
                "messages": q("messages", "ORDER BY sent DESC LIMIT 60"), "decisions": q("decisions"),
                "conflicts": self.conflicts(project), "outcomes": q("outcomes", "ORDER BY seq"),
                "escalations": q("escalations"), "coordination": dec, "stale": stale}
