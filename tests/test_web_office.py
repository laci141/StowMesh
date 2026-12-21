"""Review v19 #287: the office on the web — warehouse settings with their meaning and history of changes."""
import re
import uuid

import pytest

from stowmesh.api.auth import set_pin
from stowmesh.core import DEFAULTS, Ctx, setting
from stowmesh.domain import _insert
from stowmesh.waves import SETTINGS
from stowmesh.web import settings as WS
from tests.test_web import Web

S = "stowmesh"


@pytest.fixture(scope="module")
def ow(world):
    w = world
    w.web = Web(w)
    w.c = w.web.client()
    assert w.web.login(w.c, "web_kancel", "246810").status_code == 303
    return w


def _step(html):
    return re.search(r'name="step" value="([0-9a-f-]{36})"', html).group(1)


def _row(html, name):
    m = re.search(rf'<tr id="s-{name}".*?</tr>', html, re.S)
    return m.group(0) if m else ""


def test_every_setting_is_on_the_page_once():
    """The page lists every setting a command may change, each once, with a title and a meaning."""
    listed = [n for _, names in WS.GROUPS for n in names]
    assert sorted(listed) == sorted(SETTINGS) and len(listed) == len(set(listed))
    assert set(WS.INFO) == set(SETTINGS)
    for name, (_, _, choices) in WS.INFO.items():
        if choices:                                   # every choice passes the check of set_setting, the default is one
            assert all(SETTINGS[name](k) == k for k in choices) and DEFAULTS[name] in choices, name


def test_settings_page_change_and_history(ow):
    w = ow
    page = w.c.get(f"/web/settings?warehouse={w.wh}").text
    assert 'href="/web/settings"' in page and "Nastavenia skladu" in page
    for name in SETTINGS:
        assert f'id="s-{name}"' in page, name
    row = _row(page, "pick_assign")
    assert "Kto berie jazdu" in row and 'value="push"' in row and "predvolené" in row
    assert 'value="pull" selected' in row
    assert "Zatiaľ žiadna zmena" in page

    form = {"csrf": w.c.cookies.get("sm_csrf"), "step": _step(page), "warehouse": str(w.wh), "name": "pick_assign",
            "value": "push"}
    r = w.c.post("/web/settings", data=form)
    assert (r.status_code, r.headers["location"]) == (303, f"/web/settings?warehouse={w.wh}&done=saved#s-pick_assign")
    with w.db.connect() as c:
        assert setting(c, w.wh, "pick_assign") == "push"
    page = w.c.get(f"/web/settings?warehouse={w.wh}&done=saved").text
    row = _row(page, "pick_assign")
    assert "Uložené" in page and 'value="push" selected' in row and "predvolené" not in row
    assert "Kancelária Webová" in row and "skladník si ju vezme (pull)" in row and "vedúci ju pridelí (push)" in row
    hist = page[page.index('id="history"'):]
    assert "Kto berie jazdu" in hist and "pull" in hist and "push" in hist

    # the same form again (reload) does nothing twice; the same value again writes no history
    assert w.c.post("/web/settings", data=form).status_code == 303
    page = w.c.get(f"/web/settings?warehouse={w.wh}").text
    assert w.c.post("/web/settings", data={**form, "step": _step(page)}).status_code == 303
    assert len([e for e in w.web.events("setting") if '"pick_assign"' in e.payload]) == 1

    # a wrong value is refused with the reason, nothing changes
    bad = {**form, "step": _step(page), "name": "pick_abandon_min", "value": "x"}
    r = w.c.post("/web/settings", data=bad)
    assert r.status_code == 400 and "pick_abandon_min" in r.text and 'value="x"' in _row(r.text, "pick_abandon_min")
    r = w.c.post("/web/settings", data={**bad, "name": "route_version", "value": "5"})
    assert r.status_code == 400
    with w.db.connect() as c:
        assert setting(c, w.wh, "pick_abandon_min") == DEFAULTS["pick_abandon_min"]
        assert setting(c, w.wh, "route_version") == DEFAULTS["route_version"]

    # history of one setting; back to pull
    page = w.c.get(f"/web/settings?warehouse={w.wh}").text
    assert w.c.post("/web/settings", data={**form, "step": _step(page), "value": "pull"}).status_code == 303
    hist = w.c.get(f"/web/settings?warehouse={w.wh}&name=pick_assign").text
    hist = hist[hist.index('id="history"'):]
    assert "História: Kto berie jazdu" in hist and hist.count("<tr class=") == 2


def _supervisor(w):
    if getattr(w, "sc", None) is None:
        with w.db.begin() as c:
            u = _insert(c, "app_user", dict(login="web_veduci", display_name="Vedúci Web"))
            _insert(c, "user_role", dict(user_id=u, role="supervisor"), returning=False)
        set_pin(w.db, "web_veduci", "135795")
        w.sc = w.web.client()
        assert w.web.login(w.sc, "web_veduci", "135795").status_code == 303
    return w.sc


def _pick_run(w, run_id, parcel_id):
    with w.db.connect() as c:
        tasks = c.all(f"SELECT a.task_id, SUM(a.qty - a.picked_qty - a.short_qty) AS q FROM {S}.allocation a "
                      f"JOIN {S}.task t ON t.id = a.task_id WHERE t.pick_run_id = %(r)s AND a.status = 'open' "
                      "GROUP BY a.task_id", {"r": run_id})
    for t in tasks:
        w.do("pick", task_id=t.task_id, qty=t.q, parcel_id=parcel_id)


def test_runs_page_assign_and_back_to_pool(ow):
    """pick_assign = push: the supervisor gives a run to a picker on the web and takes it back to the pool; the office
    sees the runs without the forms."""
    w = ow
    sc = _supervisor(w)
    w.received_stock("X100", 10, to=w.a1)
    w.set("pick_assign", "push")
    try:
        doc = w.next_doc("RW")
        oid = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
                   lines=[("1", "X100", 2)])["order_id"]
        w.do("allocate", order_id=oid)
        run_id = w.do("release", Ctx(user_id=w.clerk), order_id=oid)["runs"][0]

        page = sc.get(f"/web/runs?warehouse={w.wh}").text
        row = re.search(rf'<tr id="run-{run_id}".*?</tr>', page, re.S).group(0)
        assert 'href="/web/runs"' in page and "Jazdy prideľuje vedúci (push)" in page
        assert 'name="user"' in row and "Jano" in row and "Späť do zásobníka" not in row
        office = w.c.get(f"/web/runs?warehouse={w.wh}").text
        assert f'id="run-{run_id}"' in office and 'name="user"' not in office

        form = {"csrf": sc.cookies.get("sm_csrf"), "step": _step(page), "warehouse": str(w.wh), "run": str(run_id),
                "action": "assign", "user": ""}
        assert sc.post("/web/runs", data=form).status_code == 400                         # no picker chosen
        r = sc.post("/web/runs", data={**form, "user": str(w.worker)})
        assert (r.status_code, r.headers["location"]) == (303, f"/web/runs?warehouse={w.wh}&done=assigned")
        with w.db.connect() as c:
            run = c.one(f"SELECT status, assigned_to FROM {S}.pick_run WHERE id = %(r)s", {"r": run_id})
        assert (run.status, run.assigned_to) == ("assigned", w.worker)
        page = sc.get(f"/web/runs?warehouse={w.wh}&done=assigned").text
        row = re.search(rf'<tr id="run-{run_id}".*?</tr>', page, re.S).group(0)
        assert "Jazda je daná skladníkovi" in page and "Späť do zásobníka" in row

        r = sc.post("/web/runs", data={**form, "step": _step(page), "action": "unassign"})
        assert r.status_code == 303
        with w.db.connect() as c:
            run = c.one(f"SELECT status, assigned_to FROM {S}.pick_run WHERE id = %(r)s", {"r": run_id})
        assert (run.status, run.assigned_to) == ("open", None)
        page = sc.get(f"/web/runs?warehouse={w.wh}").text
        r = sc.post("/web/runs", data={**form, "step": _step(page), "action": "unassign"})   # an open run: refused
        assert r.status_code == 409

        w.do("assign_run", Ctx(user_id=w.boss), run_id=run_id, user_id=w.worker)
        pid = w.do("open_parcel", order_id=oid, sscc=f"77{uuid.uuid4().int % 10**16:016d}")["parcel_id"]
        _pick_run(w, run_id, pid)
        assert f'id="run-{run_id}"' not in sc.get(f"/web/runs?warehouse={w.wh}").text     # done: off the list
    finally:
        w.set("pick_assign", "pull")


def _loc(w, code):
    with w.db.begin() as c:
        zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(id)s", {"id": w.a1})
        return _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code=code, kind="storage"))


def test_counts_page_round_and_recount(ow):
    """The supervisor creates a count round from place codes and the daily recount list; the office only sees them."""
    w = ow
    sc = _supervisor(w)
    loc = _loc(w, "CNT-01")
    page = sc.get(f"/web/counts?warehouse={w.wh}").text
    assert 'href="/web/counts"' in page and 'id="new-count"' in page and 'id="recount"' in page
    assert 'id="new-count"' not in w.c.get(f"/web/counts?warehouse={w.wh}").text            # office: create_count no
    form = {"csrf": sc.cookies.get("sm_csrf"), "step": _step(page), "warehouse": str(w.wh), "action": "count",
            "codes": "cnt-01, NIC-TAKE", "kind": "adhoc"}
    r = sc.post("/web/counts", data=form)
    assert r.status_code == 400 and "Neznáme miesta: NIC-TAKE" in r.text and "NIC-TAKE" in r.text
    r = sc.post("/web/counts", data={**form, "codes": "cnt-01\nCNT-01"})
    assert (r.status_code, r.headers["location"]) == (303, f"/web/counts?warehouse={w.wh}&done=count")
    with w.db.connect() as c:
        cid = c.scalar(f"SELECT MAX(count_id) FROM {S}.count_location WHERE location_id = %(l)s", {"l": loc})
        kind = c.scalar(f"SELECT kind FROM {S}.count_doc WHERE id = %(d)s", {"d": cid})
    assert kind == "adhoc"
    page = sc.get(f"/web/counts?warehouse={w.wh}&done=count").text
    row = re.search(rf'<tr id="count-{cid}".*?</tr>', page, re.S).group(0)
    assert "Kolo inventúry je vytvorené" in page and "0 / 1" in row and "Vedúci Web" in row
    w.do("finish_location", count_id=cid, location_id=loc)                    # an empty place: counted at once
    r = sc.post("/web/counts", data={**form, "step": _step(page), "action": "recount"})
    assert (r.status_code, r.headers["location"]) == (303, f"/web/counts?warehouse={w.wh}&done=recount")
    with w.db.connect() as c:
        assert c.scalar(f"SELECT COUNT(*) FROM {S}.count_doc WHERE kind = 'recount'") == 1


def _counted(w, loc, have, counted):
    w.received_stock("X100", have, to=loc)
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[loc])["count_id"]
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.x, qty=counted)
    w.do("finish_location", count_id=cid, location_id=loc)
    with w.db.connect() as c:
        return c.scalar(f"SELECT MAX(id) FROM {S}.stock_difference WHERE location_id = %(l)s", {"l": loc})


def test_differences_batch_create_category_confirm_cancel(ow):
    """Z69 on the web: differences not in a batch → a batch → categories → confirm = one stock.adjusted; a cancelled
    batch gives its differences back."""
    w = ow
    d1 = _counted(w, _loc(w, "DIF-01"), 5, 3)
    page = w.c.get(f"/web/differences?warehouse={w.wh}").text
    assert 'href="/web/differences"' in page and f'id="diff-{d1}"' in page and 'value="create"' in page
    form = {"csrf": w.c.cookies.get("sm_csrf"), "step": _step(page), "warehouse": str(w.wh), "action": "create",
            "note": "december"}
    r = w.c.post("/web/differences", data=form)
    assert (r.status_code, r.headers["location"]) == (303, f"/web/differences?warehouse={w.wh}&done=batch")
    with w.db.connect() as c:
        bid = c.scalar(f"SELECT batch_id FROM {S}.difference_batch_line WHERE stock_difference_id = %(d)s", {"d": d1})
    page = w.c.get(f"/web/differences?warehouse={w.wh}").text
    assert f'id="batch-{bid}"' in page and f'name="cat_{d1}"' in page and f'id="diff-{d1}"' not in page
    r = w.c.post("/web/differences", data={**form, "step": _step(page), "action": "create"})
    assert r.status_code == 409                                              # nothing left to batch

    base = {**form, "batch": str(bid)}
    r = w.c.post("/web/differences", data={**base, "step": _step(page), "action": "categories", f"cat_{d1}": "manko"})
    assert r.status_code == 303
    with w.db.connect() as c:
        assert c.scalar(f"SELECT category FROM {S}.difference_batch_line WHERE stock_difference_id = %(d)s",
                        {"d": d1}) == "MANKO"
    page = w.c.get(f"/web/differences?warehouse={w.wh}").text
    assert w.c.post("/web/differences", data={**base, "step": _step(page), "action": "confirm"}).status_code == 303
    with w.db.connect() as c:
        b = c.one(f"SELECT status, confirmed_by FROM {S}.difference_batch WHERE id = %(b)s", {"b": bid})
        sent = c.scalar(f"SELECT COUNT(*) FROM {S}.outbox_message WHERE message_type = 'stock.adjusted' "
                        "AND aggregate_id = %(b)s", {"b": bid})
    assert (b.status, b.confirmed_by, sent) == ("confirmed", w.web.office, 1)
    page = w.c.get(f"/web/differences?warehouse={w.wh}&done=confirmed").text
    assert f'id="batch-{bid}"' not in page and "potvrdená" in page

    d2 = _counted(w, _loc(w, "DIF-02"), 4, 6)
    page = w.c.get(f"/web/differences?warehouse={w.wh}").text
    assert w.c.post("/web/differences", data={**form, "step": _step(page)}).status_code == 303
    with w.db.connect() as c:
        bid2 = c.scalar(f"SELECT batch_id FROM {S}.difference_batch_line WHERE stock_difference_id = %(d)s", {"d": d2})
    page = w.c.get(f"/web/differences?warehouse={w.wh}").text
    r = w.c.post("/web/differences", data={**form, "step": _step(page), "batch": str(bid2), "action": "cancel",
                                          "reason": "zle spočítané"})
    assert r.status_code == 303
    with w.db.connect() as c:
        assert c.scalar(f"SELECT status FROM {S}.difference_batch WHERE id = %(b)s", {"b": bid2}) == "cancelled"
    page = w.c.get(f"/web/differences?warehouse={w.wh}").text
    assert f'id="diff-{d2}"' in page and "zle spočítané" in page


