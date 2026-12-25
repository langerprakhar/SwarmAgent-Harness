import json
from pathlib import Path

import pytest

from sharewave.core.coordinator import Coordinator
from sharewave.core.store import StoreError

CHECK = "{python} -m pytest -q -p no:cacheprovider"


def two_tasks(co):
    co.add_task("p", "tax", "Add tax to totals", check=CHECK, components=["price.py"])
    co.add_task("p", "gift", "Gift wrap in checkout", brief="call total() from cart", check=CHECK,
                components=["price.py", "cart.py"])


def break_contract(tree):
    (tree / "price.py").write_text("def total(items, rate):\n    return sum(items) * (1 + rate)\n")
    (tree / "cart.py").write_text("from price import total\n\n\ndef checkout(items):\n    return total(items, 0)\n")


def new_consumer(tree, call="total(items)"):
    (tree / "gift.py").write_text(f"from price import total\n\n\ndef wrap(items):\n    return {call} + 5\n")
    (tree / "test_gift.py").write_text("from gift import wrap\n\n\ndef test_wrap():\n    assert wrap([1, 2]) == 8\n")


def test_passes_alone_fails_together_is_caught_and_labelled(co):
    two_tasks(co)
    a, b = co.claim("p", "ann", "tax"), co.claim("p", "bob", "gift")
    new_consumer(Path(b["worktree"]))
    break_contract(Path(a["worktree"]))
    assert co.submit("p", "ann", "tax", a["fence"])["passed"]
    # bob's work passes alone, merges without a textual conflict and is still wrong
    r = co.submit("p", "bob", "gift", b["fence"])
    assert not r["passed"] and "missing 1 required positional argument" in r["log"]
    labels = [e["payload"] for e in co.store.events("p") if e["type"] == "coordination.labelled"]
    assert any(x["harmed"] and x["features"]["kind"] == "signature" and x["features"]["referenced"] for x in labels)
    out = co.refresh("p", "bob", "gift", b["fence"])
    assert any(c["component"] == "price.py" for c in out["changes"]) and not out["merge_conflicts"]
    new_consumer(Path(b["worktree"]), "total(items, 0)")
    assert co.submit("p", "bob", "gift", b["fence"])["passed"]


def test_engine_verifies_then_orders_refresh(co):
    two_tasks(co)
    a, b = co.claim("p", "ann", "tax"), co.claim("p", "bob", "gift")
    new_consumer(Path(b["worktree"]))
    break_contract(Path(a["worktree"]))
    co.submit("p", "ann", "tax", a["fence"])
    d = co.check_in("p", "bob", "gift", b["fence"], 0.8, 20000)
    assert d["action"] == "refresh"
    ev = [e for e in co.store.events("p") if e["type"] == "coordination.decided"][-1]["payload"]
    assert ev["expected_cost"] and ev["reason"] and ev["features"]


def test_harmless_change_does_not_force_a_refresh(co):
    two_tasks(co)
    a, b = co.claim("p", "ann", "tax"), co.claim("p", "bob", "gift")
    new_consumer(Path(b["worktree"]))
    p = Path(a["worktree"]) / "price.py"
    p.write_text('"""Prices."""\n' + p.read_text())
    assert co.submit("p", "ann", "tax", a["fence"])["passed"]
    assert co.check_in("p", "bob", "gift", b["fence"], 0.8, 20000)["action"] != "refresh"
    assert co.submit("p", "bob", "gift", b["fence"])["passed"]


def test_revised_human_requirement_is_a_hard_rule(co):
    two_tasks(co)
    b = co.claim("p", "bob", "gift")
    co.set_requirement("p", "R1", "totals are in cents")
    d = co.check_in("p", "bob", "gift", b["fence"], 0.1)
    assert d["action"] == "refresh" and d["hard_rule"]
    assert co.refresh("p", "bob", "gift", b["fence"])["requirements"][0]["rev"] == 2
    assert co.check_in("p", "bob", "gift", b["fence"], 0.2)["action"] == "continue"


def test_expired_lease_is_reassigned_and_the_old_worker_is_fenced_off(co, clock):
    two_tasks(co)
    a = co.claim("p", "ann", "tax")
    break_contract(Path(a["worktree"]))
    clock.t += 1000
    b = co.claim("p", "bob", "tax")
    assert b["fence"] == a["fence"] + 1 and b["worktree"] != a["worktree"]
    with pytest.raises(StoreError) as e:
        co.submit("p", "ann", "tax", a["fence"])
    assert e.value.code == "lease_lost"


def test_restart_keeps_ownership_learning_and_decisions(co, clock):
    test_passes_alone_fails_together_is_caught_and_labelled(co)
    n, mu = co.policy.model.n, co.policy.model.mu.tolist()
    again = Coordinator(co.home, clock=clock, lease=100)
    again._load("p")
    assert n > 0 and again.policy.model.n == n and again.policy.model.mu.tolist() == mu
    before = again.store.snapshot()
    again.store.rebuild()
    after = again.store.snapshot()
    for t in before:
        if t != "messages":  # retry counters are transport state, not history
            assert before[t] == after[t], t


def test_repeated_submit_integrates_once(co):
    two_tasks(co)
    a = co.claim("p", "ann", "tax", idem="c1")
    assert co.claim("p", "ann", "tax", idem="c1")["fence"] == a["fence"]
    break_contract(Path(a["worktree"]))
    r1 = co.submit("p", "ann", "tax", a["fence"], idem="s1")
    head = co.repo("p").head()
    assert co.submit("p", "ann", "tax", a["fence"], idem="s1") == r1
    assert co.repo("p").head() == head and co.store.one("SELECT COUNT(*) n FROM outcomes")["n"] == 1


def test_agents_quoting_one_source_are_one_voice(co):
    src = co.observe("p", "ann", "log says cents")["id"]
    e1 = co.observe("p", "bob", "ann told me cents", cause=src)["id"]
    e2 = co.observe("p", "cyd", "bob told me cents", cause=e1)["id"]
    co.propose("p", "bob", "unit", "cents", [e1, e2])
    other = [co.observe("p", "cyd", "doc says euros")["id"], co.observe("p", "cyd", "test uses euros")["id"]]
    c = co.propose("p", "cyd", "unit", "euros", other)["conflict"]
    assert {o["choice"]: o["independent_sources"] for o in c["options"]} == {"cents": 1, "euros": 2}


def test_source_repository_is_never_touched_and_promotion_needs_approval(co, source):
    import subprocess
    before = subprocess.run(["git", "-C", str(source), "for-each-ref"], capture_output=True, text=True).stdout
    test_passes_alone_fails_together_is_caught_and_labelled(co)
    assert subprocess.run(["git", "-C", str(source), "for-each-ref"], capture_output=True, text=True).stdout == before
    with pytest.raises(StoreError) as e:
        co.promote("p", "release")
    assert e.value.code == "approval_required"
    co.approve("p", "promote", "release")
    assert co.promote("p", "release")["pushed"] is False


def test_prerequisites_gate_claims(co):
    co.add_task("p", "one", "One", check="true")
    co.add_task("p", "two", "Two", check="true", prereqs=["one"])
    with pytest.raises(StoreError):
        co.claim("p", "ann", "two")
    c = co.claim("p", "ann", "one")
    co.submit("p", "ann", "one", c["fence"])
    assert co.claim("p", "ann")["task"] == "two"


def test_early_refresh_still_yields_a_label_by_reverse_replay(co):
    two_tasks(co)
    a, b = co.claim("p", "ann", "tax"), co.claim("p", "bob", "gift")
    break_contract(Path(a["worktree"]))
    assert co.submit("p", "ann", "tax", a["fence"])["passed"]
    co.check_in("p", "bob", "gift", b["fence"], 0.1, 20000)
    co.refresh("p", "bob", "gift", b["fence"])  # nothing written yet, so there was nothing to replay
    new_consumer(Path(b["worktree"]), "total(items, 0)")
    assert co.submit("p", "bob", "gift", b["fence"])["passed"]
    labels = [e["payload"] for e in co.store.events("p") if e["type"] == "coordination.labelled"]
    assert [x["harmed"] for x in labels if x["source"] == "reverse replay" and x["features"]["kind"] == "signature"] == [True]


def test_unfinished_work_is_not_blamed_on_other_peoples_changes(co):
    two_tasks(co)
    a, b = co.claim("p", "ann", "tax"), co.claim("p", "bob", "gift")
    tree = Path(b["worktree"])
    (tree / "test_gift.py").write_text("def test_todo():\n    assert False\n")
    break_contract(Path(a["worktree"]))
    assert co.submit("p", "ann", "tax", a["fence"])["passed"]
    assert co.speculate("p", co.task("p", "gift"))[0] is None
    new_consumer(tree)
    assert co.speculate("p", co.task("p", "gift"))[0] is False


def test_placement_avoids_and_waits_for_work_that_is_being_edited(co):
    for t, comps in (("one", ["price.py"]), ("two", ["price.py"]), ("three", ["other.py"])):
        co.add_task("p", t, t, check="true", components=comps)
    a = co.claim("p", "ann", "one")
    (Path(a["worktree"]) / "price.py").write_text("def total(items):\n    return 0\n")
    co.policy.rate = [0.5, 10.0]  # it has learned that such overlaps often hurt
    assert co.claim("p", "bob")["task"] == "three"
    with pytest.raises(StoreError) as e:
        co.claim("p", "cyd")
    assert e.value.code == "nothing_ready"
    assert co.claim("p", "cyd", "two")["task"] == "two"  # asking for a task by name overrides placement
