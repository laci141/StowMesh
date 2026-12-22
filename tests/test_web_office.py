"""Review v19 #287: the office on the web — warehouse settings with their meaning and history of changes."""
import json
import re
import uuid
from decimal import Decimal

import pytest

from stowmesh.api.auth import set_pin, verify_pin
from stowmesh.core import DEFAULTS, Ctx, in_list, setting
from stowmesh.domain import _insert
from stowmesh.waves import SETTINGS
from stowmesh.web import counts as WC
from stowmesh.web import settings as WS
from tests.dbs import shifted
from tests.test_review_v6 import _item, _order, _status, _task
from tests.test_review_v6 import _loc as _vloc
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


def _version(page, batch):
    section = page[page.index(f'id="batch-{batch}"'):]
    return re.search(r'name="version" value="([0-9a-f]+)"', section).group(1)


def _batch_of(w, diff):
    with w.db.connect() as c:
        return c.scalar(f"SELECT batch_id FROM {S}.difference_batch_line WHERE stock_difference_id = %(d)s", {"d": diff})


def _sent(w, batch):
    with w.db.connect() as c:
        msg = c.scalar(f"SELECT payload FROM {S}.outbox_message WHERE message_type = 'stock.adjusted' "
                       "AND aggregate_id = %(b)s", {"b": batch})
    return json.loads(msg) if isinstance(msg, str) else msg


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
    assert w.c.post("/web/differences", data={**base, "step": _step(page), "action": "confirm",
                                              "version": _version(page, bid), f"cat_{d1}": "manko"}).status_code == 303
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


def _draft(w):
    batch = w.do("create_difference_batch", w.clerk_ctx, warehouse_id=w.wh, erp_system_id=w.erp)["batch_id"]
    page = w.c.get(f"/web/differences?warehouse={w.wh}").text
    return batch, page, {"csrf": w.c.cookies.get("sm_csrf"), "step": _step(page), "warehouse": str(w.wh),
                         "batch": str(batch), "action": "confirm"}


def test_V7_confirm_saves_the_categories_filled_in_the_form(ow):
    """AI review v19 V7: a category typed and then Confirm (without Save) goes to the ERP, in one transaction."""
    w = ow
    diff = _counted(w, _loc(w, "D19-CAT"), 5, 3)
    batch, page, form = _draft(w)
    r = w.c.post("/web/differences", data={**form, "version": _version(page, batch), f"cat_{diff}": "manko"})
    assert r.status_code == 303
    cat = [x for x in _sent(w, batch)["lines"] if x["category"]]
    assert [(x["category"], Decimal(str(x["qty"]))) for x in cat] == [("MANKO", Decimal(-2))]


def test_V6_a_batch_page_by_page_is_confirmed_only_in_the_version_shown(ow, monkeypatch):
    """AI review v19 V6: every line of a big batch can be checked (pages, sums, export) and only the version shown is
    confirmed — without it or after a change by someone else nothing goes to the ERP."""
    w = ow
    monkeypatch.setattr(WC, "LINES_PAGE", 2)
    diffs = [_counted(w, _loc(w, f"D19-P{i}"), 5, 4) for i in range(3)]
    batch, page, form = _draft(w)
    with w.db.connect() as c:
        total = c.scalar(f"SELECT COUNT(*) FROM {S}.difference_batch_line WHERE batch_id = %(b)s", {"b": batch})
    first = page[page.index(f'id="batch-{batch}"'):]
    shown = re.findall(r'name="cat_(\d+)"', first.split("</section>")[0])
    after = re.search(rf'batch={batch}&(?:amp;)?after=(\d+)', first).group(1)
    second = w.c.get(f"/web/differences?warehouse={w.wh}&batch={batch}&after={after}").text
    second = second[second.index(f'id="batch-{batch}"'):].split("</section>")[0]
    shown += re.findall(r'name="cat_(\d+)"', second)
    assert len(shown) == len(set(shown)) == min(total, 4) and {str(d) for d in diffs} <= set(shown)
    export = w.c.get(f"/web/differences/{batch}/export?format=csv")
    assert export.status_code == 200 and export.text.count("\r\n") == total + 1

    assert w.c.post("/web/differences", data=form).status_code == 409              # no version: an old page
    seen = _version(page, batch)
    w.do("set_difference_category", w.clerk_ctx, batch_id=batch,
         categories=[{"stock_difference_id": diffs[0], "category": "INY"}])         # someone else meanwhile
    page = w.c.get(f"/web/differences?warehouse={w.wh}").text
    r = w.c.post("/web/differences", data={**form, "step": _step(page), "version": seen})
    assert r.status_code == 409 and _sent(w, batch) is None
    page = w.c.get(f"/web/differences?warehouse={w.wh}").text
    r = w.c.post("/web/differences", data={**form, "step": _step(page), "version": _version(page, batch)})
    assert r.status_code == 303 and "INY" in {x["category"] for x in _sent(w, batch)["lines"]}


def test_V8_a_wave_over_the_limit_is_refused_whole(ow, monkeypatch):
    """AI review v19 V8: more chosen orders than a wave takes are refused with the reason, none is cut off."""
    from stowmesh.web import orders as WO
    w = ow
    monkeypatch.setattr(WO, "WAVE_MAX", 2)
    w.received_stock("Y200", 3, to=w.a2)
    ids = []
    for _ in range(3):
        doc = w.next_doc("W19")
        ids.append(w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc,
                        erp_doc_no=doc, lines=[("1", "Y200", 1)])["order_id"])
        assert w.do("allocate", order_id=ids[-1])["status"] == "allocated"

    def waved():
        p = {}
        with w.db.connect() as c:
            return set(c.column(f"SELECT id FROM {S}.outbound_order WHERE wave_id IS NOT NULL "
                                f"AND id IN ({in_list('o', ids, p)})", p))
    form = {"csrf": w.c.cookies.get("sm_csrf"), "order_id": [str(i) for i in ids]}
    r = w.c.post("/web/waves", data={**form, "step": str(uuid.uuid4())})
    assert r.status_code == 409 and waved() == set()
    r = w.c.post("/web/waves", data={**form, "step": str(uuid.uuid4()), "order_id": [str(i) for i in ids[:2]]})
    assert r.status_code == 303 and waved() == set(ids[:2])


def _form(cl, page, **kw):
    return {"csrf": cl.cookies.get("sm_csrf"), "step": _step(page), **{k: str(v) for k, v in kw.items()}}


def test_replans_page_lists_and_processes(ow):
    """A request still open (a Not found on a place where another order has its goods) is on the web with its order;
    the supervisor processes it with one click, the office only sees it."""
    w = ow
    sc = _supervisor(w)
    _item(w, "WRP1")
    here, there = _vloc(w, "WRP-01", 10), _vloc(w, "WRP-02", 20)
    w.received_stock("WRP1", 4, to=here)
    _, (la,), _ = _order(w, [("1", "WRP1", 2)])
    ob, _, _ = _order(w, [("1", "WRP1", 2)], release=False)
    w.received_stock("WRP1", 4, to=there)
    with w.deferred_replans():
        (rid,) = w.do("pick_short", task_id=_task(w, la), location_id=here)["replans"]
    with w.db.connect() as c:
        doc = c.scalar(f"SELECT erp_doc_no FROM {S}.outbound_order WHERE id = %(o)s", {"o": ob})
    page = sc.get(f"/web/replans?warehouse={w.wh}").text
    row = re.search(rf'<tr id="replan-{rid}".*?</tr>', page, re.S).group(0)
    assert 'href="/web/replans"' in page and "Nenájdené na mieste" in row and "WRP-01" in row and doc in row
    assert "Spracovať teraz" in row
    office = w.c.get(f"/web/replans?warehouse={w.wh}").text
    assert f'id="replan-{rid}"' in office and "Spracovať teraz" not in office

    r = sc.post("/web/replans", data=_form(sc, page, warehouse=w.wh, request=rid))
    assert (r.status_code, r.headers["location"]) == (303, f"/web/replans?warehouse={w.wh}&done=processed")
    assert _status(w, "replan_request", rid) == "done"
    assert f'id="replan-{rid}"' not in sc.get(f"/web/replans?warehouse={w.wh}").text
    assert f'id="replan-{rid}"' in sc.get(f"/web/replans?warehouse={w.wh}&view=done").text


def test_holds_page_hold_and_release(ow):
    """The office finds free goods of a place, holds part of them with a code and releases them again."""
    w = ow
    _item(w, "WHL1")
    loc = _vloc(w, "WHL-01")
    w.received_stock("WHL1", 5, to=loc)
    with w.db.connect() as c:
        sid = c.scalar(f"SELECT id FROM {S}.stock WHERE location_id = %(l)s AND qty > 0", {"l": loc})
    r = w.c.get(f"/web/holds?warehouse={w.wh}&place=nic-tu")
    assert r.status_code == 404 and "Neznáme miesto NIC-TU" in r.text
    page = w.c.get(f"/web/holds?warehouse={w.wh}&place=whl-01").text
    assert 'href="/web/holds"' in page and f'id="free-{sid}"' in page and 'value="QC"' in page
    base = dict(warehouse=w.wh, place="WHL-01", stock=sid, action="hold", hold="QC", reason="reklamacia")
    r = w.c.post("/web/holds", data=_form(w.c, page, **base, qty="9"))
    assert r.status_code == 409 and f'id="free-{sid}"' in r.text                 # more than is free: refused
    r = w.c.post("/web/holds", data=_form(w.c, page, **base, qty="2"))
    assert (r.status_code, r.headers["location"]) == (303, f"/web/holds?warehouse={w.wh}&place=WHL-01&done=held")
    with w.db.connect() as c:
        held = c.one(f"SELECT id, qty, held_by FROM {S}.stock WHERE location_id = %(l)s AND hold_code = 'QC'",
                     {"l": loc})
    assert (float(held.qty), held.held_by) == (2.0, w.web.office)
    page = w.c.get(f"/web/holds?warehouse={w.wh}&done=held").text
    row = re.search(rf'<tr id="held-{held.id}".*?</tr>', page, re.S).group(0)
    assert "Tovar je pozdržaný" in page and "WHL1" in row and "Kontrola kvality" in row and "Kancelária Webová" in row
    r = w.c.post("/web/holds", data=_form(w.c, page, warehouse=w.wh, stock=held.id, action="release", qty="2"))
    assert (r.status_code, r.headers["location"]) == (303, f"/web/holds?warehouse={w.wh}&done=released")
    with w.db.connect() as c:
        assert c.scalar(f"SELECT COALESCE(SUM(qty), 0) FROM {S}.stock WHERE location_id = %(l)s "
                        "AND hold_code IS NOT NULL", {"l": loc}) == 0


def test_users_page_admin_only_save_and_pin(ow):
    """Only the admin sees users; a new user with roles, a change of roles, a PIN that works, no self-lockout."""
    w = ow
    assert w.c.get("/web/users").status_code == 403                              # the office is not admin
    with w.db.begin() as c:
        u = _insert(c, "app_user", dict(login="web_admin", display_name="Admin Web"))
        _insert(c, "user_role", dict(user_id=u, role="admin"), returning=False)
    set_pin(w.db, "web_admin", "864200")
    ac = w.web.client()
    assert w.web.login(ac, "web_admin", "864200").status_code == 303
    page = ac.get("/web/users").text
    assert 'href="/web/users"' in page and "web_kancel" in page and "Nový používateľ" in page
    form = {"csrf": ac.cookies.get("sm_csrf"), "step": _step(page), "action": "save", "login": "novy.skladnik",
            "name": "Nový Skladník", "roles": ["picker", "counter"], "active": "1"}
    r = ac.post("/web/users", data=form)
    assert (r.status_code, r.headers["location"]) == (303, "/web/users?edit=novy.skladnik&done=saved")
    with w.db.connect() as c:
        uid = c.scalar(f"SELECT id FROM {S}.app_user WHERE login = 'novy.skladnik'")
        assert sorted(c.column(f"SELECT role FROM {S}.user_role WHERE user_id = %(u)s", {"u": uid})) == \
            ["counter", "picker"]
    page = ac.get("/web/users?edit=novy.skladnik").text
    assert "Upraviť používateľa" in page and 'value="counter" checked' in page and 'id="pin"' in page
    r = ac.post("/web/users", data={**form, "step": _step(page), "roles": ["picker"]})
    assert r.status_code == 303
    with w.db.connect() as c:
        assert c.column(f"SELECT role FROM {S}.user_role WHERE user_id = %(u)s", {"u": uid}) == ["picker"]

    pin = {"csrf": ac.cookies.get("sm_csrf"), "action": "pin", "login": "novy.skladnik"}
    r = ac.post("/web/users", data={**pin, "pin": "12"})
    assert r.status_code == 400 and "PIN má 6 až 32 číslic" in r.text
    r = ac.post("/web/users", data={**pin, "pin": "975310"})
    assert (r.status_code, r.headers["location"]) == (303, "/web/users?edit=novy.skladnik&done=pin")
    with w.db.connect() as c:                                                   # a picker signs in on the scanner
        assert verify_pin("975310", c.scalar(f"SELECT pin_hash FROM {S}.app_user WHERE id = %(u)s", {"u": uid}))

    page = ac.get("/web/users?edit=web_admin").text                             # no self-lockout
    r = ac.post("/web/users", data={"csrf": ac.cookies.get("sm_csrf"), "step": _step(page), "action": "save",
                                    "login": "web_admin", "name": "Admin Web", "roles": ["admin"]})
    assert r.status_code == 409
    with w.db.connect() as c:
        assert c.scalar(f"SELECT is_active FROM {S}.app_user WHERE login = 'web_admin'")


def test_T6_goods_on_a_cart_without_a_run_are_a_problem_after_hours(ow):
    """Review v19 M4, T6: goods left on a cart without a picking run are on the overview of carts and ramps at once
    and in Problems of the board once nothing changed for longer than the chosen hours."""
    w = ow
    _item(w, "WCT1")
    cart, loc = _vloc(w, "VOZ-T6", kind="cart"), _vloc(w, "WCT-01")
    w.received_stock("WCT1", 3, to=loc)
    with w.db.connect() as c:
        sid = c.scalar(f"SELECT id FROM {S}.stock WHERE location_id = %(l)s AND qty > 0", {"l": loc})
    w.do("putaway", stock_id=sid, qty=3, to_location_id=cart)
    over = w.c.get(f"/web/waiting-goods?warehouse={w.wh}").text
    row = re.search(rf'<tr id="place-{cart}".*?</tr>', over, re.S).group(0)
    assert 'href="/web/waiting-goods"' in over and "VOZ-T6" in row and "na vozíku" in row and "WCT1" in row
    board = w.c.get(f"/web/picking?warehouse={w.wh}&hours=4").text
    assert f'id="waiting-{cart}"' not in board                                  # fresh: not a problem yet
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.stock SET updated_at = {shifted(w.dialect, 'updated_at', '-%(m)s', 'minute')} "
                  "WHERE location_id = %(l)s", {"m": 300, "l": cart})
    board = w.c.get(f"/web/picking?warehouse={w.wh}&hours=4").text
    item = re.search(rf'<li id="waiting-{cart}".*?</li>', board, re.S).group(0)
    assert "Tovar na vozíku alebo rampe dlhšie ako 4 h" in board and "VOZ-T6" in item and "5 h" in item
    assert f'id="waiting-{cart}"' not in w.c.get(f"/web/picking?warehouse={w.wh}&hours=8").text
    w.do("putaway", stock_id=_cart_stock(w, cart), qty=3, to_location_id=loc)   # off the cart: gone from the list
    assert f'id="place-{cart}"' not in w.c.get(f"/web/waiting-goods?warehouse={w.wh}").text


def _cart_stock(w, cart):
    with w.db.connect() as c:
        return c.scalar(f"SELECT s.id FROM {S}.stock s WHERE s.location_id = %(l)s AND s.qty > 0", {"l": cart})
