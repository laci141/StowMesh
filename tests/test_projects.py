"""Issue to a project (Z74): project list and an issue reason that requires a project. Z85: price is not recorded."""
import json

import pytest

from stowmesh.domain import DomainError, _insert

S = "stowmesh"


@pytest.fixture(scope="module")
def pj(world):
    w = world
    with w.db.begin() as c:
        w.own = _insert(c, "owner", dict(code="DIELNA", name="Dielňa"))
        w.none = _insert(c, "erp_system", dict(code="VLASTNY", adapter="none", owner_id=w.own))
    w.do("upsert_issue_reason", ctx=w.clerk_ctx, code="PROJ", name="Na projekt", project_required=True)
    w.do("upsert_issue_reason", ctx=w.clerk_ctx, code="SAMPLE", name="Vzorka")
    w.set("issue_unannounced", 1)
    w.mig = 0
    return w


def put(w, loc, item, qty):
    w.mig += 1
    w.do("opening", ctx=w.boss_ctx, location_id=loc, item_id=item, qty=qty, migration_id=w.mig)


def issue(w, item, qty, loc=None, **kw):
    return w.do("issue_stock", ctx=w.boss_ctx, warehouse_id=w.wh, reason=kw.pop("reason", "PROJ"),
                issue_lines=[{"location_id": loc or w.a1, "item_id": item, "qty": qty}], **kw)


def prices(w, issue_id):
    with w.db.connect() as c:
        return [(r.qty, r.unit_price, r.currency) for r in c.all(
            f"SELECT qty, unit_price, currency FROM {S}.stock_movement WHERE issue_id = %(i)s ORDER BY id",
            {"i": issue_id})]


def save(w, **kw):
    return w.do("save_item", ctx=w.clerk_ctx, erp_system_id=w.none, **kw)["item_id"]


def test_projects_register(pj):
    w = pj
    r = w.do("upsert_project", ctx=w.clerk_ctx, code=" hala-12 ", name="Hala Senec", external_ref="1234")
    assert r == {"project_id": r["project_id"], "code": "HALA-12", "created": True}
    r2 = w.do("upsert_project", ctx=w.clerk_ctx, code="HALA-12", name="Hala Senec 40x20", is_active=False)
    assert (r2["project_id"], r2["created"]) == (r["project_id"], False)
    with w.db.connect() as c:
        p = c.one(f"SELECT * FROM {S}.project WHERE id = %(i)s", {"i": r["project_id"]})
    assert (p.code, p.name, bool(p.is_active), p.external_ref) == ("HALA-12", "Hala Senec 40x20", False, None)
    for kw in (dict(code="", name="x"), dict(code="X" * 21, name="x"), dict(code="P1", name=" ")):
        with pytest.raises(DomainError) as e:
            w.do("upsert_project", ctx=w.clerk_ctx, **kw)
        assert e.value.code == "bad_payload", kw


def test_reason_requires_project(pj):
    w = pj
    it = save(w, sku="PASKA", name="Páska")
    put(w, w.a1, it, 10)
    w.do("upsert_project", ctx=w.clerk_ctx, code="HALA-20", name="Hala Žilina")
    w.do("upsert_project", ctx=w.clerk_ctx, code="STARY", name="Uzavretý", is_active=False)
    for kw, code in ((dict(), "project_required"), (dict(project=" "), "project_required"),
                     (dict(project="NIEJE"), "not_found"), (dict(project="stary"), "bad_state")):
        with pytest.raises(DomainError) as e:
            issue(w, it, 1, **kw)
        assert e.value.code == code, kw
    assert w.stock(w.a1, it) == (10, 0)
    r = issue(w, it, 2, project="hala-20")
    assert r["project"] == "HALA-20"
    with w.db.connect() as c:
        assert c.scalar(f"SELECT p.code FROM {S}.stock_issue i JOIN {S}.project p ON p.id = i.project_id "
                        "WHERE i.id = %(i)s", {"i": r["issue_id"]}) == "HALA-20"
    assert issue(w, it, 1, reason="SAMPLE")["project"] is None                # reason without a project
    assert issue(w, it, 1, reason="SAMPLE", project="HALA-20")["project"] == "HALA-20"
    # renaming a reason without project_required does not change the requirement; explicitly turns it off
    w.do("upsert_issue_reason", ctx=w.clerk_ctx, code="PROJ", name="Na zákazku")
    with pytest.raises(DomainError) as e:
        issue(w, it, 1)
    assert e.value.code == "project_required"
    w.do("upsert_issue_reason", ctx=w.clerk_ctx, code="PROJ2", name="Na zákazku 2", project_required=False)
    assert issue(w, it, 1, reason="PROJ2")["project"] is None


def test_issue_has_no_price(pj):
    """Z85: the warehouse keeps no prices — an issue records no price even if the item kept an old price from Z74."""
    w = pj
    it = save(w, sku="SENZOR", name="Tlakový senzor")
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.item SET purchase_price = 200.5, currency = 'EUR' WHERE id = %(i)s", {"i": it})
    put(w, w.a2, it, 5)
    w.do("upsert_project", ctx=w.clerk_ctx, code="HALA-30", name="Hala Trnava")
    first = issue(w, it, 2, loc=w.a2, project="HALA-30")
    assert "unit_price" not in first["lines"][0]
    assert prices(w, first["issue_id"]) == [(2, None, None)]


def test_project_through_erp(pj):
    w = pj
    w.do("upsert_item", ctx=w.clerk_ctx, erp_system_id=w.erp, erp_code="P500", sku="P-500", name="Plachta")
    with w.db.connect() as c:
        it = c.one(f"SELECT id FROM {S}.item WHERE sku = 'P-500'")
    put(w, w.a3, it.id, 4)
    w.do("upsert_project", ctx=w.clerk_ctx, code="HALA-40", name="Hala Brno")
    r = issue(w, it.id, 3, loc=w.a3, project="HALA-40", reason="SAMPLE")
    assert prices(w, r["issue_id"]) == [(3, None, None)]
    with w.db.connect() as c:
        body = c.scalar(f"SELECT payload FROM {S}.outbox_message WHERE aggregate_kind = 'stock_issue' "
                        "AND aggregate_id = %(i)s", {"i": r["issue_id"]})
    body = json.loads(body) if isinstance(body, str) else body
    assert body["project"] == "HALA-40" and body["lines"] == [{"erp_item_code": "P500", "qty": "3"}]
