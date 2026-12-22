"""Z88 on the web: the office adds a label printer, sets parcel labels at release, edits the warehouse's label template
with a PDF preview (nothing saved until Save; a wrong template is refused with the reason), goes back to the built-in
one, and sees the print jobs with a PDF of a parcel job and a reprint."""
import json
import re

import pytest

from stowmesh import printing
from stowmesh.core import setting
from tests.test_printing import Printer, _order
from tests.test_web import Web

S = "stowmesh"


@pytest.fixture(scope="module")
def wp(world):
    w = world
    w.web = Web(w)
    w.c = w.web.client()
    assert w.web.login(w.c, "web_kancel", "246810").status_code == 303
    w.zebra = Printer()
    w.db.print_transport = w.zebra
    yield w
    w.db.print_transport = None


def _step(html):
    return re.search(r'name="step" value="([0-9a-f-]{36})"', html).group(1)


def _post(w, path, page, **data):
    form = {"csrf": w.c.cookies.get("sm_csrf"), "step": _step(page), "warehouse": str(w.wh), **data}
    return w.c.post(path, data=form)


def test_printer_settings_template_and_jobs(wp):
    w = wp
    page = w.c.get("/web/printers").text
    assert 'href="/web/printers"' in page and 'id="printer-form"' in page and 'id="printer-ZT1"' not in page

    r = _post(w, "/web/printers", page, what="printer", code="zt1", name="Zebra expedícia", address="10.0.0.9:9100",
              dpi="203", is_active="1")
    assert (r.status_code, r.headers["location"]) == (303, f"/web/printers?warehouse={w.wh}&tpl=parcel&done=printer")
    r = _post(w, "/web/printers", w.c.get("/web/printers").text, what="printer", code="ZT2", name="x",
              address="bad address", dpi="203")
    assert r.status_code == 400                                         # the address is checked by the command
    page = w.c.get("/web/printers?edit=ZT1").text
    assert 'id="printer-ZT1"' in page and 'value="10.0.0.9:9100"' in page and "readonly" in page

    bad = _post(w, "/web/printers", page, what="settings", label_printer="ZT1", release_labels="x",
                sscc_prefix="0000000")
    assert bad.status_code == 400
    r = _post(w, "/web/printers", w.c.get("/web/printers").text, what="settings", label_printer="ZT1",
              release_labels="1", sscc_prefix="0858000")
    assert r.status_code == 303, r.text
    with w.db.connect() as c:
        assert [setting(c, w.wh, n) for n in ("label_printer", "release_labels", "sscc_prefix")] == \
            ["ZT1", "1", "0858000"]
    page = w.c.get("/web/printers").text                # Z94: the format of label PDFs from the web
    assert '<option value="a4_3x8" selected>' in page
    assert _post(w, "/web/printers", page, what="sheet", label_sheet="a5").status_code == 400
    r = _post(w, "/web/printers", w.c.get("/web/printers").text, what="sheet", label_sheet="roll_62x40")
    assert r.status_code == 303, r.text
    assert '<option value="roll_62x40" selected>' in w.c.get("/web/labels").text
    w.set("label_sheet", "a4_3x8")

    page = w.c.get("/web/printers?tpl=parcel").text
    body = json.loads(re.search(r'<textarea name="body"[^>]*>(.*?)</textarea>', page, re.S).group(1)
                      .replace("&#34;", '"').replace("&quot;", '"').replace("&amp;", "&").replace("&lt;", "<")
                      .replace("&gt;", ">").replace("&#39;", "'"))
    assert body == printing.builtin_template("parcel")
    body["name"] = "Balík skladu"
    body["blocks"].append({"type": "text", "at": [4, 4], "text": "VLASTNÝ {order.doc_no}", "height": 3})
    text = json.dumps(body, ensure_ascii=False)
    r = _post(w, "/web/printers/preview", page, tpl="parcel", code="parcel", body=text)
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf" and r.content[:5] == b"%PDF-"
    with w.db.connect() as c:                                            # a preview saves nothing
        assert printing.template(c, w.wh, "parcel")[1] is False
    r = _post(w, "/web/printers/preview", page, tpl="parcel", code="parcel", body='{"kind": "parcel", "blocks": [')
    assert r.status_code == 400 and 'name="body"' in r.text              # back in the editor with the text kept
    wrong = text.replace("{order.doc_no}", "{order.nonsense}")
    r = _post(w, "/web/printers", page, what="template", tpl="parcel", code="parcel", body=wrong)
    assert r.status_code == 400 and "order.nonsense" in r.text

    r = _post(w, "/web/printers", page, what="template", tpl="parcel", code="parcel", body=text)
    assert (r.status_code, r.headers["location"]) == (303, f"/web/printers?warehouse={w.wh}&tpl=parcel&done=template")
    with w.db.connect() as c:
        templ, own = printing.template(c, w.wh, "parcel")
    assert own and templ["name"] == "Balík skladu"
    page = w.c.get("/web/printers?tpl=parcel").text
    assert 'value="builtin"' in page                                    # the way back is offered

    oid = _order(w)
    codes = w.do("release", w.clerk_ctx, order_id=oid)["labels"]
    assert len(codes) == 1 and codes[0].startswith("0858000")
    assert len(w.zebra.sent) == 1 and "VLASTNÝ OP26/04127" in w.zebra.sent[0][1]
    with w.db.connect() as c:
        jid = c.scalar(f"SELECT id FROM {S}.print_job WHERE outbound_order_id = %(o)s", {"o": oid})
    page = w.c.get("/web/printers").text
    assert f'id="job-{jid}"' in page and f'href="/web/printers/jobs/{jid}/pdf"' in page
    pdf = w.c.get(f"/web/printers/jobs/{jid}/pdf")
    assert pdf.status_code == 200 and pdf.content[:5] == b"%PDF-"
    assert w.c.get("/web/printers/jobs/999999999/pdf").status_code == 404

    r = _post(w, "/web/printers", page, what="reprint", job=str(jid))
    assert r.status_code == 303 and len(w.zebra.sent) == 2 and w.zebra.sent[1] == w.zebra.sent[0]

    page = w.c.get("/web/printers?tpl=new").text                        # a further variant of the parcel label
    assert 'name="code"' in page and "&#34;match&#34;" in page
    b2b = {**printing.builtin_template("parcel"), "name": "Rozvoz B2B", "match": {"order.channel": ["b2b", "route"]}}
    b2b["blocks"] = b2b["blocks"] + [{"type": "text", "at": [4, 4], "text": "ROZVOZ {order.doc_no}", "height": 3}]
    r = _post(w, "/web/printers", page, what="template", tpl="new", code="parcel", body=json.dumps(b2b))
    assert r.status_code == 400                                          # a new one does not replace the kind's
    r = _post(w, "/web/printers", page, what="template", tpl="new", code="rozvoz-b2b", body=json.dumps(b2b))
    assert (r.status_code, r.headers["location"]) == (303, f"/web/printers?warehouse={w.wh}&tpl=rozvoz-b2b&done=template")
    page = w.c.get("/web/printers?tpl=rozvoz-b2b").text
    assert "Rozvoz B2B (rozvoz-b2b)" in page and "Rozvoz B2B" in page and 'value="builtin"' in page
    with w.db.connect() as c:
        assert sorted(printing.own_templates(c, w.wh, "parcel")) == ["parcel", "rozvoz-b2b"]
    r = _post(w, "/web/printers", page, what="builtin", tpl="rozvoz-b2b", code="rozvoz-b2b")
    assert r.status_code == 303
    with w.db.connect() as c:
        assert sorted(printing.own_templates(c, w.wh, "parcel")) == ["parcel"]

    r = _post(w, "/web/printers", w.c.get("/web/printers").text, what="builtin", tpl="parcel", code="parcel")
    assert r.status_code == 303
    with w.db.connect() as c:
        assert printing.template(c, w.wh, "parcel")[1] is False
    w.set("release_labels", "0")


def test_builtin_templates_pass_the_check_and_login_is_needed(wp):
    for kind in ("parcel", "item", "location", "tag"):
        printing.checked(printing.builtin_template(kind), kind)
    r = wp.web.client().get("/web/printers")
    assert r.status_code in (302, 303) and "/web/login" in r.headers["location"]
