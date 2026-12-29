"""Review v24: the office cancels an order from two pages, also the same form twice at once, while the packer hands it over and
goods go back from the parcel. What the page answers must be what happened to the order."""
import re
import threading
import uuid

import pytest

from tests.test_review_v23_office import KEY, _code, _released, _tasks, office  # noqa: F401
from tests.test_review_v4e import _loc
from tests.test_user_warehouse import limited, two  # noqa: F401
from tests.test_warehouse_cancels import _status


def packed_order(w, no, qty):
    """An order of an ERP the warehouse cancels for, all picked, its parcel closed: (order, parcel, place, item)."""
    place = _loc(w, no)
    oid, pid = _released(w, no, qty, place)
    item = w.i
    for t in _tasks(w, oid):
        w.do("pick", task_id=t.id, qty=t.qty, parcel_id=pid)
    w.do("close_parcel", parcel_id=pid)
    return oid, pid, place, item


def cancel_form(ac, url, reason="omyl"):
    step = re.search(KEY, ac.get(url).text).group(1)
    return {"csrf": ac.cookies.get("sm_csrf"), "step": step, "action": "cancel", "reason": reason}


def back_form(ac, w, pid, item, qty, place):
    return {"csrf": ac.cookies.get("sm_csrf"), "step": str(uuid.uuid4()), "action": "unpick", "parcel_id": pid, "item_id": item,
            "qty": str(qty), "place": _code(w, place)}


def together(*jobs):
    out, gate = [None] * len(jobs), threading.Barrier(len(jobs))

    def one(i, fn):
        gate.wait()
        try:
            out[i] = fn()
        except Exception as e:  # noqa: BLE001
            out[i] = e
    ts = [threading.Thread(target=one, args=x) for x in enumerate(jobs)]
    [t.start() for t in ts]
    [t.join(60) for t in ts]
    return out


@pytest.mark.parametrize("same_form", [False, True])
def test_the_page_says_what_happened_to_the_order(office, same_form):  # noqa: F811
    w, lies = office, []
    a, b = w.a_office, w.as_["v23_boss"]
    for n in range(12):
        oid, pid, place, item = packed_order(w, f"V24-{int(same_form)}{n}", 3)
        url = f"/web/orders/{oid}"
        one = cancel_form(a, url)
        two = one if same_form else cancel_form(b, url)
        jobs = [lambda: a.post(url, data=one), lambda: (a if same_form else b).post(url, data=two),  # noqa: B023
                lambda: w.do("pack_order", ctx=w.boss_ctx, order_id=oid)]  # noqa: B023
        if n % 2:
            jobs.append(lambda: a.post(url, data=back_form(a, w, pid, item, 3, place)))  # noqa: B023
        out = together(*jobs)
        status = _status(w, "outbound_order", oid)
        said = [("cancelled" if "done=cancelled" in r.headers.get("location", "") else
                 re.sub(r"\s+", " ", " ".join(re.findall(r'(?s)<p[^>]*rose-7[^>]*>(.*?)</p>', r.text)))[:120] or r.status_code)
                if hasattr(r, "status_code") else repr(r) for r in out[:2]]
        gone = status in ("confirmed", "shipped")
        if any((s == "cancelled") == gone for s in said):
            lies.append((n, status, said, repr(out[2])[:80]))
        if len(out) > 3 and hasattr(out[3], "status_code") and out[3].status_code == 303:
            assert w.stock(place, item)[0] == 3 and status == "cancelled", (n, status)
    assert not lies, lies


@pytest.mark.parametrize("same_form", [False, True])
def test_the_goods_go_back_once(office, same_form):  # noqa: F811
    """The same form sent twice at once, or two people who return the same goods: booked once, and each page is told so."""
    w = office
    a, b = w.a_office, w.as_["v23_boss"]
    for n in range(8):
        oid, pid, place, item = packed_order(w, f"V24-B{int(same_form)}{n}", 3)
        url = f"/web/orders/{oid}"
        assert a.post(url, data=cancel_form(a, url)).status_code == 303 and _status(w, "outbound_order", oid) == "cancel_pending"
        one = back_form(a, w, pid, item, 3, place)
        two = one if same_form else back_form(b, w, pid, item, 3, place)
        out = together(lambda: a.post(url, data=one), lambda: (a if same_form else b).post(url, data=two))  # noqa: B023
        codes = sorted(r.status_code for r in out)
        assert codes == ([303, 303] if same_form else [303, 409]), (n, out)
        assert (w.stock(place, item)[0], _status(w, "outbound_order", oid)) == (3, "cancelled")
