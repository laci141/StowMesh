"""Review v24: the alert of an ERP adapter that stopped (alerts.erp_silent) - who is told and when it is told needlessly."""
from datetime import datetime, timedelta, timezone

import pytest

from stowmesh import alerts
from stowmesh.core import S, insert

from tests.test_user_warehouse import _web, two  # noqa: F401


def _seen(w, ago, erp=None):
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.erp_system SET adapter_seen_at = %(t)s WHERE id = %(e)s",
                  {"t": None if ago is None else datetime.now(timezone.utc) - ago, "e": erp or w.erp})


def _told(w, wh, now=None, known=()):
    with w.db.connect() as c:
        return [(k, t) for _, k, t in alerts.due(c, wh, now or datetime.now(timezone.utc), known=known)
                if k.startswith("erp_silent")]


@pytest.fixture
def erp(two):  # noqa: F811
    """An adapter of the ERP with a valid token."""
    w = two
    from stowmesh.api.auth import issue_token, register_device
    with w.db.begin() as c:
        code = c.scalar(f"SELECT code FROM {S}.erp_system WHERE id = %(e)s", {"e": w.erp})
        if not c.scalar(f"SELECT COUNT(*) FROM {S}.app_user WHERE login = 'v24_adapter'"):
            u = insert(c, "app_user", dict(login="v24_adapter", display_name="Adapter"))
            insert(c, "user_role", dict(user_id=u, role="integration"), returning=False)
    register_device(w.db, "V24-ERP", "integration")
    w.token = issue_token(w.db, "V24-ERP", "v24_adapter", erp_code=code)
    yield w
    _seen(w, None)


def test_a_warehouse_that_never_used_the_erp_is_not_told(erp):
    """A second warehouse in the same database without any document or message of the ERP: its office gets the e-mail and its
    board shows the ERP of the other one."""
    w = erp
    with w.db.begin() as c:
        alone = insert(c, "warehouse", dict(code="V24X", name="Without an ERP"))
    _seen(w, timedelta(hours=5))
    assert _told(w, w.wh)
    assert _told(w, alone) == []


def test_an_erp_without_any_document_yet_is_told_to_everybody(erp):
    """A new ERP whose adapter stopped before its first document: no warehouse has one, somebody must know."""
    w = erp
    with w.db.begin() as c:
        owner = c.scalar(f"SELECT owner_id FROM {S}.erp_system WHERE id = %(e)s", {"e": w.erp})
        new = insert(c, "erp_system", dict(code="ERPNEW", adapter="test", owner_id=owner))
        user = c.scalar(f"SELECT id FROM {S}.app_user WHERE login = 'v24_adapter'")
    from stowmesh.api.auth import issue_token
    assert user
    issue_token(w.db, "V24-ERP", "v24_adapter", erp_code="ERPNEW")
    _seen(w, timedelta(hours=5), new)
    told = _told(w, w.wh)
    _seen(w, None, new)                                          # the world is shared by the tests of the module
    assert [t for _, t in told if t.startswith("ERPNEW")]


def test_the_server_that_was_down_does_not_blame_the_adapter(erp):
    """The server was off for three hours (an upgrade at night); its first round of the scheduler comes before the adapter
    asks again. The adapter ran all the time."""
    w, sent = erp, []
    w.set("notify_emails", "sklad@example.com")
    cfg = {"host": "x"}
    now = datetime.now(timezone.utc)
    _seen(w, timedelta(minutes=1))
    alerts.send_due(w.db, cfg, lambda *a: sent.append(a), now=now, lang="en")           # the round that marks what is known
    _seen(w, timedelta(hours=3))
    alerts.send_due(w.db, cfg, lambda *a: sent.append(a), now=now, lang="en", started=now - timedelta(minutes=1))
    assert not [x for x in sent if "does not run" in x[3]]
    later = now + timedelta(minutes=alerts.STARTED_MIN)                                 # it does not ask even then: told
    alerts.send_due(w.db, cfg, lambda *a: sent.append(a), now=later, lang="en", started=now - timedelta(minutes=1))
    w.set("notify_emails", "")
    assert len([x for x in sent if "does not run" in x[3]]) == 1


def test_an_adapter_that_stopped_on_friday_is_told_once_a_day(erp):
    w = erp
    friday = datetime(2026, 12, 18, 21, 30, tzinfo=timezone.utc)
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.erp_system SET adapter_seen_at = %(t)s WHERE id = %(e)s", {"t": friday, "e": w.erp})
    known, at = [], []
    for m in range(0, 48 * 60, 5):
        now = friday + timedelta(minutes=m)
        for k, _ in _told(w, w.wh, now, known):
            known.append(k)
            at.append(f"{now:%d. %H:%M}")
    print("#told at (UTC)", at)
    assert len(at) == 2


def test_the_time_in_the_email_is_that_of_the_warehouse(erp):
    w = erp
    t = datetime(2026, 7, 1, 10, 0, tzinfo=timezone.utc)
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.erp_system SET adapter_seen_at = %(t)s WHERE id = %(e)s", {"t": t, "e": w.erp})
    (_, text), = _told(w, w.wh, t + timedelta(hours=4))
    assert "12:00" in text, text


def test_an_adapter_that_says_why_it_cannot_work_is_not_called_stopped(erp):
    """It runs and tells its obstacle with each pass (POST /v1/inbox/waiting), but gets no further to the messages: the office
    reads the obstacle and, beside it, that the adapter does not run - and starts a service that runs."""
    w, h = erp, {"Authorization": f"Bearer {erp.token}"}
    _seen(w, timedelta(hours=5))
    since = (datetime.now(timezone.utc) - timedelta(hours=5)).isoformat()
    r = w.api.client.post("/v1/inbox/waiting", headers=h, json={"count": 1, "since": since, "note": "the database of the ERP is down"})
    assert r.status_code == 200, r.text
    try:
        with w.db.connect() as c:
            keys = [k.split(":")[0] for _, k, _ in alerts.due(c, w.wh, datetime.now(timezone.utc)) if k.startswith("erp_")]
        assert "erp_not_taken" in keys and "erp_silent" not in keys, keys
    finally:
        w.api.client.post("/v1/inbox/waiting", headers=h, json={"count": 0})
