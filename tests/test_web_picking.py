"""Tabuľa vychystávania na webe (docs/decisions.md: K-1, K-3): výdajky po stavoch s firmou, prioritou,
termínom, skladníkom, priebehom, balíkmi a časom od začatia; Problémy — manko, „Nenašiel som“, rozrobené dlhšie
ako N hodín, chyby prenosu do ERP aj z ERP."""
import json
import re
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from stowmesh.api.auth import set_pin
from stowmesh.core import Ctx, setting
from stowmesh.domain import _insert
from stowmesh.inbox import accept
from tests.test_web import Web

S = "stowmesh"


def _order(w, qty, **extra):
    doc = w.next_doc("TB")
    oid = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
               lines=[("1", "X100", qty)], **extra)["order_id"]
    w.do("allocate", order_id=oid)
    return oid, doc


def _alloc(w, oid):
    with w.db.connect() as c:
        return c.scalar(f"SELECT MIN(id) FROM {S}.allocation WHERE order_id = %(o)s AND status = 'open'", {"o": oid})


def _section(html, sid):
    m = re.search(rf'<section id="{sid}".*?</section>', html, re.S)
    return m.group(0) if m else ""


@pytest.fixture(scope="module")
def tb(world):
    w = world
    w.received_stock("X100", 30, to=w.a1)
    w.web = Web(w)
    w.c = w.web.client()
    assert w.web.login(w.c, "web_kancel", "246810").status_code == 303
    return w


def test_k1_k3_board_and_problems(tb):
    w = tb
    wait, wait_no = _order(w, 2)
    pick, pick_no = _order(w, 4, priority=80, ship_to={"name": "Moto Baláž"},
                           due_at=datetime(2026, 1, 5, 8, 0, tzinfo=timezone.utc))
    w.do("release", order_id=pick)
    parcel = w.do("open_parcel", order_id=pick, sscc=f"88{uuid.uuid4().int % 10**16:016d}",
                  close_open=False)["parcel_id"]
    w.do("pick", task_id=w.task(_alloc(w, pick)), qty=1, parcel_id=parcel)
    with w.db.begin() as c:
        assert c.scalar(f"SELECT status FROM {S}.outbound_order WHERE id = %(o)s", {"o": pick}) == "picking"
        # história je iba na zápis: začiatok pred 6 h = starší záznam toho istého prechodu
        _insert(c, "status_history", dict(entity="outbound_order", entity_id=pick, from_status="released",
                                          to_status="picking",
                                          changed_at=datetime.now(timezone.utc) - timedelta(hours=6)),
                returning=False)
        _insert(c, "outbox_message", dict(erp_system_id=w.erp, message_type="pick.confirmed",
                                          aggregate_kind="outbound_order", aggregate_id=wait, seq=1,
                                          payload=json.dumps({}), status="dead", attempts=9,
                                          last_error="ERP neodpovedá"))
        u = _insert(c, "app_user", dict(login="tb-erp", display_name="ERP"))
        _insert(c, "user_role", dict(user_id=u, role="integration"), returning=False)
    r = accept(w.db, Ctx(user_id=u, device_id=w.device), erp_system_id=w.erp, doc_kind="outbound_order",
               action="upsert", erp_doc_id="TB-ZLY", erp_version=1, payload={"due_at": "zajtra"})
    assert r["status"] == "rejected"

    page = w.c.get("/web/picking")
    assert page.status_code == 200, page.text
    html = page.text
    assert 'http-equiv="refresh"' in html                                        # dnešná tabuľa sa obnovuje
    waiting, picking = _section(html, "col-waiting"), _section(html, "col-picking")
    assert wait_no in waiting and pick_no not in waiting
    card = picking[picking.index(pick_no):]
    assert "PRIORITA" in card and "Moto Baláž" in card and "balíky 1" in card and "riadky 0/1" in card
    assert "text-danger" in card                                                   # termín je za nami
    assert re.search(r"6 h 0\d min", card)

    problems = _section(html, "problems")
    assert f'id="stale-{pick}"' in problems and "Rozrobené dlhšie ako 4 h" in problems
    assert "Neprenieslo sa do ERP" in problems and "ERP neodpovedá" in problems and wait_no in problems
    assert "Doklad z ERP sa nespracoval" in problems and "TB-ZLY" in problems
    assert "Manko" not in problems and "Nenašiel som" not in problems
    assert f'id="stale-{pick}"' not in w.c.get("/web/picking", params={"hours": 8}).text

    w.do("release", order_id=wait)
    w.short_order = wait
    w.do("pick_short", task_id=w.task(_alloc(w, wait)), reason="not_found")
    problems = _section(w.c.get("/web/picking").text, "problems")
    assert "Manko" in problems and "chýba 2 z 2" in problems and "Nenašiel som" in problems

    old = w.c.get("/web/picking", params={"day": "2026-01-01"}).text                # iný deň: bez obnovy
    assert 'http-equiv="refresh"' not in old and "Nenašiel som" not in _section(old, "problems")
    assert pick_no in old.split('id="col-waiting"')[1]                         # rozrobené sú na tabuli vždy


def test_k2_k4_pickers_and_day(tb):
    """K-2: kto na čom robí, posledný sken, dnes riadky/kusy a tempo; K-4: deň po hodinách a čo ostáva do termínu."""
    w = tb
    w.received_stock("X100", 10, to=w.a3)
    now = datetime.now(timezone.utc)
    late, late_no = _order(w, 3, due_at=now - timedelta(hours=1))
    _, later_no = _order(w, 2, due_at=now + timedelta(days=3))
    w.do("release", order_id=late)
    w.late_order = late
    parcel = w.do("open_parcel", order_id=late, sscc=f"88{uuid.uuid4().int % 10**16:016d}",
                  close_open=False)["parcel_id"]
    w.do("pick", task_id=w.task(_alloc(w, late)), qty=2, parcel_id=parcel)
    with w.db.connect() as c:
        u = c.one(f"SELECT u.id, u.display_name FROM {S}.app_user u WHERE u.id = (SELECT m.user_id FROM "
                  f"{S}.stock_movement m WHERE m.id = (SELECT MAX(x.id) FROM {S}.stock_movement x WHERE x.kind = 'pick'))")
    uid, name = u.id, u.display_name
    html = w.c.get("/web/picking").text
    row = re.search(rf'<tr id="picker-{uid}".*?</tr>', html, re.S).group(0)
    assert name in row and late_no in row and "pred " in row
    hours = _section(html, "hours")
    sums = re.findall(r"(\d+) r · (\d+) ks(?: · (\d+) výd\.)?", hours)
    # oba testy modulu: riadky 1 + 1, kusy 1 + 2; celé vychystané (mankom) sú dve výdajky z prvého testu
    assert [sum(int(x[i] or 0) for x in sums) for i in range(3)] == [2, 3, 2]
    due = _section(html, "due")
    assert "Po termíne" in due and "Neskôr" in due and "text-danger" in due
    late_row = re.search(r'id="due-late".*?</div>', due, re.S).group(0)
    assert "1 r" in late_row and "1 ks" in late_row                                   # z 3 ks ostáva 1

    old = w.c.get("/web/picking", params={"day": "2026-01-01"}).text
    assert "V tento deň nikto nevychystával" not in _section(old, "pickers")          # rozrobená výdajka ostáva
    assert "Žiadne vychystanie" in _section(old, "hours")


def test_k5_order_detail_parcels_and_timeline(tb):
    """K-5: detail výdajky — pri riadku odkiaľ sa bralo, kto a kedy; balíky s obsahom; časová os stavov, vychystaní
    a „Nenašiel som“ na miestach jej rezervácií (červeno)."""
    w = tb
    with w.db.connect() as c:
        sku = c.scalar(f"SELECT sku FROM {S}.item WHERE id = %(i)s", {"i": w.x})
        a1, a3 = (c.scalar(f"SELECT code FROM {S}.location WHERE id = %(l)s", {"l": x}) for x in (w.a1, w.a3))
        sscc = c.scalar(f"SELECT sscc FROM {S}.parcel WHERE outbound_order_id = %(o)s", {"o": w.late_order})
    html = w.c.get(f"/web/orders/{w.late_order}").text
    assert re.search(rf"z\s*<a href=\"/web/location/{w.a3}\"[^>]*>{a3}</a>\s*2 — ", html)
    parcels = _section(html, "parcels")
    assert sscc in parcels and f"{sku} — 2" in parcels and "otvorený" in parcels
    tl = _section(html, "timeline")
    assert f"Vychystané {sku} 2" in tl and f"do balík …{sscc[-4:]}" in tl and f"Balík …{sscc[-4:]}: otvorený" in tl
    assert "Výdajka: Uvoľnená → Vychystáva sa" in tl
    assert tl.index("Výdajka založená") < tl.index("Vychystané")                     # po poradí času

    tl = _section(w.c.get(f"/web/orders/{w.short_order}").text, "timeline")
    assert re.search(rf'<tr class="align-top text-danger">\s*<td[^>]*>[^<]*</td>\s*<td[^>]*>Nenašiel som: {sku} na {a1}',
                     tl)
    assert "Výdajka zatiaľ nemá balík" in w.c.get(f"/web/orders/{w.short_order}").text


def test_v_d6_pick_areas_and_parts_on_board_and_detail(tb):
    """V-D1, V-D5, V-D6 na webe: vedúci nastaví zóne celok a prah pomoci; kancelária celok nezmení; tabuľa a detail
    delenej výdajky ukážu časti (celok, skladník, miesta hotové/spolu) a balík časti."""
    w = tb
    with w.db.begin() as c:
        zone = _insert(c, "zone", dict(warehouse_id=w.wh, code="DB", name="Budova D"))
        d1 = _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code="D-01", kind="storage"))
        boss = _insert(c, "app_user", dict(login="web_celky", display_name="Vedúci Celky"))
        _insert(c, "user_role", dict(user_id=boss, role="supervisor"), returning=False)
        worker = c.scalar(f"SELECT display_name FROM {S}.app_user WHERE id = %(u)s", {"u": w.worker})
    set_pin(w.db, "web_celky", "135791")
    sc = w.web.client()
    assert w.web.login(sc, "web_celky", "135791").status_code == 303

    page = sc.get("/web/pick-areas").text
    assert 'id="zone-DB"' in page and 'href="/web/pick-areas"' in page
    form = {"csrf": sc.cookies.get("sm_csrf"), "step": _step(page), "warehouse": str(w.wh), "zone": "DB",
            "pick_area": " D "}
    r = sc.post("/web/pick-areas", data=form, follow_redirects=False)
    assert (r.status_code, r.headers.get("location")) == (303, f"/web/pick-areas?warehouse={w.wh}&done=saved"), r.text
    help_form = {**form, "step": _step(sc.get("/web/pick-areas").text), "what": "help", "pick_help_places": "x"}
    assert sc.post("/web/pick-areas", data=help_form, follow_redirects=False).status_code == 400
    r = sc.post("/web/pick-areas", data={**help_form, "pick_help_places": "5"}, follow_redirects=False)
    assert r.status_code == 303
    with w.db.connect() as c:
        assert c.scalar(f"SELECT pick_area FROM {S}.zone WHERE id = %(z)s", {"z": zone}) == "D"
        assert setting(c, w.wh, "pick_help_places") == "5"
    office = w.c.get("/web/pick-areas").text                                   # kancelária: celok iba vidí
    assert 'name="pick_area"' not in office and 'name="pick_help_places"' in office
    r = w.c.post("/web/pick-areas", data={**form, "csrf": w.c.cookies.get("sm_csrf"), "step": _step(office)},
                 follow_redirects=False)
    assert r.status_code == 400 and "oprávnenie" in r.text

    w.received_stock("Y200", 5, to=d1)
    doc = w.next_doc("TB")
    oid = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
               lines=[("1", "X100", 1), ("2", "Y200", 2)])["order_id"]
    w.do("allocate", order_id=oid)
    w.do("release", order_id=oid)
    sscc = f"88{uuid.uuid4().int % 10**16:016d}"
    parcel = w.do("open_parcel", order_id=oid, sscc=sscc, close_open=False, pick_area="D")["parcel_id"]
    with w.db.connect() as c:
        a = c.scalar(f"SELECT MIN(a.id) FROM {S}.allocation a JOIN {S}.stock s ON s.id = a.stock_id "
                     "WHERE a.order_id = %(o)s AND s.location_id = %(l)s", {"o": oid, "l": d1})
    w.do("pick", task_id=w.task(a), qty=2, parcel_id=parcel)

    board = w.c.get("/web/picking").text
    assert re.search(rf'id="part-{oid}-D"[^>]*>celok D: {worker} · miesta 1/1<', board), board
    assert re.search(rf'id="part-{oid}-"[^>]*>hlavný celok: nikto · miesta 0/1<', board)
    detail = _section(w.c.get(f"/web/orders/{oid}").text, "parcels")
    assert re.search(rf'id="part-D"[^>]*>Celok D: {worker} · miesta 1/1<', detail)
    assert sscc in detail and f"časť: celok D — {worker}" in detail
    r = sc.post("/web/pick-areas", data={**form, "step": _step(sc.get("/web/pick-areas").text), "pick_area": ""},
                follow_redirects=False)
    assert r.status_code == 303                                               # späť: zóna v hlavnom celku


def _step(html):
    return re.search(r'name="step" value="([0-9a-f-]{36})"', html).group(1)


def test_board_needs_login(tb):
    r = tb.web.client().get("/web/picking", follow_redirects=False)
    assert r.status_code in (302, 303) and "/web/login" in r.headers["location"]
