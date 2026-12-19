"""Z89: carriers — choosing the carrier by rules, the shipment created after packing (tracking numbers to the parcels,
the carrier's labels to the printer), a carrier that is down does not roll back packing, the scheduler tries again,
cancelling a shipment, a number scanned by hand checked by the pattern, the handover list, the config without secrets."""
import json
import uuid

import pytest

from stowmesh import carriers
from stowmesh.carrier_adapters import ADAPTERS, Trial
from stowmesh.ddl import upgrade_labels
from stowmesh.domain import DomainError

S = "stowmesh"


class Zebra:
    def __init__(self):
        self.sent = []

    def __call__(self, address, data):
        self.sent.append((address, data.decode("utf-8")))


@pytest.fixture
def setup(world):
    z = Zebra()
    world.db.print_transport = z
    world.do("upsert_printer", world.clerk_ctx, warehouse_id=world.wh, code="ZT230", name="Zebra", address="10.0.0.5")
    world.do("upsert_carrier", world.clerk_ctx, warehouse_id=world.wh, code="DPD", name="DPD SK", adapter="test",
             rules=[{"order.channel": "allegro"}, {"ship_to.country": ["HU", "PL"]}], priority=10)
    world.do("upsert_carrier", world.clerk_ctx, warehouse_id=world.wh, code="ROZVOZ", name="Vlastný rozvoz",
             adapter="manual", config={"tracking_pattern": "R[0-9]{6}"}, rules=[{"order.customer": "C-B2B"}],
             priority=20)
    yield z
    world.db.print_transport = None
    world.db.carrier_adapters = None


def _packed(w, channel=None, country="SK", customer="C-7", carrier=None, parcels=1):
    """An order picked into parcels, closed and packed. Returns (order id, result of pack_order, parcel ids)."""
    w.received_stock("X100", parcels, to=w.a1)
    doc = w.next_doc("OC")
    oid = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
               lines=[("1", "X100", parcels)], customer_ref=customer, channel=channel, carrier_code=carrier,
               ship_to={"name": "Kovács Kft.", "city": "Győr", "country": country})["order_id"]
    w.do("allocate", order_id=oid)
    w.do("release", order_id=oid)
    with w.db.connect() as c:
        allocs = c.all(f"SELECT id, qty FROM {S}.allocation WHERE order_id = %(o)s AND status = 'open' ORDER BY id",
                       {"o": oid})
    pids = []
    for a in allocs:
        left = int(a.qty)
        while left:
            pid = w.do("open_parcel", order_id=oid, sscc=f"77{uuid.uuid4().int % 10**16:016d}",
                       close_open=True)["parcel_id"]
            w.do("pick", **w.at(a.id), qty=1, parcel_id=pid)
            w.do("close_parcel", parcel_id=pid)
            pids.append(pid)
            left -= 1
    return oid, w.do("pack_order", w.clerk_ctx, order_id=oid), pids


def _parcels(w, pids):
    with w.db.connect() as c:
        return {r.id: r for r in c.all(f"SELECT id, tracking_no, carrier_code, sscc FROM {S}.parcel "
                                       f"WHERE id IN ({','.join(map(str, pids))})")}


def _req(w, rid):
    with w.db.connect() as c:
        return c.one(f"SELECT * FROM {S}.carrier_request WHERE id = %(r)s", {"r": rid})


def test_rule_chooses_the_carrier_and_packing_creates_the_shipment(world, setup):
    w = world
    oid, res, pids = _packed(w, channel="Allegro", parcels=2)
    rid = res["carrier_request_id"]
    r = _req(w, rid)
    assert (r.status, r.action, r.carrier_code, r.tries) == ("done", "create", "DPD", 1)
    got = _parcels(w, pids)
    assert all(p.carrier_code == "DPD" and p.tracking_no == "TST" + p.sscc[-10:] for p in got.values())
    address, zpl = setup.sent[-1]                                   # the carrier's labels on the Zebra
    assert address == "10.0.0.5" and zpl.count("^XA") == 2 and "Kovács Kft." in zpl and "1/2" in zpl
    with w.db.connect() as c:
        job = c.one(f"SELECT * FROM {S}.print_job WHERE outbound_order_id = %(o)s AND kind = 'carrier'", {"o": oid})
    assert (job.status, job.label_count) == ("sent", 2)
    assert w.do("ship_order", w.clerk_ctx, order_id=oid)["status"] == "shipped"
    assert _parcels(w, pids)[pids[0]].tracking_no.startswith("TST")     # shipping keeps the carrier's numbers


def test_no_rule_no_carrier_and_the_erp_carrier_wins(world, setup):
    w = world
    _, res, pids = _packed(w, channel="web")
    assert "carrier_request_id" not in res and _parcels(w, pids)[pids[0]].carrier_code is None
    _, res, pids = _packed(w, country="PL", carrier="rozvoz")      # the ERP's carrier before the rules
    assert "carrier_request_id" not in res                          # manual: no shipment, only the carrier
    assert _parcels(w, pids)[pids[0]].carrier_code == "ROZVOZ"


def test_carrier_down_does_not_roll_back_packing_and_is_tried_again(world, setup):
    w = world
    w.db.carrier_adapters = {**ADAPTERS, "test": type("Down", (Trial,), {"create": lambda self, s: (_ for _ in ()).throw(
        carriers.CarrierError("DPD: 503 Service Unavailable"))})}
    oid, res, pids = _packed(w, country="HU")
    assert res["status"] == "confirmed"
    r = _req(w, res["carrier_request_id"])
    assert r.status == "failed" and "503" in r.error and _parcels(w, pids)[pids[0]].tracking_no is None
    w.db.carrier_adapters = None
    assert carriers.retry_failed(w.db) == {r.id: "done"}             # the scheduler
    assert _parcels(w, pids)[pids[0]].tracking_no.startswith("TST") and _req(w, r.id).tries == 2


def test_cancel_and_request_again_with_another_carrier(world, setup):
    w = world
    w.do("upsert_carrier", w.clerk_ctx, warehouse_id=w.wh, code="GLS", name="GLS", adapter="test", priority=30)
    oid, res, pids = _packed(w, channel="allegro")
    with pytest.raises(DomainError) as e:                           # numbers already there
        w.do("request_carrier_labels", w.clerk_ctx, order_id=oid, carrier_code="GLS")
    assert e.value.code == "bad_state"
    out = w.do("cancel_carrier_shipment", w.clerk_ctx, order_id=oid)
    assert len(out["request_ids"]) == 1 and _req(w, out["request_ids"][0]).status == "done"
    assert _parcels(w, pids)[pids[0]].tracking_no is None
    again = w.do("request_carrier_labels", w.clerk_ctx, order_id=oid, carrier_code="gls")
    assert again["carrier"] == "GLS" and _req(w, again["request_id"]).status == "done"
    assert _parcels(w, pids)[pids[0]].carrier_code == "GLS"
    with pytest.raises(DomainError) as e:
        w.do("request_carrier_labels", w.clerk_ctx, order_id=oid, carrier_code="ROZVOZ")
    assert e.value.code == "bad_carrier"


def test_tracking_scanned_by_hand_is_checked_by_the_pattern(world, setup):
    w = world
    oid, res, pids = _packed(w, customer="C-B2B")
    with pytest.raises(DomainError) as e:
        w.do("set_parcel_tracking", w.clerk_ctx, parcel_id=pids[0], tracking_no="0123456789")
    assert e.value.code == "bad_tracking"
    out = w.do("set_parcel_tracking", w.clerk_ctx, parcel_id=pids[0], tracking_no=" R004127 ")
    assert out == {"parcel_id": pids[0], "tracking_no": "R004127", "carrier": "ROZVOZ"}
    w.do("ship_order", w.clerk_ctx, order_id=oid)
    day = w.do("close_carrier_day", w.clerk_ctx, warehouse_id=w.wh, carrier_code="ROZVOZ")
    assert day["parcels"] >= 1 and json.loads(_req(w, day["request_id"]).result)["doc_no"] is None
    with pytest.raises(DomainError):                                # nothing new since the last list
        w.do("close_carrier_day", w.clerk_ctx, warehouse_id=w.wh, carrier_code="ROZVOZ")


def test_config_without_secrets_and_known_rule_fields(world, setup):
    w = world
    for kw, text in ((dict(config={"api_key": "abc"}), "secret"), (dict(config={"colour": "red"}), "unknown key"),
                     (dict(rules=[{"parcel.sscc": "1"}]), "Unknown fields"), (dict(adapter="ups"), "connection"),
                     (dict(config={"tracking_pattern": "("}), "tracking_pattern")):
        with pytest.raises(DomainError) as e:
            w.do("upsert_carrier", w.clerk_ctx, warehouse_id=w.wh, code="BAD", **{"adapter": "manual", **kw})
        assert e.value.code == "bad_payload" and text in str(e.value), (kw, str(e.value))
    ok = w.do("upsert_carrier", w.clerk_ctx, warehouse_id=w.wh, code="BAD", adapter="test",
              config={"api_key_env": "STOWMESH_TEST_KEY"})
    assert ok["labels"] is True
    with pytest.raises(DomainError) as e:
        w.do("upsert_carrier", w.ctx, warehouse_id=w.wh, code="X", adapter="manual")
    assert e.value.code == "forbidden"


def test_upgrade_adds_carriers(world):
    """An existing database without carriers gets the tables and parcel.carrier_code; a rerun changes nothing."""
    with world.db.begin() as c:
        c.execute(f"DROP TABLE {S}.carrier_request")
        c.execute(f"DROP TABLE {S}.carrier")
        c.execute(f"ALTER TABLE {S}.parcel DROP COLUMN carrier_code")
    assert upgrade_labels(world.db) == ["carrier", "carrier_request", "parcel.carrier_code"]
    assert upgrade_labels(world.db) == []
    with world.db.connect() as c:
        assert c.scalar(f"SELECT COUNT(*) FROM {S}.carrier") == 0
