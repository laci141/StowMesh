"""Returned tags on the web (Z82): list with the original issue and cancelling the return."""
import re

import pytest

from stowmesh.domain import _insert
from tests.test_web import Web

S = "stowmesh"


@pytest.fixture(scope="module")
def wt(world):
    w = world
    with w.db.begin() as c:
        own = _insert(c, "owner", dict(code="DIELNA", name="Dielňa"))
        w.local = _insert(c, "erp_system", dict(code="VLASTNY", adapter="none", owner_id=own))
    w.uhol = w.do("save_item", ctx=w.clerk_ctx, erp_system_id=w.local, sku="UHOLNIK-90", name="Úholník 90")["item_id"]
    w.do("import_issued_tags", ctx=w.clerk_ctx, warehouse_id=w.wh, source="dochadzka", issued_lines=[
        {"code": "1C22C8AK", "item_code": "UHOLNIK-90", "qty": 10, "issued_on": "2022-01-20",
         "issued_to": "Súkromná spotreba"}])
    w.rid = w.do("tag_return", tag_code="1C22C8AK", to_location_id=w.a1, qty=10)["tag_return_id"]
    w.web = Web(w)
    w.c = w.web.client()
    assert w.web.login(w.c, "web_kancel", "246810").status_code == 303
    return w


def test_list_and_cancel(wt):
    page = wt.c.get("/web/tag-returns")
    assert page.status_code == 200
    assert "1C22C8AK" in page.text and "UHOLNIK-90" in page.text and "Súkromná spotreba" in page.text
    step = re.search(r'name="step" value="([0-9a-f-]{36})"', page.text).group(1)
    form = {"csrf": wt.c.cookies.get("sm_csrf"), "step": step, "tag_return_id": str(wt.rid)}
    r = wt.c.post("/web/tag-returns", data=form)
    assert r.status_code == 303 and r.headers["location"].endswith("?done=cancelled")
    with wt.db.connect() as c:
        assert c.scalar(f"SELECT cancelled_at FROM {S}.tag_return WHERE id = %(i)s", {"i": wt.rid}) is not None
    page = wt.c.get("/web/tag-returns?done=cancelled")
    assert "znova vydaná" in page.text and "Zrušiť vrátenie" not in page.text
    assert wt.c.post("/web/tag-returns", data={**form, "csrf": "x"}).status_code == 400


def test_needs_login(wt):
    assert wt.web.client().get("/web/tag-returns").status_code == 303
