"""Vychystávanie na čítačke podľa špecifikácie (docs/decisions.md, kap. 6) — vrstva S (server).

Každý test nesie ID správania zo špecifikácie; appku k tým istým ID skúša app/test/spec_pick_test.dart.
Oba dialekty, kontrolór invariantov po module (conftest)."""
import base64
import hashlib
import json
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


def _picker(w):
    """HTTP klient prihláseného skladníka (jano) na čítačke."""
    set_pin(w.db, "jano", "123456")
    client = TestClient(create_app(w.db))
    device = issue_token(w.db, "RF-01")
    r = client.post("/v1/auth/login", json={"login": "jano", "pin": "123456"},
                    headers={"Authorization": f"Bearer {device}"})
    assert r.status_code == 200, r.text
    return client, {"Authorization": f"Bearer {r.json()['token']}"}


def _order(w, qty=4, customer=None, **extra):
    doc = w.next_doc("SP")
    if customer:
        extra["ship_to"] = {"name": customer}
    extra.setdefault("lines", [("1", "X100", qty)])
    oid = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
               **extra)["order_id"]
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
    client, h = _picker(w)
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


def test_v_l3_done_order_open_parcel_stays_listed(stocked):
    """V-L3 (test #70 R2): vychystaná výdajka, ktorej balík ostal otvorený (Späť po poslednom kuse), ostane v mojom
    zozname hore ako „hotová · uzavri balík“, kým balík neuzavriem; detail vráti balík; po uzavretí zmizne.
    Časť delenej výdajky skúša test_order_parts."""
    w = stocked
    client, h = _picker(w)
    oid = _order(w, 1, customer="Autoservis Novák")
    s1 = _sscc()
    p1 = w.do("open_parcel", order_id=oid, sscc=s1, close_open=False)["parcel_id"]
    w.do("pick", task_id=w.task(_alloc(w, oid)), qty=1, parcel_id=p1)

    rows = client.get("/v1/work/pick/orders", headers=h).json()["rows"]
    (o,) = [x for x in rows if x["order_id"] == oid]
    assert (o["done"], o["mine"], o["open_parcel"], o["places"], o["customer"]) == (True, True, s1, 0,
                                                                                   "Autoservis Novák")
    assert rows.index(o) < next((i for i, x in enumerate(rows) if not x["mine"]), len(rows))   # hore
    assert all(x["done"] is False for x in rows if x["order_id"] != oid and x["places"] > 0)
    detail = client.get("/v1/work/pick", params={"order_id": oid}, headers=h).json()
    assert detail["rows"] == [] and detail["parcel"] == {"parcel_id": p1, "sscc": s1}

    r = client.post("/v1/commands/close_parcel", json={"step_id": str(uuid.uuid4()), "parcel_id": p1}, headers=h)
    assert r.status_code == 200, r.text
    rows = client.get("/v1/work/pick/orders", headers=h).json()["rows"]
    assert oid not in [x["order_id"] for x in rows]


def test_v_l4_urgent_order(stocked):
    """V-L4: prioritná výdajka (priorita nad bežnou 50) má v zozname príznak urgent a je hore pred bežnými."""
    w = stocked
    client, h = _picker(w)
    normal, urgent = _order(w, 1), _order(w, 1, priority=90)
    rows = client.get("/v1/work/pick/orders", headers=h).json()["rows"]
    flags = {x["order_id"]: x["urgent"] for x in rows}
    assert flags[normal] is False and flags[urgent] is True
    ids = [x["order_id"] for x in rows if not x["mine"]]
    assert ids.index(urgent) < ids.index(normal)


def test_v_o1_v_o3_order_overview(stocked):
    """V-O1 + V-O3: detail výdajky pre čítačku — balíky s počtom kusov a položiek (zrušené zvlášť podľa stavu),
    riadky s mernou jednotkou a otvorené rezervácie s miestom (čo ešte chýba a kde)."""
    w = stocked
    client, h = _picker(w)
    oid = _order(w, lines=[("1", "X100", 2), ("2", "X100", 3)])
    p1 = w.do("open_parcel", order_id=oid, sscc=_sscc(), close_open=False)["parcel_id"]
    with w.db.connect() as c:
        first = c.scalar(f"SELECT MIN(a.id) FROM {S}.allocation a JOIN {S}.outbound_line l ON l.id = a.outbound_line_id "
                         f"WHERE a.order_id = %(o)s AND l.line_no = '1'", {"o": oid})
    w.do("pick", task_id=w.task(first), qty=2, parcel_id=p1)
    w.do("close_parcel", parcel_id=p1)
    empty = w.do("open_parcel", order_id=oid, sscc=_sscc(), close_open=False)["parcel_id"]
    w.do("close_parcel", parcel_id=empty)                                 # prázdny → zrušený

    d = client.get(f"/v1/outbound-orders/{oid}", headers=h).json()
    parcels = {p["parcel_id"]: p for p in d["parcels"]}
    assert (parcels[p1]["status"], float(parcels[p1]["units"]), parcels[p1]["item_count"]) == ("closed", 2, 1)
    assert parcels[empty]["status"] == "cancelled" and parcels[empty]["item_count"] == 0
    lines = {str(ln["line_no"]): ln for ln in d["lines"]}
    assert lines["1"]["uom"] == "ks" and float(lines["1"]["qty_picked"]) == 2
    assert float(lines["2"]["qty_picked"]) == 0
    left = [a for a in d["allocations"] if a["line_id"] == lines["2"]["line_id"]]
    assert left and all(a["location_code"] for a in left)


def test_p1_2_p1_4_order_and_line_note(stocked):
    """P1.2, P1.4: poznámka výdajky z ERP (aj dlhá, s riadkami) a poznámka riadka prídu do skladu; čítačka ich dostane
    v zozname výdajok aj pri riadkoch vychystávania; nová verzia ich zmení, prázdna poznámka = žiadna."""
    w = stocked
    client, h = _picker(w)
    long_note = "Zákazník: zvolen denná\nvolať pred príchodom " + "x" * 3900
    oid = _order(w, lines=[("1", "X100", 1), ("2", "X100", 1)], note=long_note,
                 line_notes={"2": "  iba originál balenie  "})
    rows = {x["order_id"]: x for x in client.get("/v1/work/pick/orders", headers=h).json()["rows"]}
    assert rows[oid]["note"] == long_note
    pick = client.get("/v1/work/pick", headers=h, params={"order_id": oid}).json()
    assert pick["note"] == long_note                                      # pri otvorení výdajky
    assert sorted((x["line_note"] or "") for x in pick["rows"]) == ["", "iba originál balenie"]
    d = client.get(f"/v1/outbound-orders/{oid}", headers=h).json()
    assert d["note"] == long_note
    assert {str(ln["line_no"]): ln["note"] for ln in d["lines"]} == {"1": None, "2": "iba originál balenie"}

    w.do("change_outbound_order", order_id=oid, erp_version=2, lines=[("1", "X100", 1), ("2", "X100", 1)],
         note="   ", line_notes={"1": "zabaliť zvlášť"})
    d = client.get(f"/v1/outbound-orders/{oid}", headers=h).json()
    assert d["note"] is None
    assert {str(ln["line_no"]): ln["note"] for ln in d["lines"]} == {"1": "zabaliť zvlášť", "2": None}

    for bad in ({"note": "x" * 4001}, {"line_notes": {"1": "x" * 1001}}, {"line_notes": {"9": "neznámy riadok"}}):
        with pytest.raises(DomainError) as e:
            _order(w, **bad)
        assert e.value.code == "bad_payload", bad


def test_p3_3_other_item_codes_search(stocked):
    """P3.3: artikel má ďalšie kódy s druhom (katalóg, PLU, OE, TecDoc, zákaznícky…) z ERP; hľadá sa podľa
    ktoréhokoľvek (aj SKU, EAN), bez medzier a pomlčiek a bez ohľadu na veľké písmená. Jeden OE kód môže mať viac
    artiklov — hľadanie ich vráti všetky; sken v krokoch práce (/v1/items) ostáva iba SKU a čiarový kód."""
    w = stocked
    client, h = _picker(w)
    with w.db.connect() as c:
        name = c.scalar(f"SELECT i.name FROM {S}.item i JOIN {S}.erp_item_ref r ON r.item_id = i.id "
                        "WHERE r.erp_system_id = %(e)s AND r.erp_code = 'X100'", {"e": w.erp})
    x = w.do("upsert_item", erp_system_id=w.erp, erp_code="X100", sku="X100", name=name,
             other_codes={"oe": ["1K0 615-301.AA", "1k0615301aa"], "plu": ["4711"], "tecdoc": ["TD 99"]})["item_id"]
    y = w.do("upsert_item", erp_system_id=w.erp, erp_code="P3-OE", sku="P3-OE", name="Kotúč druhý výrobca",
             other_codes={"oe": ["1K0615301AA"], "customer": ["ZK-12"]})["item_id"]

    def found(code):
        r = client.get("/v1/items/search", headers=h, params={"code": code})
        assert r.status_code == 200, r.text
        return {(x["item_id"], x["matched_kind"]) for x in r.json()["rows"]}

    assert found("1k0-615 301aa") == {(x, "oe"), (y, "oe")}
    assert found("4711") == {(x, "plu")}
    assert found("td99") == {(x, "tecdoc")}
    assert found("X100") == {(x, "sku")}
    assert found("nič-také") == set()
    assert client.get("/v1/items", headers=h, params={"code": "4711"}).json()["rows"] == []   # sken: nie

    d = client.get(f"/v1/items/{x}", headers=h).json()
    assert d["codes"] == [{"kind": "oe", "code": "1K0615301AA"}, {"kind": "plu", "code": "4711"},
                          {"kind": "tecdoc", "code": "TD99"}]
    w.do("upsert_item", erp_system_id=w.erp, erp_code="X100", sku="X100", name=name)       # bez kódov: ostanú
    assert len(client.get(f"/v1/items/{x}", headers=h).json()["codes"]) == 3
    w.do("upsert_item", erp_system_id=w.erp, erp_code="X100", sku="X100", name=name, other_codes={"plu": ["4711"]})
    assert client.get(f"/v1/items/{x}", headers=h).json()["codes"] == [{"kind": "plu", "code": "4711"}]

    for bad in ({"OE!": ["1"]}, {"oe": ["x" * 65]}, {"oe": [" - "]}, {"oe": "1K0"}):
        with pytest.raises(DomainError) as e:
            w.do("upsert_item", erp_system_id=w.erp, erp_code="X100", sku="X100", name=name, other_codes=bad)
        assert e.value.code == "bad_payload", bad


def test_p3_2_info_recent_movements(stocked):
    """P3.2 (obrazovka Info): posledné pohyby artikla alebo miesta (/v1/movements), najnovšie prvé — druh, množstvo,
    odkiaľ, kam a miesto nálepky (from/to_place_code), kedy (kto — iba vybrané roly, K23). Bez artikla
    aj miesta sa nedá (celý sklad nie je „info“)."""
    w = stocked
    client, h = _picker(w)
    with w.db.connect() as c:
        x = c.scalar(f"SELECT item_id FROM {S}.erp_item_ref WHERE erp_system_id = %(e)s AND erp_code = 'X100'",
                     {"e": w.erp})

    def moves(**q):
        r = client.get("/v1/movements", headers=h, params=q)
        assert r.status_code == 200, r.text
        return r.json()["rows"]

    by_item = moves(item_id=x)
    assert by_item and all(m["item_id"] == x and m["item_name"] for m in by_item)
    assert [m["movement_id"] for m in by_item] == sorted((m["movement_id"] for m in by_item), reverse=True)
    assert any(m["to_place_code"] == "A-01" for m in by_item)
    assert {"kind", "qty", "uom", "occurred_at", "from_place_code", "to_place_code"} <= set(by_item[0])
    by_place = moves(location_id=w.a1)
    assert by_place and all("A-01" in (m["from_place_code"], m["to_place_code"]) for m in by_place)
    assert len(moves(item_id=x, limit=1)) == 1
    assert client.get("/v1/movements", headers=h).status_code == 422


JPEG = b"\xff\xd8\xff\xe0" + b"spec17" * 20
PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 40


def test_v_k6_item_detail_names_images(stocked):
    """V-K6: detail tovaru pre čítačku — kód, EAN, názov v inom jazyku (z ERP pri artikli), fotky (z ERP
    samostatným príkazom; tá istá fotka znova nič nemení, zlý obsah sa odmietne, None zmaže)."""
    w = stocked
    client, h = _picker(w)
    with w.db.connect() as c:
        item = c.scalar(f"SELECT item_id FROM {S}.erp_item_ref WHERE erp_system_id = %(e)s AND erp_code = 'X100'",
                        {"e": w.erp})
        name = c.scalar(f"SELECT name FROM {S}.item WHERE id = %(i)s", {"i": item})
    up = dict(erp_system_id=w.erp, erp_code="X100", sku="X100", name=name)
    w.do("upsert_item", **up, names={"en": "Brake pads", "hu": "Fékbetét"})
    w.do("upsert_item", **up, names={"en": " Brake pads front ", "de": ""})       # celý zoznam: hu a de preč
    w.do("upsert_item", **up)                                                       # bez names: nemení
    with pytest.raises(DomainError) as e:
        w.do("upsert_item", **up, names={"english": "x"})
    assert e.value.code == "bad_payload"

    b64 = base64.b64encode
    r = w.do("set_item_image", erp_system_id=w.erp, erp_code="X100", content_type="image/jpeg",
             data_base64=b64(JPEG).decode())
    assert r["changed"] and r["sha256"] == hashlib.sha256(JPEG).hexdigest()
    assert w.do("set_item_image", erp_system_id=w.erp, erp_code="X100", content_type="image/jpeg",
                data_base64=b64(JPEG).decode())["changed"] is False
    w.do("set_item_image", erp_system_id=w.erp, erp_code="X100", seq=2, content_type="image/png",
         data_base64=b64(PNG).decode())
    for bad in (dict(content_type="image/png", data_base64=b64(JPEG).decode()),     # obsah nie je PNG
                dict(content_type="image/gif", data_base64=b64(JPEG).decode()),
                dict(content_type="image/jpeg", data_base64="nie base64!"),
                dict(content_type="image/jpeg", data_base64=b64(JPEG).decode(), seq=21)):
        with pytest.raises(DomainError) as e:
            w.do("set_item_image", erp_system_id=w.erp, erp_code="X100", **bad)
        assert e.value.code == "bad_payload", bad

    d = client.get(f"/v1/items/{item}", headers=h).json()
    assert d["sku"] == "X100" and "X100" in d["erp_codes"]
    assert d["names"] == {"en": "Brake pads front"}
    assert [(i["seq"], i["content_type"], i["size_bytes"]) for i in d["images"]] == [
        (1, "image/jpeg", len(JPEG)), (2, "image/png", len(PNG))]
    r = client.get(f"/v1/items/{item}/images/1", headers=h)
    assert (r.status_code, r.content, r.headers["content-type"]) == (200, JPEG, "image/jpeg")
    etag = r.headers["etag"]
    assert client.get(f"/v1/items/{item}/images/1", headers={**h, "If-None-Match": etag}).status_code == 304
    assert client.get(f"/v1/items/{item}/images/3", headers=h).status_code == 404

    w.do("set_item_image", erp_system_id=w.erp, erp_code="X100", seq=2)          # bez obsahu = zmaž
    assert [i["seq"] for i in client.get(f"/v1/items/{item}", headers=h).json()["images"]] == [1]
    # skladník fotky nemení (iba adaptér ERP a kancelária)
    r = client.post("/v1/commands/set_item_image", headers=h, json={
        "step_id": str(uuid.uuid4()), "erp_system_id": w.erp, "erp_code": "X100", "seq": 1})
    assert r.status_code == 403, r.text


def test_v_p1_v_p2_pack_qty_critical(stocked):
    """V-P1, V-P2, V-P3: kusy v balení a príznak kritická nastaví vedúci (ERP ich často nemá); ERP ich nemení, keď ich
    nepošle; skladník ich vidí pri riadku vychystávania aj v detaile tovaru, ale nastaviť ich nesmie."""
    w = stocked
    client, h = _picker(w)
    with w.db.connect() as c:
        item = c.scalar(f"SELECT item_id FROM {S}.erp_item_ref WHERE erp_system_id = %(e)s AND erp_code = 'X100'",
                        {"e": w.erp})
        name = c.scalar(f"SELECT name FROM {S}.item WHERE id = %(i)s", {"i": item})
    r = w.do("set_item_handling", item_id=item, pack_qty=8, critical=True)
    assert (float(r["pack_qty"]), r["critical"]) == (8, True)
    w.do("upsert_item", erp_system_id=w.erp, erp_code="X100", sku="X100", name=name)   # z ERP bez nich: ostanú
    oid = _order(w, qty=8)
    rows = client.get("/v1/work/pick", headers=h, params={"order_id": oid}).json()["rows"]
    assert rows and all((float(x["pack_qty"]), x["critical"]) == (8, True) for x in rows)
    d = client.get(f"/v1/items/{item}", headers=h).json()
    assert (float(d["pack_qty"]), d["critical"]) == (8, True)

    for bad in (0, -1, "osem", 10 ** 7):
        with pytest.raises(DomainError) as e:
            w.do("set_item_handling", item_id=item, pack_qty=bad, critical=True)
        assert e.value.code == "bad_qty", bad
    with pytest.raises(DomainError) as e:
        w.do("set_item_handling", item_id=10 ** 9, pack_qty=None, critical=False)
    assert e.value.code == "not_found"
    r = client.post("/v1/commands/set_item_handling", headers=h, json={
        "step_id": str(uuid.uuid4()), "item_id": item, "pack_qty": None, "critical": False})
    assert r.status_code == 403, r.text

    r = w.do("set_item_handling", item_id=item, pack_qty=None, critical=False)        # None = bez balenia
    assert (r["pack_qty"], r["critical"]) == (None, False)
    rows = client.get("/v1/work/pick", headers=h, params={"order_id": oid}).json()["rows"]
    assert all((x["pack_qty"], x["critical"]) == (None, False) for x in rows)


def test_p4_2_short_reason_codebook(stocked):
    """P4.2: spôsob manka (nenašiel som / menej na mieste) je povinný; skladník k nemu voliteľne pridá dôvod
    z číselníka, ktorý vedie vedúci. Dôvod je pri riadku výdajky (čítačka, web) a v signáli miesta; neaktívny ani
    neznámy dôvod sa nepoužije; skladník číselník nemení."""
    w = stocked
    client, h = _picker(w)
    assert w.do("upsert_short_reason", ctx=w.boss_ctx, code="damaged", name=" Poškodené ") == \
        {"code": "DAMAGED", "created": True}
    assert w.do("upsert_short_reason", ctx=w.boss_ctx, code="OLD", name="Starý", is_active=False)["created"]
    rows = client.get("/v1/short-reasons", headers=h).json()["rows"]
    assert {r["code"]: r["name"] for r in rows} == {"DAMAGED": "Poškodené"}            # neaktívny sa neponúkne
    assert w.do("upsert_short_reason", ctx=w.boss_ctx, code="DAMAGED", name="Poškodený tovar") == \
        {"code": "DAMAGED", "created": False}
    for bad in ({"code": "", "name": "x"}, {"code": "X", "name": "  "}, {"code": "Y" * 21, "name": "x"}):
        with pytest.raises(DomainError) as e:
            w.do("upsert_short_reason", ctx=w.boss_ctx, **bad)
        assert e.value.code == "bad_reason", bad
    r = client.post("/v1/commands/upsert_short_reason", headers=h,
                    json={"step_id": str(uuid.uuid4()), "code": "LAZY", "name": "Nechcelo sa mi"})
    assert r.status_code == 403, r.text

    w.received_stock("Y200", 3, to=w.a2)
    oid = _order(w, lines=[("1", "Y200", 2)])
    task = w.task(_alloc(w, oid))
    for bad in ("OLD", "NOPE"):
        with pytest.raises(DomainError) as e:
            w.do("pick_short", task_id=task, reason="not_found", short_reason=bad)
        assert e.value.code == "bad_reason", bad
    r = client.post("/v1/commands/pick_short", headers=h, json={
        "step_id": str(uuid.uuid4()), "task_id": task, "location_id": w.a2, "reason": "not_found",
        "short_reason": "damaged"})
    assert r.status_code == 200, r.text
    (ln,) = client.get(f"/v1/outbound-orders/{oid}", headers=h).json()["lines"]
    assert (ln["short_reason"], ln["short_reason_name"]) == ("DAMAGED", "Poškodený tovar")
    with w.db.connect() as c:
        assert c.scalar(f"SELECT note FROM {S}.stock_signal WHERE location_id = %(l)s AND item_id = %(i)s "
                        "AND kind = 'not_found' ORDER BY id DESC", {"l": w.a2, "i": w.y}) == "DAMAGED"
    # bez dôvodu ako doteraz — dôvod je navyše, nie povinný (A-02 je na prepočítanie, tovar leží aj na A-03)
    w.received_stock("Y200", 1, to=w.a3)
    oid2 = _order(w, lines=[("1", "Y200", 1)])
    w.do("pick_short", task_id=w.task(_alloc(w, oid2)), reason="not_found")
    (ln,) = client.get(f"/v1/outbound-orders/{oid2}", headers=h).json()["lines"]
    assert (ln["short_reason"], ln["short_reason_name"]) == (None, None)


def test_p9_1_manual_priority(stocked):
    """P9.1, P9.6: kancelária alebo vedúci ručne zmení prioritu výdajky; zapíše sa kto a kedy; čítačka ju hneď vidí
    (V-L4). Ďalšia verzia z ERP ručnú prioritu neprepíše, výdajke bez ručnej zmeny ju ERP mení ďalej. Zrušenie =
    späť na bežnú 50. Skladník prioritu nemení; zrušená výdajka sa už nemení."""
    w = stocked
    client, h = _picker(w)

    def prio(oid):
        with w.db.connect() as c:
            return c.one(f"SELECT priority, priority_set_by, priority_set_at FROM {S}.outbound_order "
                         "WHERE id = %(o)s", {"o": oid})

    def urgent(oid):
        return {x["order_id"]: x["urgent"] for x in client.get("/v1/work/pick/orders", headers=h).json()["rows"]}[oid]

    oid, other = _order(w, 1), _order(w, 1)
    assert prio(oid).priority_set_by is None and urgent(oid) is False
    assert w.do("set_order_priority", ctx=w.boss_ctx, order_id=oid,
                priority=80) == {"order_id": oid, "priority": 80, "manual": True}
    o = prio(oid)
    assert (o.priority, o.priority_set_by) == (80, w.boss) and o.priority_set_at is not None
    assert urgent(oid) is True

    w.do("change_outbound_order", order_id=oid, erp_version=2, lines=[("1", "X100", 1)], priority=20)
    assert prio(oid).priority == 80                                           # ručná má prednosť
    w.do("change_outbound_order", order_id=other, erp_version=2, lines=[("1", "X100", 1)], priority=70)
    assert (prio(other).priority, prio(other).priority_set_by) == (70, None)  # bez ručnej zmeny platí ERP

    w.do("set_order_priority", ctx=w.boss_ctx, order_id=oid, priority=50)     # ručne bežná: stále ručná
    assert (prio(oid).priority, urgent(oid)) == (50, False) and prio(oid).priority_set_by == w.boss
    # zrušenie ručnej priority: platí znova ERP — posledná verzia poslala 20, ďalšia verzia ju zas mení
    assert w.do("set_order_priority", ctx=w.boss_ctx, order_id=oid) == {"order_id": oid, "priority": 20,
                                                                         "manual": False}
    o = prio(oid)
    assert (o.priority, o.priority_set_by, o.priority_set_at) == (20, None, None)
    w.do("change_outbound_order", order_id=oid, erp_version=3, lines=[("1", "X100", 1)], priority=80)
    assert (prio(oid).priority, urgent(oid)) == (80, True)
    with w.db.connect() as c:                                                 # kto a kedy aj pri zrušení
        log = [json.loads(p) if isinstance(p, str) else p for p in c.column(
            f"SELECT payload FROM {S}.event_log WHERE event_type = 'order_priority' AND user_id = %(u)s "
            "ORDER BY occurred_at, id", {"u": w.boss})]
    assert [(x["order_id"], x["priority"], x["manual"]) for x in log] == [(oid, 80, True), (oid, 50, True),
                                                                         (oid, 20, False)]
    third = _order(w, 1, priority=80)
    w.do("set_order_priority", ctx=w.boss_ctx, order_id=third, priority=20)
    w.do("set_order_priority", ctx=w.boss_ctx, order_id=third)
    assert (prio(third).priority, urgent(third)) == (80, True)                # späť na prioritu z ERP

    for bad in (-1, 101):
        with pytest.raises(DomainError) as e:
            w.do("set_order_priority", ctx=w.boss_ctx, order_id=oid, priority=bad)
        assert e.value.code == "bad_payload", bad
    r = client.post("/v1/commands/set_order_priority", headers=h,
                    json={"step_id": str(uuid.uuid4()), "order_id": oid, "priority": 90})
    assert r.status_code == 403, r.text
    w.do("cancel_order", ctx=w.boss_ctx, order_id=other, reason="zákazník zrušil")
    with pytest.raises(DomainError) as e:
        w.do("set_order_priority", ctx=w.boss_ctx, order_id=other, priority=80)
    assert e.value.code == "bad_state"


def test_upgrade_pick17(stocked):
    """Existujúca databáza dostane prechod parcel cancelled → open príkazom upgrade-pick17; opakovanie nič nemení."""
    w = stocked
    with w.db.begin() as c:
        c.execute(f"DELETE FROM {S}.status_transition WHERE entity = 'parcel' AND from_status = 'cancelled'")
        c.execute(f"DELETE FROM {S}.item_image")
        c.execute(f"DROP TABLE {S}.item_image")
        c.execute(f"ALTER TABLE {S}.item DROP CONSTRAINT item_pack_qty_check")
        if w.db.dialect == "mssql":                      # stĺpec s predvolenou hodnotou má na nej obmedzenie
            dflt = c.scalar("SELECT d.name FROM sys.default_constraints d JOIN sys.columns k ON k.object_id = "
                            "d.parent_object_id AND k.column_id = d.parent_column_id WHERE d.parent_object_id = "
                            "OBJECT_ID('stowmesh.item') AND k.name = 'critical'")
            c.execute(f"ALTER TABLE {S}.item DROP CONSTRAINT {dflt}")
        c.execute(f"ALTER TABLE {S}.item DROP COLUMN pack_qty")
        c.execute(f"ALTER TABLE {S}.item DROP COLUMN critical")
        c.execute(f"ALTER TABLE {S}.outbound_line DROP COLUMN note")
        c.execute(f"DROP TABLE {S}.item_code")
        c.execute(f"ALTER TABLE {S}.outbound_line DROP CONSTRAINT outbound_line_short_reason_fkey")
        c.execute(f"ALTER TABLE {S}.outbound_line DROP COLUMN short_reason")
        c.execute(f"DROP TABLE {S}.short_reason")
        c.execute(f"ALTER TABLE {S}.outbound_order DROP CONSTRAINT outbound_order_priority_set_by_fkey")
        c.execute(f"ALTER TABLE {S}.outbound_order DROP COLUMN priority_set_by")
        c.execute(f"ALTER TABLE {S}.outbound_order DROP COLUMN priority_set_at")
        c.execute(f"ALTER TABLE {S}.outbound_order DROP CONSTRAINT outbound_order_erp_priority_check")
        c.execute(f"ALTER TABLE {S}.outbound_order DROP COLUMN erp_priority")
        c.execute(f"ALTER TABLE {S}.parcel DROP CONSTRAINT parcel_order_part_id_fkey")      # V-D1–V-D3
        c.execute(f"ALTER TABLE {S}.parcel DROP COLUMN order_part_id")
        c.execute(f"DROP TABLE {S}.order_part")
        c.execute(f"ALTER TABLE {S}.zone DROP CONSTRAINT zone_ck2")
        c.execute(f"ALTER TABLE {S}.zone DROP COLUMN pick_area")
        c.execute(f"DROP TABLE {S}.parcel_check")                                         # V-C1
    assert upgrade_pick17(w.db) == ["item_image", "item_code", "short_reason", "item.pack_qty, item.critical",
                                    "outbound_line.note", "outbound_line.short_reason",
                                    "outbound_order.priority_set_by", "outbound_order.erp_priority",
                                    "zone.pick_area", "order_part",
                                    "parcel.order_part_id", "parcel_check", "parcel: cancelled -> open"]
    assert upgrade_pick17(w.db) == []
    with w.db.connect() as c:
        assert c.scalar(f"SELECT COUNT(*) FROM {S}.status_transition WHERE entity = 'parcel' "
                        "AND from_status = 'cancelled' AND to_status = 'open'") == 1
