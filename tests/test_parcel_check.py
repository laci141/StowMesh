"""Kontrola balíka (docs/decisions.md, V-C1; Peter 18.12.2026) — vrstva S.

Skladník preskenuje svoj balík naslepo (len artikle alebo s počtom), kancelária zadá kontrolu komukoľvek; rozdiel
je iba upozornenie (zásoba sa nemení), zabalenie a odoslanie blokuje nastavenie parcel_check_block."""
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from stowmesh.api import create_app
from stowmesh.api.auth import issue_token, set_pin
from stowmesh.core import Ctx
from stowmesh.domain import DomainError

from tests.conftest import _insert, ins
from tests.test_web import Web

S = "stowmesh"


def _sscc():
    return f"77{uuid.uuid4().int % 10**16:016d}"


def _login(w, login, device):
    set_pin(w.db, login, "123456")
    client = TestClient(create_app(w.db))
    r = client.post("/v1/auth/login", json={"login": login, "pin": "123456"},
                    headers={"Authorization": f"Bearer {issue_token(w.db, device)}"})
    assert r.status_code == 200, r.text
    return client, {"Authorization": f"Bearer {r.json()['token']}"}


@pytest.fixture(scope="module")
def packed(world):
    """Jano vychystal 3 × X a 2 × Y do jedného balíka a uzavrel ho; Fero je iný skladník."""
    w = world
    with w.db.begin() as c:
        w.fero = ins(c, "app_user", login="fero", display_name="Fero")
        _insert(c, "user_role", dict(user_id=w.fero, role="picker"), returning=False)
        w.dev2 = ins(c, "device", code="RF-02", kind="scanner")
    w.fero_ctx = Ctx(user_id=w.fero, device_id=w.dev2)
    w.received_stock("X100", 10, to=w.a1)
    w.received_stock("Y200", 10, to=w.a2)
    doc = w.next_doc("PD")
    w.oid = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
                 lines=[("1", "X100", 3), ("2", "Y200", 2)])["order_id"]
    w.do("allocate", order_id=w.oid)
    w.do("release", order_id=w.oid)
    w.sscc = _sscc()
    w.parcel = w.do("open_parcel", order_id=w.oid, sscc=w.sscc)["parcel_id"]
    with w.db.connect() as c:
        allocs = c.all(f"SELECT id, qty FROM {S}.allocation WHERE order_id = %(o)s AND status = 'open' ORDER BY id",
                       {"o": w.oid})
    for a in allocs:
        w.do("pick", **w.at(a.id), qty=a.qty, parcel_id=w.parcel)
    w.do("close_parcel", parcel_id=w.parcel)
    return w


def _check(w, mode, counts, ctx=None, **kw):
    return w.do("finish_parcel_check", ctx=ctx, parcel_id=w.parcel, mode=mode,
                counts=[{"item_id": i, "qty": q} for i, q in counts], **kw)


def _stock_in_parcel(w):
    with w.db.connect() as c:
        return c.scalar(f"SELECT SUM(qty) FROM {S}.stock WHERE parcel_id = %(p)s", {"p": w.parcel})


def test_k5_own_parcel_items_and_qty(packed):
    """Vlastný balík: režim „len artikle“ stačí každý druh raz (počet sa neporovná); režim s počtom nájde
    nesediaci počet. Rozdiel zásobu nezmení a bez nastavenia nič neblokuje."""
    w = packed
    r = _check(w, "items", [(w.x, 1), (w.y, 1)])
    assert (r["status"], r["missing"], r["extra"], r["qty"], r["ok_items"]) == ("ok", [], [], [], 2)
    r = _check(w, "qty", [(w.x, 2), (w.x, 1), (w.y, 1)])               # X dvakrát po sebe = spolu 3
    assert r["status"] == "diff" and r["blocked"] is False
    assert [(d["sku"], Decimal(d["expected"]), Decimal(d["counted"])) for d in r["qty"]] == [("Y-200", 2, 1)]
    assert _stock_in_parcel(w) == 5                                    # nič sa neopravilo


def test_k5_foreign_parcel_needs_assignment(packed):
    """Cudzí balík skladník sám neskontroluje; kancelária mu ho zadá — potom áno. Kontrola bez rozdielu
    vyrieši starší rozdiel balíka. Druhé zadanie toho istého balíka a skladník ako zadávateľ nie."""
    w = packed
    with pytest.raises(DomainError) as e:
        _check(w, "items", [(w.x, 1), (w.y, 1)], ctx=w.fero_ctx)
    assert e.value.code == "forbidden"
    k = w.do("assign_parcel_check", ctx=w.clerk_ctx, parcel_id=w.parcel, mode="qty", user_id=w.fero,
             note="veľa odmietnutých skenov")["check_id"]
    with pytest.raises(DomainError) as e:
        w.do("assign_parcel_check", ctx=w.clerk_ctx, parcel_id=w.parcel, mode="items")
    assert e.value.code == "duplicate"
    with pytest.raises(DomainError) as e:                              # zadaná je s počtom
        _check(w, "items", [(w.x, 1)], ctx=w.fero_ctx, check_id=k)
    assert e.value.code == "invalid_value"
    r = _check(w, "qty", [(w.x, 3), (w.y, 2)], ctx=w.fero_ctx, check_id=k)
    assert (r["check_id"], r["status"]) == (k, "ok")
    with w.db.connect() as c:
        rows = c.all(f"SELECT status, resolve_note FROM {S}.parcel_check WHERE parcel_id = %(p)s ORDER BY id",
                     {"p": w.parcel})
        assert [x.status for x in rows] == ["ok", "resolved", "ok"]
        assert rows[1].resolve_note == f"Kontrola {k} bez rozdielu"
        assert c.scalar(f"SELECT COUNT(*) FROM {S}.event_log WHERE event_type = 'parcel_check'") >= 4
    with pytest.raises(DomainError) as e:                              # hotovú kontrolu už nie
        _check(w, "qty", [(w.x, 3), (w.y, 2)], ctx=w.fero_ctx, check_id=k)
    assert e.value.code == "bad_state"


def test_k5_block_until_resolved(packed):
    """parcel_check_block = 1: balík s rozdielom (chýba Y, neznámy kód navyše) sa nezabalí, kým kancelária
    rozdiel nevyrieši s dôvodom. Zadaná a nerobená kontrola sa vyriešením zruší."""
    w = packed
    w.set("parcel_check_block", "1")
    try:
        r = _check(w, "items", [(w.x, 1)], codes=["4006381333931", " 4006381333931 "])
        assert (r["status"], r["blocked"]) == ("diff", True)
        assert [d["sku"] for d in r["missing"]] == ["Y-200"] and r["unknown"] == ["4006381333931"]
        with pytest.raises(DomainError) as e:
            w.do("pack_order", ctx=w.boss_ctx, order_id=w.oid)
        assert (e.value.code, e.value.data) == ("parcel_check_diff", {"sscc": [w.sscc]})
        with pytest.raises(DomainError) as e:
            w.do("resolve_parcel_check", ctx=w.clerk_ctx, check_id=r["check_id"], note="  ")
        assert e.value.code == "reason_required"
        assert w.do("resolve_parcel_check", ctx=w.clerk_ctx, check_id=r["check_id"],
                    note="Y bol pod X, prekontrolované")["status"] == "resolved"
        k = w.do("assign_parcel_check", ctx=w.clerk_ctx, parcel_id=w.parcel)["check_id"]
        assert w.do("resolve_parcel_check", ctx=w.boss_ctx, check_id=k, note="netreba")["status"] == "cancelled"
        assert w.do("pack_order", ctx=w.boss_ctx, order_id=w.oid)["status"] == "confirmed"
    finally:
        w.set("parcel_check_block", "0")


def test_k5_api(packed):
    """Čítačka: zadané kontroly (moje prvé, potom pre kohokoľvek), kontroly balíka v detaile balíka a výdajky;
    skladník kontrolu nezadá."""
    w = packed
    k1 = w.do("assign_parcel_check", ctx=w.clerk_ctx, parcel_id=w.parcel, mode="items")["check_id"]
    fero, hf = _login(w, "fero", "RF-02")
    rows = fero.get("/v1/work/parcel-checks", headers=hf).json()["rows"]
    assert [(r["check_id"], r["sscc"], r["mine"], r["mode"]) for r in rows] == [(k1, w.sscc, False, "items")]
    p = fero.get(f"/v1/parcels/{w.sscc}", headers=hf).json()
    assert p["checks"][0]["check_id"] == k1 and p["checks"][0]["created_name"] == "Účtáreň"
    assert [c["status"] for c in p["checks"][1:4]] == ["cancelled", "resolved", "ok"]
    o = fero.get(f"/v1/outbound-orders/{w.oid}", headers=hf).json()
    assert o["parcels"][0]["checks"][0]["status"] == "assigned"
    r = fero.post("/v1/commands/assign_parcel_check", headers=hf,
                  json={"step_id": str(uuid.uuid4()), "parcel_id": w.parcel})
    assert r.status_code == 403
    r = fero.post("/v1/commands/finish_parcel_check", headers=hf,
                  json={"step_id": str(uuid.uuid4()), "parcel_id": w.parcel, "mode": "items", "check_id": k1,
                        "counts": [{"item_id": w.x, "qty": 1}, {"item_id": w.y, "qty": 1}]})
    assert r.status_code == 200 and r.json()["status"] == "ok", r.text
    assert fero.get("/v1/work/parcel-checks", headers=hf).json()["rows"] == []


def test_my_history(packed):
    """Moja história (Peter 18.12.): skladník vidí svoje vychystané kusy (výdajka, miesto, balík), uzavretý balík
    s obsahom a „Nenašiel som“, od najnovšieho; iný skladník tie isté riadky nevidí."""
    w = packed
    with w.db.begin() as c:
        sig = ins(c, "stock_signal", warehouse_id=w.wh, location_id=w.a1, item_id=w.x, kind="not_found",
                  weight=3, user_id=w.worker, device_id=w.device)
    jano, hj = _login(w, "jano", "RF-01")
    r = jano.get("/v1/work/my-history", headers=hj)
    assert r.status_code == 200, r.text
    rows = r.json()["rows"]
    picks = [x for x in rows if x["type"] == "move" and x["kind"] == "pick" and x["sscc"] == w.sscc]
    assert sorted((x["sku"], Decimal(x["qty"])) for x in picks) == [("X-100", 3), ("Y-200", 2)]
    with w.db.connect() as c:
        doc = c.scalar(f"SELECT erp_doc_no FROM {S}.outbound_order WHERE id = %(o)s", {"o": w.oid})
    assert {x["doc_no"] for x in picks} == {doc} and {x["from_place_code"] for x in picks} != {None}
    parcel = next(x for x in rows if x["type"] == "parcel" and x["sscc"] == w.sscc)
    assert parcel["parcel_status"] == "closed" and parcel["doc_no"] == doc
    assert [(g["sku"], Decimal(g["qty"])) for g in parcel["goods"]] == [("X-100", 3), ("Y-200", 2)]
    assert rows.index(parcel) < min(rows.index(x) for x in picks)          # uzavretie je novšie než kusy
    signal = next(x for x in rows if x["type"] == "signal" and x["id"] == sig)
    assert signal["kind"] == "not_found" and signal["sku"] == "X-100"
    assert rows.index(signal) < rows.index(parcel)
    fero, hf = _login(w, "fero", "RF-02")
    other = fero.get("/v1/work/my-history", headers=hf).json()["rows"]
    assert not any(x.get("sscc") == w.sscc or (x["type"] == "signal" and x["id"] == sig) for x in other)
    later = jano.get("/v1/work/my-history", headers=hj, params={"since": "2999-01-01T00:00:00+00:00"}).json()
    assert later["rows"] == []


def test_k5_web(packed):
    """Web: na detaile výdajky kancelária zadá kontrolu balíka (režim, komu, prečo), vidí výsledok kontroly
    (čo chýba, čo je navyše) a rozdiel vyrieši s poznámkou."""
    w = packed
    web = Web(w)
    c = web.client()
    assert web.login(c, "web_kancel", "246810").status_code == 303
    page = c.get(f"/web/orders/{w.oid}").text
    assert "Dať na kontrolu" in page and "ktokoľvek zo skladu" in page
    form = {"csrf": c.cookies.get("sm_csrf"), "step": str(uuid.uuid4()), "action": "check_assign",
            "parcel_id": str(w.parcel), "mode": "qty", "user_id": str(w.fero), "note": "zmätok pri vychystávaní"}
    r = c.post(f"/web/orders/{w.oid}", data=form)
    assert r.status_code == 303 and "done=check" in r.headers["location"]
    page = c.get(f"/web/orders/{w.oid}").text
    assert "Čaká na kontrolu" in page and "zmätok pri vychystávaní" in page and "Fero" in page
    with w.db.connect() as conn:
        k = conn.scalar(f"SELECT id FROM {S}.parcel_check WHERE parcel_id = %(p)s AND status = 'assigned'",
                        {"p": w.parcel})
    r = _check(w, "qty", [(w.x, 3), (w.y, 4)], ctx=w.fero_ctx, check_id=k, codes=["ABC-1"])
    assert r["status"] == "diff"
    page = c.get(f"/web/orders/{w.oid}").text
    assert f'id="check-{k}"' in page and "Rozdiel pri kontrole" in page
    assert "Y-200: má byť 2, napočítané 4" in page and "neznámy kód ABC-1" in page
    form = {"csrf": c.cookies.get("sm_csrf"), "step": str(uuid.uuid4()), "action": "check_resolve",
            "check_id": str(k), "note": ""}
    assert c.post(f"/web/orders/{w.oid}", data=form).status_code == 409             # bez poznámky nie
    form["note"] = "prepočítané, Y sú 2"
    r = c.post(f"/web/orders/{w.oid}", data=form)
    assert r.status_code == 303 and "done=check_resolved" in r.headers["location"]
    page = c.get(f"/web/orders/{w.oid}").text
    assert "Rozdiel vyriešený" in page and "prepočítané, Y sú 2" in page
    # nastavenie skladu: blokovať balík s rozdielom (stránka Celky vychystávania)
    page = c.get(f"/web/pick-areas?warehouse={w.wh}").text
    assert 'id="parcel-check"' in page and 'value="0" selected' in page
    r = c.post("/web/pick-areas", data={"csrf": c.cookies.get("sm_csrf"), "step": str(uuid.uuid4()),
                                        "warehouse": str(w.wh), "what": "parcel_check", "parcel_check_block": "1"})
    assert r.status_code == 303
    assert 'value="1" selected' in c.get(f"/web/pick-areas?warehouse={w.wh}").text
    w.set("parcel_check_block", "0")
    # Z30: hranica otázky na zostatok (tá istá stránka); záporná hodnota sa odmietne
    assert 'name="low_qty_confirm" value="3"' in c.get(f"/web/pick-areas?warehouse={w.wh}").text
    post = lambda v: c.post("/web/pick-areas", data={"csrf": c.cookies.get("sm_csrf"), "step": str(uuid.uuid4()),
                                                     "warehouse": str(w.wh), "what": "low_qty", "low_qty_confirm": v})
    assert post("1").status_code == 303
    assert 'name="low_qty_confirm" value="1"' in c.get(f"/web/pick-areas?warehouse={w.wh}").text
    assert post("-1").status_code == 400
    w.set("low_qty_confirm", "3")
