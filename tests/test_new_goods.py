"""New goods (Z86): a worker captures goods the warehouse does not know (photos, maker code, our tag, quantity,
location); the office processes them — item, code, photos and a receipt with location; without a location no putaway."""
import base64
import json
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from stowmesh.api import create_app
from stowmesh.api.auth import issue_token, register_device, set_pin
from stowmesh.ddl import upgrade_new_goods
from stowmesh.domain import DomainError, _insert
from stowmesh.invariants import check
from tests.test_web import SK

S = "stowmesh"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40
JPG = b"\xff\xd8\xff\xe0" + b"\x01" * 40


def photo(data=PNG, ctype="image/png"):
    return {"content_type": ctype, "data_base64": base64.b64encode(data).decode()}


@pytest.fixture(scope="module")
def ng(world):
    w = world
    with w.db.begin() as c:
        w.own = _insert(c, "owner", dict(code="DIELNA", name="Dielňa"))
        w.none = _insert(c, "erp_system", dict(code="VLASTNY", adapter="none", owner_id=w.own))
    w.kotva = w.do("save_item", ctx=w.clerk_ctx, erp_system_id=w.none, sku="KOTVA", name="Kotva oceľová")["item_id"]
    return w


def capture(w, **kw):
    kw.setdefault("warehouse_id", w.wh)
    kw.setdefault("qty", 1)
    return w.do("capture_new_goods", **kw)


def resolve(w, gid, **kw):
    return w.do("resolve_new_goods", ctx=w.clerk_ctx, new_goods_id=gid, **kw)


def row(w, gid):
    with w.db.connect() as c:
        return c.one(f"SELECT * FROM {S}.new_goods WHERE id = %(g)s", {"g": gid})


def test_capture_waits_then_new_item_with_place_is_received(ng):
    w = ng
    g = capture(w, qty=3, barcode="8595100133182", location_id=w.a1, photos=[photo(), photo(JPG, "image/jpeg")],
                note="Den Braven Exteriér 13 kg")
    assert (g["status"], g["photos"], g["same_barcode_waiting"]) == ("waiting", 2, 0)
    with w.db.connect() as c:                                    # capture does not change stock
        assert c.scalar(f"SELECT COUNT(*) FROM {S}.stock WHERE location_id = %(l)s", {"l": w.a1}) == 0
    second = capture(w, qty=2, barcode="8595100133182", location_id=w.a2)      # the same code: no photo
    assert second["same_barcode_waiting"] == 1
    r = resolve(w, g["new_goods_id"], sku="DB-HYDRO-13", name="Den Braven hydroizolácia Exteriér 13 kg",
                category="Chémia")
    assert r["created"] and r["barcode_added"] and r["sku"] == "DB-HYDRO-13"
    assert [x["new_goods_id"] for x in r["rows"]] == [g["new_goods_id"], second["new_goods_id"]]
    it = r["item_id"]
    assert (w.stock(w.a1, it), w.stock(w.a2, it)) == ((3, 0), (2, 0))
    assert all(x["receipt_no"].startswith("PR") for x in r["rows"])
    with w.db.connect() as c:
        assert c.column(f"SELECT barcode FROM {S}.item_barcode WHERE item_id = %(i)s", {"i": it}) == ["8595100133182"]
        assert c.column(f"SELECT seq FROM {S}.item_image WHERE item_id = %(i)s ORDER BY seq", {"i": it}) == [1, 2]
    assert (row(w, second["new_goods_id"]).status, row(w, second["new_goods_id"]).item_id) == ("done", it)
    with pytest.raises(DomainError) as e:                        # processed goods are not processed again
        resolve(w, g["new_goods_id"], item_id=it)
    assert e.value.code == "bad_state"
    with pytest.raises(DomainError) as e:                        # code already known: normal receipt, no document
        capture(w, barcode="8595100133182", photos=[photo()])
    assert e.value.code == "known_item" and e.value.data["sku"] == "DB-HYDRO-13"


def test_without_place_goes_to_the_receipt_location(ng):
    w = ng
    g = capture(w, qty=5, barcode="4006381333931", photos=[photo()])
    with pytest.raises(DomainError) as e:            # Z92: never processed off the stock — without the setting refused
        resolve(w, g["new_goods_id"], item_id=w.kotva)
    assert e.value.code == "place_required" and row(w, g["new_goods_id"]).status == "waiting"
    with pytest.raises(DomainError) as e:
        w.do("set_setting", ctx=w.boss_ctx, warehouse_id=w.wh, name="receipt_location", value="NIKDE")
    assert e.value.code == "bad_setting"
    w.do("set_setting", ctx=w.boss_ctx, warehouse_id=w.wh, name="receipt_location", value=" prijem ")
    try:
        r = resolve(w, g["new_goods_id"], item_id=w.kotva)
    finally:
        w.set("receipt_location", "")
    assert not r["created"] and r["rows"][0]["receipt_no"].startswith("PR") and r["rows"][0]["location_id"] == w.dock
    assert w.stock(w.dock, w.kotva) == (5, 0) and row(w, g["new_goods_id"]).location_id == w.dock
    with w.db.connect() as c:
        assert c.scalar(f"SELECT COUNT(*) FROM {S}.item_barcode WHERE item_id = %(i)s AND barcode = '4006381333931'",
                        {"i": w.kotva}) == 1
    with w.db.connect() as c:
        whs = c.scalar(f"SELECT COUNT(*) FROM {S}.warehouse")
    g = w.do("capture_new_goods", qty=1, location_id=w.a1, photos=[photo()])      # warehouse taken from the location
    assert row(w, g["new_goods_id"]).warehouse_id == w.wh
    w.do("reject_new_goods", ctx=w.clerk_ctx, new_goods_id=g["new_goods_id"], note="test")
    if whs > 1:
        with pytest.raises(DomainError) as e:
            w.do("capture_new_goods", qty=1, photos=[photo()])
        assert e.value.code == "location_required"


def test_our_tag_takes_the_goods(ng):
    w = ng
    tag = w.tags(1)[0]
    g = capture(w, qty=4, barcode=tag.lower(), location_id=w.a3, photos=[photo()])  # a tag in the maker code field
    assert (g["barcode"], g["tag_code"]) == (None, tag)
    with pytest.raises(DomainError) as e:
        capture(w, tag_code=tag, photos=[photo()])
    assert e.value.code == "tag_used"
    r = resolve(w, g["new_goods_id"], item_id=w.kotva)
    with w.db.connect() as c:
        t = c.one(f"SELECT id, parent_id, tag_item_id FROM {S}.location WHERE code = %(c)s AND kind = 'tag'",
                  {"c": tag})
    assert (t.parent_id, t.tag_item_id) == (w.a3, w.kotva) and r["rows"][0]["tags"] == []
    assert w.stock(t.id, w.kotva) == (4, 0)
    with pytest.raises(DomainError) as e:                        # the tag is already in the warehouse
        capture(w, tag_code=tag, photos=[photo()])
    assert e.value.code == "tag_used"


def test_tracked_item_without_tag_gets_tag_per_piece(ng):
    w = ng
    g = capture(w, qty=2, location_id=w.a2, photos=[photo()])
    r = resolve(w, g["new_goods_id"], sku="SENZOR-T", name="Tlakový senzor", tag_tracked=True)
    assert len(r["rows"][0]["tags"]) == 2


def test_capture_refusals_and_reject(ng):
    w = ng
    for kw, code in ((dict(), "photo_required"),                                   # no photo and no waiting code
                     (dict(barcode="5900000000999"), "photo_required"),
                     (dict(photos=[photo(b"GIF89a....", "image/png")]), "bad_payload"),
                     (dict(photos=[photo()] * 6), "bad_payload"),
                     (dict(photos=[photo()], qty=0), "bad_qty"),
                     (dict(photos=[photo()], barcode="KOTVA"), "known_item"),          # the SKU is a known item
                     (dict(photos=[photo()], barcode="A-01"), "bad_payload"),          # a location code
                     (dict(photos=[photo()], tag_code="TG0000000000"), "tag_not_printed")):
        with pytest.raises(DomainError) as e:
            capture(w, **kw)
        assert e.value.code == code, kw
    g = capture(w, photos=[photo()], note="omyl")
    with pytest.raises(DomainError) as e:
        w.do("reject_new_goods", ctx=w.clerk_ctx, new_goods_id=g["new_goods_id"], note=" ")
    assert e.value.code == "reason_required"
    assert w.do("reject_new_goods", ctx=w.clerk_ctx, new_goods_id=g["new_goods_id"],
                note="Duplicita")["status"] == "rejected"
    with pytest.raises(DomainError) as e:
        resolve(w, g["new_goods_id"], item_id=w.kotva)
    assert e.value.code == "bad_state"
    # an item from the ERP does not learn a code (Z75, Z90): the office adds it in the ERP; the goods wait for its receipt
    g = capture(w, barcode="5900000000777", location_id=w.a2, photos=[photo()])
    r = resolve(w, g["new_goods_id"], item_id=w.x)
    assert (r["barcode_added"], r["barcode_to_erp"], r["rows"][0]["receipt_id"], r["rows"][0]["waiting"]) == \
        (False, True, None, True)
    w.do("reject_new_goods", ctx=w.clerk_ctx, new_goods_id=g["new_goods_id"], note="test")
    with w.db.connect() as c:
        assert c.scalar(f"SELECT COUNT(*) FROM {S}.item_barcode WHERE barcode = '5900000000777'") == 0


def test_api_queue_photos_similar(ng):
    w = ng
    for login in ("jano", "ucto"):
        set_pin(w.db, login, "123456")
    client = TestClient(create_app(w.db), headers=SK)
    register_device(w.db, "PC-KANC", "pc")

    def login(name, device):                                     # one device = one session
        r = client.post("/v1/auth/login", json={"login": name, "pin": "123456"},
                        headers={"Authorization": f"Bearer {issue_token(w.db, device)}"})
        return {"Authorization": f"Bearer {r.json()['token']}"}
    jano, ucto = login("jano", "RF-01"), login("ucto", "PC-KANC")
    body = {"step_id": "5b0d7a52-8d1e-4f7a-9d55-0a4b1c2d3e4f", "warehouse_id": w.wh, "qty": "6",
            "barcode": "8590000000444", "location_id": w.a1, "photos": [photo()]}
    r = client.post("/v1/commands/capture_new_goods", json=body, headers=jano)
    assert r.status_code == 200, r.text
    gid = r.json()["new_goods_id"]
    assert client.post("/v1/commands/resolve_new_goods", headers=jano, json={
        "step_id": "6b0d7a52-8d1e-4f7a-9d55-0a4b1c2d3e4f", "new_goods_id": gid, "item_id": w.kotva}).status_code == 403
    rows = client.get("/v1/new-goods", headers=ucto).json()["rows"]
    mine = next(x for x in rows if x["new_goods_id"] == gid)
    assert (mine["barcode"], Decimal(mine["qty"]), mine["location_code"], mine["created_by_name"]) == (
        "8590000000444", 6, "A-01", "Jano")
    assert mine["photos"] == [{"seq": 1, "content_type": "image/png", "size_bytes": len(PNG)}]
    pic = client.get(f"/v1/new-goods/{gid}/photos/1", headers=ucto)
    assert pic.status_code == 200 and pic.content == PNG and pic.headers["content-type"] == "image/png"
    assert client.get(f"/v1/new-goods/{gid}/photos/2", headers=ucto).status_code == 404
    assert client.get("/v1/new-goods", params={"barcode": "8590000000444"}, headers=jano).json()["rows"][0][
        "new_goods_id"] == gid
    hits = client.get("/v1/new-goods/similar", params={"q": "kotva"}, headers=ucto).json()["rows"]
    assert [h["sku"] for h in hits] == ["KOTVA"]
    hits = client.get("/v1/new-goods/similar", params={"q": "EAN 8595100133182 13 kg"}, headers=ucto).json()["rows"]
    assert [h["sku"] for h in hits] == ["DB-HYDRO-13"]
    r = client.post("/v1/commands/resolve_new_goods", headers=ucto, json={
        "step_id": "7b0d7a52-8d1e-4f7a-9d55-0a4b1c2d3e4f", "new_goods_id": gid, "item_id": w.kotva})
    assert r.status_code == 200, r.text
    one = client.get(f"/v1/new-goods/{gid}", headers=ucto).json()
    assert (one["status"], one["sku"], one["receipt_no"]) == ("done", "KOTVA", r.json()["rows"][0]["receipt_no"])
    assert w.stock(w.a1, w.kotva) == (6, 0)


def test_web_queue(ng):
    """Web /web/new-goods: queue with photo, assign by SKU, similar by text, new item, rejection."""
    import re
    from tests.test_web import Web
    w = ng
    web = Web(w)
    cl = web.client()
    assert web.login(cl, "web_kancel", "246810").status_code == 303
    a = capture(w, qty=2, barcode="8590000000555", location_id=w.a2, photos=[photo()], note="vrecko skrutiek")
    b = capture(w, qty=1, photos=[photo(JPG, "image/jpeg")])
    c_ = capture(w, qty=1, photos=[photo()], note="omyl")
    page = cl.get("/web/new-goods")
    assert page.status_code == 200 and "8590000000555" in page.text and "vrecko skrutiek" in page.text
    assert f"/web/new-goods/{a['new_goods_id']}/photos/1" in page.text and "Nový tovar" in page.text
    pic = cl.get(f"/web/new-goods/{b['new_goods_id']}/photos/1")
    assert pic.status_code == 200 and pic.content == JPG

    def post(gid, **form):
        html = cl.get("/web/new-goods").text
        step = re.search(rf'name="step" value="([0-9a-f-]{{36}})">\s*<input type="hidden" name="new_goods_id" value="{gid}"',
                         html).group(1)
        return cl.post("/web/new-goods", data={"csrf": cl.cookies.get("sm_csrf"), "step": step, "new_goods_id": gid,
                                                **form})
    r = post(a["new_goods_id"], action="assign", code="NEEXISTUJE")
    assert r.status_code == 409 and "nepoznám" in r.text
    r = post(a["new_goods_id"], action="assign", code="kotva")
    assert r.status_code == 303, re.findall(r'rose-700">\s*<div>(.*?)</div>', r.text, re.S)
    assert (r.status_code, r.headers["location"]) == (303, "/web/new-goods?done=resolved")
    assert row(w, a["new_goods_id"]).status == "done" and w.stock(w.a2, w.kotva)[0] >= 2
    hits = cl.get("/web/new-goods", params={"for": b["new_goods_id"], "q": "kotva oceľová"}).text
    assert "Kotva oceľová" in hits
    assert "nastav skladu miesto príjmu" in cl.get("/web/new-goods").text               # b has no place
    r = post(b["new_goods_id"], action="create", sku="WEB-NEW", name="Nový z webu", uom="ks", category="")
    assert r.status_code == 409 and row(w, b["new_goods_id"]).status == "waiting"
    w.set("receipt_location", "PRIJEM")
    try:
        assert "miesto príjmu PRIJEM" in cl.get("/web/new-goods").text
        r = post(b["new_goods_id"], action="create", sku="WEB-NEW", name="Nový z webu", uom="ks", category="")
    finally:
        w.set("receipt_location", "")
    assert r.status_code == 303 and row(w, b["new_goods_id"]).status == "done"
    assert row(w, b["new_goods_id"]).location_id == w.dock and row(w, b["new_goods_id"]).receipt_id is not None
    r = post(c_["new_goods_id"], action="reject", note="Duplicita")
    assert r.status_code == 303 and row(w, c_["new_goods_id"]).status == "rejected"
    done = cl.get("/web/new-goods?status=done").text
    assert "WEB-NEW" in done and "KOTVA" in done
    assert web.client().get("/web/new-goods").status_code == 303           # not logged in


def test_mcp(ng):
    """MCP /mcp: tool list, queue, photo as image, search, preview writes nothing, apply processes, rejection;
    a worker without the office role may not process."""
    w = ng
    set_pin(w.db, "ucto", "123456")
    set_pin(w.db, "jano", "123456")
    client = TestClient(create_app(w.db))
    register_device(w.db, "MCP-UCTO", "pc")
    register_device(w.db, "MCP-JANO", "pc")
    ucto = {"Authorization": f"Bearer {issue_token(w.db, 'MCP-UCTO', 'ucto')}"}
    jano = {"Authorization": f"Bearer {issue_token(w.db, 'MCP-JANO', 'jano')}"}
    n = iter(range(1, 100))

    def call(method, params=None, who=ucto):
        r = client.post("/mcp", json={"jsonrpc": "2.0", "id": next(n), "method": method, "params": params or {}},
                        headers=who)
        assert r.status_code == 200, r.text
        return r.json()

    def tool(name, who=ucto, **args):
        res = call("tools/call", {"name": name, "arguments": args}, who)["result"]
        return res, (json.loads(res["content"][0]["text"]) if res["content"][0]["type"] == "text"
                     and not res.get("isError") else None)
    assert client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code == 401
    assert call("initialize", {"protocolVersion": "2025-03-26"})["result"]["protocolVersion"] == "2025-03-26"
    assert client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                       headers=ucto).status_code == 202
    names = {t["name"] for t in call("tools/list")["result"]["tools"]}
    assert names == {"new_goods_queue", "new_goods_photo", "find_items", "resolve_new_goods", "reject_new_goods"}
    assert call("nope")["error"]["code"] == -32601
    g = capture(w, qty=4, barcode="8590000000666", location_id=w.a1, photos=[photo(JPG, "image/jpeg")],
                note="krabica kotiev")
    _, q = tool("new_goods_queue")
    mine = next(r for r in q["rows"] if r["new_goods_id"] == g["new_goods_id"])
    assert (mine["barcode"], mine["photos"], mine["location_code"]) == ("8590000000666", 1, "A-01")
    res, _ = tool("new_goods_photo", new_goods_id=g["new_goods_id"], seq=1)
    assert res["content"][0]["type"] == "image" and base64.b64decode(res["content"][0]["data"]) == JPG
    assert tool("new_goods_photo", new_goods_id=g["new_goods_id"], seq=9)[0]["isError"]
    _, found = tool("find_items", text="kotva")
    assert found["rows"][0]["sku"] == "KOTVA" and found["rows"][0]["exact"]
    _, pre = tool("resolve_new_goods", new_goods_id=g["new_goods_id"], item_id=w.kotva)
    assert pre["preview"] and pre["rows"][0]["received_on"] == "A-01" and pre["item"]["sku"] == "KOTVA"
    assert row(w, g["new_goods_id"]).status == "waiting"                    # preview wrote nothing
    res, _ = tool("resolve_new_goods", who=jano, new_goods_id=g["new_goods_id"], item_id=w.kotva, mode="apply")
    assert res["isError"] and "may not" in res["content"][0]["text"]
    before = w.stock(w.a1, w.kotva)[0]
    _, done = tool("resolve_new_goods", new_goods_id=g["new_goods_id"], item_id=w.kotva, mode="apply")
    assert done["item_id"] == w.kotva and done["rows"][0]["receipt_no"]
    assert w.stock(w.a1, w.kotva)[0] == before + 4
    res, _ = tool("resolve_new_goods", new_goods_id=g["new_goods_id"], item_id=w.kotva, mode="apply")
    assert res["isError"] and "already processed" in res["content"][0]["text"]
    r2 = capture(w, qty=1, photos=[photo()])
    _, rej = tool("reject_new_goods", new_goods_id=r2["new_goods_id"], note="omyl")
    assert rej["status"] == "rejected"


def test_upgrade_new_goods(ng):
    """An existing database gets the queue via upgrade-new-goods; a rerun changes nothing."""
    w = ng
    with w.db.begin() as c:
        c.execute(f"DROP TABLE {S}.new_goods_photo")
        c.execute(f"DROP TABLE {S}.new_goods")
    assert upgrade_new_goods(w.db) == ["new_goods", "new_goods_photo"]
    assert upgrade_new_goods(w.db) == []
    assert capture(w, photos=[photo()])["status"] == "waiting"


def test_upgrade_gives_an_old_processed_row_its_place(ng):
    """Review v19 T14: a row processed by an older version without a place breaks the invariant „processed new goods have
    a movement“; upgrade-new-goods gives it the place of its receipt movement, a rerun changes nothing."""
    w = ng
    g = capture(w, qty=2, location_id=w.a1, photos=[photo()])
    resolve(w, g["new_goods_id"], item_id=w.kotva)
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.new_goods SET location_id = NULL WHERE id = %(g)s", {"g": g["new_goods_id"]})
    with w.db.connect() as c:
        assert check(c)["23_new_goods_done_movement"] == [g["new_goods_id"]]
    assert upgrade_new_goods(w.db) == ["new_goods.location_id: 1"]
    assert upgrade_new_goods(w.db) == []
    assert row(w, g["new_goods_id"]).location_id == w.a1
    with w.db.connect() as c:
        assert "23_new_goods_done_movement" not in check(c)


def test_V2_a_companion_rejected_meanwhile_is_not_received(ng, monkeypatch):
    """AI review v19 V2: a row of the same code rejected by another transaction between finding and locking it stays
    rejected and gives no stock."""
    from stowmesh import new_goods
    w = ng
    g = capture(w, barcode="BOX-DUP-19", location_id=w.a1, photos=[photo()])
    other = capture(w, barcode="BOX-DUP-19", location_id=w.a2, qty=4)["new_goods_id"]
    before = w.stock(w.a2, w.kotva)[0]
    found = new_goods._waiting_same

    def rejected_meanwhile(*args, **kwargs):
        ids = found(*args, **kwargs)
        if other in ids:
            w.do("reject_new_goods", ctx=w.boss_ctx, new_goods_id=other, note="Returned")
        return ids

    monkeypatch.setattr(new_goods, "_waiting_same", rejected_meanwhile)
    try:
        resolve(w, g["new_goods_id"], item_id=w.kotva)
    except DomainError:
        pass
    assert (row(w, other).status, w.stock(w.a2, w.kotva)[0] - before) == ("rejected", 0)


def test_S4_a_known_sku_beats_the_foreign_tag_pattern_in_scan_and_new_goods(ng):
    from stowmesh.api.scan import classify
    w = ng
    item = w.do("save_item", ctx=w.clerk_ctx, erp_system_id=w.none, sku="TEST8AB1", name="Test")["item_id"]
    w.set("foreign_tag_pattern", "[A-Z0-9]{8}")
    try:
        with w.db.connect() as c:
            assert classify(c, "TEST8AB1", w.wh)["kind"] == "item"
        with pytest.raises(DomainError) as e:
            capture(w, barcode="TEST8AB1", photos=[photo()])
        assert (e.value.code, e.value.data["item_id"]) == ("known_item", item)
    finally:
        w.set("foreign_tag_pattern", "")


def test_S3_http_receipt_without_a_place_uses_the_receipt_location(ng):
    from uuid import uuid4
    from tests.test_putaway import _client
    w = ng
    w.set("receipt_location", "PRIJEM")
    try:
        client, headers = _client(w)
        r = client.post("/v1/commands/receive_free", headers=headers, json={
            "step_id": str(uuid4()), "warehouse_id": w.wh, "receipt_lines": [{"item_id": w.kotva, "qty": "1"}]})
        assert r.status_code == 200, r.text
        assert r.json()["lines"][0]["location_id"] == w.dock
    finally:
        w.set("receipt_location", "")
