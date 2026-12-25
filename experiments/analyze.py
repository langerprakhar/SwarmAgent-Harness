"""Turn raw results into the tables and the summary the report and dashboard read."""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

OUT = Path(__file__).resolve().parent.parent / "results"
B = 10_000
OURS = ("cfac", "cfac_sched")


def load(name):
    f = OUT / f"{name}.jsonl"
    return [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []


def table(rows, metric):
    """scenario -> policy -> vector ordered by seed"""
    t = defaultdict(lambda: defaultdict(dict))
    for r in rows:
        t[r["scenario"]][r["policy"]][r["seed"]] = r[metric]
    return {s: {p: np.array([v[k] for k in sorted(v)], float) for p, v in d.items()} for s, d in t.items()}


def boot(num, den=None, seed=0):
    """Percentile interval for mean(num), or for mean(num)/mean(den), resampling seeds."""
    r = np.random.default_rng(seed)
    n = len(num)
    i = r.integers(0, n, (B, n))
    v = num[i].mean(1) if den is None else num[i].mean(1) / np.maximum(den[i].mean(1), 1e-12)
    lo, hi = np.percentile(v, [2.5, 97.5])
    return float(lo), float(hi)


def versus(a, b):
    """Relative change of a over b with a paired interval; undefined when b is always zero."""
    if b.mean() < 1e-9:
        return {"rel": None, "lo": None, "hi": None, "verdict": "tie" if a.mean() < 1e-9 else "higher"}
    d = a - b
    lo, hi = boot(d, b)
    return {"rel": float(d.mean() / max(b.mean(), 1e-12)), "lo": lo, "hi": hi,
            "verdict": "higher" if lo > 0 else "lower" if hi < 0 else "tie"}


def compare(rows, ours="cfac"):
    out = {}
    top = table(rows, "correct")
    for metric, better in (("correct_per_mtok", max), ("coord_failures", min), ("correct", max), ("escaped", min)):
        t = table(rows, metric)
        res = {}
        for s, d in t.items():
            # Oracles are bounds, not competitors.  A policy that finishes under half as much correct
            # work as the best one (broadcast, when its tokens run out) cannot win by doing nothing.
            cap = max(v.mean() for v in top[s].values())
            field = [p for p in d if p not in OURS and "oracle" not in p and top[s][p].mean() > cap / 2]
            best = better(field, key=lambda p: d[p].mean())
            res[s] = {"best": best, "best_mean": float(d[best].mean()), "ours_mean": float(d[ours].mean()),
                      "oracle_mean": float(d["oracle"].mean()) if "oracle" in d else None, "vs_best": versus(d[ours], d[best]),
                      "oracle_vs_best": versus(d["oracle"], d[best]) if "oracle" in d else None,
                      "means": {p: float(v.mean()) for p, v in d.items()},
                      "vs": {p: versus(d[ours], v) for p, v in d.items() if p != ours}}
        out[metric] = res
    return out


def pooled(rows, metric, ours="cfac"):
    """Average the per-scenario relative differences, resampling seeds inside each scenario."""
    t = table(rows, metric)
    r = np.random.default_rng(0)
    pols = [p for p in next(iter(t.values())) if p != ours]
    out = {}
    for p in pols:
        draws, point = [], []
        for d in t.values():
            a, b = d[ours], d[p]
            i = r.integers(0, len(a), (2000, len(a)))
            draws.append((a - b)[i].mean(1) / np.maximum(b[i].mean(1), 1e-12))
            point.append((a - b).mean() / max(b.mean(), 1e-12))
        if any(d[p].mean() < 1e-9 for d in t.values()):
            continue  # a relative difference to zero has no meaning
        lo, hi = np.percentile(np.mean(draws, 0), [2.5, 97.5])
        out[p] = {"rel": float(np.mean(point)), "lo": float(lo), "hi": float(hi)}
    return out


def pct(x):
    if x["rel"] is None:
        return "undefined (zero baseline)"
    return f"{100 * x['rel']:+.1f}% [{100 * x['lo']:+.1f}, {100 * x['hi']:+.1f}]"


def main():
    s = {}
    for key, ours in (("main", "cfac"), ("confirm", "cfac_sched")):
        rows = load(key)
        if not rows:
            continue
        c = s[key] = {"ours": ours, "by_scenario": compare(rows, ours),
                      "pooled": {m: pooled(rows, m, ours) for m in ("correct_per_mtok", "coord_failures", "correct")}}
        for m in ("correct_per_mtok", "coord_failures"):
            print("==", key, m)
            for sc, d in c["by_scenario"][m].items():
                print(f"{sc:28s} best {d['best']:18s} {d['best_mean']:6.2f} ours {d['ours_mean']:6.2f} "
                      f"| ours vs best {pct(d['vs_best']):28s} {d['vs_best']['verdict']:6s}| oracle {pct(d['oracle_vs_best'])}")
            for p, v in c["pooled"][m].items():
                print("   pooled vs", p, pct(v))
        c["secondary"] = {p: {k: float(np.mean([r[k] for r in rows if r["policy"] == p])) for k in
                              ("correct", "tokens", "coord_tokens", "rework", "escaped", "coord_failures", "gate_failures",
                               "refreshes", "needless_refreshes", "verifies", "judged", "wait", "makespan", "jain", "denied")}
                          for p in sorted({r["policy"] for r in rows})}
    rows = load("ablation")
    if rows:
        s["ablation"] = {m: pooled(rows, m, "full") for m in ("correct_per_mtok", "coord_failures", "escaped", "tokens")}
        print("== ablation: full relative to variant")
        for v in s["ablation"]["correct_per_mtok"]:
            print(f"{v:22s} correct/Mtok {pct(s['ablation']['correct_per_mtok'][v])}  failures "
                  f"{pct(s['ablation']['coord_failures'][v])}")
    rows = load("labels")
    if rows:
        g = defaultdict(lambda: defaultdict(list))
        for r in rows:
            g[(r["scenario"], r["policy"])][r["project"]].append(r)
        s["labels"] = [{"scenario": k[0], "policy": k[1],
                        "late": {m: float(np.mean([r[m] for i in range(10, 25) for r in v[i] if r[m] is not None]))
                                 for m in ("correct_per_mtok", "coord_failures", "needless_refreshes", "brier", "coord_tokens")},
                        "curve": [float(np.mean([r["brier"] or 0 for r in v[i]])) for i in sorted(v)]}
                       for k, v in g.items()]
        print("== labels (projects 11 to 25)")
        for x in s["labels"]:
            print(f"{x['scenario']:9s} {x['policy']:42s}", {k: round(v, 3) for k, v in x["late"].items()})
        # paired by rep and project
        P = defaultdict(dict)
        for r in rows:
            if r["project"] >= 10:
                P[(r["scenario"], r["policy"])][(r["rep"], r["project"])] = r
        s["label_tests"] = {}
        for sc in ("typical", "harmless"):
            for lad in ("refresh_only", "full_ladder"):
                for pr in ("neutral", "cautious"):
                    a = P[(sc, f"hindsight|{lad}|{pr}")]
                    for o in ("outcome", "outcome_explore", "self_report", "none"):
                        b = P[(sc, f"{o}|{lad}|{pr}")]
                        ks = sorted(a)
                        # resample repetitions, since projects inside one share a learner
                        res = {}
                        for m in ("correct_per_mtok", "coord_failures"):
                            x = np.array([np.mean([a[k][m] for k in ks if k[0] == rep]) for rep in range(10)])
                            y = np.array([np.mean([b[k][m] for k in ks if k[0] == rep]) for rep in range(10)])
                            res[m] = versus(x, y)
                        s["label_tests"][f"{sc}|{lad}|{pr}|{o}"] = res
                        print(f"{sc:9s}{lad:13s}{pr:9s} hindsight vs {o:16s} c/Mt {pct(res['correct_per_mtok'])}  "
                              f"fail {pct(res['coord_failures'])}")
    rows = load("headroom")
    if rows:
        t = table(rows, "correct_per_mtok")
        s["headroom"] = {}
        for sc, d in t.items():
            best = max((p for p in d if p not in OURS and "oracle" not in p), key=lambda p: d[p].mean())
            h = s["headroom"][sc] = {"best": best, "oracle": versus(d["serial_oracle"], d[best]),
                                     "ours": versus(d["cfac_sched"], d[best])}
            print(sc, best, "oracle", pct(h["oracle"]), "ours", pct(h["ours"]))
    rows = load("sweep")
    if rows:
        s["sweep"] = {m: {sc: {p: float(v.mean()) for p, v in d.items()} for sc, d in table(rows, m).items()}
                      for m in ("correct_per_mtok", "coord_failures")}
        for sc, d in s["sweep"]["correct_per_mtok"].items():
            f = s["sweep"]["coord_failures"][sc]
            print(f"{sc:22s}", " ".join(f"{p[:9]}={d[p]:.2f}/{f[p]:.1f}" for p in d))
    h = OUT / "history_summary.json"
    if h.exists():
        s["history"] = json.loads(h.read_text())
    lv = OUT / "live_summary.json"
    if lv.exists():
        s["live"] = json.loads(lv.read_text())
    (OUT / "summary.json").write_text(json.dumps(s, indent=1))


if __name__ == "__main__":
    main()
