"""Review v18 (follow-up after v17, main e1291f4): the carrier requests, the print queue after a gap between the commit
and sending, the carrier's handover list. Only the in-memory Zebra and the trial carrier, no external traffic."""
import json

import pytest

from stowmesh import carriers, printing
from stowmesh.carrier_adapters import Trial
from stowmesh.core import SECONDS_AGO
from stowmesh.ddl import upgrade_dispatch_queue
from stowmesh.domain import DomainError
from tests.test_carriers import setup, _packed, _parcels, _req  # noqa: F401
from tests.test_printing import zebra, _order, _job  # noqa: F401


def test_no_partial_tracking(world, setup):
    """H2: one parcel without a number fails the whole request and writes no number at all."""
    class Broken(Trial):
        def create(self, data):
            result = super().create(data)
            result[-1]["tracking_no"] = ""
            return result
    world.db.carrier_adapters = {"test": Broken}
    _, res, ids = _packed(world, country="HU", parcels=2)
    assert _req(world, res["carrier_request_id"]).status == "failed"
    assert [p.tracking_no for p in _parcels(world, ids).values()] == [None, None]


def test_retry_preserves_replacement(world, setup):
    """H1: a number set by hand withdraws the failed request; the scheduler does not overwrite the shipped parcel."""
    class Offline(Trial):
        def create(self, data):
            raise carriers.CarrierError("offline")
    world.db.carrier_adapters = {"test": Offline}
    oid, res, ids = _packed(world, country="HU")
    assert _req(world, res["carrier_request_id"]).status == "failed"
    world.do("set_parcel_tracking", world.clerk_ctx, parcel_id=ids[0],
             tracking_no="R004127", carrier_code="ROZVOZ")
    assert world.do("ship_order", world.clerk_ctx, order_id=oid)["status"] == "shipped"
    world.db.carrier_adapters = None
    carriers.retry_failed(world.db)
    p = _parcels(world, ids)[ids[0]]
    assert (p.carrier_code, p.tracking_no) == ("ROZVOZ", "R004127")


def test_carrier_after_commit_gap(world, setup, monkeypatch):
    """H3: a request saved with the step but never sent is picked up by the scheduler."""
    with monkeypatch.context() as m:
        m.setattr(world.db, "defer_carriers", True, raising=False)
        _, res, _ = _packed(world, country="HU")
    rid = res["carrier_request_id"]
    assert _req(world, rid).status == "queued"
    carriers.retry_failed(world.db)
    assert _req(world, rid).status == "done"


def test_print_after_commit_gap(world, zebra, monkeypatch):
    """H3: a print job saved with the step but never sent is picked up by the scheduler."""
    world.set("release_labels", "1")
    oid = _order(world)
    with monkeypatch.context() as m:
        m.setattr(world.db, "defer_prints", True, raising=False)
        world.do("release", world.clerk_ctx, order_id=oid)
    with world.db.connect() as c:
        jid = c.scalar("SELECT id FROM stowmesh.print_job WHERE outbound_order_id=%(o)s", {"o": oid})
    assert _job(world, jid).status == "queued"
    printing.retry_failed(world.db)
    assert _job(world, jid).status == "sent"


def test_failed_manifest_not_submitted_twice(world, setup):
    """M1: a failed handover list repeated by hand is the same list; the scheduler does not send a second one."""
    class Down(Trial):
        def close_day(self, parcels):
            raise carriers.CarrierError("offline")
    oid, _, ids = _packed(world, country="HU")
    assert world.do("ship_order", world.clerk_ctx, order_id=oid)["status"] == "shipped"
    world.db.carrier_adapters = {"test": Down}

    def close():
        return world.do("close_carrier_day", world.clerk_ctx,
                        warehouse_id=world.wh, carrier_code="DPD")["request_id"]
    first = close()
    assert _req(world, first).status == "failed"
    world.db.carrier_adapters = None
    try:
        second = close()
    except DomainError:
        second = first
    carriers.retry_failed(world.db)
    for rid in {first, second}:
        assert ids[0] in json.loads(_req(world, rid).parcels)
    assert sum(_req(world, rid).status == "done" for rid in {first, second}) == 1


# ------------------------------------------------------------------ beyond the attached tests

def _ago(world, table, row_id, seconds):
    """A row taken for sending `seconds` ago (a process that stopped during the call)."""
    with world.db.begin() as c:
        c.execute(f"UPDATE stowmesh.{table} SET status = 'sending', claimed_by = 'gone:1:x', "
                  f"claimed_at = {SECONDS_AGO[c.dialect]} WHERE id = %(i)s", {"i": row_id, "age": seconds})


def test_late_answer_after_manual_number_is_kept_for_reconciliation(world, setup):
    """H1: the number is set by hand while the call is running; the late answer overwrites nothing and stays in
    result."""
    ids = []

    class Slow(Trial):
        def create(self, data):
            world.do("set_parcel_tracking", world.clerk_ctx, parcel_id=ids[0], tracking_no="R004127",
                     carrier_code="ROZVOZ")
            return super().create(data)
    world.db.carrier_adapters = {"test": Slow}
    with pytest.MonkeyPatch.context() as m:                   # the parcel id is known only after packing
        m.setattr(world.db, "defer_carriers", True, raising=False)
        oid, res, got = _packed(world, country="HU")
    ids.extend(got)
    rid = res["carrier_request_id"]
    assert carriers.retry_failed(world.db) == {rid: "failed"}
    p = _parcels(world, ids)[ids[0]]
    assert (p.carrier_code, p.tracking_no) == ("ROZVOZ", "R004127")
    r = _req(world, rid)
    assert r.tries == carriers.MAX_TRIES and "parcels changed" in r.error
    assert json.loads(r.result)[str(ids[0])].startswith("TST")              # the carrier's number to reconcile
    with world.db.connect() as c:
        assert not c.scalar("SELECT COUNT(*) FROM stowmesh.print_job WHERE outbound_order_id = %(o)s", {"o": oid})


def test_unusable_answer_is_kept_and_not_tried_again(world, setup):
    """H2: an answer that cannot be used may mean a shipment at the carrier — kept in result, no automatic retry."""
    class Twice(Trial):
        def create(self, data):
            result = super().create(data)
            return result + result[:1]
    world.db.carrier_adapters = {"test": Twice}
    _, res, ids = _packed(world, country="HU", parcels=2)
    r = _req(world, res["carrier_request_id"])
    assert (r.status, r.tries) == ("failed", carriers.MAX_TRIES) and "exactly once" in r.error
    assert len(json.loads(r.result)) == 3
    world.db.carrier_adapters = None
    assert carriers.retry_failed(world.db) == {}
    assert [p.tracking_no for p in _parcels(world, ids).values()] == [None, None]


def test_stuck_carrier_request_is_given_up_for_a_person(world, setup):
    """H3: a call left in sending has an unknown result — the scheduler gives it up instead of sending it again,
    then the office may request the labels again."""
    class Offline(Trial):
        def create(self, data):
            raise carriers.CarrierError("offline")
    world.db.carrier_adapters = {"test": Offline}
    oid, res, ids = _packed(world, country="HU")
    rid = res["carrier_request_id"]
    world.db.carrier_adapters = None
    _ago(world, "carrier_request", rid, 60)
    assert carriers.retry_failed(world.db) == {}                    # young: still being sent
    assert _req(world, rid).status == "sending"
    _ago(world, "carrier_request", rid, carriers.STALE_S + 60)
    assert carriers.retry_failed(world.db) == {}
    r = _req(world, rid)
    assert (r.status, r.tries) == ("failed", carriers.MAX_TRIES) and "unknown" in r.error
    again = world.do("request_carrier_labels", world.clerk_ctx, order_id=oid)
    assert _req(world, again["request_id"]).status == "done"
    assert _parcels(world, ids)[ids[0]].tracking_no.startswith("TST")


def test_print_that_may_have_printed_waits_for_a_person(world, zebra, monkeypatch):
    """H3: a job left in sending or cut off after the connection is not sent again by itself; a reprint sends it."""
    world.set("release_labels", "1")
    oid = _order(world)
    with monkeypatch.context() as m:
        m.setattr(world.db, "defer_prints", True, raising=False)
        world.do("release", world.clerk_ctx, order_id=oid)
    with world.db.connect() as c:
        jid = c.scalar("SELECT id FROM stowmesh.print_job WHERE outbound_order_id=%(o)s", {"o": oid})
    _ago(world, "print_job", jid, printing.STALE_S + 60)
    assert printing.retry_failed(world.db) == {}
    j = _job(world, jid)
    assert (j.status, j.tries) == ("failed", printing.MAX_TRIES) and printing.MAYBE in j.error
    assert zebra.sent == []
    world.do("reprint_job", world.clerk_ctx, job_id=jid)
    assert _job(world, jid).status == "sent" and len(zebra.sent) == 1

    def cut(address, data):
        raise printing.MaybePrinted("BrokenPipeError: [Errno 32] Broken pipe")
    world.db.print_transport = cut
    world.do("reprint_job", world.clerk_ctx, job_id=jid)
    j = _job(world, jid)
    assert (j.status, j.tries) == ("failed", printing.MAX_TRIES) and printing.MAYBE in j.error
    world.db.print_transport = zebra
    assert printing.retry_failed(world.db) == {} and len(zebra.sent) == 1


def test_handover_list_does_not_depend_on_the_time_of_shipping(world, setup):
    """M1: a parcel whose shipping committed after a list but with an earlier time still goes on the next list."""
    oid, _, ids = _packed(world, country="HU")
    world.do("ship_order", world.clerk_ctx, order_id=oid)
    first = world.do("close_carrier_day", world.clerk_ctx, warehouse_id=world.wh, carrier_code="DPD")
    oid2, _, ids2 = _packed(world, country="HU")
    world.do("ship_order", world.clerk_ctx, order_id=oid2)
    with world.db.begin() as c:
        c.execute("UPDATE stowmesh.parcel SET shipped_at = (SELECT created_at FROM stowmesh.carrier_request "
                  "WHERE id = %(r)s) WHERE id = %(p)s", {"r": first["request_id"], "p": ids2[0]})
    second = world.do("close_carrier_day", world.clerk_ctx, warehouse_id=world.wh, carrier_code="DPD")
    assert json.loads(_req(world, second["request_id"]).parcels) == ids2
    assert ids[0] in json.loads(_req(world, first["request_id"]).parcels)


def test_upgrade_dispatch_queue(world):
    assert upgrade_dispatch_queue(world.db) == []
    with world.db.begin() as c:              # a database from before AI review v19 S8 and S10 gets both columns
        c.execute("ALTER TABLE stowmesh.print_job DROP COLUMN dpi")
        c.execute("ALTER TABLE stowmesh.tag_print DROP COLUMN batch_id")
    assert upgrade_dispatch_queue(world.db) == ["print_job.dpi", "tag_print.batch_id"]
    assert upgrade_dispatch_queue(world.db) == []
