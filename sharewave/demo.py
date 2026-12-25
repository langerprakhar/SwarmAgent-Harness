"""The demonstration: same code, same change, different coordination.

Agents here are scripted, so every run is repeatable.  Everything else is real: Git
worktrees, merges, sandboxed test runs, the event store and the decision engine.
"""
from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

from .core.coordinator import Coordinator, default_policy
from .policy.engine import Independent, Policy, VersionCheck

CHECK = "{python} -m pytest -q -p no:cacheprovider "

BASE = {
    "pricing.py": '"""Prices."""\n\n\ndef total(items):\n    return sum(items)\n\n\ndef label(name):\n    return name.title()\n',
    "shipping.py": '"""Shipping."""\n\n\ndef weight(parts):\n    return sum(parts)\n\n\ndef carrier(kg):\n    return "van" if kg > 20 else "bike"\n',
    "stock.py": '"""Stock."""\n\n\ndef count(rows):\n    return sum(rows)\n\n\ndef shelf(n):\n    return f"S{n}"\n',
    "test_base.py": "from pricing import label\nfrom shipping import carrier\nfrom stock import shelf\n\n\n"
                    "def test_base():\n    assert label('ab') == 'Ab' and carrier(1) == 'bike' and shelf(1) == 'S1'\n",
}
# module -> (function whose behaviour changes, harmless neighbour)
MODULES = {"pricing": ("total", "label('ab')", "'Ab'"), "shipping": ("weight", "carrier(1)", "'bike'"),
           "stock": ("count", "shelf(1)", "'S1'")}


class NoCheck(Independent):
    name = "independent"


def source(root: Path) -> Path:
    d = root / "source"
    if d.exists():
        return d
    d.mkdir(parents=True)
    for f, s in BASE.items():
        (d / f).write_text(s)
    for c in (["init", "-q", "-b", "main"], ["add", "-A"],
              ["-c", "user.name=demo", "-c", "user.email=demo@localhost", "commit", "-qm", "base"]):
        subprocess.run(["git", "-C", str(d), *c], check=True)
    return d


def change(tree: Path, mod: str, kind: str) -> None:
    fn = MODULES[mod][0]
    p, s = tree / f"{mod}.py", None
    s = p.read_text()
    arg = s.split(f"def {fn}(")[1].split(")")[0]
    if kind == "contract":     # a new required argument
        s = s.replace(f"def {fn}({arg}):\n    return sum({arg})", f"def {fn}({arg}, scale):\n    return sum({arg}) * scale")
    elif kind == "meaning":    # same signature, different unit: nothing in the contract says so
        s = s.replace(f"return sum({arg})", f"return sum({arg}) * 100  # smallest unit")
    else:                      # documentation only
        s = s.replace(f"def {fn}({arg}):\n", f'def {fn}({arg}):\n    """Add everything up."""\n')
    p.write_text(s)


def consumer(tree: Path, mod: str) -> None:
    """A scripted engineer: reads the file as it is in its own worktree and codes against that."""
    fn, s = MODULES[mod][0], (tree / f"{mod}.py").read_text()
    call = f"{fn}(x, 1)" if ", scale" in s else f"{fn}(x) // 100" if "* 100" in s else f"{fn}(x)"
    (tree / "invoice.py").write_text(f"from {mod} import {fn}\n\n\ndef invoice(x):\n    return {call} + 5\n")
    (tree / "test_invoice.py").write_text("from invoice import invoice\n\n\ndef test_invoice():\n    assert invoice([1, 2]) == 8\n")


def neighbour(tree: Path, mod: str) -> None:
    fn, call, want = MODULES[mod]
    name = call.split("(")[0]
    (tree / "report.py").write_text(f"from {mod} import {name}\n\n\ndef report():\n    return {call}\n")
    (tree / "test_report.py").write_text(f"from report import report\n\n\ndef test_report():\n    assert report() == {want}\n")


# Expected tokens per task.  At this size a refresh costs about as much as a one-in-six chance of rework, so
# the decision really depends on the estimate.  For much larger tasks refreshing always pays and nothing is learned
# that changes behaviour; for much smaller ones waiting for the merge gate always pays.
EFFORT = 16_000


def episode(co: Coordinator, pid: str, title: str, mod: str, kind: str, src: Path) -> dict:
    """Ann changes a module while Bob depends on what changed and Cyd uses the same file but not that part."""
    co.create_project(pid, title, f"Ship invoices and reports while {mod}.py changes", str(src))
    co.set_requirement(pid, "amounts", "Invoices add a fixed fee of 5 to the sum of all items.")
    for a, skill in (("ann", "library"), ("bob", "billing"), ("cyd", "reporting")):
        co.add_agent(pid, a, "simulated", [skill])
    comp = [f"{mod}.py"]
    co.add_task(pid, "library", f"Change {MODULES[mod][0]}() in {mod}.py", check=CHECK + "test_base.py", components=comp, skill="library", effort=EFFORT)
    co.add_task(pid, "invoice", "Build invoices", f"use {MODULES[mod][0]}", CHECK + "test_invoice.py", components=comp, skill="billing", effort=EFFORT)
    co.add_task(pid, "report", "Build the report", f"use {MODULES[mod][1].split('(')[0]}", CHECK + "test_report.py",
                components=comp, skill="reporting", effort=EFFORT)
    co.add_task(pid, "release", "Release notes", check=CHECK, prereqs=["library", "invoice", "report"])
    a, b, c = (co.claim(pid, n, t) for n, t in (("ann", "library"), ("bob", "invoice"), ("cyd", "report")))
    change(Path(a["worktree"]), mod, kind)
    co.submit(pid, "ann", "library", a["fence"], f"{MODULES[mod][0]}() changed")
    n = {"refreshes": 0, "gate_failures": 0, "early_refreshes": 0, "actions": []}
    for who, cl, work in (("bob", b, consumer), ("cyd", c, neighbour)):
        t, f, tree = cl["task"], cl["fence"], Path(cl["worktree"])
        for step in (0.2, 0.6, 1.0):
            if step == 0.6:
                work(tree, mod)
            d = co.check_in(pid, who, t, f, step, EFFORT / 5, at_gate=step == 1.0)
            n["actions"].append(f"{who}@{step}:{d['action']}")
            if d["action"] == "refresh":
                n["refreshes"] += 1
                n["early_refreshes"] += step == 0.2
                co.refresh(pid, who, t, f)
                if step > 0.2:
                    work(tree, mod)
        for m in co.mail.receive(pid, who):
            co.mail.ack(pid, who, m["id"])
        while not co.submit(pid, who, t, f, f"{t} done")["passed"]:
            n["gate_failures"] += 1
            co.refresh(pid, who, t, f)
            n["refreshes"] += 1
            work(tree, mod)
    r = co.claim(pid, "ann", "release")
    ok = co.submit(pid, "ann", "release", r["fence"], "whole suite on merged state")["passed"]
    return {"project": pid, **n, "whole_suite_passes": ok}


def rules(co: Coordinator, src: Path) -> dict:
    """What is not learned: human requirements and conflicting decisions follow fixed rules."""
    pid = "g-rules"
    co.create_project(pid, "G. Fixed rules, nothing learned", "Show what the learner is never allowed to decide", str(src))
    co.set_requirement(pid, "amounts", "Invoices add a fixed fee of 5 to the sum of all items.")
    for a in ("ann", "bob"):
        co.add_agent(pid, a, "simulated", [])
    co.add_task(pid, "invoice", "Build invoices", "use total", CHECK + "test_invoice.py", components=["pricing.py"], effort=EFFORT)
    c = co.claim(pid, "bob", "invoice")
    co.set_requirement(pid, "amounts", "Invoices add a fixed fee of 5 and state the currency.")
    d = co.check_in(pid, "bob", "invoice", c["fence"], 0.1, EFFORT / 10)
    co.refresh(pid, "bob", "invoice", c["fence"])
    seen = co.observe(pid, "ann", "The ledger export is in euros.")["id"]
    co.propose(pid, "ann", "currency", "euros", [seen])
    told = co.observe(pid, "bob", "A comment in the code says dollars.")["id"]
    clash = co.propose(pid, "bob", "currency", "dollars", [told])["conflict"]
    q = co.escalate(pid, "bob", "Which currency should invoices state?")
    held = co.check_in(pid, "bob", "invoice", c["fence"], 0.2, EFFORT / 10)
    return {"project": pid, "after a revised requirement": d["action"], "fixed rule": d["hard_rule"],
            "conflict found": bool(clash), "while the question is open": held["action"],
            "held by a fixed rule": held["hard_rule"], "question": q}


def engine() -> Policy:
    p = default_policy()
    p.use_judge = False  # scripted agents cannot read a notice and form an opinion
    return p


def run_demo(out: Path | None = None) -> dict:
    home = Path(out) if out else Path(tempfile.mkdtemp(prefix="sharewave-demo-"))
    if (home / "state.db").exists():
        raise SystemExit(f"{home} already holds a project database; choose an empty folder")
    src = source(home)
    pol = engine()
    curve = []

    def note(when):
        curve.append({"after": when, "hidden change, named by the consumer": round(pol.p(_probe("internal", True)), 3),
                      "contract change, not named by the consumer": round(pol.p(_probe("signature", False)), 3)})

    def learned(pid, title, mod, kind):
        """Run one project with the policy exactly as the previous projects left it."""
        state = pol.model.dumps()
        r = episode(Coordinator(home, pol), pid, title, mod, kind, src)
        assert pol.model.n >= type(pol.model).loads(state).n
        note(pid)
        return r

    fixed = lambda p, *a: episode(Coordinator(home, p), *a, src)
    res = {"home": str(home), "agents": "scripted, not language models"}
    note("start (rates learned from public Git histories)")
    res["A"] = learned("a-normal", "A. Normal coordination", "pricing", "docs")
    res["C"] = fixed(NoCheck(), "c-independent", "C. A contract changes and nobody checks", "pricing", "contract")
    res["D first"] = learned("d-first", "D. Controller, first contract change it meets", "pricing", "contract")
    res["E before"] = learned("e-0-before", "E. Controller, first hidden change of unit", "pricing", "meaning")
    for i, (mod, kind) in enumerate((("shipping", "meaning"), ("shipping", "contract"), ("pricing", "meaning"),
                                     ("pricing", "contract")), 1):
        learned(f"e-{i}-practice", f"E. Practice project {i}", mod, kind)
    res["D later"] = learned("e-8-contract", "D. Contract change in a module never seen before", "stock", "contract")
    res["E after"] = learned("e-9-hidden", "E. Hidden change in a module never seen before", "stock", "meaning")
    res["F contract"] = fixed(VersionCheck(), "f-contract", "F. Always refresh, contract change", "stock", "contract")
    res["F hidden"] = fixed(VersionCheck(), "f-hidden", "F. Always refresh, hidden change", "stock", "meaning")
    res["F docs"] = fixed(VersionCheck(), "f-docs", "F. Always refresh, documentation change", "pricing", "docs")
    res["G"] = rules(Coordinator(home, engine()), src)
    res["estimated harm"] = curve
    return res


def _probe(kind: str, referenced: bool):
    from .policy.engine import Change
    return Change("probe", "x", kind, 100, referenced, True)
