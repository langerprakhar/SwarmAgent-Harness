import multiprocessing as mp
import os
import signal
import sqlite3
import time

import pytest

from sharewave.core.store import AGENT, HUMAN, VERIFIER, Store, StoreError


@pytest.fixture
def st(tmp_path):
    s = Store(tmp_path / "s.db")
    s.append("p", "project.created", "human", HUMAN, {"name": "P"})
    return s


def test_agents_cannot_write_requirements_approvals_or_outcomes(st):
    for typ, body in [("requirement.set", {"key": "R", "rev": 1, "text": "x"}),
                      ("approval.granted", {"action": "promote", "target": "main"}),
                      ("outcome.established", {"task": "t", "passed": True, "evidence": {}})]:
        with pytest.raises(StoreError) as e:
            st.append("p", typ, "ann", AGENT, body)
        assert e.value.code == "not_authorized"
    assert len(st.events("p")) == 1


def test_event_log_is_immutable(st):
    for sql in ("DELETE FROM events", "UPDATE events SET actor='x'"):
        with pytest.raises(sqlite3.IntegrityError):
            st.conn().execute(sql)


def test_failed_projection_rolls_back_the_event(st):
    st.append("p", "requirement.set", "h", HUMAN, {"key": "R", "rev": 1, "text": "x"})
    with pytest.raises(sqlite3.IntegrityError):
        st.append("p", "requirement.set", "h", HUMAN, {"key": "R", "rev": 1, "text": "y"})
    assert len(st.events("p")) == 2


def test_idempotency_key(st):
    n = []
    go = lambda: (n.append(1), {"n": len(n)})[1]
    assert st.once("p", "k", ["a"], go) == st.once("p", "k", ["a"], go) == {"n": 1}
    with pytest.raises(StoreError) as e:
        st.once("p", "k", ["b"], go)
    assert e.value.code == "idempotency_conflict"


def test_three_times_are_kept_apart(st):
    e = st.append("p", "observation.recorded", "ann", AGENT, {"text": "x"}, event_time=5.0, observed_version=3)
    row = st.events("p", e["seq"] - 1)[0]
    assert row["event_time"] == 5.0 and row["recorded_at"] > 5.0 and row["observed_version"] == 3


def _writer(path, go):
    s = Store(path)
    go.set()
    i = 0
    while True:
        i += 1
        s.append("p", "requirement.set", "h", HUMAN, {"key": "R", "rev": i, "text": "x" * 200})


def test_killed_writer_leaves_log_and_projection_equal(st):
    ctx = mp.get_context("spawn")
    go = ctx.Event()
    p = ctx.Process(target=_writer, args=(st.path, go))
    p.start()
    assert go.wait(30)
    time.sleep(0.5)
    os.kill(p.pid, signal.SIGKILL)
    p.join()
    s = Store(st.path)
    logged = s.one("SELECT COUNT(*) n FROM events WHERE type='requirement.set'")["n"]
    assert logged > 0 and logged == s.one("SELECT COUNT(*) n FROM requirements")["n"]
    before = s.snapshot()
    s.rebuild()
    assert s.snapshot() == before


def test_verifier_only_outcome(st):
    st.append("p", "task.added", "h", HUMAN, {"id": "t", "title": "T", "spec": {}})
    st.append("p", "outcome.established", "gate", VERIFIER, {"task": "t", "passed": True, "evidence": {}})
    assert st.one("SELECT state FROM tasks WHERE id='t'")["state"] == "done"
