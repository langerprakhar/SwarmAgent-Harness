"""Decide on real histories: is this stale consumer about to break?

Every row is a real (commit, test module) pair with an executed label.  Policies see only
static features.  Costs use the engine's own model; the loss ratio is swept because nobody
knows it, so no single value is presented as the truth.
"""
from __future__ import annotations

import json
import random
import sys
from pathlib import Path

import numpy as np

from sharewave.bench.history import refeature
from sharewave.policy.engine import Change, HindsightFreshness
from sharewave.policy.model import KINDS, HarmModel, featurize

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "results"
PRIOR = ROOT / "sharewave" / "policy" / "prior.json"


def rows():
    cfg = {r["name"]: r for r in json.loads((ROOT / "experiments/history_repos.json").read_text())}
    data = [json.loads(l) for l in (OUT / "history.jsonl").read_text().splitlines()]
    for r in data:
        r["split"] = cfg[r["repo"]]["split"]
        kinds = [k for k in KINDS if r[f"n_{k}"]]
        hit = [k for k in KINDS if r[f"ref_{k}"]]
        r["referenced"] = bool(hit)
        r["kind"] = (hit or kinds or ["internal"])[-1]
    return sorted(data, key=lambda r: (r["time"], r["commit"], r["consumer"]))


def feats(r):
    return featurize(r["kind"], r["referenced"], r["module_named"], r["diff_chars"] / 4)


def fit(data, passes=1):
    m = HarmModel(prior_logit=-2.0)
    for _ in range(passes):
        for r in data:
            m.update(feats(r), float(r["harm"]))
    # Test modules hit by one commit are not independent.  Widen the posterior by the mean cluster size,
    # so the evidence counts as commits rather than rows and a new project can still move it.
    m.cov *= len(data) / max(1, len({r["commit"] for r in data}))
    return m


def auc(p, y):
    p, y = np.asarray(p), np.asarray(y, bool)
    if y.all() or not y.any():
        return None
    order = p.argsort(kind="mergesort")
    rank = np.empty(len(p))
    rank[order] = np.arange(1, len(p) + 1)
    for v in np.unique(p):  # average ranks over ties
        rank[p == v] = rank[p == v].mean()
    return float((rank[y].sum() - y.sum() * (y.sum() + 1) / 2) / (y.sum() * (~y).sum()))


def cost_table(test, probs, ratios):
    """Mean cost per decision in units of one refresh.  A missed harm costs `ratio` refreshes."""
    y = np.array([r["harm"] for r in test])
    named = np.array([r["module_named"] for r in test])
    ref = np.array([r["referenced"] for r in test])
    contract = np.array([r["kind"] in ("signature", "removed") for r in test])
    acts = {"never refresh": lambda L: np.zeros(len(y), bool), "any change (version check)": lambda L: np.ones(len(y), bool),
            "module named in consumer": lambda L: named, "changed symbol named": lambda L: ref,
            "contract change": lambda L: contract, "learned value rule": lambda L: probs * L > 1,
            "oracle": lambda L: y}
    out = {}
    commits = np.array([r["commit"] for r in test])
    uniq, inv = np.unique(commits, return_inverse=True)
    rng = np.random.default_rng(0)
    pick = rng.integers(0, len(uniq), (2000, len(uniq)))
    size = np.bincount(inv)
    for L in ratios:
        row = {}
        per = {}
        for n, f in acts.items():
            a = f(L)
            per[n] = np.bincount(inv, weights=np.where(a, 1.0, y * L))
            row[n] = {"cost": float(per[n].sum() / len(y)), "refresh_rate": float(a.mean()),
                      "missed": int((y & ~a).sum()), "caught": int((y & a).sum())}
        best = min((n for n in row if n not in ("oracle", "learned value rule")), key=lambda n: row[n]["cost"])
        d = per["learned value rule"] - per[best]   # commits are the independent unit
        boot = d[pick].sum(1) / per[best][pick].sum(1)
        row["best_simple"] = best
        row["learned_vs_best"] = {"rel": float(d.sum() / per[best].sum()), "lo": float(np.percentile(boot, 2.5)),
                                  "hi": float(np.percentile(boot, 97.5))}
        out[str(L)] = row
    return out


def label_study(dev, test, L=30.0, reps=20):
    """Online learning in time order from a cold start, one decision per row, on held-out repositories."""
    res = {}
    for name, src, eps in (("hindsight", "all", 0.0), ("outcome only", "skipped", 0.0), ("outcome + 10% exploration", "skipped", 0.1)):
        for start, lg in (("neutral", -1.0), ("cautious", 2.0)):
            tot = []
            for rep in range(reps):
                rng = random.Random(rep)
                commits = sorted({r["commit"] for r in test})
                rng.shuffle(commits)
                pos = {c: i for i, c in enumerate(commits)}
                m, cost = HarmModel(prior_logit=lg), 0.0
                for r in sorted(test, key=lambda r: (pos[r["commit"]], r["consumer"])):
                    x = feats(r)
                    act = m.predict(x) * L > 1
                    if act and rng.random() < eps:
                        act = False
                    cost += 1.0 if act else L * r["harm"]
                    if src == "all" or not act:
                        m.update(x, float(r["harm"]))
                tot.append(cost / len(test))
            res[f"{name} | {start}"] = {"mean": float(np.mean(tot)), "sd": float(np.std(tot))}
    return res


def main():
    data = rows()
    dev, test = [[r for r in data if r["split"] == s] for s in ("dev", "heldout")]
    m = fit(dev)
    p = np.array([m.predict(feats(r)) for r in test])
    y = np.array([r["harm"] for r in test])
    # leave the test repositories out of training, but let the model keep learning in time order
    on, po = HarmModel.loads(m.dumps()), []
    for r in test:
        po.append(on.predict(feats(r)))
        on.update(feats(r), float(r["harm"]))
    ratios = (3, 10, 30, 100, 300)
    s = {"rows": len(data), "commits": len({r["commit"] for r in data}), "repos": len({r["repo"] for r in data}),
         "harm_pairs": int(sum(r["harm"] for r in data)),
         "harm_commits": len({r["commit"] for r in data if r["harm"]}),
         "test_rows": len(test), "test_harm": int(y.sum()), "test_commits": len({r["commit"] for r in test}),
         "auc_transfer": auc(p, y), "auc_online": auc(po, y), "brier_transfer": float(np.mean((p - y) ** 2)),
         "brier_base_rate": float(np.mean((np.mean([r["harm"] for r in dev]) - y) ** 2)),
         "mean_predicted": float(p.mean()), "observed_rate": float(y.mean()),
         "by_kind": {k: {"n": sum(r["kind"] == k for r in data), "harm": sum(r["harm"] for r in data if r["kind"] == k)}
                     for k in KINDS},
         "by_repo": {n: {"rows": sum(r["repo"] == n for r in data), "harm": sum(r["harm"] for r in data if r["repo"] == n),
                         "commits": len({r["commit"] for r in data if r["repo"] == n})}
                     for n in sorted({r["repo"] for r in data})},
         "transfer": cost_table(test, p, ratios), "online": cost_table(test, np.array(po), ratios),
         "labels": label_study(dev, test)}
    (OUT / "history_summary.json").write_text(json.dumps(s, indent=1))
    print(json.dumps({k: v for k, v in s.items() if k not in ("transfer", "online", "by_repo")}, indent=1))
    for which in ("transfer", "online"):
        for L, r in s[which].items():
            b = r["learned_vs_best"]
            print(which, "loss ratio", L, "best:", r["best_simple"], round(r[r["best_simple"]]["cost"], 3), "learned:",
                  round(r["learned value rule"]["cost"], 3), f"{100 * b['rel']:+.0f}% [{100 * b['lo']:+.0f}, {100 * b['hi']:+.0f}]",
                  "refresh rate", round(r["learned value rule"]["refresh_rate"], 3), "oracle", round(r["oracle"]["cost"], 3))


if __name__ == "__main__":
    if sys.argv[1:] and sys.argv[1] == "features":
        cfg = {r["name"]: r for r in json.loads((ROOT / "experiments/history_repos.json").read_text())}
        raw = [json.loads(l) for l in (OUT / "history_raw.jsonl").read_text().splitlines()]
        with open(OUT / "history.jsonl", "w") as f:
            for r in refeature(raw, cfg, Path(sys.argv[2])):
                f.write(json.dumps(r) + "\n")
    elif sys.argv[1:] and sys.argv[1] == "prior":
        PRIOR.write_text(fit([r for r in rows() if r["split"] == "dev"]).dumps())
        print("prior written from development repositories")
    else:
        main()
