"""Outbox for ERP (stowmesh/outbox.py): lease, order within a document, ack/nack/dead/requeue, two adapters racing."""
import itertools
import threading

import pytest

from stowmesh import outbox
from stowmesh.core import DomainError, emit
from stowmesh.domain import _insert

S = "stowmesh"
_n = itertools.count(1)


@pytest.fixture
def erp(world):
    """A separate ERP system for each test — tests do not affect each other."""
    with world.db.begin() as c:
        owner = c.scalar(f"SELECT owner_id FROM {S}.erp_system WHERE id = %(e)s", {"e": world.erp})
        return _insert(c, "erp_system", dict(code=f"OB{next(_n)}", adapter="test", owner_id=owner))


def put(w, erp, *msgs):
    """msgs: (type, aggregate) — emit assigns seq; returns ids in order."""
    with w.db.begin() as c:
        for mtype, agg in msgs:
            emit(c, erp, mtype, "outbound_order", agg, {"agg": agg})
        return c.column(f"SELECT id FROM {S}.outbox_message WHERE erp_system_id = %(e)s ORDER BY id", {"e": erp})


def ids(r):
    return [m["id"] for m in r["messages"]]


def tok(r):
    """message id → lease_token from fetch."""
    return {m["id"]: m["lease_token"] for m in r["messages"]}


def test_order_within_document_and_ack(world, erp):
    w = world
    a1, a2, b1, c1 = put(w, erp, ("pick.confirmed", 1), ("shipment.confirmed", 1), ("pick.confirmed", 2),
                         ("pick.confirmed", 3))
    r = outbox.fetch(w.db, erp)
    assert ids(r) == [a1, b1, c1]                                      # a2 waits for a1
    m0 = r["messages"][0]
    assert m0["payload"] == {"agg": 1} and m0["attempts"] == 1
    assert m0["schema_version"] == outbox.SCHEMA_VERSION
    # review v20 B4: never the id alone - after a restore from a backup the ids come again for other messages
    assert m0["idempotency_key"] != str(a1) and len({m["idempotency_key"] for m in r["messages"]}) == 3
    assert ids(outbox.fetch(w.db, erp)) == []                          # leased
    res = outbox.ack(w.db, erp, [{"id": a1, "lease_token": tok(r)[a1]}, {"id": 999999, "lease_token": "x"}])
    assert (res["acked"], res["unknown"]) == ([a1], [999999])
    assert outbox.ack(w.db, erp, [{"id": a1, "lease_token": tok(r)[a1]}])["already"] == [a1]
    assert ids(outbox.fetch(w.db, erp)) == [a2]
    assert ids(outbox.fetch(w.db, erp, types=["pick.confirmed"])) == []


def test_nack_retry_reject_requeue(world, erp):
    w = world
    b1, c1 = put(w, erp, ("pick.confirmed", 2), ("pick.confirmed", 3))
    t = tok(outbox.fetch(w.db, erp))
    r = outbox.nack(w.db, erp, b1, "ERP nebeží", lease_token=t[b1])
    assert r["status"] == "pending" and r["retry_in_s"] == 30
    assert outbox.nack(w.db, erp, c1, "Neznámy doklad", lease_token=t[c1], retry=False)["status"] == "rejected"
    assert ids(outbox.fetch(w.db, erp)) == []                          # b1 waits for retry, c1 rejected
    with pytest.raises(DomainError) as e:
        outbox.nack(w.db, erp, c1, "znova", lease_token=t[c1])
    assert e.value.code == "bad_state"
    with pytest.raises(DomainError):
        outbox.nack(w.db, erp, b1, " ", lease_token=t[b1])
    assert outbox.requeue(w.db, erp, c1)["status"] == "pending"
    assert ids(outbox.fetch(w.db, erp)) == [c1]
    with pytest.raises(DomainError) as e:
        outbox.requeue(w.db, erp, c1)
    assert e.value.code == "bad_state"


def test_settle_by_erp_with_own_retry(world, erp):
    """ERP handled a rejected message itself (own queue of unprocessed messages): the adapter closes it, frees the doc.
    Only a rejected one and only its own; neither a dead nor an unhandled one."""
    w = world
    a1, a2 = put(w, erp, ("pick.confirmed", 21), ("order.cancel.result", 21))
    t = tok(outbox.fetch(w.db, erp))
    who = w.clerk_ctx.user_id
    with pytest.raises(DomainError) as e:
        outbox.settle(w.db, erp, a1, "vybavené v ERP", user_id=who)          # still leased, not rejected
    assert e.value.code == "bad_state"
    outbox.nack(w.db, erp, a1, "ERP odmietlo", lease_token=t[a1], retry=False)
    with pytest.raises(DomainError) as e:
        outbox.settle(w.db, w.erp, a1, "cudzí systém", user_id=who)
    assert e.value.code == "not_found"
    with pytest.raises(DomainError):
        outbox.settle(w.db, erp, a1, " ", user_id=who)
    assert outbox.settle(w.db, erp, a1, "vybavené v ERP", user_id=who) == {"id": a1, "status": "resolved"}
    assert ids(outbox.fetch(w.db, erp)) == [a2]                            # the document was freed
    with pytest.raises(DomainError) as e:
        outbox.settle(w.db, erp, a1, "znova", user_id=who)
    assert e.value.code == "bad_state"


def test_lease_expiry_and_dead(world, erp):
    w = world
    (m,) = put(w, erp, ("pick.confirmed", 7))
    assert ids(outbox.fetch(w.db, erp, lease=0)) == [m]
    again = outbox.fetch(w.db, erp, lease=0)                          # unconfirmed -> comes again
    assert ids(again) == [m] and again["messages"][0]["attempts"] == 2
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.outbox_message SET attempts = %(a)s WHERE id = %(id)s",
                  {"a": outbox.MAX_ATTEMPTS, "id": m})
    r = outbox.fetch(w.db, erp)
    assert ids(r) == [] and r["dead"] == [m]
    (later,) = put(w, erp, ("shipment.confirmed", 7))[1:]
    assert ids(outbox.fetch(w.db, erp)) == []                          # a dead message blocks the next in the document
    outbox.requeue(w.db, erp, m)
    r = outbox.fetch(w.db, erp)
    assert ids(r) == [m]
    assert outbox.ack(w.db, erp, r["messages"])["acked"] == [m]
    assert ids(outbox.fetch(w.db, erp)) == [later]


def test_deferred_message_waits_without_spending_attempts(world, erp):
    """Z106: the ERP has the message but does not work at night. The adapter puts it off as many times as needed:
    it never dies, it is not handed out before its time and it still holds back the next message of the document."""
    w = world
    m, later = put(w, erp, ("order.ack", 12), ("pick.confirmed", 12))
    for _ in range(outbox.MAX_ATTEMPTS * 2):
        r = outbox.fetch(w.db, erp, lease=0)
        assert ids(r) == [m] and r["messages"][0]["attempts"] == 1
        assert outbox.defer(w.db, erp, r["messages"], 0) == {"deferred": [m], "lease_lost": []}
    old, r = r, outbox.fetch(w.db, erp)
    assert outbox.defer(w.db, erp, old["messages"], 0)["lease_lost"] == [m]           # another adapter holds it now
    assert outbox.defer(w.db, w.erp, r["messages"], 0)["lease_lost"] == [m]           # nor a foreign ERP system
    assert outbox.defer(w.db, erp, r["messages"], 600)["deferred"] == [m]
    assert ids(outbox.fetch(w.db, erp)) == []                                         # its time has not come
    assert outbox.ack(w.db, erp, r["messages"])["acked"] == [m]                       # the lease is still the adapter's
    r = outbox.fetch(w.db, erp)
    assert ids(r) == [later]
    outbox.nack(w.db, erp, later, "refused", lease_token=tok(r)[later], retry=False)
    assert outbox.defer(w.db, erp, r["messages"], 0)["lease_lost"] == [later]         # a decided message stays decided


def test_K25_lease_token(world, erp):
    """Adapter A fetches a message, its lease expires and B fetches the message. A can no longer reject or
    confirm it (lease_lost); B confirms it. The old token is invalid even after confirmation."""
    w = world
    (m,) = put(w, erp, ("pick.confirmed", 11))
    a = outbox.fetch(w.db, erp, lease=0)
    b = outbox.fetch(w.db, erp)
    assert ids(a) == ids(b) == [m] and tok(a)[m] != tok(b)[m]
    with pytest.raises(DomainError) as e:
        outbox.nack(w.db, erp, m, "ERP odmieta", lease_token=tok(a)[m], retry=False)
    assert e.value.code == "lease_lost"
    res = outbox.ack(w.db, erp, a["messages"])
    assert (res["acked"], res["lease_lost"]) == ([], [m])
    assert outbox.ack(w.db, erp, b["messages"])["acked"] == [m]
    with pytest.raises(DomainError) as e:
        outbox.nack(w.db, erp, m, "neskoro", lease_token=tok(b)[m])
    assert e.value.code == "bad_state"


def test_other_erp_is_isolated(world, erp):
    w = world
    (m,) = put(w, erp, ("pick.confirmed", 9))
    with w.db.begin() as c:
        owner = c.scalar(f"SELECT owner_id FROM {S}.erp_system WHERE id = %(e)s", {"e": erp})
        other = _insert(c, "erp_system", dict(code=f"OB{next(_n)}", adapter="test", owner_id=owner))
    assert ids(outbox.fetch(w.db, other)) == []
    t = tok(outbox.fetch(w.db, erp))[m]
    assert outbox.ack(w.db, other, [{"id": m, "lease_token": t}])["unknown"] == [m]
    with pytest.raises(DomainError) as e:
        outbox.nack(w.db, other, m, "x", lease_token=t)
    assert e.value.code == "not_found"


def test_two_adapters_never_get_the_same_message(world, erp):
    w = world
    all_ids = put(w, erp, *[("pick.confirmed", 100 + k) for k in range(40)])
    got, gate, errors = [[], []], threading.Barrier(2), []

    def adapter(k):
        gate.wait()
        try:
            while True:
                r = outbox.fetch(w.db, erp, limit=3)
                if not r["messages"]:
                    return
                got[k] += ids(r)
        except Exception as e:        # an error in the thread would otherwise only be a warning and the test would pass
            errors.append(repr(e))

    threads = [threading.Thread(target=adapter, args=(k,)) for k in (0, 1)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert not set(got[0]) & set(got[1])
    assert sorted(got[0] + got[1]) == all_ids
