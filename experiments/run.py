"""Run the simulation study.  `python -m experiments.run <tune|main|ablate|labels|sweep|headroom|misspec>`"""
from __future__ import annotations

import copy
import json
import os
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from sharewave.policy import engine as E
from sharewave.sim.world import Scenario, simulate, variant

from .scenarios import BASE, DEV, HELDOUT, confirm

OUT = Path(__file__).resolve().parent.parent / "results"
TRAIN_SEEDS = range(0, 30)
TUNE_SEEDS = range(100, 140)
TEST_SEEDS = range(10_000, 10_100)
JOBS = int(os.environ.get("JOBS", max(1, (os.cpu_count() or 2) - 1)))

ALL = ("doc", "added", "internal", "optional_param", "signature", "removed")
GRID = {
    "periodic": [lambda e=e: E.Periodic(e) for e in (10, 20, 40, 80)],
    "contract_check": [lambda k=k: E.ContractCheck(k) for k in (ALL[4:], ALL[3:], ALL[2:], ALL[1:])],
    "random_matched": [lambda r=r: E.RandomMatched(r) for r in (0.05, 0.1, 0.2, 0.4)],
    "ledger_topk": [lambda k=k: E.ModelJudge("ledger_topk", top_k=k) for k in (1, 2, 3, 5)],
    "stale_prompt": [lambda c=c: E.StalePrompt(c) for c in (0.5, 0.7, 0.85, 1.0)],
    "cfac_sched": [lambda w=w: E.HindsightFreshness(pace=2.0, schedule=True, wait_above=w, name="cfac_sched")
                   for w in (None, 0.05, 0.1, 0.2)],
    "cfac": [lambda p=p: E.HindsightFreshness(pace=p) for p in (0.0, 1.0, 2.0, 4.0)],
}
FIXED = {
    "independent": E.Independent, "shared_memory": E.SharedMemory, "broadcast": E.Broadcast,
    "version_check": E.VersionCheck, "speculative_verify": E.SpeculativeVerify,
    "coagent_push": lambda: E.ModelJudge("coagent_push"),
    "central": lambda: E.ModelJudge("central", declared_only=True, serialize=True),
    "serial_verify": lambda: E.SpeculativeVerify(True, "serial_verify"),
    "serial_version": lambda: E.VersionCheck(True, "serial_version"),
    "oracle": E.Oracle, "serial_oracle": lambda: E.Oracle(True, "serial_oracle"),
}


def chosen() -> dict:
    f = OUT / "tuned.json"
    return json.loads(f.read_text()) if f.exists() else {}


def make(name: str) -> E.Policy:
    return FIXED[name]() if name in FIXED else GRID[name][chosen()[name]]()


def pretrain(pol: E.Policy) -> E.Policy:
    """Give a learning policy the development projects; does nothing for the others."""
    if isinstance(pol, E.HindsightFreshness) and pol.learning:
        keep, pol.persistent = pol.persistent, True
        for sc in DEV.values():
            for s in TRAIN_SEEDS:
                simulate(sc, pol, s)
        pol.persistent = keep
    return pol


def pmap(fn, jobs):
    with ProcessPoolExecutor(JOBS) as ex:
        return [r for rows in ex.map(fn, jobs) for r in rows]


def save(name, rows):
    OUT.mkdir(exist_ok=True)
    with open(OUT / f"{name}.jsonl", "w") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")
    print(name, len(rows), "rows")


def _tune(job):
    name, i = job
    base = pretrain(GRID[name][i]())
    return [{"policy": name, "cfg": i, "scenario": n, "seed": s, **simulate(sc, copy.deepcopy(base), s)}
            for n, sc in DEV.items() for s in TUNE_SEEDS]


def tune(only=None):
    grid = {n: g for n, g in GRID.items() if only in (None, n)}
    rows = pmap(_tune, [(n, i) for n, g in grid.items() for i in range(len(g))])
    best = chosen() if only else {}
    for n, g in grid.items():
        score = [sum(r["correct_per_mtok"] for r in rows if r["policy"] == n and r["cfg"] == i) / 200
                 for i in range(len(g))]
        best[n] = max(range(len(g)), key=score.__getitem__)
        extra = [{k: round(sum(r[k] for r in rows if r["policy"] == n and r["cfg"] == i) / 200, 2)
                  for k in ("coord_failures", "makespan", "correct")} for i in range(len(g))]
        print(n, [round(x, 3) for x in score], "->", best[n], extra)
    (OUT / "tuned.json").write_text(json.dumps(best, indent=1))


def _eval(job):
    """Every project starts from the same trained copy, so seeds are independent."""
    label, pol, scs, seeds = job
    return [{"policy": label, "scenario": n, "seed": s, **simulate(sc, copy.deepcopy(pol), s)}
            for n, sc in scs.items() for s in seeds]


def split(jobs):
    return [(l, p, {n: sc}, seeds) for l, p, scs, seeds in jobs for n, sc in scs.items()]


def main_study():
    jobs = [(n, pretrain(make(n)), HELDOUT, TEST_SEEDS) for n in (*FIXED, *GRID)]
    save("main", pmap(_eval, split(jobs)))


CONFIRM_SEEDS = range(50_000, 50_060)


def confirm_study():
    jobs = [(n, pretrain(make(n)), confirm(), CONFIRM_SEEDS) for n in (*FIXED, *GRID)]
    save("confirm", pmap(_eval, split(jobs)))


def ablate():
    wait = (None, 0.05, 0.1, 0.2)[chosen()["cfac_sched"]]
    H = lambda **k: E.HindsightFreshness(**{"pace": 2.0, "schedule": True, "wait_above": wait, **k})
    V = {"full": H(), "no_freshness": H(use_freshness=False), "no_dependency": H(use_deps=False),
         "no_learning": H(learn=False), "no_conflict": H(use_conflict=False),
         "no_recipients": H(use_recipients=False), "no_value": H(use_value=False),
         "no_verify": H(use_verify=False), "no_judge": H(use_judge=False),
         "no_verify_no_judge": H(use_verify=False, use_judge=False),
         "no_persistence": H(persistent=False), "no_specialization": H(skill_match=False),
         "no_scheduling": H(schedule=False, wait_above=None), "no_pacing": H(pace=0.0), "no_cost_learning": H(learn_costs=False)}
    save("ablation", pmap(_eval, split([(k, pretrain(v), confirm(), CONFIRM_SEEDS) for k, v in V.items()])))


def _curve(job):
    label, kw, scn, sc, rep = job
    pol = E.HindsightFreshness(**kw)
    return [{"policy": label, "scenario": scn, "rep": rep, "project": i,
             **simulate(sc, pol, 20_000 + 1000 * rep + i)} for i in range(25)]


def labels():
    """Cold start, no transfer: which label source lets the harm model learn?"""
    base = dict(use_verify=False, use_judge=False)
    S = {"hindsight": {}, "outcome": dict(labels="outcome"), "outcome_explore": dict(labels="outcome", explore=0.1),
         "self_report": dict(labels="self_report"), "none": dict(learn=False)}
    scs = {"typical": Scenario(**BASE), "harmless": HELDOUT["H6_stale_mostly_harmless"]}
    jobs = [(f"{k}|{ladder}|{prior}", {**kw, **(base if ladder == "refresh_only" else {}), "prior_logit": lg},
             n, sc, rep)
            for k, kw in S.items() for ladder in ("refresh_only", "full_ladder")
            for prior, lg in (("neutral", -1.0), ("cautious", 2.0)) for n, sc in scs.items() for rep in range(10)]
    save("labels", pmap(_curve, jobs))


SWEEP_POLICIES = ("version_check", "speculative_verify", "coagent_push", "central", "serial_verify", "cfac",
                  "cfac_sched", "oracle", "serial_oracle")


def sweep():
    mid = Scenario(**BASE, coord_budget=0.05)
    axes = {"n_agents": [(2, dict(n_agents=2)), (4, dict(n_agents=4)), (8, dict(n_agents=8)),
                         (16, dict(n_agents=16, n_tasks=80))],
            "delay": [(v, dict(delay=v)) for v in (0.5, 3.0, 10.0, 25.0)],
            "coord_budget": [(v, dict(coord_budget=v)) for v in (0.01, 0.02, 0.05, 0.1)],
            "change_rate": [(v, dict(change_rate=v)) for v in (0.05, 0.15, 0.3, 0.6)],
            "dep_density": [(v, dict(dep_density=v)) for v in (1.0, 2.0, 4.0, 7.0)],
            "heterogeneity": [(v, dict(hetero=v)) for v in (0.0, 0.2, 0.4, 0.6)],
            "judge_error": [(v, dict(judge_miss=v, judge_false=v)) for v in (0.0, 0.05, 0.15, 0.3)],
            "verify_cost": [(v, dict(verify=v)) for v in (0.05, 0.2, 1.0, 4.0)]}
    scs = {f"{a}={v}": variant(mid, **kw) for a, vs in axes.items() for v, kw in vs}
    save("sweep", pmap(_eval, split([(n, pretrain(make(n)), scs, range(30_000, 30_040)) for n in SWEEP_POLICIES])))


def headroom():
    """How much could any coordination policy gain?  Oracle against the best simple rule."""
    scs = {f"rate={r}|refresh={c}": Scenario(change_rate=r, dep_density=3.5, refresh_base=c)
           for r in (0.05, 0.15, 0.3, 0.6) for c in (1.0, 2.0, 5.0, 10.0)}
    pols = ("independent", "version_check", "contract_check", "speculative_verify", "coagent_push", "central", "serial_verify", "cfac_sched", "serial_oracle")
    save("headroom", pmap(_eval, split([(n, pretrain(make(n)), scs, range(40_000, 40_030)) for n in pols])))


if __name__ == "__main__":
    {"tune": tune, "main": main_study, "confirm": confirm_study, "ablate": ablate, "labels": labels, "sweep": sweep,
     "headroom": headroom}[sys.argv[1]](*sys.argv[2:])
