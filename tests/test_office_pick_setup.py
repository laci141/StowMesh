"""B3.8 (review v19 #2): the office sets up picking on the web — the picking rules (a new set with a reason, every error
at once, older sets), wave templates with the departures of carriers, and where each picker takes runs."""
import json
import re
import uuid

import pytest

from stowmesh.core import S
from stowmesh.api.auth import set_pin

from .conftest import ins
from .test_web import Web
from .test_web_office import _step

RULES = [{"name": "Kuriér DPD", "when": {"carrier": "DPD"}, "pick": "discrete"},
         {"name": "Ostatné", "pick": "discrete"}]


@pytest.fixture(scope="module")
def ps(world):
    w = world
    w.web = Web(w)
    with w.db.begin() as c:
        w.boss_web = ins(c, "app_user", login="web_veduci", display_name="Vedúci Webový")
        c.execute(f"INSERT INTO {S}.user_role (user_id, role) VALUES (%(u)s, 'supervisor')", {"u": w.boss_web})
    set_pin(w.db, "web_veduci", "975310")
    w.c = w.web.client()
    assert w.web.login(w.c, "web_kancel", "246810").status_code == 303
    w.sc = w.web.client()
    assert w.web.login(w.sc, "web_veduci", "975310").status_code == 303
    return w


def _form(c, page, **kw):
    return {"csrf": c.cookies.get("sm_csrf"), "step": _step(page), **kw}


def test_rules_a_new_set_with_a_reason_and_every_error_at_once(ps):
    w = ps
    page = w.c.get(f"/web/pick-rules?warehouse={w.wh}").text
    assert "Pravidlá vychystávania" in page and "každá objednávka sa vychystá samostatne" in page

    bad = [{"name": "", "pick": "zigzag"}, {"name": "X", "when": {"nonsense": 1}}]
    r = w.c.post("/web/pick-rules", data=_form(w.c, page, warehouse=str(w.wh), rules=json.dumps(bad), reason="test"))
    assert r.status_code == 400
    assert "name is missing" in r.text and "zigzag" in r.text and "nonsense" in r.text     # all errors, not only one
    assert "zigzag" in r.text[r.text.index("<textarea"):]                                 # what was typed stays
    r = w.c.post("/web/pick-rules", data=_form(w.c, page, warehouse=str(w.wh), rules="[{", reason="test"))
    assert r.status_code == 400 and "nie sú platný JSON" in r.text
    r = w.c.post("/web/pick-rules", data=_form(w.c, page, warehouse=str(w.wh), rules=json.dumps(RULES), reason=""))
    assert r.status_code == 409 and "DPD" in r.text[r.text.index("<textarea"):]                              # no reason, nothing saved

    r = w.c.post("/web/pick-rules", data=_form(w.c, page, warehouse=str(w.wh), rules=json.dumps(RULES),
                                               reason="DPD zvlášť"))
    assert (r.status_code, r.headers["location"]) == (303, f"/web/pick-rules?warehouse={w.wh}&done=rules")
    page = w.c.get(r.headers["location"]).text
    assert "Pravidlá sú uložené" in page
    valid = page[page.index('id="valid"'):page.index('id="new"')]
    assert "Kuriér DPD" in valid and "carrier=DPD" in valid and "každá objednávka (predvolené)" in valid
    assert "DPD zvlášť" in page[page.index('id="history"'):]
    assert json.loads(re.search(r"<textarea[^>]*>(.*?)</textarea>", page, re.S).group(1)
                      .replace("&#34;", '"').replace("&quot;", '"')) == RULES                 # the next change starts here


def test_wave_template_added_changed_and_departures_of_a_carrier(ps):
    w = ps
    page = w.c.get(f"/web/wave-templates?warehouse={w.wh}").text
    assert "Šablóny vĺn" in page and "objednávky sa uvoľňujú ručne" in page
    form = _form(w.c, page, warehouse=str(w.wh), what="template", code="RANO", name="Ranná", release_mode="scheduled",
                 times="", is_active="1")
    r = w.c.post("/web/wave-templates", data=form)
    assert r.status_code == 409 and 'value="RANO"' in r.text                        # at times without times
    r = w.c.post("/web/wave-templates", data={**form, "step": str(uuid.uuid4()), "min_orders": "nula"})
    assert r.status_code == 400 and "min_orders" in r.text
    r = w.c.post("/web/wave-templates", data={**form, "step": str(uuid.uuid4()), "times": "06:30, 10:00",
                                              "days": "12345"})
    assert r.status_code == 303, re.findall(r'rose-700">(.*?)</div>', r.text, re.S)
    assert r.headers["location"] == f"/web/wave-templates?warehouse={w.wh}&done=template"
    page = w.c.get(r.headers["location"]).text
    row = re.search(r'<tr id="template-RANO".*?</tr>', page, re.S).group(0)
    assert "06:30,10:00" in row and "12345" in row and "áno" in row

    page = w.c.get(f"/web/wave-templates?warehouse={w.wh}&edit=RANO").text          # a change keeps the code
    edit = page[page.index('id="template-form"'):]
    assert 'value="RANO" maxlength="20" class="input w-28" readonly' in edit and 'value="06:30,10:00"' in edit
    r = w.c.post("/web/wave-templates", data=_form(w.c, page, warehouse=str(w.wh), what="template", code="RANO",
                                                   name="Ranná", release_mode="count", min_orders="20",
                                                   max_wait_min="45"))
    assert r.status_code == 303
    with w.db.connect() as c:
        t = c.one(f"SELECT * FROM {S}.wave_template WHERE warehouse_id = %(w)s AND code = 'RANO'", {"w": w.wh})
    assert (t.release_mode, t.min_orders, t.max_wait_min, bool(t.is_active)) == ("count", 20, 45, False)

    page = w.c.get(f"/web/wave-templates?warehouse={w.wh}").text
    r = w.c.post("/web/wave-templates", data=_form(w.c, page, warehouse=str(w.wh), what="departures",
                                                   departure_carrier="DPD", departure_times="14:00, 16:30",
                                                   departure_lead="45"))
    assert (r.status_code, r.headers["location"]) == (303, f"/web/wave-templates?warehouse={w.wh}&done=departures")
    page = w.c.get(r.headers["location"]).text
    row = re.search(r'<tr id="carrier-DPD".*?</tr>', page, re.S).group(0)
    assert "14:00, 16:30" in row and "každý deň" in row and ">45<" in row
    r = w.c.post("/web/wave-templates", data=_form(w.c, page, warehouse=str(w.wh), what="departures",
                                                   departure_carrier="DPD", departure_times="", departure_lead="45"))
    assert r.status_code == 303                                                  # empty = the carrier has none
    assert 'id="carrier-DPD"' not in w.c.get(f"/web/wave-templates?warehouse={w.wh}").text


def test_scope_of_pickers_the_supervisor_ticks_zones(ps):
    w = ps
    with w.db.begin() as c:
        zone = ins(c, "zone", warehouse_id=w.wh, code="WS-B", name="Regály B")
    page = w.c.get(f"/web/work-scope?warehouse={w.wh}").text                   # the office sees, does not change
    row = re.search(rf'<tr id="picker-{w.web.picker}".*?</tr>', page, re.S).group(0)
    assert "Skladník Web" in row and "disabled" in row and "<button" not in row

    page = w.sc.get(f"/web/work-scope?warehouse={w.wh}").text
    row = re.search(rf'<tr id="picker-{w.web.picker}".*?</tr>', page, re.S).group(0)
    assert 'value="WS-B"' in row and "checked" not in row
    r = w.sc.post("/web/work-scope", data=_form(w.sc, row, warehouse=str(w.wh), user=str(w.web.picker), zone="WS-B"))
    assert r.status_code == 303 and r.headers["location"].endswith(f"done=scope#picker-{w.web.picker}")
    with w.db.connect() as c:
        assert c.column(f"SELECT zone_id FROM {S}.work_scope WHERE user_id = %(u)s", {"u": w.web.picker}) == [zone]
    page = w.sc.get(f"/web/work-scope?warehouse={w.wh}").text
    row = re.search(rf'<tr id="picker-{w.web.picker}".*?</tr>', page, re.S).group(0)
    assert re.search(r'value="WS-B" checked', row)

    r = w.sc.post("/web/work-scope", data=_form(w.sc, row, warehouse=str(w.wh), user=str(w.web.picker)))
    assert r.status_code == 303                                                  # nothing ticked = everywhere
    with w.db.connect() as c:
        assert not c.scalar(f"SELECT COUNT(*) FROM {S}.work_scope WHERE user_id = %(u)s", {"u": w.web.picker})
    r = w.c.post("/web/work-scope", data=_form(w.c, row, warehouse=str(w.wh), user=str(w.web.picker), zone="WS-B"))
    assert r.status_code == 409                                                  # the office may not
