"""Review v24: a step dropped after the office settled it (v23 B1) - two scanners of one person, and what the office does then."""
import uuid

from stowmesh.core import S
from tests.test_review_v22 import _drop_it, _places, _refused_move, _settle


def _row22(w, body):
    with w.db.connect() as c:
        return c.one(f"SELECT * FROM {S}.refused_step WHERE client_step_id = %(s)s", {"s": uuid.UUID(body["step_id"])})


def test_the_scanner_with_the_old_instruction_is_heard_after_the_other_one_cleared_the_step(world):
    """One person, two scanners: the first shows "take the goods back", the second only "settled"."""
    w = world
    a, b, st = _places(w, "TWO24")
    client, h, body = _refused_move(w, st, b, 3)
    _settle(w, body)
    assert _drop_it(w, client, h, body, told_settled=True) == "settled"
    assert _row22(w, body).settled_at is not None
    assert _drop_it(w, client, h, body) == "settled"
    r = _row22(w, body)
    assert r.settled_at is None and r.dropped_at is not None
    assert _drop_it(w, client, h, body, told_settled=True) == "settled"          # and the clearing told again hides nothing
    assert _row22(w, body).settled_at is None
