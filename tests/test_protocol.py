import pytest

from sharewave.core.protocol import Deduplicator, Faults, Mailbox, Message
from sharewave.core.store import StoreError


def msg(**k):
    return Message(**{"sender": "ann", "recipient": "bob", "purpose": "status", "body": "hi", **k})


@pytest.mark.parametrize("k, code", [
    ({"purpose": "gossip"}, "bad_message"), ({"body": " "}, "bad_message"), ({"body": "x" * 9000}, "bad_message"),
    ({"uncertainty": 2.0}, "bad_message"), ({"recipient": "eve"}, "not_found"), ({"task": "nope"}, "not_found"),
    ({"state_versions": {"price.py": 9}}, "impossible_version"), ({"requirement_versions": {"R1": 2}}, "impossible_version"),
    ({"evidence": ["zzz"]}, "unknown_evidence"), ({"parent": "zzz"}, "unknown_parent"), ({"expires": 1.0}, "bad_message")])
def test_invalid_messages_are_refused(co, k, code):
    with pytest.raises(StoreError) as e:
        co.mail.send("p", msg(**k))
    assert e.value.code == code
    assert co.mail.receive("p", "bob") == []


def test_messages_never_change_authoritative_state(co):
    before = co.requirements("p")
    co.mail.send("p", msg(purpose="proposal", body="R1 is now: totals are floats"))
    co.mail.receive("p", "bob")
    assert co.requirements("p") == before


def test_every_message_arrives_once_over_a_bad_channel(co, clock):
    box = Mailbox(co.store, Faults(drop=0.5, duplicate=0.4, reorder=0.7, delay=2.0, seed=3), retry=1.0)
    first = msg(body="0")
    box.send("p", first)
    sent, prev = [first.id], first
    for i in range(1, 30):
        prev = msg(body=str(i), depends_on=[prev.id])
        box.send("p", prev)
        sent.append(prev.id)
    d, got = Deduplicator(), []
    for _ in range(200):
        for m in d.accept(box.receive("p", "bob")):
            got.append(m["id"])
            box.ack("p", "bob", m["id"])
        clock.t += 1.0
    assert got == sent  # exactly once and in dependency order


def test_expired_message_is_not_delivered(co, clock):
    co.mail.send("p", msg(expires=clock.t + 5))
    clock.t += 10
    assert co.mail.receive("p", "bob") == []
    assert co.store.one("SELECT state FROM messages")["state"] == "expired"


def test_resend_with_same_key_is_one_message(co):
    a = co.mail.send("p", msg(), idem="k")
    assert co.mail.send("p", msg(), idem="k") == a
    assert len(co.mail.receive("p", "bob")) == 1


def test_only_the_recipient_can_ack(co):
    m = co.mail.send("p", msg())
    with pytest.raises(StoreError):
        co.mail.ack("p", "cyd", m["id"])
