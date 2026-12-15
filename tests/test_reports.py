"""Prehľady (Z77): stav skladu s hodnotou, pod minimom, výdaje a náklady podľa projektu/kategórie/dôvodu/artikla
(cena z času výdaja, Z74) a história nálepky."""
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from stowmesh.api import create_app
from stowmesh.api.auth import issue_token, set_pin
from stowmesh.domain import _insert

S = "stowmesh"


@pytest.fixture(scope="module")
def rp(world):
    w = world
    with w.db.begin() as c:
        w.own = _insert(c, "owner", dict(code="DIELNA", name="Dielňa"))
        w.none = _insert(c, "erp_system", dict(code="VLASTNY", adapter="none", owner_id=w.own))
    w.do("upsert_issue_reason", ctx=w.clerk_ctx, code="PROJ", name="Na projekt", project_required=True)
    w.do("upsert_issue_reason", ctx=w.clerk_ctx, code="SKODA", name="Poškodené")
    w.do("upsert_project", ctx=w.clerk_ctx, code="HALA-1", name="Hala Senec")
    w.do("upsert_project", ctx=w.clerk_ctx, code="HALA-2", name="Hala Trnava")
    w.set("issue_unannounced", 1)

    def save(**kw):
        return w.do("save_item", ctx=w.clerk_ctx, erp_system_id=w.none, **kw)["item_id"]
    w.senzor = save(sku="SENZ", name="Senzor", category="Elektro", min_qty=5, purchase_price="200", currency="EUR",
                    tag_tracked=True)
    w.lano = save(sku="LANO", name="Lano", category="Spojovací", min_qty=100, purchase_price="1.5", currency="EUR")
    w.lepidlo = save(sku="LEP", name="Lepidlo", category="Chémia", min_qty=2)              # bez ceny, bez zásoby
    w.skrutka = save(sku="SKR", name="Skrutka", category="Spojovací", purchase_price="0.1", currency="CZK")
    got = w.do("receive_free", warehouse_id=w.wh, receipt_lines=[
        {"item_id": w.senzor, "qty": 3, "location_id": w.a1},
        {"item_id": w.lano, "qty": 120, "location_id": w.a2},
        {"item_id": w.skrutka, "qty": 1000, "location_id": w.a2}])
    w.tag = got["lines"][0]["stock"][0]["tag_code"]

    def issue(item, qty, loc, **kw):
        return w.do("issue_stock", ctx=w.boss_ctx, warehouse_id=w.wh, reason=kw.pop("reason", "PROJ"),
                    issue_lines=[{"location_id": loc, "item_id": item, "qty": qty}], **kw)
    with w.db.connect() as c:
        w.tag_id = c.scalar(f"SELECT id FROM {S}.location WHERE code = %(c)s", {"c": w.tag})
    issue(w.senzor, 1, w.tag_id, project="HALA-1")
    issue(w.lano, 30, w.a2, project="HALA-1")
    w.do("save_item", ctx=w.clerk_ctx, erp_system_id=w.none, item_id=w.lano, sku="LANO", name="Lano",
         category="Spojovací", min_qty=100, purchase_price="2", currency="EUR")         # neskoršia cena
    issue(w.lano, 10, w.a2, project="HALA-2")
    issue(w.skrutka, 100, w.a2, project="HALA-2")
    issue(w.lano, 5, w.a2, reason="SKODA")
    set_pin(w.db, "jano", "123456")
    client = TestClient(create_app(w.db))
    device = issue_token(w.db, "RF-01")
    r = client.post("/v1/auth/login", json={"login": "jano", "pin": "123456"},
                    headers={"Authorization": f"Bearer {device}"})
    w.client, w.token = client, r.json()["token"]
    return w


def get(w, path, **params):
    r = w.client.get(path, params=params, headers={"Authorization": f"Bearer {w.token}"})
    assert r.status_code == 200, r.text
    return r.json()


def by_sku(rows):
    return {r["sku"]: r for r in rows}


def test_stock_with_value(rp):
    w = rp
    rows = by_sku(get(w, "/v1/reports/stock", warehouse_id=w.wh)["rows"])
    assert {"SENZ", "LANO", "SKR"} <= set(rows) and "LEP" not in rows                # bez zásoby iba s with_zero
    assert (rows["SENZ"]["on_hand"], rows["SENZ"]["value"]) == ("2.000", "400.00")
    assert (rows["LANO"]["on_hand"], rows["LANO"]["value"]) == ("75.000", "150.00")     # súčasná cena 2 €
    r = get(w, "/v1/reports/stock", warehouse_id=w.wh, category="Spojovací")
    assert set(by_sku(r["rows"])) == {"LANO", "SKR"} and r["value_totals"] == {"CZK": "90.00", "EUR": "150.00"}
    assert "LEP" in by_sku(get(w, "/v1/reports/stock", with_zero=True)["rows"])


def test_below_min(rp):
    w = rp
    rows = by_sku(get(w, "/v1/reports/stock", warehouse_id=w.wh, below_min=True)["rows"])
    assert set(rows) == {"SENZ", "LANO", "LEP"}                                         # SKR minimum nemá
    assert (rows["SENZ"]["to_order"], rows["LANO"]["to_order"], rows["LEP"]["to_order"]) == ("3.000", "25.000", "2.000")


def test_issue_costs_by_project_and_category(rp):
    w = rp
    rows = {r["key"]: r for r in get(w, "/v1/reports/issues", group_by="project")["rows"]}
    assert rows["HALA-1"]["cost"] == {"EUR": "245.00"} and rows["HALA-1"]["name"] == "Hala Senec"   # 200 + 30 × 1,5
    assert rows["HALA-2"]["cost"] == {"CZK": "10.00", "EUR": "20.00"} and rows["HALA-2"]["issues"] == 2
    assert rows[None]["cost"] == {"EUR": "10.00"}                                       # výdaj bez projektu
    rows = {r["key"]: r for r in get(w, "/v1/reports/issues", group_by="category")["rows"]}
    assert rows["Spojovací"]["cost"] == {"CZK": "10.00", "EUR": "75.00"}
    rows = {r["key"]: r for r in get(w, "/v1/reports/issues", group_by="reason", project="hala-1")["rows"]}
    assert list(rows) == ["PROJ"] and rows["PROJ"]["movements"] == 2
    tomorrow = date.today() + timedelta(days=2)
    assert get(w, "/v1/reports/issues", since=tomorrow.isoformat())["rows"] == []


def test_issue_lines_feed(rp):
    """Z78: výdaje po pohyboch pre iný systém — od najstaršieho, stránkovanie, projekt, nálepka a cena z výdaja;
    adaptér iného systému ERP ich nevidí."""
    w = rp
    rows = get(w, "/v1/issue-lines")["rows"]
    assert [(r["sku"], Decimal(r["qty"]), r["project"]) for r in rows] == [
        ("SENZ", 1, "HALA-1"), ("LANO", 30, "HALA-1"), ("LANO", 10, "HALA-2"), ("SKR", 100, "HALA-2"), ("LANO", 5, None)]
    first = rows[0]
    assert (first["from_location_code"], first["from_location_kind"], first["tag_source"], first["erp_item_code"],
            Decimal(first["unit_price"]), first["currency"], first["reason_code"]) == (
        w.tag, "tag", None, "SENZ", 200, "EUR", "PROJ")
    assert (rows[2]["from_location_kind"], Decimal(rows[2]["unit_price"])) == ("storage", 2)   # cena z času výdaja
    page1 = get(w, "/v1/issue-lines", limit=2)
    assert len(page1["rows"]) == 2 and page1["next_after_id"] == rows[1]["movement_id"]
    rest = get(w, "/v1/issue-lines", after_id=page1["next_after_id"])
    assert [r["movement_id"] for r in rest["rows"]] == [r["movement_id"] for r in rows[2:]] and rest["next_after_id"] is None
    assert [r["sku"] for r in get(w, "/v1/issue-lines", project="hala-2")["rows"]] == ["LANO", "SKR"]
    with w.db.begin() as c:
        u = _insert(c, "app_user", dict(login="erp-feed", display_name="Adaptér"))
        _insert(c, "user_role", dict(user_id=u, role="integration"), returning=False)
        _insert(c, "device", dict(code="ERP-FEED", kind="integration"))
    other = {"Authorization": f"Bearer {issue_token(w.db, 'ERP-FEED', 'erp-feed', erp_code='ERP')}"}
    assert w.client.get("/v1/issue-lines", headers=other).json()["rows"] == []             # výdaje iného systému
    assert w.client.get("/v1/issue-lines", params={"erp_system_id": w.none}, headers=other).status_code == 403
    own = {"Authorization": f"Bearer {issue_token(w.db, 'ERP-FEED', 'erp-feed', erp_code='VLASTNY')}"}
    assert len(w.client.get("/v1/issue-lines", headers=own).json()["rows"]) == 5


def test_tag_history(rp):
    w = rp
    t = get(w, "/v1/reports/tag", code=w.tag.lower())
    assert (t["code"], t["sku"], t["parent_code"], t["imported_from"]) == (w.tag, "SENZ", "A-01", None)
    assert t["stock"] == []                                                             # jediný kus vydaný
    assert [(m["kind"], Decimal(m["qty"])) for m in t["movements"]][0] == ("issue", 1)
    r = w.client.get("/v1/reports/tag", params={"code": "TG0000000000"}, headers={"Authorization": f"Bearer {w.token}"})
    assert r.status_code == 404
