"""Event-driven simulator of a coding fleet working from partially stale views.

Work, notices, refreshes and tests are separate events on one clock.  Everything
random is drawn from streams keyed by (seed, purpose, entity), so two policies on
the same seed face the same tasks, the same changes and the same hidden harms.
Harm is a hidden property of a (change, task) pair, which makes every outcome
computable without asking any policy.
"""
from __future__ import annotations

import heapq
import random
import math
from dataclasses import asdict, dataclass, field, replace

from ..policy.engine import CONTINUE, JUDGE, REFRESH, VERIFY, Change, Context, Costs, Policy
from ..policy.model import KINDS


@dataclass(frozen=True)
class Scenario:
    family: str = "mixed"
    n_agents: int = 6
    n_tasks: int = 40
    dep_density: float = 2.0        # mean declared dependencies per task
    undeclared: float = 0.15        # chance that a task also has a hidden dependency
    scan_recall: float = 0.75       # static scan finds a genuine reference
    scan_false: float = 0.15
    change_rate: float = 0.05       # exogenous requirement or interface changes per time unit
    side_changes: float = 0.6       # extra component changes per finished task
    delay: float = 3.0              # mean notice delay
    loss: float = 0.1               # each loss costs one retransmission timeout
    misreport: float = 0.1          # notice carries the wrong change kind
    conflict: float = 0.05          # notice contradicts another source
    kind_mix: tuple = (0.15, 0.2, 0.35, 0.1, 0.12, 0.08)
    harm_ref: tuple = (0.0, 0.02, 0.15, 0.10, 0.75, 0.95)    # P(harm | kind) if referenced
    harm_unref: tuple = (0.0, 0.01, 0.04, 0.02, 0.10, 0.15)
    harm_spread: float = 0.3        # project-level multiplicative variation
    shift_at: float | None = None   # fraction of the run after which harm rates change
    harm_after: tuple | None = None
    effort: float = 40.0            # median task size, thousand tokens
    effort_sigma: float = 0.5
    hetero: float = 0.35            # spread of agent speed by task type
    crash_rate: float = 0.002
    late_rework: float = 0.5
    early_rework: float = 0.25
    test_sensitivity: float = 0.9
    refresh_base: float = 2.0       # thousand tokens
    judge: float = 0.6
    judge_miss: float = 0.05
    judge_false: float = 0.05
    coord_budget: float | None = None  # coordination tokens allowed, as a share of total effort
    verify: float = 0.2
    budget: float = 1.6             # token budget as a multiple of total expected effort
    horizon: float = 1.8            # deadline as a multiple of ideal parallel time


@dataclass
class Task:
    id: int
    effort: float
    type: int
    deps: set
    hidden: set
    prereq: set
    comp: int
    state: str = "todo"
    owner: int | None = None
    start: float = 0.0
    done: float = 0.0
    pending: dict = field(default_factory=dict)   # change id -> true world change
    seen: dict = field(default_factory=dict)      # change id -> Change as noticed
    fresh_new: list = field(default_factory=list)
    unlabeled: set = field(default_factory=set)
    owed: list = field(default_factory=list)
    escaped: bool = False
    cost: float = 0.0


@dataclass
class WorldChange:
    id: str
    comp: int
    kind: int
    size: float
    time: float
    conflicting: bool


@dataclass
class Metrics:
    completed: int = 0
    correct: int = 0
    tokens: float = 0.0
    refreshes: int = 0
    needless_refreshes: int = 0
    verifies: int = 0
    gate_failures: int = 0
    escaped: int = 0
    rework: float = 0.0
    coord_tokens: float = 0.0
    wait: float = 0.0
    makespan: float = 0.0
    notices: int = 0
    harms: int = 0
    crashes: int = 0
    judged: int = 0
    denied: int = 0
    n_tasks: int = 0
    jain: float = 0.0
    brier: float = 0.0
    n_pred: int = 0

    def summary(self) -> dict:
        d = asdict(self)
        d["correct_per_mtok"] = self.correct / max(self.tokens / 1000, 1e-9)
        d["coord_failures"] = self.gate_failures + self.escaped
        d["failures_per_task"] = d["coord_failures"] / max(self.completed, 1)
        d["brier"] = self.brier / self.n_pred if self.n_pred else None
        return d


class World:
    def __init__(self, sc: Scenario, policy: Policy, seed: int, trace: list | None = None):
        self.sc, self.pol, self.seed, self.trace = sc, policy, seed, trace
        self.t, self.q, self.n = 0.0, [], 0
        self.m = Metrics(n_tasks=sc.n_tasks)
        self.prng = random.Random(f"{seed}:policy")
        r = random.Random(f"{seed}:setup")
        mult = [min(1.3, max(0.5, r.lognormvariate(0, sc.harm_spread))) for _ in KINDS]
        self.harm = {True: [min(0.98, h * m) for h, m in zip(sc.harm_ref, mult)],
                     False: [min(0.98, h * m) for h, m in zip(sc.harm_unref, mult)]}
        self.tasks: list[Task] = []
        for i in range(sc.n_tasks):
            deps, prereq = set(), set()
            for _ in range(self._poisson(r, sc.dep_density)):
                deps.add(r.randrange(sc.n_tasks))
            deps.discard(i)
            for d in list(deps):
                if d < i and r.random() < 0.35:
                    prereq.add(d)
            hidden = {r.randrange(sc.n_tasks)} - deps - {i} if r.random() < sc.undeclared else set()
            self.tasks.append(Task(i, sc.effort * r.lognormvariate(0, sc.effort_sigma), r.randrange(3),
                                   deps, hidden, prereq, i))
        self.speed = [[max(0.4, r.gauss(1, sc.hetero)) for _ in range(3)] for _ in range(sc.n_agents)]
        self.agent_tokens = [0.0] * sc.n_agents
        self.idle = set(range(sc.n_agents))
        self.idle_since = [0.0] * sc.n_agents
        self.epoch = [0] * sc.n_agents
        self.running: dict[int, Task] = {}
        self.last = [0.0] * sc.n_agents
        self.busy_until = [0.0] * sc.n_agents
        total = sum(t.effort for t in self.tasks)
        self.budget = sc.budget * total
        ideal = total / sc.n_agents
        self.deadline = sc.horizon * ideal
        self.shift_time = sc.shift_at * ideal if sc.shift_at is not None else None
        self.spent_coord = 0.0  # voluntary coordination only
        self._cache: dict = {}
        self.children = [sum(i in t.prereq for t in self.tasks) for i in range(sc.n_tasks)]
        if hasattr(policy, "oracle"):
            policy.oracle = lambda cid, tid: self._harm(self.changes[cid], self.tasks[int(tid)])[0]
        self.changes: dict[str, WorldChange] = {}
        t, k = 0.0, 0
        while sc.change_rate > 0:
            t += r.expovariate(sc.change_rate)
            if t > self.deadline:
                break
            self.push(t, "change", (r.randrange(sc.n_tasks), f"x{k}"))
            k += 1
        for a in range(sc.n_agents):
            if sc.crash_rate > 0:
                self.push(r.expovariate(sc.crash_rate), "crash", a)
            if policy.poll_every:
                self.push(policy.poll_every * (1 + a / sc.n_agents), "poll", a)

    @staticmethod
    def _poisson(r, lam):
        l, k, p = math.exp(-lam), 0, 1.0
        while True:
            p *= r.random()
            if p <= l:
                return k
            k += 1

    def push(self, t, kind, data):
        self.n += 1
        heapq.heappush(self.q, (t, self.n, kind, data))

    def log(self, event, **kw):
        if self.trace is not None:
            self.trace.append({"t": round(self.t, 3), "event": event, **kw})

    # ------------------------------------------------------------ hidden truth
    def _harm(self, c: WorldChange, task: Task) -> tuple[bool, bool, bool, bool]:
        """(harmful, caught by tests, static scan says referenced, genuinely referenced)"""
        key = (c.id, task.id)
        if key in self._cache:
            return self._cache[key]
        r = random.Random(f"{self.seed}:harm:{c.id}:{task.id}")
        declared, hidden = c.comp in task.deps, c.comp in task.hidden
        touches = declared or hidden
        genuine = touches and r.random() < (0.6 if declared else 0.9)
        scan = r.random() < (self.sc.scan_recall if genuine else (self.sc.scan_false if touches else 0.03))
        rates = self.harm
        if self.shift_time is not None and c.time > self.shift_time and self.sc.harm_after:
            rates = {True: self.sc.harm_after, False: self.sc.harm_unref}
        harmful = touches and r.random() < rates[genuine][c.kind]
        out = self._cache[key] = (harmful, r.random() < self.sc.test_sensitivity, scan, genuine)
        return out

    # ------------------------------------------------------------ accounting
    def spend(self, a: int, task: Task | None, ktok: float, coord=False):
        self.m.tokens += ktok
        self.agent_tokens[a] += ktok
        if coord:
            self.m.coord_tokens += ktok
        if task:
            task.cost += ktok

    def advance(self, a: int):
        task = self.running.get(a)
        if task is None:
            return
        begin = max(self.last[a], min(self.busy_until[a], self.t))
        d = max(0.0, self.t - begin) * self.speed[a][task.type]
        d = min(d, task.effort - task.done)
        task.done += d
        self.spend(a, task, d)
        self.last[a] = self.t

    def reschedule(self, a: int):
        task = self.running[a]
        self.epoch[a] += 1
        begin = max(self.t, self.busy_until[a])
        self.push(begin + (task.effort - task.done) / self.speed[a][task.type], "finish", (a, self.epoch[a]))

    def busy(self, a: int, dt: float):
        self.busy_until[a] = max(self.t, self.busy_until[a]) + dt

    # ------------------------------------------------------------ loop
    def run(self) -> Metrics:
        self.assign()
        while self.q:
            t, _, kind, data = heapq.heappop(self.q)
            if t > self.deadline or self.m.tokens >= self.budget:
                break
            self.t = t
            getattr(self, "on_" + kind)(data)
            if all(x.state == "done" for x in self.tasks):
                break
        self.m.makespan = self.t
        for a in self.idle:
            self.m.wait += self.t - self.idle_since[a]
        s, s2 = sum(self.agent_tokens), sum(x * x for x in self.agent_tokens)
        self.m.jain = s * s / (len(self.agent_tokens) * s2) if s2 else 0.0
        return self.m

    def ready(self, task: Task) -> bool:
        if task.state != "todo" or any(self.tasks[p].state != "done" for p in task.prereq):
            return False
        if self.pol.serialize:
            live = list(self.running.values())
            return not any(o.comp in task.deps or task.comp in o.deps for o in live)
        return True

    def coupling(self, task: Task) -> float:
        direct = shared = 0
        for o in self.running.values():
            direct += (o.comp in task.deps) + (task.comp in o.deps)
            shared += len(o.deps & task.deps)
        return self.pol.interference(task.effort, direct, shared) if direct or shared else 0.0

    def assign(self):
        while self.idle:
            options = [t for t in self.tasks if self.ready(t)]
            if not options:
                return
            loss = {t.id: self.coupling(t) for t in options}
            cap = self.pol.wait_above
            if cap is not None and self.running:
                options = [t for t in options if loss[t.id] <= cap * t.effort]
                if not options:
                    return  # waiting costs less than working beside a task that will invalidate this one
            a = min(self.idle)
            if self.pol.skill_match:
                a, task = max(((a, t) for a in self.idle for t in options),
                              key=lambda p: (self.speed[p[0]][p[1].type] - loss[p[1].id] / p[1].effort,
                                             self.children[p[1].id], -p[1].id, -p[0]))
            else:
                task = min(options, key=lambda t: (loss[t.id] / t.effort, t.id))
            self.idle.discard(a)
            self.m.wait += self.t - self.idle_since[a]
            task.state, task.owner, task.start = "running", a, self.t
            task.pending.clear(), task.seen.clear(), task.fresh_new.clear()
            self.running[a], self.last[a], self.busy_until[a] = task, self.t, self.t
            self.log("claim", agent=a, task=task.id)
            self.reschedule(a)

    def on_change(self, data):
        comp, cid = data
        r = random.Random(f"{self.seed}:change:{cid}")
        c = WorldChange(cid, comp, r.choices(range(6), self.sc.kind_mix)[0], r.lognormvariate(-0.7, 0.8), self.t,
                        r.random() < self.sc.conflict)
        self.changes[cid] = c
        self.log("change", id=cid, component=comp, kind=KINDS[c.kind])
        for a, task in list(self.running.items()):
            if task.comp == comp:
                continue
            touches = comp in task.deps or comp in task.hidden
            if touches:
                task.pending[cid] = c
                self.m.harms += self._harm(c, task)[0]
            if self.pol.notices:
                rn = random.Random(f"{self.seed}:notice:{cid}:{task.id}")
                d = rn.expovariate(1 / self.sc.delay) if self.sc.delay > 0 else 0.0
                while rn.random() < self.sc.loss:
                    d += 3 * self.sc.delay
                kind = rn.randrange(6) if rn.random() < self.sc.misreport else c.kind
                self.m.notices += 1
                self.push(self.t + d, "notice", (a, task.id, cid, kind))

    def on_notice(self, data):
        a, tid, cid, kind = data
        task = self.tasks[tid]
        if self.running.get(a) is not task or cid in task.seen:
            return
        c = self.changes[cid]
        self.advance(a)
        ch = Change(cid, str(c.comp), KINDS[kind], c.size * 1000, self._harm(c, task)[2], c.comp in task.deps,
                    c.conflicting, c.time)
        task.seen[cid] = ch
        task.fresh_new.append(ch)
        self.consider(a, task, False)
        self.reschedule(a)

    def on_poll(self, a):
        self.push(self.t + self.pol.poll_every, "poll", a)
        task = self.running.get(a)
        if task is not None:
            self.advance(a)
            self.refresh(a, task, list(task.pending))
            self.reschedule(a)

    def on_crash(self, a):
        r = random.Random(f"{self.seed}:crash:{a}:{self.t:.4f}")
        self.push(self.t + r.expovariate(self.sc.crash_rate), "crash", a)
        self.pol.restart()
        self.m.crashes += 1
        if a in self.running:
            self.advance(a)
            self.busy(a, 3.0)
            self.reschedule(a)

    # ------------------------------------------------------------ coordination
    def context(self, a, task, gate) -> Context:
        s = self.sc
        return Context(str(a), str(task.id), task.effort * 1000, task.done * 1000, self.children[task.id],
                       list(task.seen.values()), list(task.fresh_new), gate, task.done > 0.3 * task.effort,
                       Costs(s.refresh_base * 1000, s.judge * 1000, s.judge_miss, s.judge_false, s.verify * 1000,
                             s.late_rework, s.early_rework, sensitivity=s.test_sensitivity),
                       budget_fill=self.fill())

    def fill(self) -> float:
        """Share of the coordination allowance released so far that is still unspent.

        The allowance is released in step with finished work, plus a small float, and
        applies to every policy alike.  Repair after a failed gate is never blocked."""
        if self.sc.coord_budget is None:
            return 1.0
        total = self.sc.coord_budget * sum(t.effort for t in self.tasks)
        released = total * min(1.0, 0.15 + self.m.completed / len(self.tasks))
        return max(0.0, 1 - self.spent_coord / released)

    def consider(self, a, task, gate):
        ctx = self.context(a, task, gate)
        d = self.pol.decide(ctx, self.prng)
        task.fresh_new.clear()
        if d.action != CONTINUE and ctx.budget_fill <= 0.0:
            self.m.denied += 1
            return
        before = self.m.coord_tokens
        if d.p_harm is not None and ctx.pending:
            truth = any(self._harm(self.changes[c.id], task)[0] for c in ctx.pending)
            self.m.brier += (d.p_harm - truth) ** 2
            self.m.n_pred += 1
        if d.action != CONTINUE or gate:
            self.log("decision", agent=a, task=task.id, action=d.action, targets=d.targets, reason=d.reason,
                     p=None if d.p_harm is None else round(d.p_harm, 3), gate=gate)
        if d.action == REFRESH:
            self.refresh(a, task, d.targets)
        elif d.action == VERIFY:
            self.verify(a, task, d.targets)
        elif d.action == JUDGE:
            self.judge(a, task, d.targets)
        self.spent_coord += self.m.coord_tokens - before

    def judge(self, a, task, ids):
        self.m.judged += len(ids)
        self.spend(a, task, self.sc.judge * len(ids), True)
        self.busy(a, self.sc.judge * len(ids))
        yes = []
        for i in ids:
            r = random.Random(f"{self.seed}:judge:{i}:{task.id}")
            harmful = self._harm(self.changes[i], task)[0]
            if r.random() < ((1 - self.sc.judge_miss) if harmful else self.sc.judge_false):
                yes.append(i)
            else:
                self.label(task, i, "judge")
                task.seen.pop(i, None)
        self.log("judge", agent=a, task=task.id, changes=list(ids), relevant=yes)
        if yes:
            self.refresh(a, task, yes)

    def label(self, task, cid, stage):
        """Offer training labels to the policy under each source's real visibility."""
        if cid in task.unlabeled or cid not in task.seen:
            return
        harmful, caught, *_ = self._harm(self.changes[cid], task)
        ch = task.seen[cid]
        if task.done > 0.3 * task.effort:
            self.pol.learn(ch, harmful and caught, "hindsight")
        elif getattr(self.pol, "reverse", False) and ch.kind != "added":
            task.owed.append((ch, harmful and caught))  # labelled by reverse replay once the task is integrated
        if stage == "judge":  # the agent's own opinion is the only signal besides replay
            self.pol.learn(ch, False, "self_report")
            return
        if stage == "refresh":
            r = random.Random(f"{self.seed}:self:{cid}:{task.id}")
            self.pol.learn(ch, (r.random() < 0.9) if harmful else (r.random() < 0.15), "self_report")
        else:
            self.pol.learn(ch, harmful and caught, "outcome")
            self.pol.learn(ch, harmful and caught, "self_report")
        task.unlabeled.add(cid)

    def refresh(self, a, task, ids, stage="early"):
        """Reload context from authoritative state for the given changes and adapt the work."""
        s = self.sc
        cost = s.refresh_base + sum(self.changes[i].size for i in ids)
        self.m.refreshes += 1
        harmful = [i for i in ids if i in task.pending and self._harm(task.pending[i], task)[0]]
        self.m.needless_refreshes += not harmful
        self.spend(a, task, cost, True)
        self.busy(a, cost)
        r = random.Random(f"{self.seed}:rework:{task.id}:{','.join(map(str, sorted(ids)))}")
        if harmful and stage == "early":
            lost = min(1.0, s.early_rework * r.uniform(0.5, 1.5)) * task.done
            task.done -= lost
            self.m.rework += lost
            if task.done + lost > 0:
                self.pol.observe_rework("early", lost / (task.done + lost))
        for i in ids:
            self.label(task, i, "refresh")
            task.pending.pop(i, None)
            task.seen.pop(i, None)
        self.log("refresh", agent=a, task=task.id, changes=list(ids), useful=bool(harmful), ktok=round(cost, 2))

    def verify(self, a, task, ids):
        self.m.verifies += 1
        self.spend(a, task, self.sc.verify, True)
        self.busy(a, 2.0)
        bad = []
        for i in ids:
            if i not in self.changes:
                continue
            harmful, caught, *_ = self._harm(self.changes[i], task)
            if harmful and caught:
                bad.append(i)
            else:
                self.label(task, i, "verify")
                task.seen.pop(i, None)  # stays pending in truth: an undetected harm can still escape
        self.log("verify", agent=a, task=task.id, changes=list(ids), failed=bad)
        if bad:
            self.refresh(a, task, bad)

    def on_finish(self, data):
        a, ep = data
        if ep != self.epoch[a] or a not in self.running:
            return
        task = self.running[a]
        self.advance(a)
        if task.effort - task.done > 1e-6:
            return self.reschedule(a)
        self.consider(a, task, True)
        if task.effort - task.done > 1e-6 or self.busy_until[a] > self.t + 1e-9:
            return self.reschedule(a)
        # Integration gate: identical for every policy.  Merged tests run on authoritative head.
        self.spend(a, task, 0.3)
        caught = [i for i, c in task.pending.items() if (h := self._harm(c, task))[0] and h[1]]
        for i in list(task.pending):
            self.label(task, i, "gate")
        if caught:
            self.m.gate_failures += 1
            r = random.Random(f"{self.seed}:late:{task.id}:{len(task.pending)}")
            lost = min(1.0, self.sc.late_rework * r.uniform(0.5, 1.5)) * task.effort
            self.pol.observe_rework("late", lost / task.effort)
            task.done -= lost
            self.m.rework += lost
            self.log("gate_failed", agent=a, task=task.id, changes=caught)
            self.refresh(a, task, list(task.pending), "gate")
            return self.reschedule(a)
        task.escaped = any(self._harm(c, task)[0] for c in task.pending.values())
        for ch, y in task.owed:
            self.pol.learn(ch, y, "hindsight")
        task.state = "done"
        self.m.completed += 1
        self.m.escaped += task.escaped
        self.m.correct += not task.escaped
        self.log("integrated", agent=a, task=task.id, correct=not task.escaped)
        del self.running[a]
        self.idle.add(a)
        self.idle_since[a] = self.t
        r = random.Random(f"{self.seed}:side:{task.id}")
        self.on_change((task.comp, f"t{task.id}"))
        for k in range(self._poisson(r, self.sc.side_changes)):
            pool = sorted(task.deps) or [task.comp]
            self.on_change((r.choice(pool), f"t{task.id}s{k}"))
        self.assign()


def simulate(sc: Scenario, policy: Policy, seed: int, trace: list | None = None) -> dict:
    return World(sc, policy, seed, trace).run().summary()


def variant(sc: Scenario, **kw) -> Scenario:
    return replace(sc, **kw)
