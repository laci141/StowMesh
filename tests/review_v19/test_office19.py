"""v19 web acceptance: review exactly the data that the warehouse confirms."""
import json
import re
import uuid

from tests.conftest import world  # noqa: F401
from tests.test_web_office import ow, _counted, _loc, _step  # noqa: F401


def _draft(w):
    batch = w.do("create_difference_batch", w.clerk_ctx, warehouse_id=w.wh, erp_system_id=w.erp)["batch_id"]
    page = w.c.get(f"/web/differences?warehouse={w.wh}").text
    assert f'id="batch-{batch}"' in page
    # V8: confirm carries the version of the batch the page showed
    version = re.search(r'name="version" value="([^"]*)"', page[page.index(f'id="batch-{batch}"'):]).group(1)
    return page, dict(csrf=w.c.cookies.get("sm_csrf"), step=_step(page), warehouse=str(w.wh),
                      action="confirm", batch=str(batch), version=version)


def _payload(w, form):
    with w.db.connect() as c:
        msg = c.scalar("SELECT payload FROM stowmesh.outbox_message WHERE message_type='stock.adjusted' "
                       "AND aggregate_id=%(id)s", {"id": int(form["batch"])})
    return json.loads(msg) if isinstance(msg, str) else msg


def test_confirm_preserves_edited_category_or_blocks(ow):
    w = ow
    diff = _counted(w, _loc(w, "D19-CAT"), 5, 3)
    page, form = _draft(w)
    assert f'name="cat_{diff}"' in page
    result = w.c.post("/web/differences", data={**form, f"cat_{diff}": "MANKO"})
    msg = _payload(w, form)
    assert (result.status_code in (400, 409, 422) and msg is None) or (
        msg and msg["lines"][0]["category"] == "MANKO"), (result.status_code, msg)


def test_confirm_requires_complete_preview(ow):
    w = ow
    # 1001 real shortages on a single SKU, across repeated rounds.
    loc = _loc(w, "D19-MANY")
    w.received_stock("X100", 1002, to=loc)
    for remaining in range(1001, 0, -1):
        cid = w.do("create_count", warehouse_id=w.wh, location_ids=[loc])["count_id"]
        w.do("count_scan", count_id=cid, location_id=loc, item_id=w.x, qty=remaining)
        w.do("finish_location", count_id=cid, location_id=loc)
    page, form = _draft(w)
    fields = re.findall(r'name="(cat_\d+)"', page)
    # V6 design: rows are paged (500 per page), but the page shows the totals of the whole batch and the confirmation is
    # bound to the version of the whole batch — what goes to the ERP is exactly the total the person saw.
    assert len(fields) == 500 and re.search(r"-1\D{0,7}001\b", page)     # the total, with a thousands separator
    stale = w.c.post("/web/differences", data={**form, "version": "0" * len(form["version"])})
    assert stale.status_code in (400, 409, 422) and _payload(w, form) is None
    page, form = _draft_again(w, form)
    result = w.c.post("/web/differences", data={**form, **dict.fromkeys(fields, "")})
    msg = _payload(w, form)
    assert result.status_code == 303 and msg["lines"] == [{"erp_item_code": "X100", "qty": "-1001", "category": None}], (
        result.status_code, msg)


def _draft_again(w, form):
    page = w.c.get(f"/web/differences?warehouse={w.wh}").text
    version = re.search(r'name="version" value="([^"]*)"', page[page.index(f'id="batch-{form["batch"]}"'):]).group(1)
    return page, {**form, "csrf": w.c.cookies.get("sm_csrf"), "step": _step(page), "version": version}


def test_wave_does_not_drop_selected_order_1001(ow):
    w = ow
    w.received_stock("Y200", 1001, to=w.a2)
    ids = []
    for _ in range(1001):
        doc = w.next_doc("W19")
        order = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp,
                     erp_doc_id=doc, erp_doc_no=doc, lines=[("1", "Y200", 1)])["order_id"]
        assert w.do("allocate", order_id=order)["status"] == "allocated"
        ids.append(order)
    r = w.c.post("/web/waves", data={"step": str(uuid.uuid4()), "csrf": w.c.cookies.get("sm_csrf"),
                                      "order_id": list(map(str, ids))})
    with w.db.connect() as c:
        n = c.scalar("SELECT COUNT(*) FROM stowmesh.outbound_order WHERE wave_id IS NOT NULL")
    assert (r.status_code == 303 and n == 1001) or (r.status_code in (400, 409, 422) and n == 0), (r.status_code, n)
