"""E-mail notifications of the office (review v19 #2 B3.9, Z98): instead of opening Problems, the office gets an e-mail
when a message to the ERP failed (rejected or given up), a picked line is short, or new goods wait longer than the
limit. Settings of the warehouse: notify_emails (the recipients; empty = off), notify_events (which of them) and
notify_new_goods_hours. The scheduler (scheduler.tick_all) calls send_due every round.

Every event is mailed once (table notice_sent, its key per warehouse) and only one that appeared after notifications
were switched on: the first round of a warehouse with recipients marks what is already there as known (key _start)
without mailing it, and switching the recipients off forgets the keys. Without a mail server (STOWMESH_SMTP_HOST)
nothing is marked or sent — an e-mail is never lost, only not sent. A failed send rolls the marks back, so the next
round tries again; two API processes do not send twice (the second one's marks collide with the first one's)."""
import logging
import os
import smtplib
import ssl
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from email.message import EmailMessage

from .api.warehouse_scope import MESSAGE_WAREHOUSE
from .core import S, insert, setting
from .i18n import DEFAULT_LANG, Msg, pick_language, tr

log = logging.getLogger("stowmesh.alerts")

EVENTS = ("erp", "short", "new_goods")
START = "_start"
SMTP_TIMEOUT = 10                   # s
MAX_EVENTS = 200                    # per kind and round: a flood is cut, the rest comes in the next round
SHORT_DAYS = 7                      # short lines of orders changed over the last days


def mail_config(environ=None):
    """The mail server from the environment; None = the server sends no e-mail."""
    env = os.environ if environ is None else environ
    host = (env.get("STOWMESH_SMTP_HOST") or "").strip()
    if not host:
        return None
    tls = (env.get("STOWMESH_SMTP_TLS") or "starttls").strip().lower()
    if tls not in ("starttls", "ssl", "none"):
        raise ValueError(f"STOWMESH_SMTP_TLS = {tls!r}: starttls, ssl or none")
    port = int(env.get("STOWMESH_SMTP_PORT") or (465 if tls == "ssl" else 587))
    user = (env.get("STOWMESH_SMTP_USER") or "").strip()
    sender = (env.get("STOWMESH_SMTP_FROM") or user).strip()
    if not sender:
        raise ValueError("STOWMESH_SMTP_FROM (or STOWMESH_SMTP_USER) is needed with STOWMESH_SMTP_HOST")
    return {"host": host, "port": port, "tls": tls, "user": user, "password": env.get("STOWMESH_SMTP_PASSWORD") or "",
            "sender": sender}


def smtp_send(cfg, to, subject, body):
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = cfg["sender"], ", ".join(to), subject
    msg.set_content(body)
    if cfg["tls"] == "ssl":
        server = smtplib.SMTP_SSL(cfg["host"], cfg["port"], timeout=SMTP_TIMEOUT, context=ssl.create_default_context())
    else:
        server = smtplib.SMTP(cfg["host"], cfg["port"], timeout=SMTP_TIMEOUT)
    with server:
        if cfg["tls"] == "starttls":
            server.starttls(context=ssl.create_default_context())
        if cfg["user"]:
            server.login(cfg["user"], cfg["password"])
        server.send_message(msg)


def _no_server(e):
    """The mail server does not answer (not: it refused this e-mail)."""
    return isinstance(e, (smtplib.SMTPConnectError, smtplib.SMTPServerDisconnected)) or (
        isinstance(e, OSError) and not isinstance(e, smtplib.SMTPException))


def _q(v):
    return format(Decimal(v).normalize(), "f")


def _aware(v):
    return v if v is None or v.tzinfo is not None else v.replace(tzinfo=timezone.utc)


def due(c, wh, now, events=EVENTS, hours=24):
    """The events of the warehouse to tell about now: [(kind, key, line of text)]."""
    out = []
    if "erp" in events:
        p = {"w": wh}
        for r in c.all(f"""
SELECT m.id, m.message_type, m.status, m.last_error, e.code AS erp_code, o.erp_doc_no
  FROM {S}.outbox_message m JOIN {S}.erp_system e ON e.id = m.erp_system_id
  LEFT JOIN {S}.outbound_order o ON o.id = m.aggregate_id AND m.aggregate_kind = 'outbound_order'
 WHERE m.status IN ('rejected', 'dead') AND ({MESSAGE_WAREHOUSE}) = %(w)s
 ORDER BY m.id""", p)[:MAX_EVENTS]:
            out.append(("erp", f"erp:{r.id}", f"{r.erp_code} {r.message_type} {r.erp_doc_no or ''} [{r.status}] "
                                              f"{(r.last_error or '')[:200]}".replace("  ", " ")))
    if "short" in events:
        p = {"w": wh, "since": now - timedelta(days=SHORT_DAYS)}
        for r in c.all(f"""
SELECT l.id, o.erp_doc_no, o.id AS order_id, i.sku, l.erp_item_code, l.qty_short, l.qty_ordered, l.short_reason
  FROM {S}.outbound_line l JOIN {S}.outbound_order o ON o.id = l.order_id LEFT JOIN {S}.item i ON i.id = l.item_id
 WHERE l.qty_short > 0 AND o.warehouse_id = %(w)s AND o.updated_at >= %(since)s
 ORDER BY l.id""", p)[:MAX_EVENTS]:
            out.append(("short", f"short:{r.id}", f"{r.erp_doc_no or r.order_id}: {r.sku or r.erp_item_code} "
                                                  f"{_q(r.qty_short)} / {_q(r.qty_ordered)}"
                                                  + (f" ({r.short_reason})" if r.short_reason else "")))
    if "new_goods" in events:
        p = {"w": wh, "since": now - timedelta(hours=hours)}
        for r in c.all(f"""
SELECT n.id, n.qty, n.created_at, i.sku, n.barcode, loc.code AS location_code
  FROM {S}.new_goods n LEFT JOIN {S}.item i ON i.id = n.item_id LEFT JOIN {S}.location loc ON loc.id = n.location_id
 WHERE n.status = 'waiting' AND n.warehouse_id = %(w)s AND n.created_at < %(since)s
 ORDER BY n.id""", p)[:MAX_EVENTS]:
            out.append(("new_goods", f"new_goods:{r.id}", f"{r.sku or r.barcode or '?'} {_q(r.qty)}"
                                                          f" @ {r.location_code or '—'} ({_aware(r.created_at):%d.%m. %H:%M})"))
    return out


def _settings(c, wh):
    emails = [x for x in (setting(c, wh, "notify_emails") or "").split(",") if x]
    events = tuple(x for x in (setting(c, wh, "notify_events") or "").split(",") if x in EVENTS)
    return emails, events, int(setting(c, wh, "notify_new_goods_hours"))


def body(code, name, events, lang, hours):
    titles = {"erp": Msg("Messages to the ERP that failed"), "short": Msg("Picked lines short"),
              "new_goods": Msg("New goods waiting longer than {hours} h", hours=hours)}
    lines = [tr(Msg("Warehouse {code} — {name}", code=code, name=name), lang), ""]
    for kind in EVENTS:
        rows = [text for k, _, text in events if k == kind]
        if rows:
            lines += [f"{tr(titles[kind], lang)} ({len(rows)}):", *(f"- {x}" for x in rows), ""]
    lines.append(tr(Msg("The office web shows the details under Picking → Problems. The recipients are set in the "
                        "warehouse settings (Notifications)."), lang))
    return "\n".join(lines)


def send_warehouse(db, wh, cfg, send, now, lang):
    """One warehouse: mails what is new; returns the number of events mailed (0 = nothing, also on the first round)."""
    with db.begin() as c:
        emails, events, hours = _settings(c, wh)
        if not emails or not events:
            c.execute(f"DELETE FROM {S}.notice_sent WHERE warehouse_id = %(w)s", {"w": wh})
            return 0
        known = set(c.column(f"SELECT event_key FROM {S}.notice_sent WHERE warehouse_id = %(w)s", {"w": wh}))
        new = [e for e in due(c, wh, now, events, hours) if e[1] not in known]
        first = START not in known
        for key in ([START] if first else []) + [e[1] for e in new]:
            insert(c, "notice_sent", {"warehouse_id": wh, "event_key": key}, returning=False)
        if first or not new:
            return 0
        w = c.one(f"SELECT code, name FROM {S}.warehouse WHERE id = %(w)s", {"w": wh})
        subject = tr(Msg("Stowmesh {code}: {n} new problems", code=w.code, n=len(new)), lang)
        send(cfg, emails, subject, body(w.code, w.name, new, lang, hours))     # an error rolls the marks back
        return len(new)


def send_due(db, cfg=None, send=None, now=None, lang=None):
    """One round over every warehouse; returns {warehouse: events mailed}. A failed warehouse is logged."""
    cfg = mail_config() if cfg is None else cfg
    if cfg is None:
        return {}
    send = send or smtp_send
    now = now or datetime.now(timezone.utc)
    lang = lang or pick_language(os.environ.get("STOWMESH_LANG", DEFAULT_LANG)) or DEFAULT_LANG
    with db.connect() as c:
        whs = c.column(f"SELECT DISTINCT warehouse_id FROM {S}.setting WHERE name = 'notify_emails' ORDER BY warehouse_id")
    out = {}
    for wh in whs:
        try:
            out[wh] = send_warehouse(db, wh, cfg, send, now, lang)
        except Exception as e:
            log.exception("notifications: warehouse %s", wh)
            if _no_server(e):               # A33: the other warehouses would wait for the same server; the next round
                break
    return out
