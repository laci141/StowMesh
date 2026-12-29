"""E-mail notifications of the office (review v19 #2 B3.9, Z98): instead of opening Problems, the office gets an e-mail
when a message to the ERP failed (rejected or given up) or the adapter takes none for notify_erp_wait_hours, a scanner
sent a step the server refused long after the scan (Z104), a picked line is short, or new goods wait longer than the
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
from zoneinfo import ZoneInfo

from .api.warehouse_scope import MESSAGE_WAREHOUSE
from .core import S, in_list, insert, setting
from .i18n import DEFAULT_LANG, Msg, from_json, pick_language, tr
from .outbox import OPEN
from .refusals import WAITING

log = logging.getLogger("stowmesh.alerts")

EVENTS = ("erp", "short", "new_goods", "refused")
START = "_start"
SMTP_TIMEOUT = 10                   # s
MAX_EVENTS = 200                    # new ones per kind and round: a flood is cut, the rest comes in the next round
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


PUT_OFF_H = 24                      # a message the adapter puts off is told about after a day: a usual night tells nothing


def erp_waiting(c, now, hours, warehouses=None, put_off=False):
    """The ERP systems whose adapter does not take messages: [{erp_id, erp_code, n, since}]. A message counts when it is
    due longer than the hours and no older one of its document holds it; one the adapter put off is not due.
    put_off = the other ones: taken and put off again and again for more than PUT_OFF_H since the first time - the ERP does
    not process them and no attempt is counted, so they never become dead (review v21 A11). A message the adapter takes
    only now, after a weekend switched off, is not one of them (review v22 A14)."""
    p = {"t": now - timedelta(hours=hours)}
    since, when = "m.created_at", "m.created_at < %(t)s AND m.next_attempt_at < %(t)s"
    if put_off:
        p["o"] = now - timedelta(hours=PUT_OFF_H)
        since, when = "m.put_off_at", "m.put_off_at < %(o)s AND m.next_attempt_at >= %(t)s"
    mine = "" if warehouses is None else f" AND ({MESSAGE_WAREHOUSE}) IN ({in_list('wh', sorted(warehouses), p)})"
    return c.all(f"""
SELECT e.id AS erp_id, e.code AS erp_code, COUNT(*) AS n, MIN({since}) AS since
  FROM {S}.outbox_message m JOIN {S}.erp_system e ON e.id = m.erp_system_id
 WHERE m.status IN ('pending', 'sent') AND {when}{mine}
   AND NOT EXISTS (SELECT 1 FROM {S}.outbox_message x WHERE x.erp_system_id = m.erp_system_id
                     AND x.aggregate_kind = m.aggregate_kind AND x.aggregate_id = m.aggregate_id
                     AND x.seq < m.seq AND x.status IN {OPEN})
 GROUP BY e.id, e.code ORDER BY e.id""", p)


def erp_not_taken(c, now, hours):
    """The ERP systems with documents their adapter cannot take over (outbox.report_waiting), the oldest longer than the
    hours: [{erp_id, erp_code, n, since, note}]. They have no warehouse yet, so every warehouse is told."""
    return c.all(f"SELECT id AS erp_id, code AS erp_code, waiting_docs AS n, waiting_since AS since, waiting_note AS note "
                 f"FROM {S}.erp_system WHERE waiting_docs > 0 AND waiting_since < %(t)s ORDER BY id",
                 {"t": now - timedelta(hours=hours)})


STARTED_MIN = 10                    # after a start of the server its adapters get this long to ask before one is blamed


def erp_silent(c, now, hours, warehouses=None):
    """The ERP systems whose adapter ran and has not asked for messages for the hours: with nothing waiting for
    the ERP nobody else notices that its documents do not come either. An adapter whose tokens were all revoked was taken
    out of use. warehouses: only the systems these ever had a document of; one without any document yet (a new ERP)
    concerns everybody. [{erp_id, erp_code, since}]"""
    p = {"t": now - timedelta(hours=hours)}
    mine = ""
    if warehouses is not None:
        docs = [f"EXISTS (SELECT 1 FROM {S}.{t} o WHERE o.erp_system_id = e.id" for t in ("inbound_order", "outbound_order", "stock_issue")]
        whs = in_list("wh", sorted(warehouses), p)
        mine = (" AND (" + " OR ".join(f"{d} AND o.warehouse_id IN ({whs}))" for d in docs)
                + " OR NOT (" + " OR ".join(f"{d})" for d in docs) + "))")
    return c.all(f"SELECT e.id AS erp_id, e.code AS erp_code, e.adapter_seen_at AS since FROM {S}.erp_system e "
                 f"WHERE e.adapter_seen_at < %(t)s AND EXISTS (SELECT 1 FROM {S}.api_token t WHERE t.erp_system_id = e.id "
                 f"AND t.revoked_at IS NULL){mine} ORDER BY e.id", p)


def due(c, wh, now, events=EVENTS, hours=24, *, known=(), limit=MAX_EVENTS, erp_hours=2, started=None, told=None):
    """The events of the warehouse to tell about now: [(kind, key, line of text)], without the known ones; at most
    limit of a kind (None = all) - the older known ones must not push a new one out. The times are those of the
    warehouse. started: since when the server runs - an adapter could not ask a server that was down (review v24 A14).
    told: {key without its last part: when it was mailed last} - a trouble of an ERP that lasts is told again after 24
    hours, not when the date changes; one that began after the last e-mail is a new one, told the next day of UTC at
    the latest (review v24 A15)."""
    out = []
    tz = ZoneInfo(c.scalar(f"SELECT time_zone FROM {S}.warehouse WHERE id = %(w)s", {"w": wh}) or "UTC")

    def at(v):
        return f"{_aware(v).astimezone(tz):%d.%m. %H:%M}"

    def daily(kind, r):
        """The key of a trouble that lasts, None = told already. The date in it lets two API processes collide."""
        last = (told or {}).get(f"{kind}:{r.erp_id}")
        key = f"{kind}:{r.erp_id}:{now:%Y-%m-%d}"
        lasts = last is not None and _aware(r.since) <= last and now - last < timedelta(hours=24)
        return None if lasts or key in known else key

    def fresh(rows, kind):
        return [r for r in rows if f"{kind}:{r.id}" not in known][:limit]
    if "erp" in events:
        p = {"w": wh}
        up = started is None or now - started >= timedelta(minutes=STARTED_MIN)      # else what is known is from before the outage
        for put_off, kind, tag in ((False, "erp_wait", "waiting"), (True, "erp_put_off", "not processed by the ERP")):
            for r in erp_waiting(c, now, erp_hours, [wh], put_off) if up or put_off else ():     # A15: once a day while it lasts
                if key := daily(kind, r):
                    out.append(("erp", key, f"{r.erp_code}: {r.n} × [{tag}] {at(r.since)}"))
        for r in erp_silent(c, now, erp_hours, [wh]) if up else ():
            key = f"erp_silent:{r.erp_id}:{_aware(r.since):%Y%m%d%H%M}:{(now - _aware(r.since)).days}"   # once in 24 hours of silence
            if key not in known:
                out.append(("erp", key, f"{r.erp_code}: [the adapter does not run] {at(r.since)}"))
        for r in erp_not_taken(c, now, erp_hours) if up else ():
            if key := daily("erp_not_taken", r):
                out.append(("erp", key, f"{r.erp_code}: {r.n} × [not taken over from the ERP] {at(r.since)} "
                                        f"{r.note or ''}".rstrip()))
        for r in fresh(c.all(f"""
SELECT m.id, m.message_type, m.status, m.last_error, e.code AS erp_code, o.erp_doc_no
  FROM {S}.outbox_message m JOIN {S}.erp_system e ON e.id = m.erp_system_id
  LEFT JOIN {S}.outbound_order o ON o.id = m.aggregate_id AND m.aggregate_kind = 'outbound_order'
 WHERE m.status IN ('rejected', 'dead') AND ({MESSAGE_WAREHOUSE}) = %(w)s
 ORDER BY m.id""", p), "erp"):
            out.append(("erp", f"erp:{r.id}", f"{r.erp_code} {r.message_type} {r.erp_doc_no or ''} [{r.status}] "
                                              f"{(r.last_error or '')[:200]}".replace("  ", " ")))
    if "short" in events:
        p = {"w": wh, "since": now - timedelta(days=SHORT_DAYS)}
        for r in fresh(c.all(f"""
SELECT l.id, o.erp_doc_no, o.id AS order_id, i.sku, l.erp_item_code, l.qty_short, l.qty_ordered, l.short_reason
  FROM {S}.outbound_line l JOIN {S}.outbound_order o ON o.id = l.order_id LEFT JOIN {S}.item i ON i.id = l.item_id
 WHERE l.qty_short > 0 AND o.warehouse_id = %(w)s AND o.updated_at >= %(since)s
 ORDER BY l.id""", p), "short"):
            out.append(("short", f"short:{r.id}", f"{r.erp_doc_no or r.order_id}: {r.sku or r.erp_item_code} "
                                                  f"{_q(r.qty_short)} / {_q(r.qty_ordered)}"
                                                  + (f" ({r.short_reason})" if r.short_reason else "")))
    if "new_goods" in events:
        p = {"w": wh, "since": now - timedelta(hours=hours)}
        for r in fresh(c.all(f"""
SELECT n.id, n.qty, n.created_at, i.sku, n.barcode, loc.code AS location_code
  FROM {S}.new_goods n LEFT JOIN {S}.item i ON i.id = n.item_id LEFT JOIN {S}.location loc ON loc.id = n.location_id
 WHERE n.status = 'waiting' AND n.warehouse_id = %(w)s AND n.created_at < %(since)s
 ORDER BY n.id""", p), "new_goods"):
            out.append(("new_goods", f"new_goods:{r.id}", f"{r.sku or r.barcode or '?'} {_q(r.qty)}"
                                                          f" @ {r.location_code or '—'} ({at(r.created_at)})"))
    if "refused" in events:                                        # Z104
        rows = c.all(f"""
SELECT r.id, r.command, r.code, r.client_time, r.refused_at, r.settled_by, d.code AS device, u.display_name
  FROM {S}.refused_step r JOIN {S}.device d ON d.id = r.device_id LEFT JOIN {S}.app_user u ON u.id = r.user_id
 WHERE r.late = %(final)s AND r.warehouse_id = %(w)s AND {WAITING}
 ORDER BY r.id""", {"w": wh, "final": True})
        for kind, back in (("refused", False), ("refused_again", True)):       # settled, then dropped: told again (v23 B1)
            for r in fresh([r for r in rows if (r.settled_by is not None) == back], kind):
                out.append(("refused", f"{kind}:{r.id}", f"{at(r.client_time or r.refused_at)} "
                                                         f"{r.display_name or ''} ({r.device}): {r.command} [{r.code}]"))
    return out


def _settings(c, wh):
    emails = [x for x in (setting(c, wh, "notify_emails") or "").split(",") if x]
    events = tuple(x for x in (setting(c, wh, "notify_events") or "").split(",") if x in EVENTS)
    return emails, events, int(setting(c, wh, "notify_new_goods_hours")), int(setting(c, wh, "notify_erp_wait_hours"))


def body(code, name, events, lang, hours):
    titles = {"erp": Msg("Messages to the ERP that failed"),
              "refused": Msg("Steps of the scanners not written, sent long after the scan (page Not through)"), "short": Msg("Picked lines short"),
              "new_goods": Msg("New goods waiting longer than {hours} h", hours=hours)}
    lines = [tr(Msg("Warehouse {code} — {name}", code=code, name=name), lang), ""]
    for kind in EVENTS:
        rows = [text for k, _, text in events if k == kind]
        if rows:
            lines += [f"{tr(titles[kind], lang)} ({len(rows)}):", *(f"- {x}" for x in rows), ""]
    lines.append(tr(Msg("The office web shows the details under Picking → Problems. The recipients are set in the "
                        "warehouse settings (Notifications)."), lang))
    return "\n".join(lines)


def send_warehouse(db, wh, cfg, send, now, lang, started=None):
    """One warehouse: mails what is new; returns the number of events mailed (0 = nothing, also on the first round)."""
    with db.begin() as c:
        emails, events, hours, erp_hours = _settings(c, wh)
        if not emails or not events:
            c.execute(f"DELETE FROM {S}.notice_sent WHERE warehouse_id = %(w)s", {"w": wh})
            return 0
        sent = c.all(f"SELECT event_key, sent_at FROM {S}.notice_sent WHERE warehouse_id = %(w)s ORDER BY sent_at", {"w": wh})
        known, told = {r.event_key for r in sent}, {r.event_key.rpartition(":")[0]: _aware(r.sent_at) for r in sent}
        first = START not in known
        new = due(c, wh, now, events, hours, known=known, limit=None if first else MAX_EVENTS, erp_hours=erp_hours,
                  started=started, told=told)
        for key in ([START] if first else []) + [e[1] for e in new]:
            insert(c, "notice_sent", {"warehouse_id": wh, "event_key": key, "sent_at": now}, returning=False)
        if first or not new:
            return 0
        w = c.one(f"SELECT code, name FROM {S}.warehouse WHERE id = %(w)s", {"w": wh})
        subject = tr(Msg("Stowmesh {code}: {n} new problems", code=w.code, n=len(new)), lang)
        send(cfg, emails, subject, body(w.code, w.name, new, lang, hours))     # an error rolls the marks back
        return len(new)


def send_due(db, cfg=None, send=None, now=None, lang=None, started=None):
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
            out[wh] = send_warehouse(db, wh, cfg, send, now, lang, started)
        except Exception as e:
            log.exception("notifications: warehouse %s", wh)
            if _no_server(e):               # A33: the other warehouses would wait for the same server; the next round
                break
    return out
