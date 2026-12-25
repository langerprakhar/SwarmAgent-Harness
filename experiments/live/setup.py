"""Prepare and grade the live study.  `prepare DIR SOURCE` then run the agents, then `grade DIR`."""
from __future__ import annotations

import json
import sys
from pathlib import Path

from sharewave.core.coordinator import Coordinator

from .tasks import BRIEF, HARMFUL, HIDDEN, PRODUCER

ARMS = ("independent", "stale_prompt", "harness")
TEST = "{python} -m pytest -q -p no:cacheprovider -o addopts= "


def produce(tree: Path, task: str) -> None:
    for f, old, new in PRODUCER[task][1]:
        s = (tree / f).read_text()
        if old not in s:
            raise SystemExit(f"{task}: pattern missing in {f}")
        (tree / f).write_text(s.replace(old, new))


def prepare(home: Path, source: Path) -> None:
    out = {}
    for arm in ARMS:
        for t in BRIEF:
            co, p = Coordinator(home), f"{arm}-{t}"
            co.create_project(p, f"tinydb {t} ({arm})", source=str(source))
            co.add_agent(p, "producer", "scripted")
            co.add_agent(p, "worker", "claude-subagent")
            co.add_task(p, "change", PRODUCER[t][0], check=TEST + "tests")
            co.add_task(p, t, f"Add {t}", brief=BRIEF[t], check=TEST + f"tests/test_{t}.py", effort=40000)
            w = co.claim(p, "worker", t)            # the worker branches first ...
            c = co.claim(p, "producer", "change")   # ... then the change lands
            produce(Path(c["worktree"]), t)
            r = co.submit(p, "producer", "change", c["fence"], PRODUCER[t][0])
            if not r["passed"]:
                raise SystemExit(f"{p}: producer change fails its own tests\n{r['log']}")
            out[p] = {"worktree": w["worktree"], "fence": w["fence"], "brief": BRIEF[t], "check": w["check"]}
    (home / "assignments.json").write_text(json.dumps(out, indent=1))
    print(json.dumps({k: v["worktree"] for k, v in out.items()}, indent=1))


def grade(home: Path) -> list[dict]:
    """Merge each worktree with verified head, then run the hidden test and the whole suite."""
    co, rows = Coordinator(home), []
    for p, a in json.loads((home / "assignments.json").read_text()).items():
        arm, t = p.rsplit("-", 1)
        r, tree = co.repo(p), Path(a["worktree"])
        snap = r.snapshot(tree, "final state")
        alone = r.scratch("grade-alone", snap)
        own = co._test(alone, a["check"])[0]
        r.drop(alone)
        g = r.scratch("grade", r.head())
        try:
            bad = r.merge_into(g, snap)
            (g / "tests" / "test_hidden_grade.py").write_text(HIDDEN[t])
            hidden = not bad and co._test(g, TEST + "tests/test_hidden_grade.py")
            suite = not bad and co._test(g, TEST + "tests")
        finally:
            r.drop(g)
        ev = co.store.events(p, limit=2000)
        change = co.store.one("SELECT commit_sha s FROM changes WHERE project=? ORDER BY seq LIMIT 1", p)["s"]
        refreshed = r.git("merge-base", "--is-ancestor", change, snap, check=False).returncode == 0
        rows.append({"arm": arm, "task": t, "harmful_change": t in HARMFUL, "own_tests_alone": own,
                     "merge_conflict": bool(bad), "hidden_pass": bool(hidden and hidden[0]),
                     "suite_pass": bool(suite and suite[0]), "worker_has_the_change": refreshed,
                     "log": "" if hidden and hidden[0] and suite[0] else ((hidden or suite or (0, ""))[1])[-700:],
                     "decisions": [{k: e["payload"][k] for k in ("action", "reason", "p_harm", "expected_cost")}
                                   for e in ev if e["type"] == "coordination.decided"],
                     "gate": [e["payload"]["passed"] for e in ev if e["type"] == "outcome.established"
                              and e["payload"]["task"] == t],
                     "labels": [e["payload"]["harmed"] for e in ev if e["type"] == "coordination.labelled"]})
    return rows


if __name__ == "__main__":
    home = Path(sys.argv[2]).resolve()
    if sys.argv[1] == "prepare":
        prepare(home, Path(sys.argv[3]))
    else:
        rows = grade(home)
        for r in rows:
            print({k: v for k, v in r.items() if k not in ("log",)})
        (home / "grades.json").write_text(json.dumps(rows, indent=1))
