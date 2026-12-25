import random

import pytest

from sharewave.bench.astdiff import describe_change
from sharewave.policy.engine import (CONTINUE, ESCALATE, REFRESH, WAIT, Change, Context, HindsightFreshness,
                                     Independent, Oracle, VersionCheck)
from sharewave.policy.model import HarmModel, featurize
from sharewave.sim.world import Scenario, World, simulate

SMALL = Scenario(n_tasks=15, change_rate=0.3, dep_density=3)


@pytest.mark.parametrize("old, new, kind", [
    ("def f(a): return 1", "def f(a, b): return 1", "signature"),
    ("def f(a): return 1", "def f(a, b=2): return 1", "optional_param"),
    ("def f(a): return 1", "def f(x): return 1", "signature"),
    ("def f(a, b=1): return 1", "def f(a, b): return 1", "signature"),
    ("def f(a): return 1", "def f(a): return 2", "internal"),
    ("def f(a): return 1", "def f(a):\n  'doc'\n  return 1", None),
    ("def f(a): return 1", "", "removed"), ("", "def f(a): return 1", "added")])
def test_change_kinds(old, new, kind):
    k = describe_change(old, new).kinds
    assert k.get("f") == kind if kind else k == {"<module>": "doc"}


def test_property_to_method_is_a_contract_change():
    a, b = "class C:\n  @property\n  def x(self): return 1", "class C:\n  def x(self): return 1"
    assert describe_change(a, b).kinds == {"C.x": "signature"}


def test_import_change_is_not_a_doc_change():
    assert describe_change("import a", "import b").kinds == {"<module>": "internal"}
    assert describe_change("import a", "import a  # why").kinds == {"<module>": "doc"}


def test_model_learns_and_survives_serialisation():
    r, m = random.Random(0), HarmModel()
    for _ in range(400):
        sig = r.random() < 0.5
        m.update(featurize("signature" if sig else "internal", True, True, 500), float(r.random() < (0.8 if sig else 0.1)))
    hi, lo = (m.predict(featurize(k, True, True, 500)) for k in ("signature", "internal"))
    assert abs(hi - 0.8) < 0.12 and abs(lo - 0.1) < 0.08
    n = HarmModel.loads(m.dumps())
    assert n.predict(featurize("signature", True, True, 500)) == hi


def ctx(done, **k):
    return Context("a", "t", 40000, done, pending=[Change("c", "x", "signature", 500, True)], **k)


def trained(harm):
    p, r = HindsightFreshness(use_verify=False, use_judge=False), random.Random(1)
    for _ in range(300):
        p.learn(Change("c", "x", "signature", 500, True), r.random() < harm, "hindsight")
    return p


def test_learned_choice_depends_on_outcomes_not_on_the_kind_alone():
    rng = random.Random(0)
    assert trained(0.9).decide(ctx(10000), rng).action == REFRESH
    assert trained(0.01).decide(ctx(10000), rng).action == CONTINUE


def test_hard_rules_run_first_and_cannot_be_learned_away():
    p, rng = trained(0.0), random.Random(0)
    assert p.decide(ctx(1, authority_conflict=True), rng).action == ESCALATE
    d = p.decide(ctx(1, missing_prerequisite=True), rng)
    assert d.action == WAIT and d.hard


def test_labels_from_other_sources_are_ignored():
    p = HindsightFreshness(labels="hindsight")
    p.learn(Change("c", "x", "signature"), True, "outcome")
    assert p.model.n == 0


def test_same_seed_replays_exactly():
    a, b = [], []
    assert simulate(SMALL, VersionCheck(), 5, a) == simulate(SMALL, VersionCheck(), 5, b)
    assert a == b and len(a) > 20


def test_policies_face_the_same_hidden_world():
    w1, w2 = World(SMALL, VersionCheck(), 3), World(SMALL, Independent(), 3)
    w1.run(), w2.run()
    both = [(c, t) for c in w1.changes.keys() & w2.changes.keys() for t in range(15)]
    assert both and all(w1._harm(w1.changes[c], w1.tasks[t]) == w2._harm(w2.changes[c], w2.tasks[t])
                        for c, t in both if w1.changes[c].kind == w2.changes[c].kind)


def test_oracle_bounds_failures_and_no_communication_is_worse():
    f = lambda p: sum(simulate(SMALL, p, s)["coord_failures"] for s in range(25))
    assert f(Oracle()) < f(Independent())


def test_no_staleness_means_no_coordination_failures():
    calm = Scenario(n_tasks=15, harm_ref=(0,) * 6, harm_unref=(0,) * 6)
    assert all(simulate(calm, Independent(), s)["coord_failures"] == 0 for s in range(10))


def test_budget_caps_voluntary_coordination():
    tight = Scenario(n_tasks=15, change_rate=0.6, dep_density=4, coord_budget=0.01)
    assert simulate(tight, VersionCheck(), 1)["denied"] > 0


def test_vanishing_test_ids_are_not_harm():
    from sharewave.bench.history import broken_tests
    before = {"C::t[12:00:01]": True, "C::a": True, "C::b": False}
    assert broken_tests(before, {"C::t[12:00:09]": True, "C::a": True}) == set()
    assert broken_tests(before, {"C::a": False, "C::b": False}) == {"C::a"}
    assert broken_tests(before, {"<collection>": False}) == {"C::t[12:00:01]", "C::a"}
    assert broken_tests(before, {}) == {"C::t[12:00:01]", "C::a"}
