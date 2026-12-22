"""Z88: printing labels from the server — printers, the warehouse's own template, parcel labels at release (new SSCC
from the sequence, bound to the order), sending after the commit (a printer that is off does not roll back the step),
a reprint, labels of items and locations, the preview and the upgrade of an existing database."""
import json

import pytest

from stowmesh import barcodes, printing
from stowmesh.ddl import upgrade_labels
from stowmesh.domain import DomainError
from tests.test_labels import parse

S = "stowmesh"


class Printer:
    """Stands in for the TCP connection to printers: what came to which address; an address in down refuses."""

    def __init__(self):
        self.sent, self.down = [], set()

    def __call__(self, address, data):
        if address in self.down:
            raise ConnectionRefusedError(111, "Connection refused")
        self.sent.append((address, data.decode("utf-8")))


@pytest.fixture
def zebra(world):
    p = Printer()
    world.db.print_transport = p
    world.do("upsert_printer", world.clerk_ctx, warehouse_id=world.wh, code="ZT230", name="Zebra expedícia",
             address="10.0.0.5")
    yield p
    world.db.print_transport = None
    world.set("release_labels", "0")


def _order(w, qty=1, carrier="DPD", city="Žilina"):
    w.received_stock("X100", qty, to=w.a1)
    oid = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=w.next_doc("OP"),
               erp_doc_no="OP26/04127", lines=[("1", "X100", qty)], customer_ref="C-7",
               ship_to={"name": "Autoservis Kováč", "street": "Hlavná 12", "zip": "010 01", "city": city},
               carrier_code=carrier)["order_id"]
    assert w.do("allocate", order_id=oid)["status"] == "allocated"
    return oid


def _job(w, jid):
    with w.db.connect() as c:
        return c.one(f"SELECT * FROM {S}.print_job WHERE id = %(j)s", {"j": jid})


def test_release_prints_parcel_labels_bound_to_the_order(world, zebra):
    w = world
    w.set("release_labels", "2")
    oid = _order(w)
    res = w.do("release", w.clerk_ctx, order_id=oid)
    codes = res["labels"]
    assert len(codes) == 2 and all(len(s) == 18 and s.isdigit() for s in codes)
    assert all(barcodes.check_digit(s[:17]) == s[17] for s in codes) and codes[0].startswith("0000000")
    assert len(zebra.sent) == 1
    address, zpl = zebra.sent[0]
    assert address == "10.0.0.5" and zpl.count("^XA") == 2
    assert "Autoservis Kováč" in zpl and f"(00){codes[1]}" in zpl and "OP26/04127" in zpl and "2 / 2" in zpl
    with w.db.connect() as c:
        job = c.one(f"SELECT * FROM {S}.print_job WHERE outbound_order_id = %(o)s", {"o": oid})
    assert (job.status, job.label_count, job.tries) == ("sent", 2, 1) and job.sent_at is not None
    other = _order(w)
    w.set("release_labels", "0")
    w.do("release", w.clerk_ctx, order_id=other)
    with pytest.raises(DomainError) as e:                         # the label of one order does not open another's parcel
        w.do("open_parcel", order_id=other, sscc=codes[0])
    assert e.value.code == "label_other_order" and e.value.data["order_id"] == oid
    assert w.do("open_parcel", order_id=oid, sscc=codes[0])["parcel_id"]


def test_printer_off_does_not_roll_back_the_release(world, zebra):
    w = world
    w.set("release_labels", "1")
    zebra.down.add("10.0.0.5")
    oid = _order(w)
    res = w.do("release", w.clerk_ctx, order_id=oid)
    assert res["status"] == "released" and len(res["labels"]) == 1
    with w.db.connect() as c:
        jid = c.scalar(f"SELECT id FROM {S}.print_job WHERE outbound_order_id = %(o)s", {"o": oid})
    job = _job(w, jid)
    assert job.status == "failed" and "refused" in job.error
    zebra.down.clear()
    assert printing.retry_failed(w.db) == {jid: "sent"}           # the scheduler sends it again
    assert _job(w, jid).status == "sent" and _job(w, jid).tries == 2
    again = w.do("reprint_job", w.clerk_ctx, job_id=jid)          # the same codes once more (damaged labels)
    assert again["labels"] == 1 and zebra.sent[-1][1] == zebra.sent[-2][1]


def test_more_labels_from_the_office_and_without_a_printer(world, zebra):
    w = world
    oid = _order(w)
    w.do("release", w.clerk_ctx, order_id=oid)
    res = w.do("print_parcel_labels", w.clerk_ctx, order_id=oid, count=3)
    assert len(res["codes"]) == 3 and len(set(res["codes"])) == 3
    with pytest.raises(DomainError) as e:
        w.do("print_parcel_labels", w.clerk_ctx, order_id=oid, count=3, printer_code="NOPE")
    assert e.value.code == "not_found"
    with pytest.raises(DomainError):
        w.do("print_parcel_labels", w.clerk_ctx, order_id=oid, count=21)
    w.do("upsert_printer", w.clerk_ctx, warehouse_id=w.wh, code="ZT230", name="Zebra", address="10.0.0.5",
         is_active=False)
    w.set("release_labels", "1")                                  # no active printer: release goes on, job waits
    other = _order(w)
    assert w.do("release", w.clerk_ctx, order_id=other)["status"] == "released"
    with w.db.connect() as c:
        job = c.one(f"SELECT * FROM {S}.print_job WHERE outbound_order_id = %(o)s", {"o": other})
    assert job.status == "failed" and job.printer_id is None
    w.do("upsert_printer", w.clerk_ctx, warehouse_id=w.wh, code="ZT230", name="Zebra", address="10.0.0.5:9100")
    assert w.do("reprint_job", w.clerk_ctx, job_id=job.id)["printer"] == "ZT230"
    assert _job(w, job.id).status == "sent"


def test_own_template_replaces_the_builtin_one(world, zebra):
    w = world
    t = printing.builtin_template("location")
    t["blocks"].append({"type": "text", "at": [50, 40], "text": "REGÁL {location.code|upper}", "height": 4})
    res = w.do("set_label_template", w.clerk_ctx, warehouse_id=w.wh, kind="location", body=json.dumps(t))
    assert res["own"]
    w.do("print_labels", w.clerk_ctx, warehouse_id=w.wh, kind="location", codes=["A-01", "A-02"])
    assert zebra.sent[-1][1].count("^XA") == 2 and "REGÁL A-02" in zebra.sent[-1][1]
    with w.db.connect() as c:
        pdf = printing.preview_pdf(c, w.wh, "location")
    assert len(parse(pdf)[0]) == 1
    bad = dict(t, blocks=[{"type": "text", "at": [0, 0], "text": "x", "height": -1}])
    with pytest.raises(DomainError) as e:
        w.do("set_label_template", w.clerk_ctx, warehouse_id=w.wh, kind="location", body=bad)
    assert e.value.code == "bad_template" and "blocks[0]" in str(e.value)
    with pytest.raises(DomainError):                              # a parcel template saved as location
        w.do("set_label_template", w.clerk_ctx, warehouse_id=w.wh, kind="location",
             body=printing.builtin_template("parcel"))
    assert not w.do("set_label_template", w.clerk_ctx, warehouse_id=w.wh, kind="location", body="")["own"]
    w.do("print_labels", w.clerk_ctx, warehouse_id=w.wh, kind="item", item_ids=[w.x])
    assert "X-100" in zebra.sent[-1][1]


def test_variants_of_one_kind_by_match_and_by_code(world, zebra):
    """More templates of one kind side by side, made only of JSON: each label gets its own by "match" (the most
    conditions win), otherwise the warehouse's template of the kind or the built-in one; template_code chooses one
    (e.g. a pallet label); the job keeps the template it was printed with."""
    w = world
    w.set("release_labels", "1")
    base = printing.builtin_template("parcel")

    def variant(name, mark, match=None):
        t = {**base, "name": name, "blocks": base["blocks"] + [{"type": "text", "at": [4, 4], "height": 3,
                                                                 "text": mark + " {order.doc_no}"}]}
        return json.dumps({**t, "match": match} if match else t)

    def release(**kw):
        oid = _order(w, **kw)
        w.do("release", w.clerk_ctx, order_id=oid)
        with w.db.connect() as c:
            job = c.one(f"SELECT * FROM {S}.print_job WHERE outbound_order_id = %(o)s", {"o": oid})
        return oid, job, zebra.sent[-1][1]

    for code, body in (("allegro-dpd", variant("Allegro DPD", "DPDLBL", {"order.carrier": "dpd"})),
                       ("dpd-zilina", variant("DPD Žilina", "ZILINALBL", {"order.carrier": "DPD",
                                                                           "ship_to.city": ["Žilina", "Martin"]})),
                       ("paleta", variant("Paleta", "PALETALBL"))):
        assert w.do("set_label_template", w.clerk_ctx, warehouse_id=w.wh, code=code, body=body)["kind"] == "parcel"
    with w.db.connect() as c:
        assert sorted(printing.own_templates(c, w.wh, "parcel")) == ["allegro-dpd", "dpd-zilina", "paleta"]

    _, job, zpl = release()                                        # DPD to Žilina: two conditions beat one
    assert job.template_code == "dpd-zilina" and "ZILINALBL" in zpl and "DPDLBL" not in zpl
    _, job, zpl = release(city="Bratislava")
    assert job.template_code == "allegro-dpd" and "DPDLBL" in zpl
    oid, job, zpl = release(carrier="ROZVOZ")                      # no match: the built-in one (paleta only by code)
    assert job.template_code == "parcel" and not any(m in zpl for m in ("DPDLBL", "ZILINALBL", "PALETALBL"))
    res = w.do("print_parcel_labels", w.clerk_ctx, order_id=oid, count=2, template_code="paleta")
    assert _job(w, res["job_id"]).template_code == "paleta" and zebra.sent[-1][1].count("PALETALBL") == 2
    with w.db.connect() as c:
        assert parse(printing.job_preview_pdf(c, res["job_id"]))
    with pytest.raises(DomainError) as e:
        w.do("print_parcel_labels", w.clerk_ctx, order_id=oid, template_code="nope")
    assert e.value.code == "not_found"

    for code, body, err in (("parcel", printing.builtin_template("item"), "bad_payload"),   # code of another kind
                            ("Zlý kód", variant("x", "X"), "bad_payload"),
                            ("x", variant("x", "X", {"order.carier": "DPD"}), "bad_template"),
                            ("x", variant("x", "X", {"order.carrier": {"a": 1}}), "bad_template")):
        with pytest.raises(DomainError) as e:
            w.do("set_label_template", w.clerk_ctx, warehouse_id=w.wh, code=code, body=body)
        assert e.value.code == err, code
    for code in ("allegro-dpd", "dpd-zilina", "paleta"):
        assert not w.do("set_label_template", w.clerk_ctx, warehouse_id=w.wh, code=code, body="")["own"]


def test_auto_estimate_by_volume_and_weight(world, zebra):
    w = world
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.item SET volume_l = 10, weight_kg = 2 WHERE id = %(i)s", {"i": w.x})
        if not c.scalar(f"SELECT COUNT(*) FROM {S}.parcel_type WHERE code = 'K40'"):
            c.execute(f"INSERT INTO {S}.parcel_type (code, name, volume_l, max_kg) VALUES ('K40', 'Kartón', 40, 30)")
    oid = _order(w, 7)                                            # 70 l into 40 l × 0.8 = 3 parcels, 14 kg < 30
    with w.db.connect() as c:
        assert printing.estimate_parcels(c, oid) == 3
    w.set("release_labels", "auto")
    assert len(w.do("release", w.clerk_ctx, order_id=oid)["labels"]) == 3
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.item SET volume_l = NULL, weight_kg = NULL WHERE id = %(i)s", {"i": w.x})


@pytest.mark.parametrize("name, value, ok", [("sscc_prefix", "0859000", True), ("sscc_prefix", "08x", False),
                                             ("sscc_prefix", "0" * 13, False), ("release_labels", "auto", True),
                                             ("release_labels", "21", False), ("label_printer", "ZT230", True),
                                             ("label_printer", "NONE", False)])
def test_setting_values(world, zebra, name, value, ok):
    w = world
    if ok:
        w.do("set_setting", w.boss_ctx, warehouse_id=w.wh, name=name, value=value)
    else:
        with pytest.raises(DomainError):
            w.do("set_setting", w.boss_ctx, warehouse_id=w.wh, name=name, value=value)
    w.set(name, {"sscc_prefix": "0000000", "release_labels": "0", "label_printer": ""}[name] or "ZT230")


def test_printer_address_is_checked(world):
    w = world
    for address in ("", "10.0.0.5:0", "10.0.0.5:99999", "host name", "a;b"):
        with pytest.raises(DomainError):
            w.do("upsert_printer", w.clerk_ctx, warehouse_id=w.wh, code="P2", name="x", address=address)
    with pytest.raises(DomainError):
        w.do("upsert_printer", w.ctx, warehouse_id=w.wh, code="P2", name="x", address="zebra2.local")


def test_api_preview_jobs_and_job_pdf(world, zebra):
    from fastapi.testclient import TestClient
    from stowmesh.api import create_app
    from stowmesh.api.auth import issue_token, set_pin
    w = world
    set_pin(w.db, "jano", "123456")
    client = TestClient(create_app(w.db))
    r = client.post("/v1/auth/login", json={"login": "jano", "pin": "123456"},
                    headers={"Authorization": f"Bearer {issue_token(w.db, 'RF-01')}"})
    h = {"Authorization": f"Bearer {r.json()['token']}"}
    r = client.get(f"/v1/labels/preview?warehouse_id={w.wh}&kind=parcel", headers=h)
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"
    bad = {"kind": "item", "size_mm": [50, 25], "blocks": [{"type": "circle"}]}
    r = client.post("/v1/labels/preview", json={"warehouse_id": w.wh, "kind": "item", "template": bad}, headers=h)
    assert r.status_code == 422 and r.json()["error"] == "bad_template"
    oid = _order(w)
    w.do("release", w.clerk_ctx, order_id=oid)
    jid = w.do("print_parcel_labels", w.clerk_ctx, order_id=oid, count=2)["job_id"]
    r = client.get(f"/v1/print-jobs?warehouse_id={w.wh}&limit=5", headers=h)
    assert r.status_code == 200 and r.json()["jobs"][0]["id"] == jid and r.json()["jobs"][0]["status"] == "sent"
    r = client.get(f"/v1/print-jobs/{jid}/pdf", headers=h)
    assert r.status_code == 200 and len(parse(r.content)[0]) == 2


def test_upgrade_labels(world):
    """A database installed from today's schema already has it; a rerun changes nothing."""
    assert upgrade_labels(world.db) == []


def test_zpl_tag_codes_pass_the_pdf_check(world, zebra):
    """AI review v19 S7: a tag code with a right check digit but never given out nor adopted is refused for the ZPL of
    a printer exactly as for the PDF — no label comes out that a scan then refuses."""
    w = world
    from stowmesh.core import tag_code
    code = tag_code(900000001)
    with pytest.raises(DomainError) as e:
        w.do("print_labels", w.clerk_ctx, warehouse_id=w.wh, kind="tag", codes=[code])
    assert e.value.code == "bad_tag" and not zebra.sent
    issued = w.do("print_tags", w.clerk_ctx, warehouse_id=w.wh, count=1)["codes"]
    w.do("print_labels", w.clerk_ctx, warehouse_id=w.wh, kind="tag", codes=issued)
    assert len(zebra.sent) == 1 and issued[0] in zebra.sent[0][1]


def test_reprint_keeps_the_resolution_of_the_job(world, zebra):
    """AI review v19 S8: the ZPL of a job is in dots of the resolution it was made in — after the same printer is set
    to another resolution, a reprint is refused (print anew) instead of coming out smaller."""
    w = world
    opts = dict(warehouse_id=w.wh, kind="location", codes=["A-01"])
    job = w.do("print_labels", w.clerk_ctx, **opts)
    assert _job(w, job["job_id"]).dpi == 203
    w.do("upsert_printer", w.clerk_ctx, warehouse_id=w.wh, code="ZT230", name="Zebra expedícia", address="10.0.0.5",
         dpi=300)
    sent = len(zebra.sent)
    with pytest.raises(DomainError) as e:
        w.do("reprint_job", w.clerk_ctx, job_id=job["job_id"])
    assert e.value.code == "bad_printer" and len(zebra.sent) == sent
    new = w.do("print_labels", w.clerk_ctx, **opts)          # a new print is made in 300 dpi and reprints as it is
    assert _job(w, new["job_id"]).dpi == 300
    w.do("reprint_job", w.clerk_ctx, job_id=new["job_id"])
    assert zebra.sent[-1][1] == zebra.sent[-2][1]
