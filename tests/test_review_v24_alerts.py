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


def _mails(w, start, hours, step=5):
    """Every round of the scheduler from start on: [(time, body)] of the e-mails. The caller switched the notifications on."""
    out = []
    for m in range(0, hours * 60, step):
        now = start + timedelta(minutes=m)
        alerts.send_due(w.db, {"host": "x"}, lambda cfg, to, subject, body: out.append((now, body)), now=now, lang="en")
    return out


@pytest.fixture
def evening(erp):
    """Friday 18.12.2026 20:40 UTC: the notifications are on, what is there is known, no message waits for the ERP."""
    w, start = erp, datetime(2026, 12, 18, 20, 40, tzinfo=timezone.utc)
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.outbox_message SET status = 'acked' WHERE status IN ('pending', 'sent')")
    w.set("notify_emails", "")
    alerts.send_due(w.db, {"host": "x"}, lambda *a: None, now=start)                    # forgets the marks
    w.set("notify_emails", "sklad@example.com")
    assert _mails(w, start, 1, 60) == []
    yield w, start
    w.set("notify_emails", "")
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.outbox_message SET status = 'acked' WHERE status IN ('pending', 'sent')")


def _message(w, t, **kw):
    doc = w.next_doc("V24A")
    oid = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
               lines=[("1", "X100", 3)])["order_id"]
    with w.db.begin() as c:
        return insert(c, "outbox_message", {**dict(
            erp_system_id=w.erp, message_type="pick.confirmed", aggregate_kind="outbound_order", aggregate_id=oid, seq=900,
            payload="{}", status="pending", created_at=t, next_attempt_at=t), **kw})


def test_a_message_waiting_for_a_stopped_adapter_is_not_told_again_at_midnight(evening):
    """The adapter stopped in the evening with a result waiting: the line [waiting] comes once in 24 hours too, not again
    when the date changes."""
    w, start = evening
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.erp_system SET adapter_seen_at = %(t)s WHERE id = %(e)s",
                  {"t": start - timedelta(minutes=10), "e": w.erp})
    _message(w, start - timedelta(minutes=5))
    mails = _mails(w, start, 49)
    print("#mailed at (UTC)", [f"{t:%d. %H:%M}" for t, _ in mails])
    at = [t for t, body in mails if "[waiting]" in body]
    assert len(at) == 2 and at[1] - at[0] >= timedelta(hours=24), at
    assert not [t for t, _ in mails if start + timedelta(hours=2) < t < start + timedelta(hours=23)]


def test_documents_not_taken_over_are_not_told_again_at_midnight(evening):
    w, start = evening
    sql = f"UPDATE {S}.erp_system SET waiting_docs = %(n)s, waiting_since = %(t)s WHERE id = %(e)s"
    with w.db.begin() as c:
        c.execute(sql, {"n": 1, "t": start, "e": w.erp})
    try:
        first = _mails(w, start, 12)
        with w.db.begin() as c:                                      # solved; in the morning another one gets stuck
            c.execute(sql, {"n": 1, "t": start + timedelta(hours=12), "e": w.erp})
        second = _mails(w, start + timedelta(hours=12), 6)
    finally:
        with w.db.begin() as c:
            c.execute(sql, {"n": 0, "t": None, "e": w.erp})
    assert len(first) == 1, [t for t, _ in first]
    assert [t for t, _ in second] == [start + timedelta(hours=14, minutes=5)]           # a new trouble does not wait 24 hours


def _after_an_outage(w, start, tag, adapter=lambda t: None):
    """The server was off for three hours: is the line in the e-mail of its first round, and in the one after STARTED_MIN?
    adapter(t) = what the adapter does after the round."""
    now, out = start + timedelta(hours=3), []
    for t in (now, now + timedelta(minutes=alerts.STARTED_MIN)):
        sent = []
        alerts.send_due(w.db, {"host": "x"}, lambda cfg, to, subject, body: sent.append(body), now=t, lang="en",
                        started=now - timedelta(minutes=1))
        out.append(any(tag in body for body in sent))
        adapter(t)
    return out


@pytest.mark.parametrize("taken", [False, True])
def test_a_message_put_off_before_an_outage_does_not_blame_the_adapter(evening, taken):
    """A result the adapter put off (the ERP is closed at night) is overdue when the server comes back only because nobody could
    ask for it. The office is told when the adapter does not take it even after the start."""
    w, start = evening
    m = _message(w, start - timedelta(minutes=10), status="sent", put_off_at=start - timedelta(minutes=9),
                 next_attempt_at=start + timedelta(minutes=5))

    def put_off(t):                                                  # it asks again and puts it off again
        with w.db.begin() as c:
            c.execute(f"UPDATE {S}.outbox_message SET next_attempt_at = %(t)s WHERE id = %(i)s",
                      {"t": t + timedelta(minutes=5), "i": m})
    if taken:
        assert _after_an_outage(w, start, "[waiting]", put_off) == [False, False]
    else:
        assert _after_an_outage(w, start, "[waiting]") == [False, True]


def test_documents_reported_before_an_outage_wait_for_a_new_report(evening):
    """The adapter could not tell a server that was down that its documents are taken over by now."""
    w, start = evening
    sql = f"UPDATE {S}.erp_system SET waiting_docs = %(n)s, waiting_since = %(t)s WHERE id = %(e)s"
    with w.db.begin() as c:
        c.execute(sql, {"n": 1, "t": start - timedelta(minutes=5), "e": w.erp})
    try:
        assert _after_an_outage(w, start, "[not taken over from the ERP]") == [False, True]
    finally:
        with w.db.begin() as c:
            c.execute(sql, {"n": 0, "t": None, "e": w.erp})


def test_the_waiting_line_does_not_repeat_when_the_oldest_message_changes(evening):
    """The adapter takes a message now and then: the oldest waiting one changes, the office is told once in 24 hours."""
    w, start = evening
    ids = [_message(w, start + timedelta(minutes=i)) for i in range(4)]
    mails = _mails(w, start, 3)
    for i, m in enumerate(ids[:3]):
        with w.db.begin() as c:
            c.execute(f"UPDATE {S}.outbox_message SET status = 'acked' WHERE id = %(i)s", {"i": m})
        mails += _mails(w, start + timedelta(hours=3 + i), 1)
    assert len([t for t, body in mails if "[waiting]" in body]) == 1, [t for t, _ in mails]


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
