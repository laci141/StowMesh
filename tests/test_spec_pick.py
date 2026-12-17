"""Vychystávanie na čítačke podľa špecifikácie (Stowmesh-private design/17, kap. 2) — vrstva S (server).

Každý test nesie ID správania zo špecifikácie; appku k tým istým ID skúša app/test/spec_pick_test.dart.
Oba dialekty, kontrolór invariantov po module (conftest)."""
import uuid

import pytest
from fastapi.testclient import TestClient

from stowmesh.api import create_app
from stowmesh.api.auth import issue_token, set_pin
from stowmesh.ddl import upgrade_pick17
from stowmesh.domain import DomainError

S = "stowmesh"


def _sscc():
    return f"88{uuid.uuid4().int % 10**16:016d}"


def _order(w, qty=4, customer=None):
    doc = w.next_doc("SP")
    extra = {"ship_to": {"name": customer}} if customer else {}
    oid = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
               lines=[("1", "X100", qty)], **extra)["order_id"]
    w.do("allocate", order_id=oid)
    w.do("release", order_id=oid)
    return oid


def _alloc(w, oid):
    with w.db.connect() as c:
        return c.scalar(f"SELECT MIN(id) FROM {S}.allocation WHERE order_id = %(o)s AND status = 'open'", {"o": oid})


def _parcel(w, pid):
    with w.db.connect() as c:
        return c.one(f"SELECT status, outbound_order_id, cancel_reason FROM {S}.parcel WHERE id = %(p)s", {"p": pid})


@pytest.fixture(scope="module")
def stocked(world):
    world.received_stock("X100", 40, to=world.a1)
    return world


def test_v_b3_one_open_parcel(stocked):
    """V-B3: výdajka má najviac jeden otvorený balík. Nový štítok pri otvorenom → otázka (parcel_still_open);
    Áno (close_open) → starý sa uzavrie, nový sa otvorí. Prázdny starý sa pri tom zruší."""
    w = stocked
    oid = _order(w)
    s1, s2, s3 = _sscc(), _sscc(), _sscc()
    p1 = w.do("open_parcel", order_id=oid, sscc=s1, close_open=False)["parcel_id"]
    w.do("pick", task_id=w.task(_alloc(w, oid)), qty=1, parcel_id=p1)
    with pytest.raises(DomainError) as e:
        w.do("open_parcel", order_id=oid, sscc=s2, close_open=False)
    assert e.value.code == "parcel_still_open"
    assert e.value.data == {"parcel_id": p1, "sscc": s1}
    p2 = w.do("open_parcel", order_id=oid, sscc=s2, close_open=True)["parcel_id"]
    assert _parcel(w, p1).status == "closed" and _parcel(w, p2).status == "open"
    p3 = w.do("open_parcel", order_id=oid, sscc=s3, close_open=True)["parcel_id"]
    assert _parcel(w, p2).status == "cancelled"                        # prázdny sa zruší, nie uzavrie
    assert _parcel(w, p3).status == "open"
    # bez close_open (baliareň, web) pravidlo neplatí — jadro je univerzálne
    p4 = w.do("open_parcel", order_id=oid, sscc=_sscc())["parcel_id"]
    assert _parcel(w, p3).status == "open" and _parcel(w, p4).status == "open"


def test_v_b5_cancelled_label_reused(stocked):
    """V-B5: uzavretie prázdneho balíka ho zruší; jeho štítok sa dá znova použiť pre tú istú aj inú výdajku."""
    w = stocked
    a, b = _order(w, 1), _order(w, 1)
    s = _sscc()
    p = w.do("open_parcel", order_id=a, sscc=s, close_open=False)["parcel_id"]
    assert w.do("close_parcel", parcel_id=p)["status"] == "cancelled"
    again = w.do("open_parcel", order_id=a, sscc=s, close_open=False)
    assert again == {"parcel_id": p, "reused": True} and _parcel(w, p).status == "open"
    assert w.do("close_parcel", parcel_id=p)["status"] == "cancelled"
    other = w.do("open_parcel", order_id=b, sscc=s, close_open=False)
    assert other["parcel_id"] == p
    r = _parcel(w, p)
    assert (r.status, r.outbound_order_id, r.cancel_reason) == ("open", b, None)
    w.do("pick", task_id=w.task(_alloc(w, b)), qty=1, parcel_id=p)
    # štítok balíka s tovarom (otvoreného či uzavretého) sa znova nepoužije
    with pytest.raises(DomainError) as e:
        w.do("open_parcel", order_id=a, sscc=s, close_open=False)
    assert e.value.code == "duplicate_sscc"


def test_v_b6_reopen_closed_parcel(stocked):
    """V-B6: omylom uzavretý balík mojej výdajky sa dá otvoriť znova, kým výdajka nie je zabalená; otvorený iný
    balík sa pri tom uzavrie (V-B3)."""
    w = stocked
    oid = _order(w, 2)
    p1 = w.do("open_parcel", order_id=oid, sscc=_sscc(), close_open=False)["parcel_id"]
    w.do("pick", task_id=w.task(_alloc(w, oid)), qty=1, parcel_id=p1)
    w.do("close_parcel", parcel_id=p1)
    p2 = w.do("open_parcel", order_id=oid, sscc=_sscc(), close_open=False)["parcel_id"]
    w.do("pick", task_id=w.task(_alloc(w, oid)), qty=1, parcel_id=p2)
    with pytest.raises(DomainError) as e:
        w.do("reopen_parcel", parcel_id=p1, close_open=False)
    assert e.value.code == "parcel_still_open" and e.value.data["parcel_id"] == p2
    assert w.do("reopen_parcel", parcel_id=p1, close_open=True)["status"] == "open"
    assert (_parcel(w, p1).status, _parcel(w, p2).status) == ("open", "closed")
    # po zabalení (potvrdení do ERP) sa už nič neotvára
    w.do("close_parcel", parcel_id=p1)
    w.do("pack_order", ctx=w.boss_ctx, order_id=oid)
    with pytest.raises(DomainError) as e:
        w.do("reopen_parcel", parcel_id=p1, close_open=True)
    assert e.value.code == "bad_state"


def test_v_b1_v_l3_unfinished_order_api(stocked):
    """V-B1 + V-L3 + V-B7 cez HTTP: rozrobená výdajka (balík ostal otvorený, nič sa neuzatvára) je v zozname
    hore s koncom otvoreného balíka; balík povie stav a komu patrí; skladník smie balík otvoriť znova (V-B6)."""
    w = stocked
    set_pin(w.db, "jano", "123456")
    client = TestClient(create_app(w.db))
    device = issue_token(w.db, "RF-01")
    r = client.post("/v1/auth/login", json={"login": "jano", "pin": "123456"},
                    headers={"Authorization": f"Bearer {device}"})
    assert r.status_code == 200, r.text
    h = {"Authorization": f"Bearer {r.json()['token']}"}
    oid = _order(w, 3, customer="Auto Novák")
    s1 = _sscc()
    p1 = w.do("open_parcel", order_id=oid, sscc=s1, close_open=False)["parcel_id"]
    w.do("pick", task_id=w.task(_alloc(w, oid)), qty=1, parcel_id=p1)

    rows = client.get("/v1/work/pick/orders", headers=h).json()["rows"]
    n_mine = sum(x["mine"] for x in rows)
    assert all(x["mine"] for x in rows[:n_mine])                         # moje rozrobené hore
    (o,) = [x for x in rows if x["order_id"] == oid]
    assert o["mine"] and o["open_parcel"] == s1
    assert all(x["open_parcel"] is None for x in rows if not x["mine"])
    assert client.get("/v1/work/pick", params={"order_id": oid}, headers=h).json()["parcel"]["sscc"] == s1

    p = client.get(f"/v1/parcels/{s1}", headers=h).json()
    assert (p["status"], p["outbound_order_id"], p["customer"]) == ("open", oid, "Auto Novák")

    step = {"step_id": str(uuid.uuid4()), "parcel_id": p1}
    r = client.post("/v1/commands/close_parcel", json=step, headers=h)
    assert r.status_code == 200, r.text
    r = client.post("/v1/commands/reopen_parcel", json={"step_id": str(uuid.uuid4()), "parcel_id": p1,
                                                        "close_open": False}, headers=h)
    assert r.status_code == 200, r.text                                  # skladník (picker) smie
    assert _parcel(w, p1).status == "open"
    r = client.post("/v1/commands/open_parcel", json={"step_id": str(uuid.uuid4()), "order_id": oid,
                                                      "sscc": _sscc(), "close_open": False}, headers=h)
    assert (r.status_code, r.json()["error"], r.json()["data"]["sscc"]) == (409, "parcel_still_open", s1)


def test_upgrade_pick17(stocked):
    """Existujúca databáza dostane prechod parcel cancelled → open príkazom upgrade-pick17; opakovanie nič nemení."""
    w = stocked
    with w.db.begin() as c:
        c.execute(f"DELETE FROM {S}.status_transition WHERE entity = 'parcel' AND from_status = 'cancelled'")
    assert upgrade_pick17(w.db) == ["parcel: cancelled -> open"]
    assert upgrade_pick17(w.db) == []
    with w.db.connect() as c:
        assert c.scalar(f"SELECT COUNT(*) FROM {S}.status_transition WHERE entity = 'parcel' "
                        "AND from_status = 'cancelled' AND to_status = 'open'") == 1
