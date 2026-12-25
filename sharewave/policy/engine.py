"""Coordination decision engine, shared by the simulator, the replay study and the live runtime.

Two layers that are never mixed:

* `guard` holds hard rules (authority, prerequisites, conflicts).  They are fixed
  code, they run first and no learned value can override them.
* `Policy.decide` is the optimisation layer.  Learned policies only choose among
  actions the guard left open.
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field

from .model import HarmModel, featurize

CONTINUE, JUDGE, REFRESH, VERIFY, WAIT, ESCALATE = (
    "continue", "judge", "refresh", "verify", "wait", "escalate")


@dataclass
class Change:
    """One change to shared state as this agent has been told about it."""
    id: str
    component: str
    kind: str
    size: float = 500.0         # tokens needed to read the change
    referenced: bool = False    # static scan: does the consumer mention a changed symbol
    declared: bool = True       # is the component a declared dependency of the task
    conflicting: bool = False   # two sources disagree about this component
    time: float = 0.0


@dataclass
class Costs:
    refresh_base: float = 2000.0   # reload context from authoritative state
    judge: float = 600.0           # let a model read one notice and say whether it matters
    judge_miss: float = 0.05
    judge_false: float = 0.05
    verify: float = 200.0          # run the consumer's tests on head + work in progress
    late_rework: float = 0.5       # share of task effort lost when caught at the gate
    early_rework: float = 0.25     # share of effort already spent that is lost when caught early
    downstream: float = 0.1        # extra share lost per waiting dependent task
    sensitivity: float = 0.9       # assumed chance that tests expose a real incompatibility
    escape: float = 1.5            # share of effort lost when a wrong result is integrated unnoticed


@dataclass
class Context:
    agent: str
    task: str
    effort: float                      # expected total tokens for the task
    done: float                        # tokens already spent on it
    downstream: int = 0
    pending: list[Change] = field(default_factory=list)
    new: list[Change] = field(default_factory=list)   # subset not yet considered
    at_gate: bool = False
    verifiable: bool = False           # an executable artifact exists
    costs: Costs = field(default_factory=Costs)
    authority_conflict: bool = False   # conflicting human-owned requirements
    missing_prerequisite: bool = False
    budget_fill: float = 1.0           # share of the paced coordination allowance still available


@dataclass
class Decision:
    action: str
    targets: list[str] = field(default_factory=list)
    reason: str = ""
    hard: bool = False                 # produced by a guard, not by optimisation
    p_harm: float | None = None
    values: dict[str, float] = field(default_factory=dict)  # action -> expected token cost


def guard(ctx: Context) -> Decision | None:
    if ctx.authority_conflict:
        return Decision(ESCALATE, reason="two human-owned requirements disagree; agents may not choose", hard=True)
    if ctx.missing_prerequisite:
        return Decision(WAIT, reason="a declared prerequisite is not integrated", hard=True)
    return None


class Policy:
    name = "base"
    notices = True          # subscribes to change notices
    poll_every: float | None = None
    serialize = False       # avoid running tasks that touch the same component together
    skill_match = True

    def decide(self, ctx: Context, rng: random.Random) -> Decision:
        return Decision(CONTINUE)

    def learn(self, change: Change, harmed: bool, source: str) -> None: ...

    def observe_rework(self, stage: str, share: float) -> None: ...

    def restart(self) -> None: ...

    def interference(self, effort: float, direct: int, shared: int) -> float:
        """Expected tokens lost by running a task beside work it is coupled to.  0 means do not care."""
        return 0.0

    wait_above: float | None = None  # leave an agent idle when every option costs more than this share


# ---------------------------------------------------------------- baselines
class Independent(Policy):
    name, notices = "independent", False


class SharedMemory(Policy):
    """Notices land in shared memory; the agent reads it once, before integrating."""
    name = "shared_memory"

    def decide(self, ctx, rng):
        if ctx.at_gate and any(c.declared for c in ctx.pending):
            return Decision(REFRESH, [c.id for c in ctx.pending], "reads shared memory before finishing")
        return Decision(CONTINUE)


class Broadcast(Policy):
    name = "broadcast"

    def decide(self, ctx, rng):
        return Decision(REFRESH, [c.id for c in ctx.pending], "every update reaches everyone") if ctx.new \
            else Decision(CONTINUE)


class Periodic(Policy):
    name, notices = "periodic", False

    def __init__(self, every: float = 15.0):
        self.poll_every = every


class VersionCheck(Policy):
    """Refresh when any declared dependency has a newer version."""
    name = "version_check"

    def __init__(self, serialize=False, name=None):
        self.serialize, self.name = serialize, name or self.name

    def decide(self, ctx, rng):
        hit = [c.id for c in ctx.new if c.declared]
        return Decision(REFRESH, hit, "a declared dependency moved") if hit else Decision(CONTINUE)


class ContractCheck(Policy):
    """Refresh only when a referenced public contract moved (hand-written semantic versioning)."""
    name = "contract_check"
    kinds = {"signature", "removed"}

    def __init__(self, kinds=None):
        self.kinds = set(kinds or self.kinds)

    def decide(self, ctx, rng):
        hit = [c.id for c in ctx.new if c.kind in self.kinds and (c.referenced or c.declared)]
        return Decision(REFRESH, hit, "a public contract moved") if hit else Decision(CONTINUE)


class StalePrompt(Policy):
    """'Check whether your information is stale before acting', followed with some compliance."""
    name = "stale_prompt"

    def __init__(self, compliance: float = 0.7):
        self.compliance = compliance

    def decide(self, ctx, rng):
        if ctx.pending and (ctx.at_gate or ctx.new) and rng.random() < self.compliance:
            hit = [c.id for c in ctx.pending if c.declared]
            if hit:
                return Decision(REFRESH, hit, "agent chose to re-read its dependencies")
        return Decision(CONTINUE)


class SpeculativeVerify(Policy):
    """Speculative integration on every relevant change (Crystal-style); refresh only on failure."""
    name = "speculative_verify"

    def __init__(self, serialize=False, name=None):
        self.serialize, self.name = serialize, name or self.name

    def decide(self, ctx, rng):
        hit = [c.id for c in ctx.pending if c.declared or c.referenced]
        if not hit:
            return Decision(CONTINUE)
        if ctx.verifiable:
            return Decision(VERIFY, hit, "test the merged state now")
        return Decision(CONTINUE, reason="nothing executable yet")


class RandomMatched(Policy):
    name = "random_matched"

    def __init__(self, rate: float = 0.2):
        self.rate = rate

    def decide(self, ctx, rng):
        if ctx.new and rng.random() < self.rate:
            return Decision(REFRESH, [c.id for c in ctx.new], "random draw at matched budget")
        return Decision(CONTINUE)


class ModelJudge(Policy):
    """A model reads every relevant notice and decides whether to refresh.

    With `push` semantics this is the notification rule of CoAgent (arXiv:2606.15376): registered
    readers are notified and the agent judges relevance.  With `top_k` it is the routed variant of
    the decision-ledger work (arXiv:2610.18126).  In simulation the judge is a surrogate with
    configured error rates and a token cost, not a live model.
    """
    name = "model_judge"

    def __init__(self, name=None, declared_only=False, serialize=False, top_k=None):
        self.name, self.declared_only, self.serialize, self.top_k = (
            name or self.name, declared_only, serialize, top_k)

    def decide(self, ctx, rng):
        seen = [c for c in ctx.new if c.declared or (c.referenced and not self.declared_only)]
        if self.top_k is not None:
            seen = sorted(ctx.new, key=lambda c: (-c.referenced, -c.declared))[: self.top_k]
            seen = [c for c in seen if c.referenced]
        return Decision(JUDGE, [c.id for c in seen], "a model reads the notice") if seen else Decision(CONTINUE)


class Oracle(Policy):
    """Upper bound with perfect knowledge of harm.  Not a competitor."""
    name = "oracle"

    def __init__(self, serialize=False, name=None):
        self.serialize, self.name = serialize, name or self.name
        self.oracle = None  # the simulator installs the hidden truth here

    def decide(self, ctx, rng):
        hit = [c.id for c in ctx.pending if self.oracle(c.id, ctx.task)]
        return Decision(REFRESH, hit, "oracle") if hit else Decision(CONTINUE)


# ---------------------------------------------------------------- proposed
class HindsightFreshness(Policy):
    """Causal Freshness-Aware Coordination.

    Chooses the action with the least expected token cost under a learned harm
    probability.  `labels` selects where training labels come from:

    * hindsight    - replay the pre-refresh snapshot against the change, whatever was decided
    * outcome      - learn only from integrations that went ahead without refreshing (censored)
    * self_report  - ask the agent after a refresh whether it mattered (noisy)
    """
    name = "cfac"

    def __init__(self, labels="hindsight", explore=0.0, use_freshness=True, use_deps=True, use_value=True,
                 use_verify=True, use_judge=True, use_conflict=True, use_recipients=True, persistent=True, learn=True,
                 learn_costs=True, skill_match=True, forget=1.0, threshold=0.5, prior_logit=-1.0, pace=1.0, schedule=False, wait_above=None, reverse=False, name=None):
        self.reverse = reverse  # simulator only: also label early refreshes by reverse replay
        self.labels, self.explore = labels, explore
        self.use_freshness, self.use_deps, self.use_value = use_freshness, use_deps, use_value
        self.use_verify, self.use_conflict, self.use_recipients = use_verify, use_conflict, use_recipients
        self.use_judge, self.pace = use_judge, pace
        self.schedule, self.wait_above = schedule, wait_above
        self.rate = [0.2, 5.0]  # running mean of "a change to a declared dependency did harm"
        self.persistent, self.learning, self.learn_costs = persistent, learn, learn_costs
        self.skill_match, self.threshold = skill_match, threshold
        self._prior = {"prior_logit": prior_logit, "forget": forget}
        self.model = HarmModel(**self._prior)
        self.shares = {"late": [0.5, 4.0], "early": [0.25, 4.0]}  # running mean, pseudo-count
        self.name = name or self.name

    def x(self, c: Change):
        return featurize(c.kind if self.use_freshness else "", c.referenced and self.use_deps,
                         c.declared or not self.use_deps, c.size)

    def p(self, c: Change) -> float:
        return self.model.predict(self.x(c))

    def decide(self, ctx, rng):
        g = guard(ctx)
        if g:
            return g
        pend = ctx.pending
        if self.use_recipients:  # only consider changes that can plausibly reach this task
            pend = [c for c in pend if c.declared or c.referenced]
        if not pend:
            return Decision(CONTINUE, reason="no change touches this task")
        k = ctx.costs
        late, early = (self.shares["late"][0], self.shares["early"][0]) if self.learn_costs \
            else (k.late_rework, k.early_rework)
        ps = {c.id: self.p(c) for c in pend}
        # Greedy prefix over changes by harm density: refreshing is a batch with one fixed cost.
        order = sorted(pend, key=lambda c: -ps[c.id])
        l_late = late * ctx.effort + k.downstream * ctx.effort * min(ctx.downstream, 5) + k.refresh_base
        l_escape = k.escape * ctx.effort
        l_late = k.sensitivity * l_late + (1 - k.sensitivity) * l_escape
        l_early = early * ctx.done

        def any_harm(cs):
            q = 1.0
            for c in cs:
                q *= 1 - ps[c.id]
            return 1 - q

        P = any_harm(pend)
        # Shadow price on coordination tokens: rises as the paced allowance runs out.
        price = 1.0 + self.pace * (1.0 - max(0.0, min(1.0, ctx.budget_fill)))
        values = {CONTINUE: P * l_late}
        sets: dict[str, list[Change]] = {CONTINUE: []}
        fresh = {c.id for c in ctx.new}
        if self.use_value:
            for i in range(1, len(order) + 1):
                s, rest = order[:i], order[i:]
                v = price * (k.refresh_base + sum(c.size for c in s)) + any_harm(s) * l_early + any_harm(rest) * l_late
                if v < values.get(REFRESH, float("inf")):
                    values[REFRESH], sets[REFRESH] = v, s
            if self.use_verify and ctx.verifiable:
                fix = price * (k.refresh_base + sum(ps[c.id] * c.size for c in pend)) + l_early
                values[VERIFY] = (price * k.verify + P * k.sensitivity * fix
                                  + P * (1 - k.sensitivity) * l_escape)
                sets[VERIFY] = pend
            cand = [c for c in order if c.id in fresh]  # a second reading of the same notice adds nothing
            for i in range(1, len(cand) + 1 if self.use_judge else 0):
                s = cand[:i]
                rest = [c for c in order if c not in s]
                yes = [ps[c.id] * (1 - k.judge_miss) + (1 - ps[c.id]) * k.judge_false for c in s]
                none = 1.0
                for y in yes:
                    none *= 1 - y
                caught = 1.0
                for c in s:
                    caught *= 1 - ps[c.id] * (1 - k.judge_miss)
                missed = 1.0
                for c in s:
                    missed *= 1 - ps[c.id] * k.judge_miss
                v = (price * (k.judge * len(s) + (1 - none) * k.refresh_base + sum(y * c.size for y, c in zip(yes, s)))
                     + (1 - caught) * l_early + (1 - missed * (1 - any_harm(rest))) * l_late)
                if v < values.get(JUDGE, float("inf")):
                    values[JUDGE], sets[JUDGE] = v, s
            action = min(values, key=values.get)
            best_set = sets[action]
        else:  # ablation: fixed probability threshold, blind to cost and progress
            best_set = [c for c in pend if ps[c.id] > self.threshold]
            action = REFRESH if best_set else CONTINUE
        if self.use_conflict and any(c.conflicting for c in pend) and action == CONTINUE and P * l_late > k.verify:
            action = REFRESH  # only authoritative state settles a contradiction
            best_set = [c for c in pend if c.conflicting]
        if self.explore and action == REFRESH and rng.random() < self.explore:
            return Decision(CONTINUE, reason="exploration", p_harm=P, values=values)
        t = [c.id for c in best_set]
        why = {CONTINUE: "expected loss of staying stale is below the cost of checking",
               REFRESH: "expected rework avoided exceeds the refresh cost",
               JUDGE: "reading the notice is worth more than refreshing blind",
               VERIFY: "a cheap executable check resolves the uncertainty"}[action]
        return Decision(action, t, why, p_harm=P, values=values)

    def learn(self, change, harmed, source):
        if self.learning and source == self.labels:
            self.model.update(self.x(change), float(harmed))
            if change.declared:
                self.rate[1] += 1
                self.rate[0] += (float(harmed) - self.rate[0]) / self.rate[1]

    def interference(self, effort, direct, shared):
        """Placement by learned harm: avoid starting a task beside work likely to invalidate it."""
        if not self.schedule:
            return 0.0
        return effort * self.shares["late"][0] * (1 - (1 - self.rate[0]) ** (direct + 0.25 * shared))

    def observe_rework(self, stage, share):
        if self.learning and self.learn_costs:
            m = self.shares[stage]
            m[1] += 1
            m[0] += (share - m[0]) / m[1]

    def restart(self):
        if not self.persistent:
            self.model = HarmModel(**self._prior)
            self.shares = {"late": [0.5, 4.0], "early": [0.25, 4.0]}
            self.rate = [0.2, 5.0]
