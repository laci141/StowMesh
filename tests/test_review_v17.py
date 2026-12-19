"""Findings of review v17 (19. 12. 2026, main 3c8c248; docs/decisions.md) —
regression tests. Every dialect of the world fixture.

V1: an item message checked the newest applied version before the write; an older version that ran in between
    overwrote the item written by a newer one and ended as applied.
"""
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from stowmesh import inbox
from stowmesh.api.erp import InboxMessage
from stowmesh.api.ui_events import purge
from stowmesh.core import DomainError
from stowmesh.ddl import upgrade_erp_versions
from stowmesh.domain import _insert
from tests.test_inbox import erp, outbox  # noqa: F401
from tools import apk_identity

S = "stowmesh"


def _item_name(w, sku):
    with w.db.connect() as c:
        return c.scalar(f"SELECT name FROM {S}.item WHERE sku = %(s)s", {"s": sku})


def _newer_inside_older(monkeypatch, erp, doc, newer):  # noqa: F811
    """Runs the item message `newer` between the version check of version 1 and its write."""
    original = inbox.HANDLERS["item"]

    def after_version_check(db, ctx, m, payload):
        if m.erp_version == 1 and m.erp_doc_id == doc:
            assert erp("item", "upsert", doc, *newer)["status"] == "applied"
        return original(db, ctx, m, payload)

    monkeypatch.setitem(inbox.HANDLERS, "item", after_version_check)


def test_V1_item_latest_wins_on_create(world, erp, monkeypatch):  # noqa: F811
    """Neither version has created the item yet: version 2 creates it inside version 1, version 1 ends superseded."""
    _newer_inside_older(monkeypatch, erp, "V17A", (2, {"sku": "V17A", "name": "new", "barcodes": ["8580017000021"]}))
    old = erp("item", "upsert", "V17A", 1, {"sku": "V17A", "name": "old", "barcodes": ["8580017000014"]})
    assert old["status"] == "superseded", old
    assert _item_name(world, "V17A") == "new"
    with world.db.connect() as c:
        codes = c.column(f"SELECT b.barcode FROM {S}.item_barcode b JOIN {S}.item i ON i.id = b.item_id "
                         "WHERE i.sku = 'V17A'")
        assert codes == ["8580017000021"]
        assert c.scalar(f"SELECT erp_version FROM {S}.erp_item_ref WHERE erp_code = 'V17A'") == 2


def test_V1_item_latest_wins_on_update(world, erp, monkeypatch):  # noqa: F811
    """The item exists (version 1 applied earlier under another code is not involved): version 3 runs inside version 2
    of the same code — version 2 must not overwrite it; a repeated version 3 stays applied."""
    assert erp("item", "upsert", "V17B", 1, {"sku": "V17B", "name": "first"})["status"] == "applied"
    original = inbox.HANDLERS["item"]

    def after_version_check(db, ctx, m, payload):
        if m.erp_version == 2 and m.erp_doc_id == "V17B":
            assert erp("item", "upsert", "V17B", 3, {"sku": "V17B", "name": "third", "is_active": False})["status"] \
                == "applied"
        return original(db, ctx, m, payload)

    monkeypatch.setitem(inbox.HANDLERS, "item", after_version_check)
    second = erp("item", "upsert", "V17B", 2, {"sku": "V17B", "name": "second"})
    assert second["status"] == "superseded" and second["result"]["current_version"] == 3, second
    assert _item_name(world, "V17B") == "third"
    with world.db.connect() as c:
        assert not c.scalar(f"SELECT is_active FROM {S}.item WHERE sku = 'V17B'")
    again = erp("item", "upsert", "V17B", 3, {"sku": "V17B", "name": "third", "is_active": False})
    assert again["status"] == "applied" and again.get("replayed"), again


def _acks(w, order_id):
    return [(p["erp_version"], [ln["erp_line_id"] for ln in p["lines"]])
            for kind, p in outbox(w, "outbound_order", order_id) if kind == "order.ack"]


def test_V2_order_ack_snapshot(world, erp, monkeypatch):  # noqa: F811
    """Version 2 is applied between the step of version 1 and the result of its message: order.ack of version 1 has
    only its own line 1 and goes out before version 2."""
    original = inbox._finish
    base = {"warehouse_code": "W1", "erp_doc_no": "V17-ACK"}

    def before_result(db, m, status, result, ack=None):
        if m.erp_doc_id == "V17-ACK" and m.erp_version == 1 and ack:
            newer = erp("outbound_order", "upsert", "V17-ACK", 2,
                        dict(base, lines=[["1", "X100", "3"], ["2", "Y200", "4"]]))
            assert newer["status"] == "applied", newer
        return original(db, m, status, result, ack)

    monkeypatch.setattr(inbox, "_finish", before_result)
    old = erp("outbound_order", "upsert", "V17-ACK", 1, dict(base, lines=[["1", "X100", "2"]]))
    assert old["status"] == "applied", old
    assert [ln["erp_line_id"] for ln in old["result"]["lines"]] == ["1"]
    assert _acks(world, old["result"]["order_id"]) == [(1, ["1"]), (2, ["1", "2"])]


def test_V2_crash_before_the_result(world, erp, monkeypatch):  # noqa: F811
    """The process dies after the step of version 1 (order.ack already in the outbox) and before its result; version 2
    comes meanwhile. The repeat of version 1 answers with the stored lines of its own version, is applied (not
    superseded by version 2) and sends no second order.ack."""
    original = inbox._finish
    base = {"warehouse_code": "W1", "erp_doc_no": "V17-CRASH"}

    def crash(db, m, status, result, ack=None):
        if m.erp_doc_id == "V17-CRASH" and m.erp_version == 1:
            raise RuntimeError("process killed")
        return original(db, m, status, result, ack)

    monkeypatch.setattr(inbox, "_finish", crash)
    v1 = dict(base, lines=[["1", "X100", "2"]])
    try:
        erp("outbound_order", "upsert", "V17-CRASH", 1, v1)
    except RuntimeError:
        pass
    monkeypatch.setattr(inbox, "_finish", original)
    assert erp("outbound_order", "upsert", "V17-CRASH", 2,
               dict(base, lines=[["1", "X100", "3"], ["2", "Y200", "4"]]))["status"] == "applied"
    again = erp("outbound_order", "upsert", "V17-CRASH", 1, v1)
    assert again["status"] == "applied", again
    assert [ln["erp_line_id"] for ln in again["result"]["lines"]] == ["1"]
    assert _acks(world, again["result"]["order_id"]) == [(1, ["1"]), (2, ["1", "2"])]


@pytest.mark.parametrize("bad_id", [True, False, 1.9, 0, -1, "1x", "١"])
def test_V3_bad_warehouse_id(erp, bad_id):  # noqa: F811
    """true, 1.9 and other non-ids were turned into warehouse 1 by int()."""
    doc = f"V17-WH-{bad_id!r}"
    r = erp("inbound_order", "upsert", doc, 1,
            {"warehouse_id": bad_id, "erp_doc_no": doc, "lines": [["1", "X100", "1"]]})
    assert r["status"] == "rejected" and r["result"]["error"] == "bad_payload", r


def test_V3_warehouse_id_forms(world, erp):  # noqa: F811
    """A whole number, a whole float and a text of digits are the id; id and code of two warehouses are refused."""
    for n, wid in enumerate([world.wh, float(world.wh), str(world.wh)]):
        doc = f"V17-WHOK-{n}"
        r = erp("inbound_order", "upsert", doc, 1, {"warehouse_id": wid, "warehouse_code": "W1", "erp_doc_no": doc,
                                                   "lines": [["1", "X100", "1"]]})
        assert r["status"] == "applied", r
    r = erp("inbound_order", "upsert", "V17-WHMIX", 1, {"warehouse_id": world.wh + 1000, "warehouse_code": "W1",
                                                       "erp_doc_no": "V17-WHMIX", "lines": [["1", "X100", "1"]]})
    assert r["status"] == "rejected" and r["result"]["error"] == "bad_payload", r


def test_V3_version_true_is_refused(world, erp):  # noqa: F811
    with pytest.raises(DomainError) as e:
        erp("item", "upsert", "V17-VER", True, {"sku": "V17-VER", "name": "x"})
    assert e.value.code == "bad_kind"
    with pytest.raises(ValidationError):
        InboxMessage(doc_kind="item", action="upsert", erp_doc_id="V17-VER", erp_version=True)


def _lot_with_date(w, code, best_before):
    from tests.test_review_v6 import _item
    item = _item(w, code)
    w.received_stock(code, 2, to=w.a1)
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.lot SET best_before = %(d)s WHERE item_id = %(i)s", {"d": best_before, "i": item})
    return item


@pytest.mark.parametrize("zone", ["Pacific/Kiritimati", "Etc/GMT+12"])
def test_V4_expiry_uses_warehouse_calendar(world, zone):
    """UTC+14 and UTC-12: a lot whose best-before day is yesterday of the warehouse is not offered, a lot of today is —
    whatever the date of the database (UTC). With the database calendar one of the two zones failed at any hour."""
    from datetime import timedelta
    from zoneinfo import ZoneInfo
    from stowmesh.core import NOW
    from stowmesh.outbound import _candidates
    w = world
    with w.db.begin() as c:
        old_zone = c.scalar(f"SELECT time_zone FROM {S}.warehouse WHERE id = %(w)s", {"w": w.wh})
        c.execute(f"UPDATE {S}.warehouse SET time_zone = %(z)s WHERE id = %(w)s", {"z": zone, "w": w.wh})
        now = c.scalar(f"SELECT {NOW[c.dialect]}")
    try:
        if now.tzinfo is None:
            from datetime import timezone
            now = now.replace(tzinfo=timezone.utc)
        local = now.astimezone(ZoneInfo(zone)).date()
        tag = zone.split("/")[1][:4].upper().replace("+", "P")
        expired = _lot_with_date(w, f"V17E-{tag}", local - timedelta(days=1))
        fresh = _lot_with_date(w, f"V17F-{tag}", local)
        with w.db.connect() as c:
            got = _candidates(c, w.wh, [expired, fresh])
        assert expired not in got and fresh in got, (zone, local, got)
    finally:
        with w.db.begin() as c:
            c.execute(f"UPDATE {S}.warehouse SET time_zone = %(z)s WHERE id = %(w)s", {"z": old_zone, "w": w.wh})


@pytest.mark.parametrize("zone", ["Pacific/Kiritimati", "Etc/GMT+12"])
def test_V4_pick_uses_warehouse_calendar(world, zone):
    """The last check at the pick step too (expired_lot on the allocated place, _usable_rows on another scanned place):
    a lot of yesterday of the warehouse is not issued, a lot of today is. UTC+14 and UTC-12 — at any hour one of the
    zones differs from the database (UTC) day, so the database calendar fails one of them."""
    from datetime import timedelta, timezone
    from zoneinfo import ZoneInfo
    from stowmesh.core import NOW
    from tests.test_fefo import _allocs, _item, _order, _receive
    w = world

    def lot_date(lot, d):
        with w.db.begin() as c:
            c.execute(f"UPDATE {S}.lot SET best_before = %(d)s WHERE id = %(l)s", {"d": d, "l": lot})

    def ready(code, qty):
        oid = _order(w, code, qty)
        w.do("allocate", order_id=oid)
        w.do("release", order_id=oid)
        return oid, w.do("open_parcel", order_id=oid, sscc=f"{910000000000000000 + oid:018d}")["parcel_id"]

    with w.db.begin() as c:
        old_zone = c.scalar(f"SELECT time_zone FROM {S}.warehouse WHERE id = %(w)s", {"w": w.wh})
        c.execute(f"UPDATE {S}.warehouse SET time_zone = %(z)s WHERE id = %(w)s", {"z": zone, "w": w.wh})
        now = c.scalar(f"SELECT {NOW[c.dialect]}")
    try:
        local = (now if now.tzinfo else now.replace(tzinfo=timezone.utc)).astimezone(ZoneInfo(zone)).date()
        yesterday = local - timedelta(days=1)

        # 1) the allocated place: its lot became yesterday's -> refused and replanned, nothing issued
        code, item = _item(w)
        first, second = _receive(w, code, [(4, local + timedelta(days=3), w.a1), (4, local + timedelta(days=20), w.a2)])
        oid, parcel = ready(code, 2)
        a, = _allocs(w, oid)
        assert a.lot_id == first
        lot_date(first, yesterday)
        res = w.do("pick", task_id=w.task(a.id), qty=2, parcel_id=parcel, location_id=w.a1)
        assert res["status"] == "pending_replan" and res["code"] == "expired", (zone, local, res)
        assert w.stock(w.a1, item) == (4, 2)

        # 2) the allocated place: its lot is today's -> issued
        code, item = _item(w)
        lot, = _receive(w, code, [(4, local + timedelta(days=3), w.a1)])
        oid, parcel = ready(code, 2)
        a, = _allocs(w, oid)
        lot_date(lot, local)
        out = w.do("pick", task_id=w.task(a.id), qty=2, parcel_id=parcel, location_id=w.a1)
        assert out["order_status"] == "picked", (zone, local, out)
        assert w.stock(w.a1, item) == (2, 0)

        # 3) another scanned place (_usable_rows): yesterday's lot there is not taken, today's is
        code, item = _item(w)
        own, other = _receive(w, code, [(4, local + timedelta(days=3), w.a1), (4, local + timedelta(days=30), w.a3)])
        oid, parcel = ready(code, 2)
        a, = _allocs(w, oid)
        assert a.lot_id == own
        lot_date(other, yesterday)
        with pytest.raises(DomainError) as e:
            w.do("pick", task_id=w.task(a.id), qty=2, parcel_id=parcel, location_id=w.a3)
        assert e.value.code == "insufficient_stock", (zone, local, e.value.code)
        assert w.stock(w.a3, item) == (4, 0)
        lot_date(other, local)
        out = w.do("pick", task_id=w.task(a.id), qty=2, parcel_id=parcel, location_id=w.a3)
        assert out["order_status"] == "picked", (zone, local, out)
        assert w.stock(w.a3, item)[0] == 2 and w.stock(w.a1, item) == (4, 0)
    finally:
        with w.db.begin() as c:
            c.execute(f"UPDATE {S}.warehouse SET time_zone = %(z)s WHERE id = %(w)s", {"z": old_zone, "w": w.wh})


def test_upgrade_erp_versions(world):
    assert upgrade_erp_versions(world.db) == []


# S1 — a late ack of a message the office (or the ERP by settle) closed meanwhile was in none of the lists
@pytest.mark.parametrize("how", ["resolve", "settle"])
def test_S1_late_ack_has_exactly_one_result(world, how):
    from stowmesh import outbox as ob
    from tests.test_outbox import put
    w = world
    with w.db.begin() as c:
        owner = c.scalar(f"SELECT owner_id FROM {S}.erp_system WHERE id = %(e)s", {"e": w.erp})
        sysid = _insert(c, "erp_system", dict(code=f"V17S1{how[:3]}", adapter="test", owner_id=owner))
    mid, = put(w, sysid, ("pick.confirmed", 17))
    msg, = ob.fetch(w.db, sysid)["messages"]
    ob.nack(w.db, sysid, mid, "manual", lease_token=msg["lease_token"], retry=False)
    if how == "resolve":
        ob.resolve(w.db, mid, "posted manually", user_id=w.clerk_ctx.user_id)
    else:
        ob.settle(w.db, sysid, mid, "settled in the ERP", user_id=w.clerk_ctx.user_id)
    res = ob.ack(w.db, sysid, [{"id": mid, "lease_token": msg["lease_token"]}, {"id": 999999, "lease_token": "x"}])
    assert res["resolved"] == [mid], res
    assert sorted(i for ids in res.values() for i in ids) == sorted([mid, 999999]), res


# S2 — number formatting ran over the whole text and turned the location code 01.020 into 01.02 / 01,02
@pytest.mark.parametrize("lang", ["en", "sk"])
def test_S2_identifiers_verbatim(lang):
    from decimal import Decimal
    from stowmesh.i18n import Msg, from_json, to_json, tr
    loc = Msg("Tag {code} is on an inactive location", code="01.020")
    assert "01.020" in tr(loc, lang) and "01.020" in tr(from_json(to_json(loc)), lang)
    sku = Msg("Item {sku} is not in the order", sku="10.500")
    assert "10.500" in tr(sku, lang)
    qty = Msg("Stock {id} does not have {qty} free", id=5, qty=Decimal("2.500"))
    want = "2.5" if lang == "en" else "2,5"
    assert want in tr(qty, lang) and want in tr(from_json(to_json(qty)), lang)


SIGNED = """Verifies
Verified using v2 scheme (APK Signature Scheme v2): true
Number of signers: 1
Signer #1 certificate DN: CN=Stowmesh
Signer #1 certificate SHA-256 digest: 2A6DAC6D48CD2B4941EAD081710C983079DBE5FB9AA8804E078C2FBA5B1101B1
"""
GOOD = "2a6dac6d48cd2b4941ead081710c983079dbe5fb9aa8804e078c2fba5b1101b1"


def test_B1_signer_and_identity_of_the_apk():
    assert apk_identity.parse_signer(SIGNED) == GOOD
    assert apk_identity.parse_signer(SIGNED.replace("Verifies", "DOES NOT VERIFY")) is None
    assert apk_identity.parse_signer(SIGNED + "Signer #2 certificate SHA-256 digest: " + "0" * 64) is None
    assert apk_identity.parse_badging("package: name='org.stowmesh.scanner' versionCode='37' versionName='0.2.0' "
                                      "platformBuildVersionName='15'") == ("org.stowmesh.scanner", 37, "0.2.0")
    ok = {"signer_sha256": GOOD, "package": "org.stowmesh.scanner", "version_code": 37, "version_name": "0.2.0"}
    assert apk_identity.problems(ok, GOOD, "0.2.0+37") == []
    debug = {**ok, "signer_sha256": "f" * 64}
    assert "debug or foreign key" in apk_identity.problems(debug, GOOD, "0.2.0+37")[0]
    assert apk_identity.problems(ok, None, "0.2.0+37")[0].startswith("no approved signer")
    assert "pubspec.yaml says 0.2.0+38" in apk_identity.problems(ok, GOOD, "0.2.0+38")[0]
    assert apk_identity.problems({**ok, "package": "com.other"}, GOOD)


def test_B3_purge_deletes_only_the_old_record(world):
    now = datetime.now(timezone.utc)
    with world.db.begin() as c:
        for seq, age in ((0, 31), (1, 29), (2, 1)):
            _insert(c, "ui_event", dict(device_id=world.device, run_id="b3b3b3b3", seq=seq, clock_skew_ms=0,
                                        kind="tap", occurred_at=now - timedelta(days=age), payload="{}"),
                    returning=False)
    assert purge(world.db, 30) == 1
    with world.db.connect() as c:
        assert c.column(f"SELECT seq FROM {S}.ui_event WHERE run_id = 'b3b3b3b3' ORDER BY seq") == [1, 2]
    assert purge(world.db, 2) == 1
    assert purge(world.db, 2) == 0
