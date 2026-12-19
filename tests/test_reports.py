"""Reports (Z77): stock status, below minimum, issues by project/category/reason/item and tag history.
Z85: no prices."""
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
    w.senzor = save(sku="SENZ", name="Senzor", category="Elektro", min_qty=5, tag_tracked=True)
    w.lano = save(sku="LANO", name="Lano", category="Spojovací", min_qty=100)
    w.lepidlo = save(sku="LEP", name="Lepidlo", category="Chémia", min_qty=2)              # without stock
    w.skrutka = save(sku="SKR", name="Skrutka", category="Spojovací")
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


def test_stock(rp):
    w = rp
    rows = by_sku(get(w, "/v1/reports/stock", warehouse_id=w.wh)["rows"])
    assert {"SENZ", "LANO", "SKR"} <= set(rows) and "LEP" not in rows                # without stock only with with_zero
    assert (rows["SENZ"]["on_hand"], rows["LANO"]["on_hand"]) == ("2.000", "75.000")
    assert "value" not in rows["SENZ"] and "purchase_price" not in rows["SENZ"]
    r = get(w, "/v1/reports/stock", warehouse_id=w.wh, category="Spojovací")
    assert set(by_sku(r["rows"])) == {"LANO", "SKR"}
    assert "LEP" in by_sku(get(w, "/v1/reports/stock", with_zero=True)["rows"])


def test_below_min(rp):
    w = rp
    rows = by_sku(get(w, "/v1/reports/stock", warehouse_id=w.wh, below_min=True)["rows"])
    assert set(rows) == {"SENZ", "LANO", "LEP"}                                         # SKR has no minimum
    assert (rows["SENZ"]["to_order"], rows["LANO"]["to_order"], rows["LEP"]["to_order"]) == ("3.000", "25.000", "2.000")


def test_issues_by_project_category_item(rp):
    w = rp
    rows = {r["key"]: r for r in get(w, "/v1/reports/issues", group_by="project")["rows"]}
    assert (rows["HALA-1"]["issues"], rows["HALA-1"]["name"]) == (2, "Hala Senec") and "cost" not in rows["HALA-1"]
    assert rows["HALA-2"]["issues"] == 2 and "qty" not in rows["HALA-2"]                 # different units not summed
    assert rows[None]["movements"] == 1                                                 # issue without a project
    rows = {r["key"]: r for r in get(w, "/v1/reports/issues", group_by="category")["rows"]}
    assert rows["Spojovací"]["issues"] == 4
    rows = {r["key"]: r for r in get(w, "/v1/reports/issues", group_by="item")["rows"]}
    assert Decimal(rows["LANO"]["qty"]) == 45
    rows = {r["key"]: r for r in get(w, "/v1/reports/issues", group_by="reason", project="hala-1")["rows"]}
    assert list(rows) == ["PROJ"] and rows["PROJ"]["movements"] == 2
    tomorrow = date.today() + timedelta(days=2)
    assert get(w, "/v1/reports/issues", since=tomorrow.isoformat())["rows"] == []


def test_issue_lines_feed(rp):
    """Z78: issues by movement for another system — oldest first, paging, project and tag (Z85: no price);
    an adapter of another ERP system does not see them."""
    w = rp
    rows = get(w, "/v1/issue-lines")["rows"]
    assert [(r["sku"], Decimal(r["qty"]), r["project"]) for r in rows] == [
        ("SENZ", 1, "HALA-1"), ("LANO", 30, "HALA-1"), ("LANO", 10, "HALA-2"), ("SKR", 100, "HALA-2"), ("LANO", 5, None)]
    first = rows[0]
    assert (first["from_location_code"], first["from_location_kind"], first["tag_source"], first["erp_item_code"],
            first["reason_code"]) == (w.tag, "tag", None, "SENZ", "PROJ")
    assert rows[2]["from_location_kind"] == "storage" and "unit_price" not in rows[2]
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
    assert w.client.get("/v1/issue-lines", headers=other).json()["rows"] == []             # issues of another system
    assert w.client.get("/v1/issue-lines", params={"erp_system_id": w.none}, headers=other).status_code == 403
    own = {"Authorization": f"Bearer {issue_token(w.db, 'ERP-FEED', 'erp-feed', erp_code='VLASTNY')}"}
    assert len(w.client.get("/v1/issue-lines", headers=own).json()["rows"]) == 5


def test_tag_history(rp):
    w = rp
    t = get(w, "/v1/reports/tag", code=w.tag.lower())
    assert (t["code"], t["sku"], t["parent_code"], t["imported_from"]) == (w.tag, "SENZ", "A-01", None)
    assert t["stock"] == []                                                             # the only piece issued
    assert [(m["kind"], Decimal(m["qty"])) for m in t["movements"]][0] == ("issue", 1)
    r = w.client.get("/v1/reports/tag", params={"code": "TG0000000000"}, headers={"Authorization": f"Bearer {w.token}"})
    assert r.status_code == 404
