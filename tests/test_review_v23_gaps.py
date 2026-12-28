"""Review v23, part C: what no other test of the server watched (found by switching the fixes off one by one)."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from stowmesh import alerts, outbox
from stowmesh.api.auth import authenticate, issue_token, new_installation, register_device, revoke_device, token_hash
from stowmesh.core import S, insert
from tests.test_late_moves import _checks, _now
from tests.test_late_refused import _count, _one_count  # noqa: F401
from tests.test_putaway import _client
from tests.test_review_v22_office import _message, _told
from tests.test_review_v4e import _loc
from tests.test_user_warehouse import _web, two  # noqa: F401


def test_a_step_of_a_lost_stock_row_asks_for_a_count_of_its_item(world):
    """After a restore the row of the step does not exist: the item it was done with (step_item_id) still says what to count."""
    w = world
    a, b = _loc(w, "GD-01"), _loc(w, "GD-02")
    w.received_stock("Y200", 3, to=a)
    client, h = _client(w)
    body = {"step_id": str(uuid.uuid4()), "client_time": _now(w).isoformat(), "stock_id": 2 ** 40, "to_location_id": b, "qty": 3,
            "step_item_id": w.y}
    _count(w, b, w.y, 3)                                            # the pieces lie there already, the count finds them
    r = client.post("/v1/commands/putaway", headers=h, json=body)
    assert r.status_code == 404, r.text
    assert _checks(w, b, w.y) == 1


def test_a_message_put_off_again_and_again_is_told_since_the_first_time(world):
    """The adapter asks the ERP every hour and puts the message off each time: a day after the first one the office is told."""
    w = world
    _message(w, "GD-P1", 60)
    outbox.defer(w.db, w.erp, outbox.fetch(w.db, w.erp)["messages"], 1)
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.outbox_message SET put_off_at = %(t)s, next_attempt_at = %(t)s WHERE put_off_at IS NOT NULL",
                  {"t": datetime.now(timezone.utc) - timedelta(hours=25)})
    again = outbox.fetch(w.db, w.erp)["messages"]
    assert again
    outbox.defer(w.db, w.erp, again, 3600)
    assert _told(w) == ["erp_put_off"]


@pytest.mark.parametrize("left", ["the session", "the token"])
def test_a_copy_of_a_database_ends_the_logins_both_ways(world, left):
    """new-installation ends the sessions and their tokens; either alone stops the scanner, each is watched here by itself."""
    w = world
    token = f"gd-{left}"
    with w.db.begin() as c:
        d = insert(c, "device", dict(code=f"GD-{left[-5:]}", kind="scanner"))
        s = insert(c, "work_session", dict(user_id=w.worker, device_id=d))
        t = insert(c, "api_token", dict(token_hash=token_hash(token), device_id=d, user_id=w.worker, session_id=s))
        dev = insert(c, "api_token", dict(token_hash=token_hash(token + "-device"), device_id=d))
    assert authenticate(w.db, token).session_id == s
    new_installation(w.db)
    with w.db.begin() as c:                                         # as if only the other one had been ended
        assert c.scalar(f"SELECT ended_at FROM {S}.work_session WHERE id = %(s)s", {"s": s}) is not None
        assert c.scalar(f"SELECT revoked_at FROM {S}.api_token WHERE id = %(t)s", {"t": t}) is not None
        assert c.scalar(f"SELECT revoked_at FROM {S}.api_token WHERE id = %(t)s", {"t": dev}) is None    # the device stays connected
        if left == "the session":
            c.execute(f"UPDATE {S}.api_token SET revoked_at = NULL WHERE id = %(t)s", {"t": t})
        else:
            c.execute(f"UPDATE {S}.work_session SET ended_at = NULL WHERE id = %(s)s", {"s": s})
    assert authenticate(w.db, token) is None


# ------------------------------------------------------------------ private F5: an adapter that stopped

def test_the_office_is_told_of_an_adapter_that_does_not_run(two):  # noqa: F811
    """Nothing waits for the ERP, so no message is late; its documents do not come and nobody else would know."""
    w = two
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.outbox_message SET status = 'acked' WHERE status NOT IN ('acked', 'resolved')")
        u = insert(c, "app_user", dict(login="gd_adapter", display_name="Adapter"))
        insert(c, "user_role", dict(user_id=u, role="integration"), returning=False)
        code = c.scalar(f"SELECT code FROM {S}.erp_system WHERE id = %(e)s", {"e": w.erp})
    register_device(w.db, "GD-ERP", "integration")
    h = {"Authorization": f"Bearer {issue_token(w.db, 'GD-ERP', 'gd_adapter', erp_code=code)}"}
    ac = _web(w).client()
    assert _web(w).login(ac, "web_kancel", "246810").status_code == 303

    def told(**later):
        with w.db.connect() as c:
            return [k.split(":")[0] for _, k, _ in alerts.due(c, w.wh, datetime.now(timezone.utc) + timedelta(**later))]

    def seen(ago=None):
        with w.db.begin() as c:
            if ago is not None:
                c.execute(f"UPDATE {S}.erp_system SET adapter_seen_at = %(t)s WHERE id = %(e)s",
                          {"t": datetime.now(timezone.utc) - ago, "e": w.erp})
            return c.scalar(f"SELECT adapter_seen_at FROM {S}.erp_system WHERE id = %(e)s", {"e": w.erp})

    def fetch():
        assert w.api.client.post("/v1/outbox/fetch", headers=h, json={"limit": 1}).status_code == 200
    assert seen() is None and told(days=3) == []                    # an adapter not started yet
    fetch()
    first = seen()
    fetch()
    assert seen() == first                                          # not written with each pass
    assert told() == [] and told(hours=3) == ["erp_silent"]
    assert f'id="erp-silent-{w.erp}"' not in ac.get("/web/picking").text
    seen(timedelta(hours=5))
    assert f'id="erp-silent-{w.erp}"' in ac.get("/web/picking").text and told() == ["erp_silent"]
    fetch()
    assert told() == []
    revoke_device(w.db, "GD-ERP")
    assert told(days=3) == ["erp_silent"]                           # another token of this ERP is still valid (the fixture)
    with w.db.connect() as c:
        others = c.column(f"SELECT DISTINCT d.code FROM {S}.api_token t JOIN {S}.device d ON d.id = t.device_id "
                          "WHERE t.erp_system_id = %(e)s AND t.revoked_at IS NULL", {"e": w.erp})
    for device in others:
        revoke_device(w.db, device)
    assert told(days=3) == []                                       # taken out of use
