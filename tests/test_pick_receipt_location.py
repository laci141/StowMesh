"""Goods on the receipt location are not put away yet: a picker who scans it instead of the place of the task is refused
(review v19 #2 A5, review v20 chapter C)."""
import pytest

from stowmesh.domain import DomainError

from tests.test_e4 import _item
from tests.test_review_v4e import _loc, _order, _start_pick


def test_a_pick_from_the_receipt_location_is_refused(world):
    w = world
    shelf, receipt = _loc(w, "RL-01", walk=10), _loc(w, "RL-PRIJEM", walk=20)       # both ordinary shelf places
    item = _item(w, "RL100")
    w.received_stock("RL100", 3, to=shelf)
    order = _order(w, "RL100", 3)
    w.received_stock("RL100", 3, to=receipt)
    parcel, allocation = _start_pick(w, order, "970000000000000001")
    assert w.at(allocation)["location_id"] == shelf
    w.set("receipt_location", "RL-PRIJEM")
    try:
        with pytest.raises(DomainError) as e:
            w.do("pick", task_id=w.task(allocation), qty=1, parcel_id=parcel, location_id=receipt)
        assert (e.value.code, e.value.data["location_id"]) == ("not_pickable", receipt)
        assert (w.stock(shelf, item)[0], w.stock(receipt, item)[0]) == (3, 3)
        w.do("pick", task_id=w.task(allocation), qty=1, parcel_id=parcel, location_id=shelf)
    finally:
        w.set("receipt_location", "")
    # the same scan is an ordinary other place once the warehouse does not receive there
    w.do("pick", task_id=w.task(allocation), qty=1, parcel_id=parcel, location_id=receipt)
    assert (w.stock(shelf, item)[0], w.stock(receipt, item)[0]) == (2, 2)
