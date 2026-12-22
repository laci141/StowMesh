"""B2 (design 20 chapter 3): a document for the scanner carries the codes it expects — the SKUs and barcodes of its
items, its places with their tags and parents — so the app classifies them ahead with GET /v1/scan/batch and reads the
scans without a call and without the network."""
from stowmesh.api.codes import CODES_MAX, task_codes
from tests.test_api_reads import out, st  # noqa: F401 (fixtures)

EAN = "8580001234567"


def test_pick_of_one_order_carries_its_codes(st, out):  # noqa: F811
    rd, s = st
    order_id, _ = out
    got = rd.get("/v1/work/pick", order_id=order_id).json()
    assert {"X-100", EAN} <= set(got["codes"])
    assert {r["place_code"] for r in got["rows"]} | {r["location_code"] for r in got["rows"]} <= set(got["codes"])
    assert "codes" not in rd.get("/v1/work/pick").json()          # the list of all work: no document, no codes


def test_putaway_count_and_receipt_carry_their_codes(st, out):  # noqa: F811
    rd, s = st
    w = rd.w
    put = rd.get("/v1/work/putaway", warehouse_id=w.wh).json()
    assert {"X-100", EAN, "PRIJEM", "A-01", "A-03"} <= set(put["codes"])   # source, the suggestion and the others
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[w.a3])["count_id"]
    (row,) = rd.rows("/v1/work/count", count_id=cid)
    round_ = rd.get(f"/v1/work/count/{row['count_location_id']}").json()
    assert {"A-03", s["tag"], "X-100", EAN} <= set(round_["codes"])        # the tag on the place, the goods on it
    order = rd.rows("/v1/inbound-orders")[0]
    receipt = rd.get(f"/v1/inbound-orders/{order['order_id']}").json()
    assert {"X-100", EAN, "PRIJEM"} <= set(receipt["codes"])


def test_the_codes_are_read_by_the_server_rule(st, out):  # noqa: F811
    rd, s = st
    order_id, _ = out
    codes = rd.get("/v1/work/pick", order_id=order_id).json()["codes"]
    rows = rd.get("/v1/scan/batch", code=codes, warehouse_id=rd.w.wh).json()["rows"]
    kinds = {r["asked"]: r["kind"] for r in rows}
    assert (kinds["X-100"], kinds[EAN], kinds["A-01"]) == ("item", "item", "location")
    assert all(k in ("item", "location", "tag") for k in kinds.values()), kinds


def test_a_tag_brings_its_place_and_a_place_its_tags(st):
    rd, s = st
    w = rd.w
    with w.db.connect() as c:
        tag_id = c.scalar("SELECT id FROM stowmesh.location WHERE code = %(c)s", {"c": s["tag"]})
        assert {"A-03", s["tag"]} <= set(task_codes(c, location_ids=[tag_id]))
        assert s["tag"] in task_codes(c, location_ids=[w.a3])
        assert task_codes(c) == [] and task_codes(c, codes=[None, "", "ZZ"]) == ["ZZ"]
        assert len(task_codes(c, codes=[f"C{i}" for i in range(CODES_MAX + 5)])) == CODES_MAX
