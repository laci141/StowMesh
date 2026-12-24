"""B3.7 (review v19 #2): the office sees the places marked full for an item (FULL on the scanner) next to the goods
waiting for putaway, and takes a wrong mark back — the place is suggested for the item again."""
import re
import uuid
from decimal import Decimal

import pytest

from stowmesh.core import S, DomainError

from .conftest import ins
from .test_web import Web
from .test_web_office import _step


@pytest.fixture(scope="module")
def ow(world):
    w = world
    w.web = Web(w)
    w.c = w.web.client()
    assert w.web.login(w.c, "web_kancel", "246810").status_code == 303
    return w


def _place(w, code):
    with w.db.begin() as c:
        z = c.scalar(f"SELECT MIN(id) FROM {S}.zone WHERE warehouse_id = %(w)s", {"w": w.wh})
        return ins(c, "location", warehouse_id=w.wh, zone_id=z, code=code, kind="storage")


def test_marks_in_force_are_listed_and_the_office_takes_one_back(ow):
    w = ow
    full, left = _place(w, "PF-01"), _place(w, "PF-02")
    w.received_stock("X100", Decimal(3), to=full)
    w.received_stock("X100", Decimal(2), to=left)
    w.do("mark_full", location_id=full, item_id=w.x)
    with w.db.begin() as c:                  # marked at 5, 2 lie there now: goods left, the mark is no longer in force
        c.execute(f"INSERT INTO {S}.putaway_full (location_id, item_id, warehouse_id, qty_at_mark, marked_by) "
                  "VALUES (%(l)s, %(i)s, %(w)s, 5, %(u)s)", {"l": left, "i": w.x, "w": w.wh, "u": w.worker})

    page = w.c.get(f"/web/waiting-goods?warehouse={w.wh}").text
    marks = page[page.index('id="full"'):]
    assert "Miesta označené ako plné" in page
    row = re.search(rf'<tr id="full-{full}-{w.x}".*?</tr>', marks, re.S).group(0)
    assert "PF-01" in row and "X-100" in row and "Odobrať označenie" in row
    assert f'id="full-{left}-' not in marks

    form = {"csrf": w.c.cookies.get("sm_csrf"), "step": _step(row), "warehouse": str(w.wh), "location": str(full),
            "item": str(w.x)}
    r = w.c.post("/web/waiting-goods", data=form)
    assert (r.status_code, r.headers["location"]) == (303, f"/web/waiting-goods?warehouse={w.wh}&done=cleared#full")
    with w.db.connect() as c:
        assert not c.scalar(f"SELECT COUNT(*) FROM {S}.putaway_full WHERE location_id = %(l)s", {"l": full})
    page = w.c.get(f"/web/waiting-goods?warehouse={w.wh}&done=cleared").text
    assert "Označenie je odobraté" in page and f'id="full-{full}-' not in page
    r = w.c.post("/web/waiting-goods", data={**form, "step": str(uuid.uuid4())})
    assert r.status_code == 409 and "nie je označené ako plné" in r.text      # nothing to take back


def test_clear_full_roles_and_a_place_not_marked(world):
    w = world
    a = _place(w, "PF-11")
    w.received_stock("X100", Decimal(1), to=a)
    w.do("mark_full", location_id=a, item_id=w.x)
    with pytest.raises(DomainError) as e:                   # a worker on the floor does not take marks back
        w.do("clear_full", location_id=a, item_id=w.x)
    assert e.value.code == "forbidden"
    assert w.do("clear_full", ctx=w.boss_ctx, location_id=a, item_id=w.x)["cleared"] is True
    with pytest.raises(DomainError) as e:
        w.do("clear_full", ctx=w.boss_ctx, location_id=a, item_id=w.x)
    assert e.value.code == "not_found"
