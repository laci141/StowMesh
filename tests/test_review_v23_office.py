"""Review v23: the office cancels an order of an ERP and books its goods back, closes a receipt where nothing came (Z114) -
a foreign warehouse, a role without the right, two people at once, a repeated form (A11), an order handed over meanwhile
(A10); the version of the app on the page Devices (A15); the index of the messages the ERP did not take (A18)."""
import json
import re
import threading
import uuid

import pytest

from stowmesh import ddl, schema_state
from stowmesh.admin import put_user
from stowmesh.api.auth import issue_token, set_pin
from stowmesh.core import DomainError, S, insert
from stowmesh.db import MS, MY, PG
from stowmesh.invariants import check
from tests.dbs import fresh_db
from tests.test_e4 import _item
from tests.test_review_v4e import _loc
from tests.test_user_warehouse import _web, limited, two  # noqa: F401
from tests.test_warehouse_cancels import _cancels, _office, _order, _post, _receipt, _sent, _status

KEY = r'name="step" value="([0-9a-f-]{36})"'


@pytest.fixture(scope="module")
def office(limited):  # noqa: F811
    w = limited
    _cancels(w, "wms")
    with w.db.begin() as c:
        for login, role, whs in (("v23_b", "office", [w.wh2]), ("v23_admin", "admin", None), ("v23_boss", "supervisor", [w.wh])):
            put_user(c, login=login, name=login, roles=[role], warehouse_ids=whs)
    for login in ("v23_b", "v23_admin", "v23_boss"):
        set_pin(w.db, login, "975310")
    w.a_office = _office(w)
    w.as_ = {}
    for login in ("v23_b", "v23_admin", "v23_boss"):
        w.as_[login] = _web(w).client()
        assert _web(w).login(w.as_[login], login, "975310").status_code == 303
    yield w
    _cancels(w, "erp")
    with w.db.connect() as c:
        assert not {k: v for k, v in check(c).items() if v}


def _tasks(w, oid):
    with w.db.connect() as c:
        return c.all(f"SELECT t.id, a.qty, a.id AS alloc FROM {S}.task t JOIN {S}.allocation a ON a.task_id = t.id "
                     "WHERE t.outbound_order_id = %(o)s AND a.status = 'open'", {"o": oid})


def _released(w, no, qty, place, stock=None):
    """An order of an item of its own, all of it on the place (w.i = the item)."""
    w.i = _item(w, f"{no}I")
    w.received_stock(f"{no}I", stock or qty, to=place)
    oid = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=no, erp_doc_no=no,
               lines=[["1", f"{no}I", str(qty)]])["order_id"]
    w.do("allocate", ctx=w.boss_ctx, order_id=oid)
    w.do("release", ctx=w.boss_ctx, order_id=oid)
    return oid, w.do("open_parcel", order_id=oid, sscc=f"77{uuid.uuid4().int % 10**16:016d}")["parcel_id"]


def _code(w, lid):
    with w.db.connect() as c:
        return c.scalar(f"SELECT code FROM {S}.location WHERE id = %(l)s", {"l": lid})


def _results(w, oid):
    return [p for k, p in _sent(w, oid) if k == "order.cancel.result"]


def test_a_foreign_warehouse_and_a_role_without_the_right(office):
    w = office
    place = _loc(w, "V23-F")
    oid, pid = _released(w, "V23-F", 3, place)
    t, = _tasks(w, oid)
    w.do("pick", task_id=t.id, qty=2, parcel_id=pid)
    url = f"/web/orders/{oid}"
    foreign, admin = w.as_["v23_b"], w.as_["v23_admin"]
    r = _post(foreign, url, action="cancel", reason="x")
    assert r.status_code in (403, 404, 409) and _status(w, "outbound_order", oid) == "picking"
    assert _post(admin, url, action="cancel", reason="x").status_code == 409 and _status(w, "outbound_order", oid) == "picking"
    assert 'value="cancel"' not in admin.get(url).text and foreign.get(url).status_code == 404
    assert _post(w.as_["v23_boss"], url, action="cancel", reason="x").status_code == 303
    assert _status(w, "outbound_order", oid) == "cancel_pending"
    back = dict(action="unpick", parcel_id=pid, item_id=w.i, qty="2", place=_code(w, place))
    for ac in (foreign, admin):
        assert _post(ac, url, **back).status_code in (403, 404, 409)
    assert _status(w, "outbound_order", oid) == "cancel_pending"
    # the parcel through another order of the own warehouse, and an own place while the order is of another one
    other = _order(w, "V23-F2", 1)
    assert _post(w.a_office, f"/web/orders/{other}", **back).status_code == 409
    for bad in ("NaN", "Infinity", "-1", "0", "0.0001", "1e3", "3", ""):
        assert _post(w.a_office, url, **{**back, "qty": bad}).status_code == 409, bad
    for bad in ("", "B-01", "NIE", "x" * 60):
        assert _post(w.a_office, url, **{**back, "place": bad}).status_code == 409, bad
    for bad in ("", "0", "999999", "abc", "9223372036854775807"):
        assert _post(w.a_office, url, **{**back, "parcel_id": bad}).status_code == 409, bad
        assert _post(w.a_office, url, **{**back, "item_id": bad}).status_code == 409, bad
    assert _post(w.a_office, url, **back).status_code == 303 and _status(w, "outbound_order", oid) == "cancelled"
    assert w.stock(place, w.i) == (3, 0) and len(_results(w, oid)) == 1


def test_the_same_form_twice_and_the_form_of_the_step_before(office):
    w = office
    place = _loc(w, "V23-T")
    oid, pid = _released(w, "V23-T", 4, place)
    t, = _tasks(w, oid)
    w.do("pick", task_id=t.id, qty=4, parcel_id=pid)
    url, ac = f"/web/orders/{oid}", w.a_office
    step = re.search(KEY, ac.get(url).text).group(1)
    form = {"csrf": ac.cookies.get("sm_csrf"), "step": step, "action": "cancel", "reason": "dvakrát"}
    assert ac.post(url, data=form).status_code == 303
    step = re.search(KEY, ac.get(url).text).group(1)
    form = {"csrf": ac.cookies.get("sm_csrf"), "step": step, "action": "unpick", "parcel_id": pid, "item_id": w.i, "qty": "1",
            "place": _code(w, place)}
    assert [ac.post(url, data=form).status_code for _ in range(2)] == [303, 303]
    assert w.stock(place, w.i)[0] == 1
    assert ac.post(url, data={**form, "qty": "2"}).status_code == 409 and w.stock(place, w.i)[0] == 1
    assert _post(ac, url, **{k: v for k, v in form.items() if k not in ("csrf", "step")} | {"qty": "3"}).status_code == 303
    assert (_status(w, "outbound_order", oid), w.stock(place, w.i)[0], len(_results(w, oid))) == ("cancelled", 4, 1)


@pytest.mark.parametrize("own", [False, True])
def test_the_form_of_a_cancellation_sent_again_does_not_blame_the_erp(office, own):
    """A second press or a refresh sends the same step: it is written, and the page says so. (own: a manual order)"""
    w = office
    if own:
        with w.db.begin() as c:
            erp = c.scalar(f"SELECT id FROM {S}.erp_system WHERE code = 'V23OWN'") or insert(c, "erp_system", dict(
                code="V23OWN", adapter="none", doc_source="wms", owner_id=c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(i)s", {"i": w.x})))
            if not c.scalar(f"SELECT COUNT(*) FROM {S}.erp_item_ref WHERE erp_system_id = %(e)s", {"e": erp}):
                insert(c, "erp_item_ref", dict(erp_system_id=erp, erp_code="X100", item_id=w.x,
                                               owner_id=c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(i)s", {"i": w.x})), returning=False)
    else:
        erp = w.erp
    no = f"V23-2{own}"
    oid = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=erp, erp_doc_id=no, erp_doc_no=no, lines=[["1", "X100", "1"]])["order_id"]
    url, ac = f"/web/orders/{oid}", w.a_office
    step = re.search(KEY, ac.get(url).text).group(1)
    form = {"csrf": ac.cookies.get("sm_csrf"), "step": step, "action": "cancel", "reason": "dvakrát"}
    first, again = ac.post(url, data=form), ac.post(url, data=form)
    assert first.status_code == 303 and _status(w, "outbound_order", oid) == "cancelled"
    assert again.status_code == 303, re.findall(r'(?s)text-rose-700[^>]*>([^<]*ERP[^<]*)<', again.text)[:1]


def test_an_order_handed_over_while_the_office_presses_cancel(office, monkeypatch):
    """The page read "picked", the packer hands it over before the cancellation gets the order: the web must not say it is
    cancelled."""
    w = office
    place = _loc(w, "V23-H")
    oid, pid = _released(w, "V23-H", 1, place)
    t, = _tasks(w, oid)
    w.do("pick", task_id=t.id, qty=1, parcel_id=pid)
    w.do("close_parcel", parcel_id=pid)
    assert _status(w, "outbound_order", oid) == "picked"
    from stowmesh.web import orders as page
    orig = page.do

    def packed_meanwhile(request, me, command, step, **kw):
        w.do("pack_order", ctx=w.boss_ctx, order_id=oid)
        return orig(request, me, command, step, **kw)
    url = f"/web/orders/{oid}"
    step = re.search(KEY, w.a_office.get(url).text).group(1)
    monkeypatch.setattr(page, "do", packed_meanwhile)
    r = w.a_office.post(url, data={"csrf": w.a_office.cookies.get("sm_csrf"), "step": step, "action": "cancel", "reason": "neskoro"})
    assert _status(w, "outbound_order", oid) == "confirmed"
    assert "done=cancelled" not in r.headers.get("location", ""), "the web says cancelled, the order leaves with the carrier"


def _together(*jobs):
    out, gate = [None] * len(jobs), threading.Barrier(len(jobs))

    def one(i, fn):
        gate.wait()
        try:
            out[i] = fn()
        except Exception as e:  # noqa: BLE001
            out[i] = e
    ts = [threading.Thread(target=one, args=x) for x in enumerate(jobs)]
    [t.start() for t in ts]
    [t.join(60) for t in ts]
    return out


def test_the_picker_picks_while_two_people_cancel(office):
    w = office
    for n in range(12):
        place = _loc(w, f"V23-R{n}")
        oid, pid = _released(w, f"V23-R{n}", 4, place)
        t, = _tasks(w, oid)
        if n % 3 == 0:
            w.do("pick", task_id=t.id, qty=1, parcel_id=pid)
        pick = lambda: w.do("pick", task_id=t.id, qty=2, parcel_id=pid)  # noqa: E731,B023
        out = _together(pick, lambda: w.do("cancel_order", ctx=w.clerk_ctx, order_id=oid, reason="a"),  # noqa: B023
                        lambda: w.do("cancel_order", ctx=w.boss_ctx, order_id=oid, reason="b"))         # noqa: B023
        assert all(isinstance(x, (dict, DomainError)) for x in out), out
        assert not isinstance(out[1], DomainError) and not isinstance(out[2], DomainError), out
        in_box = 4 - w.stock(place, w.i)[0]
        if in_box:
            assert _status(w, "outbound_order", oid) == "cancel_pending", (n, out)
            back = lambda who, q: w.do("unpick", ctx=who, parcel_id=pid, item_id=w.i, qty=q, location_id=place)  # noqa: E731,B023
            two_ = _together(lambda: back(w.clerk_ctx, in_box), lambda: back(w.boss_ctx, in_box))  # noqa: B023
            assert sum(isinstance(x, dict) for x in two_) == 1, two_
        assert (_status(w, "outbound_order", oid), w.stock(place, w.i), len(_results(w, oid))) == ("cancelled", (4, 0), 1), (n, out)


def test_a_picked_order_the_erp_knows_of_gives_the_goods_back_to_its_stock(office):
    w = office
    place = _loc(w, "V23-E")
    oid, pid = _released(w, "V23-E", 3, place)
    t, = _tasks(w, oid)
    w.do("pick", task_id=t.id, qty=3, parcel_id=pid)
    w.do("close_parcel", parcel_id=pid)
    assert "pick.confirmed" in [k for k, _ in _sent(w, oid)]
    url = f"/web/orders/{oid}"
    assert _post(w.a_office, url, action="cancel", reason="z").status_code == 303
    assert _results(w, oid) == []                                       # only when the goods are back
    assert _post(w.a_office, url, action="unpick", parcel_id=pid, item_id=w.i, qty="3", place=_code(w, place)).status_code == 303
    res, = _results(w, oid)
    assert res["cancelled"] is True and [float(x["qty"]) for x in res["stock_effect"]] == [3.0], res


# ------------------------------------------------------------------ a receipt where nothing came

def test_a_receipt_closed_empty_while_the_goods_are_received(office):
    w = office
    for n in range(8):
        o = _receipt(w, f"V23-Q{n}")
        out = _together(lambda: w.do("receive", inbound_line_id=o["lines"][0]["line_id"], qty=2, location_id=w.dock),  # noqa: B023
                        lambda: w.do("close_receipt", ctx=w.clerk_ctx, order_id=o["order_id"], confirm_discrepancies=True),  # noqa: B023
                        lambda: w.do("close_receipt", ctx=w.boss_ctx, order_id=o["order_id"], confirm_discrepancies=True))  # noqa: B023
        assert sum(isinstance(x, dict) for x in out[1:]) == 1, out
        assert all(isinstance(x, (dict, DomainError)) for x in out), out
        got = [p for k, p in _sent(w, o["order_id"], "inbound_order") if k == "receipt.closed"]
        assert len(got) == 1 and float(got[0]["lines"][0]["received"]) == (2 if isinstance(out[0], dict) else 0), out


def test_an_empty_receipt_of_another_warehouse(office):
    w = office
    oid = _receipt(w, "V23-QF")["order_id"]
    for who in ("v23_b", "v23_admin"):
        assert _post(w.as_[who], f"/web/receipts/{oid}", action="close", confirm="1").status_code in (403, 404, 409)
    assert _status(w, "inbound_order", oid) == "expected"
    r = w.api.cmd("close_receipt", w.boris, order_id=oid, confirm_discrepancies=True)
    assert r.status_code == 403
    assert _post(w.as_["v23_boss"], f"/web/receipts/{oid}", action="close", confirm="1").status_code == 303


# ------------------------------------------------------------------ A10: a page read before the order went on

def _own_erp(w):
    with w.db.begin() as c:
        owner = c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(i)s", {"i": w.x})
        return c.scalar(f"SELECT id FROM {S}.erp_system WHERE code = 'V23OWN'") or insert(c, "erp_system", dict(
            code="V23OWN", adapter="none", doc_source="wms", owner_id=owner))


def test_an_old_page_does_not_cancel_a_picked_order_of_the_warehouse_nor_one_handed_over(office):
    """The page offers the cancellation of an own order only until it is picked; the form of an older page says why not."""
    w = office
    place = _loc(w, "V23-O")
    oid, pid = _released(w, "V23-O", 1, place)
    t, = _tasks(w, oid)
    w.do("pick", task_id=t.id, qty=1, parcel_id=pid)
    w.do("close_parcel", parcel_id=pid)
    url, own = f"/web/orders/{oid}", _own_erp(w)

    def erp(e):
        with w.db.begin() as c:
            c.execute(f"UPDATE {S}.outbound_order SET erp_system_id = %(e)s WHERE id = %(o)s", {"e": e, "o": oid})
    erp(own)
    r = _post(w.a_office, url, action="cancel", reason="x")
    assert r.status_code == 409 and "už vychystaná, tu sa nezruší" in r.text and _status(w, "outbound_order", oid) == "picked"
    erp(w.erp)
    w.do("pack_order", ctx=w.boss_ctx, order_id=oid)
    told = len(_results(w, oid))
    r = _post(w.a_office, url, action="cancel", reason="x")
    assert r.status_code == 409 and "už odovzdaná, nezrušila sa" in r.text
    assert (_status(w, "outbound_order", oid), len(_results(w, oid))) == ("confirmed", told)        # nothing new for the ERP


# ------------------------------------------------------------------ A15: the version of the app

def test_the_page_devices_shows_the_version_of_the_app(office, monkeypatch):
    from stowmesh.api import auth
    w = office
    with w.db.begin() as c:
        d = insert(c, "device", dict(code="V23-APP", kind="scanner"))
    token, writes, update = issue_token(w.db, "V23-APP"), [], auth.update
    monkeypatch.setattr(auth, "update", lambda *a: (writes.append(a[3]), update(*a))[1])

    def shown(agent):
        r = w.api.client.get("/v1/auth/me", headers={"Authorization": f"Bearer {token}", "User-Agent": agent})
        assert r.status_code == 200
        row = re.search(rf'<tr id="device-{d}".*?</tr>', w.as_["v23_admin"].get("/web/devices").text, re.S).group(0)
        return re.search(r'font-mono text-xs whitespace-nowrap">([^<]*)<', row).group(1)
    assert shown("Mozilla/5.0") == "—"                              # a browser or a script is no version of the app
    assert shown("Stowmesh/0.2.0+50") == "0.2.0+50"
    assert shown("Stowmesh/0.2.0+50") == "0.2.0+50" and len(writes) == 1       # written only when it changes
    for odd in ("Stowmesh/", "Stowmesh/" + "9" * 41, "curl/8.0"):
        assert shown(odd) == "0.2.0+50", odd
    assert shown("Stowmesh/0.2.0+51 (Android 13)") == "0.2.0+51"    # updated while its person stays signed in
    assert shown("Stowmesh/<b>1") == "&lt;b&gt;1"


# ------------------------------------------------------------------ A15, A18: an existing database

@pytest.mark.parametrize("dialect", [PG, MS, MY])
def test_the_upgrade_adds_the_version_and_the_index_of_messages_not_taken(dialect):
    db = fresh_db(dialect, "sm_test_v23_upgrade")
    try:
        ddl.install(db)
        with db.begin() as c:                                       # as the version before
            c.execute(f"DROP INDEX {S}.outbox_failed" if dialect == PG else f"DROP INDEX outbox_failed ON {S}.outbox_message")
            c.execute(f"ALTER TABLE {S}.device DROP COLUMN app_version")
        assert sorted(schema_state.missing(db)) == ["device.app_version", "outbox_failed"]
        assert sorted(schema_state.upgrade_all(db)) == ["device.app_version", "outbox_failed"]
        assert schema_state.missing(db) == [] and schema_state.upgrade_all(db) == []
    finally:
        db.close()
