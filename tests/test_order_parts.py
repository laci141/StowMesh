"""Delenie výdajky na časti pri vychystávaní po výdajkách (docs/decisions.md, V-D1–V-D4) — vrstva S.

Zóna B (iná budova) je celok „B", zóna A hlavný celok. Výdajka s miestami v oboch sa vychystáva po častiach
súbežne dvoma skladníkmi, každý so svojím balíkom; hotová je až po oboch. Sklad bez celkov sa nemení."""
import uuid

import pytest
from fastapi.testclient import TestClient

from stowmesh.api import create_app
from stowmesh.api.auth import issue_token, set_pin
from stowmesh.core import Ctx
from stowmesh.domain import DomainError

from tests.conftest import _insert, ins

S = "stowmesh"


def _sscc():
    return f"88{uuid.uuid4().int % 10**16:016d}"


def _login(w, login, device):
    set_pin(w.db, login, "123456")
    client = TestClient(create_app(w.db))
    r = client.post("/v1/auth/login", json={"login": login, "pin": "123456"},
                    headers={"Authorization": f"Bearer {issue_token(w.db, device)}"})
    assert r.status_code == 200, r.text
    return client, {"Authorization": f"Bearer {r.json()['token']}"}


@pytest.fixture(scope="module")
def two(world):
    w = world
    with w.db.begin() as c:
        zb = ins(c, "zone", warehouse_id=w.wh, code="B", name="Budova B")
        w.b1 = ins(c, "location", warehouse_id=w.wh, zone_id=zb, code="B-01", kind="storage")
        w.fero = ins(c, "app_user", login="fero", display_name="Fero")
        _insert(c, "user_role", dict(user_id=w.fero, role="picker"), returning=False)
        w.dev2 = ins(c, "device", code="RF-02", kind="scanner")
    w.fero_ctx = Ctx(user_id=w.fero, device_id=w.dev2)
    w.received_stock("X100", 40, to=w.a1)
    w.received_stock("Y200", 40, to=w.b1)
    return w


def _order(w):
    doc = w.next_doc("PD")
    oid = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
               lines=[("1", "X100", 2), ("2", "Y200", 3)])["order_id"]
    w.do("allocate", order_id=oid)
    w.do("release", order_id=oid)
    return oid


def _alloc_at(w, oid, location_id):
    with w.db.connect() as c:
        return c.scalar(f"SELECT MIN(a.id) FROM {S}.allocation a JOIN {S}.stock s ON s.id = a.stock_id "
                        "WHERE a.order_id = %(o)s AND s.location_id = %(l)s AND a.status = 'open'",
                        {"o": oid, "l": location_id})


def _rows(client, h, oid):
    return [r for r in client.get("/v1/work/pick/orders", headers=h).json()["rows"] if r["order_id"] == oid]


def test_v_d_without_areas_unchanged(two):
    """Sklad bez celkov: výdajka v dvoch zónach je jeden riadok a patrí jednému skladníkovi ako doteraz."""
    w = two
    jano, hj = _login(w, "jano", "RF-01")
    fero, hf = _login(w, "fero", "RF-02")
    oid = _order(w)
    (row,) = _rows(jano, hj, oid)
    assert (row["split"], row["places"]) == (False, 2)
    p = w.do("open_parcel", order_id=oid, sscc=_sscc(), close_open=False, pick_area="B")["parcel_id"]
    w.do("pick", task_id=w.task(_alloc_at(w, oid, w.a1)), qty=2, parcel_id=p)
    assert _rows(fero, hf, oid) == []                                         # celá výdajka je Janova
    with w.db.connect() as c:
        assert c.scalar(f"SELECT picker_id FROM {S}.outbound_order WHERE id = %(o)s", {"o": oid}) == w.worker
        assert c.scalar(f"SELECT order_part_id FROM {S}.parcel WHERE id = %(p)s", {"p": p}) is None
    w.do("pick", task_id=w.task(_alloc_at(w, oid, w.b1)), qty=3, parcel_id=p)


def test_v_d1_to_d4_parts_in_parallel(two):
    """V-D1: zóna B → celok B (vedúci). V-D2: výdajka v A aj B = dva riadky, každý si vezme iný skladník.
    V-D3: každá časť svoj balík, jeden otvorený v rámci časti, balík inej časti odmietnutý. V-D4: výdajka je
    vychystaná až po oboch častiach; čítačka vidí, čo ostáva; zabaliť sa dá až s uzavretými balíkmi oboch."""
    w = two
    with pytest.raises(DomainError) as e:
        w.do("set_pick_area", zone_code="B", pick_area="B")                    # skladník nie
    assert e.value.code == "forbidden"
    assert w.do("set_pick_area", ctx=w.boss_ctx, zone_code="b", pick_area=" B ")["pick_area"] == "B"
    jano, hj = _login(w, "jano", "RF-01")
    fero, hf = _login(w, "fero", "RF-02")
    oid = _order(w)
    rows = {r["pick_area"]: r for r in _rows(jano, hj, oid)}
    assert set(rows) == {None, "B"} and all(r["split"] and r["places"] == 1 for r in rows.values())

    # Jano hlavný celok, Fero celok B — súbežne, každý vlastný štítok
    pj = w.do("open_parcel", order_id=oid, sscc=_sscc(), close_open=False, pick_area="")["parcel_id"]
    pf = w.do("open_parcel", ctx=w.fero_ctx, order_id=oid, sscc=_sscc(), close_open=False,
              pick_area="B")["parcel_id"]                                   # Janov otvorený balík mu neprekáža
    with pytest.raises(DomainError) as e:                                      # tovar z B do Janovho balíka
        w.do("pick", ctx=w.fero_ctx, task_id=w.task(_alloc_at(w, oid, w.b1)), qty=1, parcel_id=pj)
    assert (e.value.code, e.value.data) == ("parcel_other_part", {"pick_area": None})
    w.do("pick", task_id=w.task(_alloc_at(w, oid, w.a1)), qty=2, parcel_id=pj)
    with w.db.connect() as c:
        assert c.scalar(f"SELECT picker_id FROM {S}.outbound_order WHERE id = %(o)s", {"o": oid}) is None
    # Jano svoju časť dokončil, B vidí iba Fero (Jano ju nemá v zozname, Fero nemá hlavný celok); Jano má svoju
    # hotovú časť hore, kým neuzavrie jej balík (test #70: inak sa k otvorenému balíku nevráti)
    (jr,) = _rows(jano, hj, oid)
    assert (jr["done"], jr["split"], jr["pick_area"], jr["places"]) == (True, True, None, 0)
    (fr,) = _rows(fero, hf, oid)
    assert (fr["pick_area"], fr["mine"], fr["open_parcel"] is not None) == ("B", True, True)
    with pytest.raises(DomainError) as e:                                      # V-B3 v rámci časti
        w.do("open_parcel", ctx=w.fero_ctx, order_id=oid, sscc=_sscc(), close_open=False, pick_area="B")
    assert (e.value.code, e.value.data["parcel_id"]) == ("parcel_still_open", pf)

    view = jano.get("/v1/work/pick", headers=hj, params={"order_id": oid, "pick_area": ""}).json()
    assert view["rows"] == [] and view["places"] == {"done": 1, "total": 1}
    assert view["parts"] == [{"pick_area": "B", "pickers": ["Fero"], "places_left": 1}]     # V-D4: čo ostáva
    fv = fero.get("/v1/work/pick", headers=hf, params={"order_id": oid, "pick_area": "B"}).json()
    assert [r["pick_area"] for r in fv["rows"]] == ["B"] and fv["parcel"]["parcel_id"] == pf
    w.do("close_parcel", parcel_id=pj)
    assert _rows(jano, hj, oid) == []
    with w.db.connect() as c:
        assert c.scalar(f"SELECT status FROM {S}.outbound_order WHERE id = %(o)s", {"o": oid}) == "picking"

    w.do("pick", ctx=w.fero_ctx, task_id=w.task(_alloc_at(w, oid, w.b1)), qty=3, parcel_id=pf)
    with w.db.connect() as c:
        assert c.scalar(f"SELECT status FROM {S}.outbound_order WHERE id = %(o)s", {"o": oid}) == "picked"
    with pytest.raises(DomainError) as e:                                      # Ferov balík ešte otvorený
        w.do("pack_order", ctx=w.boss_ctx, order_id=oid)
    assert e.value.code == "parcel_open"
    w.do("close_parcel", ctx=w.fero_ctx, parcel_id=pf)
    w.do("pack_order", ctx=w.boss_ctx, order_id=oid)
    w.do("set_pick_area", ctx=w.boss_ctx, zone_code="B", pick_area="")      # späť: celok zrušený


def test_v_d3_parcel_of_other_part_known_on_scan(two):
    """V-D3 pri skene štítku: balík hovorí, ktorej časti patrí (celok a skladník), aby ho čítačka odmietla hneď,
    nie až pri prvom kuse; uzavretý balík inej časti skladník s vlastnou časťou znova neotvorí."""
    w = two
    w.do("set_pick_area", ctx=w.boss_ctx, zone_code="B", pick_area="B")
    jano, hj = _login(w, "jano", "RF-01")
    oid = _order(w)
    sj, sf = _sscc(), _sscc()
    pj = w.do("open_parcel", order_id=oid, sscc=sj, close_open=False, pick_area="")["parcel_id"]
    # pilot 18.12.: karta Celok B, ktorý ešte nemám, nesmie ponúknuť môj balík hlavného celku ako „pokračuj doň"
    jb = jano.get("/v1/work/pick", headers=hj, params={"order_id": oid, "pick_area": "B"}).json()
    assert jb["parcel"] is None and [r["pick_area"] for r in jb["rows"]] == ["B"]
    pf = w.do("open_parcel", ctx=w.fero_ctx, order_id=oid, sscc=sf, close_open=False, pick_area="B")["parcel_id"]
    got = jano.get(f"/v1/parcels/{sf}", headers=hj).json()
    assert (got["parcel_id"], got["pick_area"], got["part_picker_id"]) == (pf, "B", w.fero)
    got = jano.get(f"/v1/parcels/{sj}", headers=hj).json()
    assert (got["pick_area"], got["part_picker_id"]) == (None, w.worker) and got["order_part_id"] is not None
    w.do("pick", ctx=w.fero_ctx, task_id=w.task(_alloc_at(w, oid, w.b1)), qty=1, parcel_id=pf)
    w.do("close_parcel", ctx=w.fero_ctx, parcel_id=pf)
    with pytest.raises(DomainError) as e:                                      # Jano má vlastnú časť
        w.do("reopen_parcel", parcel_id=pf, close_open=False)
    assert (e.value.code, e.value.data) == ("parcel_other_part", {"pick_area": "B"})
    assert w.do("reopen_parcel", ctx=w.fero_ctx, parcel_id=pf, close_open=False)["status"] == "open"
    with w.db.connect() as c:                                                  # Janov balík ostal otvorený
        assert c.scalar(f"SELECT status FROM {S}.parcel WHERE id = %(p)s", {"p": pj}) == "open"
    w.do("set_pick_area", ctx=w.boss_ctx, zone_code="B", pick_area="")


def test_v_d5_help_with_big_order(two):
    """V-D5: rozrobenú výdajku s aspoň N otvorenými miestami (pick_help_places) vidí iný skladník ako „pomôcť";
    pomocník ide od konca trasy a má vlastný balík; pôvodný skladník pokračuje vo svojom. 0 = vypnuté."""
    w = two
    jano, hj = _login(w, "jano", "RF-01")
    fero, hf = _login(w, "fero", "RF-02")
    doc = w.next_doc("PD")
    oid = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
               lines=[("1", "X100", 1), ("2", "X100", 1), ("3", "X100", 1), ("4", "X100", 1)])["order_id"]
    w.do("allocate", order_id=oid)
    w.do("release", order_id=oid)
    pj = w.do("open_parcel", order_id=oid, sscc=_sscc(), close_open=False)["parcel_id"]
    first = jano.get("/v1/work/pick", headers=hj, params={"order_id": oid}).json()["rows"]
    assert len(first) == 4
    w.do("pick", task_id=first[0]["task_id"], qty=1, parcel_id=pj)
    assert _rows(fero, hf, oid) == []                                  # predvolene 15 miest — 3 nestačia
    w.do("set_setting", ctx=w.boss_ctx, warehouse_id=w.wh, name="pick_help_places", value="3")
    (h,) = _rows(fero, hf, oid)
    assert (h["help"], h["mine"], h["pickers"], h["places"]) == (True, False, ["Jano"], 3)
    assert [r["help"] for r in _rows(jano, hj, oid)] == [False]         # Jano ju má ako svoju

    pf = w.do("open_parcel", ctx=w.fero_ctx, order_id=oid, sscc=_sscc(), close_open=False,
              pick_area="")["parcel_id"]                               # Janov otvorený balík nevadí
    fv = fero.get("/v1/work/pick", headers=hf, params={"order_id": oid, "pick_area": ""}).json()
    assert [r["task_id"] for r in fv["rows"]] == [r["task_id"] for r in first[1:]][::-1]   # od konca trasy
    assert fv["parcel"]["parcel_id"] == pf
    w.do("pick", ctx=w.fero_ctx, task_id=fv["rows"][0]["task_id"], qty=1, parcel_id=pf)
    (mine,) = _rows(fero, hf, oid)
    assert (mine["help"], mine["mine"], mine["open_parcel"] is not None) == (False, True, True)
    jv = jano.get("/v1/work/pick", headers=hj, params={"order_id": oid}).json()
    assert [r["task_id"] for r in jv["rows"]] == [r["task_id"] for r in first[1:3]] and jv["parcel"]["parcel_id"] == pj
    for r in jv["rows"]:
        w.do("pick", task_id=r["task_id"], qty=1, parcel_id=pj)
    with w.db.connect() as c:
        assert c.scalar(f"SELECT status FROM {S}.outbound_order WHERE id = %(o)s", {"o": oid}) == "picked"
        assert c.scalar(f"SELECT picker_id FROM {S}.outbound_order WHERE id = %(o)s", {"o": oid}) == w.worker
    w.do("set_setting", ctx=w.boss_ctx, warehouse_id=w.wh, name="pick_help_places", value="0")
