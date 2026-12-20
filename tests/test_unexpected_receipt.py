"""Goods not on a receipt (Z90, 20.12.2026): a known item that no receipt from the ERP has. The worker puts it on a place and
records it; with an ERP the row waits in the queue of new goods — the stock does not change and nothing goes to the ERP —
until the office pairs it with a line of a receipt from the ERP (received like every receipt) or rejects it. Without an ERP
the goods are received at once."""
import base64
import json
import re
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from stowmesh.api import create_app
from stowmesh.api.auth import issue_token, register_device, set_pin

from stowmesh.domain import DomainError, _insert

S = "stowmesh"


@pytest.fixture(scope="module")
def ux(world):
    w = world
    with w.db.begin() as c:
        own = _insert(c, "owner", dict(code="DIELNA", name="Dielňa"))
        w.none = _insert(c, "erp_system", dict(code="VLASTNY", adapter="none", owner_id=own))
    w.kotva = w.do("save_item", ctx=w.clerk_ctx, erp_system_id=w.none, sku="KOTVA", name="Kotva oceľová")["item_id"]
    return w


def unexpected(w, **kw):
    kw.setdefault("item_id", w.x)
    kw.setdefault("qty", 3)
    kw.setdefault("location_id", w.a1)
    return w.do("receive_unexpected", **kw)


def resolve(w, gid, **kw):
    return w.do("resolve_new_goods", ctx=w.clerk_ctx, new_goods_id=gid, **kw)


def outbox(w):
    with w.db.connect() as c:
        return c.scalar(f"SELECT COUNT(*) FROM {S}.outbox_message")


def row(w, gid):
    with w.db.connect() as c:
        return c.one(f"SELECT * FROM {S}.new_goods WHERE id = %(g)s", {"g": gid})


def receipt(w, item_code, qty):
    doc = w.next_doc("CP")
    return {**w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
                   lines=[("1", item_code, qty)]), "doc": doc}


def test_with_an_erp_the_goods_wait_and_nothing_goes_to_the_erp(ux):
    w = ux
    came = receipt(w, "Y200", 2)                 # the delivery had a receipt, but not for X
    before, msgs = w.stock(w.a2, w.x), outbox(w)
    g = unexpected(w, location_id=w.a2, inbound_order_id=came["order_id"], note="prišlo navyše")
    assert (g["status"], g["item_id"], g["receipt_id"]) == ("waiting", w.x, came["order_id"])
    assert w.stock(w.a2, w.x) == before and outbox(w) == msgs      # no stock to pick, nothing to the ERP
    r = row(w, g["new_goods_id"])
    assert (r.status, r.item_id, r.qty, r.location_id, r.barcode) == ("waiting", w.x, Decimal(3), w.a2, None)

    with pytest.raises(DomainError) as e:        # an ERP item is not received without a receipt of the ERP
        resolve(w, g["new_goods_id"])
    assert e.value.code == "receipt_line_required"

    erp = receipt(w, "X100", 3)                  # the office made the receipt in the ERP, it came
    r = resolve(w, g["new_goods_id"], inbound_line_id=erp["lines"][0]["line_id"], note="CP doplnená v ERP")
    assert (r["item_id"], r["created"], r["rows"][0]["receipt_id"]) == (w.x, False, erp["order_id"])
    assert w.stock(w.a2, w.x)[0] == before[0] + 3
    with w.db.connect() as c:
        line = c.one(f"SELECT qty_received, status FROM {S}.inbound_line WHERE id = %(l)s",
                     {"l": erp["lines"][0]["line_id"]})
        assert (line.qty_received, line.status) == (3, "complete")
        assert c.scalar(f"SELECT COUNT(*) FROM {S}.stock_movement WHERE kind = 'receipt' AND inbound_line_id = %(l)s",
                        {"l": erp["lines"][0]["line_id"]}) == 1
    assert (row(w, g["new_goods_id"]).status, row(w, g["new_goods_id"]).receipt_id) == ("done", erp["order_id"])
    # received like every receipt: until the ERP confirms the part the stock is not allocated (Z35)
    part = w.do("close_receipt_part", order_id=erp["order_id"])["part_id"]
    assert outbox(w) == msgs + 1
    w.do("ack_receipt_part", part_id=part)
    with pytest.raises(DomainError) as e:
        resolve(w, g["new_goods_id"], inbound_line_id=erp["lines"][0]["line_id"])
    assert e.value.code == "bad_state"


def test_the_line_must_fit(ux):
    w = ux
    g = unexpected(w, qty=1)
    y = receipt(w, "Y200", 1)
    with pytest.raises(DomainError) as e:
        resolve(w, g["new_goods_id"], inbound_line_id=y["lines"][0]["line_id"])
    assert e.value.code == "wrong_item"
    w.set("returns_unannounced", 1)
    w.do("upsert_return_reason", ctx=w.boss_ctx, code="ZLE", name="Zlý tovar")
    ret = w.do("create_return", warehouse_id=w.wh, erp_system_id=w.erp)
    got = w.do("receive_return", order_id=ret["order_id"], item_id=w.x, qty=1, location_id=w.a3, reason="ZLE",
               condition="sellable")
    with pytest.raises(DomainError) as e:            # a customer return is not a receipt of the supplier
        resolve(w, g["new_goods_id"], inbound_line_id=got["line_id"])
    assert e.value.code == "bad_state"
    x = receipt(w, "X100", 1)
    with w.db.begin() as c:
        wh2 = _insert(c, "warehouse", dict(code="W2", name="Sklad 2"))
    doc = w.next_doc("CP")
    other = w.do("create_inbound_order", warehouse_id=wh2, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
                 lines=[("1", "X100", 1)])
    with pytest.raises(DomainError) as e:
        resolve(w, g["new_goods_id"], inbound_line_id=other["lines"][0]["line_id"])
    assert e.value.code == "wrong_warehouse"
    assert row(w, g["new_goods_id"]).status == "waiting"
    r = resolve(w, g["new_goods_id"], inbound_line_id=x["lines"][0]["line_id"])
    assert r["rows"][0]["receipt_no"] == x["doc"]


@pytest.mark.parametrize("extra", [0, 2])
def test_a_count_before_pairing_does_not_book_the_waiting_goods_twice(ux, extra):
    """Capability review 20.12.: the waiting goods are on the place, so a count there expects them — it books only
    what is really over them, and pairing then receives them once; stock = what lies on the shelf."""
    w = ux
    loc = w.a2
    before = w.stock(loc, w.x)[0]
    g = unexpected(w, qty=3, location_id=loc)
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[loc])["count_id"]
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.x, qty=before + 3 + extra)
    w.do("finish_location", count_id=cid, location_id=loc)
    assert w.stock(loc, w.x)[0] == before + extra       # the waiting 3 are not booked by the count
    with w.db.connect() as c:
        d = c.all(f"SELECT delta FROM {S}.stock_difference sd JOIN {S}.count_location cl ON cl.id = sd.count_location_id "
                  "WHERE cl.count_id = %(c)s", {"c": cid})
    assert [x.delta for x in d] == ([extra] if extra else [])
    erp = receipt(w, "X100", 3)
    resolve(w, g["new_goods_id"], inbound_line_id=erp["lines"][0]["line_id"])
    assert w.stock(loc, w.x)[0] == before + 3 + extra   # exactly what lies on the shelf


def test_rejected_goods_leave_no_trace_in_the_stock(ux):
    w = ux
    before, msgs = w.stock(w.a3, w.y), outbox(w)
    g = unexpected(w, item_id=w.y, qty=7, location_id=w.a3)
    w.do("reject_new_goods", ctx=w.clerk_ctx, new_goods_id=g["new_goods_id"], note="vrátené dodávateľovi")
    assert row(w, g["new_goods_id"]).status == "rejected"
    assert w.stock(w.a3, w.y) == before and outbox(w) == msgs


def test_our_tag_goes_with_the_goods(ux):
    w = ux
    tag = w.tags(1)[0]
    g = unexpected(w, qty=2, location_id=w.a1, tag_code=tag.lower())
    assert g["tag_code"] == tag
    with pytest.raises(DomainError) as e:                # the tag already waits in the queue
        unexpected(w, qty=1, tag_code=tag)
    assert e.value.code == "tag_used"
    x = receipt(w, "X100", 2)
    resolve(w, g["new_goods_id"], inbound_line_id=x["lines"][0]["line_id"])
    with w.db.connect() as c:
        t = c.one(f"SELECT id, parent_id, tag_item_id FROM {S}.location WHERE code = %(c)s AND kind = 'tag'", {"c": tag})
    assert (t.parent_id, t.tag_item_id) == (w.a1, w.x) and w.stock(t.id, w.x)[0] == 2


def test_a_count_of_tagged_waiting_goods_books_nothing(ux):
    """The tag of waiting goods is not in the warehouse yet: the count says so and the goods counted without it are
    expected on the place — pairing then puts them onto the tag, the loose stock stays as it was."""
    w = ux
    loc, tag = w.a3, w.tags(1)[0]
    before = w.stock(loc, w.x)[0]
    g = unexpected(w, qty=2, location_id=loc, tag_code=tag)
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[loc])["count_id"]
    with pytest.raises(DomainError) as e:
        w.do("count_scan", count_id=cid, location_id=loc, tag_code=tag, qty=2)
    assert e.value.code == "unknown_tag"
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.x, qty=before + 2)
    w.do("finish_location", count_id=cid, location_id=loc)
    assert w.stock(loc, w.x)[0] == before
    x = receipt(w, "X100", 2)
    resolve(w, g["new_goods_id"], inbound_line_id=x["lines"][0]["line_id"])
    with w.db.connect() as c:
        t = c.scalar(f"SELECT id FROM {S}.location WHERE code = %(c)s AND kind = 'tag'", {"c": tag})
    assert (w.stock(loc, w.x)[0], w.stock(t, w.x)[0]) == (before, 2)


def test_without_an_erp_the_goods_are_received_at_once(ux):
    w = ux
    msgs = outbox(w)
    r = unexpected(w, item_id=w.kotva, qty=4, location_id=w.a3)
    assert (r["status"], r["new_goods_id"]) == ("received", None) and r["receipt_no"].startswith("PR")
    assert w.stock(w.a3, w.kotva) == (4, 0) and outbox(w) == msgs


def test_bad_input_is_refused(ux):
    w = ux
    tag = w.tags(1)[0]
    w.received_stock("Y200", 1, tag_code=tag)
    with w.db.begin() as c:
        tag_loc = c.scalar(f"SELECT id FROM {S}.location WHERE code = %(c)s AND kind = 'tag'", {"c": tag})
        orphan = _insert(c, "item", dict(owner_id=c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(i)s",
                                                           {"i": w.x}), sku="BEZ-KODU", name="Bez kódu"))
    for kw, code in (({"location_id": tag_loc}, "bad_location"), ({"qty": 0}, "bad_qty"),
                     ({"item_id": orphan}, "not_found"), ({"item_id": 999999}, "not_found")):
        with pytest.raises(DomainError) as e:
            unexpected(w, **kw)
        assert e.value.code == code, kw
    g = unexpected(w, qty=1)
    w.do("reject_new_goods", ctx=w.clerk_ctx, new_goods_id=g["new_goods_id"], note="test")


def test_recognized_new_goods_of_an_erp_item_wait_for_the_receipt(ux):
    w = ux
    png = {"content_type": "image/png",
           "data_base64": base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 40).decode()}
    g = w.do("capture_new_goods", warehouse_id=w.wh, qty=2, barcode="4006381333931", location_id=w.a3, photos=[png])
    before, msgs = w.stock(w.a3, w.y), outbox(w)
    r = resolve(w, g["new_goods_id"], item_id=w.y)          # the office recognized Y, an item of the ERP
    assert not r["barcode_added"] and r["barcode_to_erp"]                # codes of an ERP item come from the ERP
    assert r["rows"][0]["waiting"] and r["rows"][0]["receipt_id"] is None
    assert (row(w, g["new_goods_id"]).status, row(w, g["new_goods_id"]).item_id) == ("waiting", w.y)
    assert w.stock(w.a3, w.y) == before and outbox(w) == msgs
    with pytest.raises(DomainError) as e:                   # recognized once — now it needs the line
        resolve(w, g["new_goods_id"])
    assert e.value.code == "receipt_line_required"
    y = receipt(w, "Y200", 2)
    resolve(w, g["new_goods_id"], inbound_line_id=y["lines"][0]["line_id"])
    assert w.stock(w.a3, w.y)[0] == before[0] + 2 and row(w, g["new_goods_id"]).status == "done"


def test_a_known_code_in_new_goods_points_to_goods_not_on_a_receipt(ux):
    w = ux
    with pytest.raises(DomainError) as e:
        w.do("capture_new_goods", warehouse_id=w.wh, qty=1, barcode="X-100",
             photos=[{"content_type": "image/png", "data_base64": "iVBORw0KGgoAAAAAAAAAAAAAAAAAAAAAAAAA"}])
    assert e.value.code == "known_item" and e.value.data["item_id"] == w.x
    assert "not on a receipt" in str(e.value)


def test_web_pairs_goods_not_on_a_receipt(ux):
    """Web /web/new-goods: the row shows the item and the ERP receipt lines of it; pairing receives on the line."""
    from tests.test_web import Web
    w = ux
    web = Web(w)
    cl = web.client()
    assert web.login(cl, "web_kancel", "246810").status_code == 303
    came = receipt(w, "Y200", 1)
    g = unexpected(w, qty=2, location_id=w.a2, inbound_order_id=came["order_id"], note="paleta navyše")
    erp = receipt(w, "X100", 2)
    line = erp["lines"][0]["line_id"]
    page = cl.get("/web/new-goods").text
    assert "Mimo príjemky" in page and f"prišiel s príjemkou {came['doc']}" in page and "Spárovať a prijať" in page
    assert f'name="inbound_line_id" value="{line}"' in page
    y_line = came["lines"][0]["line_id"]
    assert f'name="inbound_line_id" value="{y_line}"' not in page        # a line of another item is not offered

    def post(**form):
        html = cl.get("/web/new-goods").text
        step = re.search(rf'name="step" value="([0-9a-f-]{{36}})">\s*<input type="hidden" name="new_goods_id" '
                         rf'value="{g["new_goods_id"]}"', html).group(1)
        return cl.post("/web/new-goods", data={"csrf": cl.cookies.get("sm_csrf"), "step": step,
                                                "new_goods_id": g["new_goods_id"], **form})
    r = post(action="pair", inbound_line_id=str(y_line))
    assert r.status_code == 409 and row(w, g["new_goods_id"]).status == "waiting"
    before = w.stock(w.a2, w.x)[0]
    r = post(action="pair", inbound_line_id=str(line))
    assert (r.status_code, r.headers["location"]) == (303, "/web/new-goods?done=paired")
    assert w.stock(w.a2, w.x)[0] == before + 2 and row(w, g["new_goods_id"]).receipt_id == erp["order_id"]
    assert erp["doc"] in cl.get("/web/new-goods?status=done").text


def test_api_and_mcp_offer_receipt_lines(ux):
    """GET /v1/new-goods gives receipt_lines (the receipt it came with first); MCP previews the pairing and applies it."""
    w = ux
    set_pin(w.db, "ucto", "123456")
    register_device(w.db, "MCP-UX", "pc")
    client = TestClient(create_app(w.db))
    ucto = {"Authorization": f"Bearer {issue_token(w.db, 'MCP-UX', 'ucto')}"}
    old = receipt(w, "X100", 1)
    came = receipt(w, "X100", 4)
    g = unexpected(w, qty=1, location_id=w.a3, inbound_order_id=came["order_id"])
    rows = client.get("/v1/new-goods", headers=ucto).json()["rows"]
    mine = next(x for x in rows if x["new_goods_id"] == g["new_goods_id"])
    ids = [x["inbound_line_id"] for x in mine["receipt_lines"]]
    assert ids[0] == came["lines"][0]["line_id"] and old["lines"][0]["line_id"] in ids
    n = iter(range(1, 100))

    def tool(name, **args):
        r = client.post("/mcp", json={"jsonrpc": "2.0", "id": next(n), "method": "tools/call",
                                      "params": {"name": name, "arguments": args}}, headers=ucto)
        res = r.json()["result"]
        return res, (None if res.get("isError") else json.loads(res["content"][0]["text"]))
    _, q = tool("new_goods_queue")
    assert next(x for x in q["rows"] if x["new_goods_id"] == g["new_goods_id"])["receipt_lines"][0][
        "inbound_line_id"] == ids[0]
    res, _ = tool("resolve_new_goods", new_goods_id=g["new_goods_id"])     # an ERP item needs the line
    assert res["isError"] and "inbound_line_id" in res["content"][0]["text"]
    _, pre = tool("resolve_new_goods", new_goods_id=g["new_goods_id"], inbound_line_id=ids[0])
    assert pre["preview"] and pre["receipt_line"]["erp_doc_no"] == came["doc"] and pre["rows"][0]["received_on"]
    assert len(pre["rows"]) == 1 and row(w, g["new_goods_id"]).status == "waiting"
    before = w.stock(w.a3, w.x)[0]
    _, done = tool("resolve_new_goods", new_goods_id=g["new_goods_id"], inbound_line_id=ids[0], mode="apply")
    assert done["rows"][0]["receipt_id"] == came["order_id"] and w.stock(w.a3, w.x)[0] == before + 1
