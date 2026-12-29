"""B3.9 (review v19 #2, Z98): e-mail notifications of the office — a message to the ERP that failed, a short picked line
and new goods waiting too long are mailed once to the addresses of the warehouse, only what appeared after the
notifications were switched on; without a mail server nothing is sent or marked; a failed send is tried again."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from stowmesh import alerts
from stowmesh.core import S, DomainError
from stowmesh.domain import _insert

CFG = {"host": "smtp.example.com", "port": 587, "tls": "starttls", "user": "", "password": "", "sender": "wms@example.com"}


class Outbox:
    def __init__(self):
        self.mails, self.fail = [], False

    def __call__(self, cfg, to, subject, body):
        if self.fail:
            raise OSError("the mail server does not answer")
        self.mails.append((to, subject, body))


def _dead(w, aggregate_id, error):
    with w.db.begin() as c:
        seq = (c.scalar(f"SELECT MAX(seq) FROM {S}.outbox_message WHERE aggregate_id = %(a)s "
                        "AND aggregate_kind = 'outbound_order'", {"a": aggregate_id}) or 0) + 1
        return _insert(c, "outbox_message", dict(erp_system_id=w.erp, message_type="pick.confirmed",
                                                 aggregate_kind="outbound_order", aggregate_id=aggregate_id, seq=seq,
                                                 payload=json.dumps({}), status="dead", attempts=9, last_error=error))


def _order(w):
    doc = w.next_doc("AL")
    oid = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
               lines=[("1", "X100", 3)])["order_id"]
    return oid, doc


def _short(w, oid, qty):
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.outbound_line SET qty_short = %(q)s WHERE order_id = %(o)s", {"q": qty, "o": oid})


def _new_goods(w, hours_ago, barcode):
    with w.db.begin() as c:
        return _insert(c, "new_goods", dict(warehouse_id=w.wh, barcode=barcode, qty=2, created_by=w.worker,
                                            created_at=datetime.now(timezone.utc) - timedelta(hours=hours_ago)))


def _round(w, box):
    return alerts.send_due(w.db, CFG, box, lang="sk").get(w.wh, 0)


@pytest.fixture
def box(world):
    w = world
    w.set("notify_emails", "")
    alerts.send_due(w.db, CFG, Outbox())                 # switched off: the marks are forgotten
    return Outbox()


def test_only_new_events_are_mailed_once(world, box):
    w = world
    old, old_doc = _order(w)
    _dead(w, old, "ERP neodpovedá")
    assert alerts.send_due(w.db, None, box) == {} and box.mails == []        # no mail server: nothing at all
    w.set("notify_emails", "kancel@example.com,veduci@example.com")
    assert _round(w, box) == 0 and box.mails == []        # the first round: what is there is known, not mailed

    oid, doc = _order(w)
    _short(w, oid, 1)
    _dead(w, oid, "Doklad je uzavretý")
    _new_goods(w, 30, "8591234567890")
    _new_goods(w, 2, "8590000000001")                     # waits only 2 h of 24
    assert _round(w, box) == 3
    (to, subject, body), = box.mails
    assert to == ["kancel@example.com", "veduci@example.com"] and subject == "Stowmesh W1: 3 nových problémov"
    assert "Správy do ERP, ktoré zlyhali (1):" in body and "Doklad je uzavretý" in body and "ERP neodpovedá" not in body
    assert "Vychystané riadky s mankom (1):" in body and f"{doc}: X-100 1 / 3" in body
    assert "Nový tovar čaká dlhšie ako 24 h (1):" in body and "8591234567890 2" in body and "8590000000001" not in body
    assert _round(w, box) == 0 and len(box.mails) == 1    # once

    w.set("notify_new_goods_hours", "1")
    assert _round(w, box) == 1 and "8590000000001" in box.mails[-1][2]


def test_a_failed_send_is_tried_again_and_events_can_be_chosen(world, box):
    w = world
    w.set("notify_emails", "kancel@example.com")
    w.set("notify_events", "short")
    assert _round(w, box) == 0
    oid, doc = _order(w)
    _short(w, oid, 2)
    _dead(w, oid, "Nikto")                                # not chosen
    box.fail = True
    assert _round(w, box) == 0 and box.mails == []        # the error is logged, the marks are rolled back
    box.fail = False
    assert _round(w, box) == 1
    assert f"{doc}: X-100 2 / 3" in box.mails[0][2] and "Nikto" not in box.mails[0][2]
    w.set("notify_events", "erp,short,new_goods")


def test_switching_off_forgets_and_on_again_starts_quiet(world, box):
    w = world
    w.set("notify_emails", "kancel@example.com")
    assert _round(w, box) == 0
    w.set("notify_emails", "")
    oid, _ = _order(w)
    _short(w, oid, 1)                                     # while switched off
    assert _round(w, box) == 0
    with w.db.connect() as c:
        assert not c.scalar(f"SELECT COUNT(*) FROM {S}.notice_sent WHERE warehouse_id = %(w)s", {"w": w.wh})
    w.set("notify_emails", "kancel@example.com")
    assert _round(w, box) == 0 and _round(w, box) == 0 and box.mails == []


def test_settings_are_checked_and_normalized(world):
    w = world
    r = w.do("set_setting", ctx=w.boss_ctx, warehouse_id=w.wh, name="notify_emails",
             value=" Kancel@Example.com; veduci@example.com,kancel@example.com ")
    assert r["value"] == "kancel@example.com,veduci@example.com"
    assert w.do("set_setting", ctx=w.boss_ctx, warehouse_id=w.wh, name="notify_events",
                value="new_goods, erp")["value"] == "erp,new_goods"
    for name, value in (("notify_emails", "kancel"), ("notify_emails", ",".join(f"osoba{i}@example.com" for i in range(12))), ("notify_events", "all"),
                        ("notify_new_goods_hours", "0")):
        with pytest.raises(DomainError) as e:
            w.do("set_setting", ctx=w.boss_ctx, warehouse_id=w.wh, name=name, value=value)
        assert e.value.code == "bad_setting"
    w.do("set_setting", ctx=w.boss_ctx, warehouse_id=w.wh, name="notify_emails", value="")
    w.do("set_setting", ctx=w.boss_ctx, warehouse_id=w.wh, name="notify_events", value="erp,short,new_goods")


def test_mail_config_and_smtp(monkeypatch):
    assert alerts.mail_config({}) is None
    cfg = alerts.mail_config({"STOWMESH_SMTP_HOST": "smtp.example.com", "STOWMESH_SMTP_USER": "wms@example.com",
                              "STOWMESH_SMTP_PASSWORD": "tajne"})
    assert cfg == {"host": "smtp.example.com", "port": 587, "tls": "starttls", "user": "wms@example.com",
                   "password": "tajne", "sender": "wms@example.com"}
    assert alerts.mail_config({"STOWMESH_SMTP_HOST": "h", "STOWMESH_SMTP_TLS": "ssl",
                               "STOWMESH_SMTP_FROM": "a@b.test"})["port"] == 465
    for bad in ({"STOWMESH_SMTP_HOST": "h"}, {"STOWMESH_SMTP_HOST": "h", "STOWMESH_SMTP_FROM": "a@b.test",
                                              "STOWMESH_SMTP_TLS": "tls"}):
        with pytest.raises(ValueError):
            alerts.mail_config(bad)

    calls = []

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            calls.append(("connect", host, port))

        def __enter__(self):
            return self

        def __exit__(self, *a):
            calls.append(("quit",))

        def starttls(self, context):
            calls.append(("starttls",))

        def login(self, user, password):
            calls.append(("login", user, password))

        def send_message(self, msg):
            calls.append(("send", msg["To"], msg["Subject"], msg.get_content().strip()))

    monkeypatch.setattr(alerts.smtplib, "SMTP", FakeSMTP)
    alerts.smtp_send(cfg, ["kancel@example.com", "veduci@example.com"], "Stowmesh W1: 1 nových problémov", "telo")
    assert calls == [("connect", "smtp.example.com", 587), ("starttls",), ("login", "wms@example.com", "tajne"),
                     ("send", "kancel@example.com, veduci@example.com", "Stowmesh W1: 1 nových problémov", "telo"),
                     ("quit",)]


def test_a_new_event_is_mailed_with_many_older_ones_known(world, box):
    """Review v20 A16: the limit of a round counts new events only; the first round marks everything that is there."""
    w = world
    with w.db.begin() as c:
        for i in range(alerts.MAX_EVENTS + 5):
            _insert(c, "new_goods", dict(warehouse_id=w.wh, barcode=str(100000 + i), qty=1, created_by=w.worker,
                                         created_at=datetime.now(timezone.utc) - timedelta(hours=30)), returning=False)
    w.set("notify_emails", "kancel@example.com")
    assert _round(w, box) == 0 and _round(w, box) == 0 and box.mails == []
    _new_goods(w, 30, "8591111111111")
    assert _round(w, box) == 1 and "8591111111111" in box.mails[0][2]
    with w.db.begin() as c:
        c.execute(f"DELETE FROM {S}.new_goods WHERE warehouse_id = %(w)s", {"w": w.wh})


def test_a_stopped_adapter_is_mailed_once_a_day(world, box):
    """Review v20 A15: messages nobody takes; not one the adapter put off nor one held by a rejected message."""
    w = world
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.outbox_message SET status = 'acked' WHERE status IN ('pending', 'sent', 'dead', 'rejected')")
    now = datetime.now(timezone.utc)
    oid, _ = _order(w)

    def message(aggregate_id, seq, **kw):
        with w.db.begin() as c:
            return _insert(c, "outbox_message", {**dict(
                erp_system_id=w.erp, message_type="pick.confirmed", aggregate_kind="outbound_order", aggregate_id=aggregate_id,
                seq=seq, payload="{}", status="pending", created_at=now - timedelta(hours=5),
                next_attempt_at=now - timedelta(hours=5)), **kw})

    def waits(at=now):
        with w.db.connect() as c:
            return [k for _, k, _ in alerts.due(c, w.wh, at, ("erp",)) if k.startswith("erp_wait")]

    message(oid, 900, next_attempt_at=now + timedelta(hours=1))              # put off by the adapter
    other, _ = _order(w)
    message(other, 900, status="rejected", last_error="x", attempts=1)
    message(other, 901)                                                      # held by the rejected one
    third, _ = _order(w)
    message(third, 900, created_at=now - timedelta(hours=1), next_attempt_at=now - timedelta(hours=1))
    assert waits() == []
    assert len(waits(now + timedelta(minutes=70))) == 1                      # the third one after two hours
    w.set("notify_emails", "kancel@example.com")
    assert _round(w, box) == 0
    fourth, _ = _order(w)
    message(fourth, 900)
    assert _round(w, box) == 1 and "[waiting]" in box.mails[0][2]
    assert _round(w, box) == 0                                               # once a day
    assert alerts.send_due(w.db, CFG, box, now=now + timedelta(days=1, minutes=5), lang="sk").get(w.wh) >= 1
