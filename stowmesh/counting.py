"""Cycle counting (4.10, 4.12): authorisation instead of approval (Z1), the difference goes to stock at once (Z5),
rounds with their own identity (Z4), a snapshot and content version with every entry (Z3, Z33), add/correct (Z18),
a recount on a movement between entries (Z20), scope location/item (Z19), surplus threshold (Z21), tags (Z32)."""
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from .core import (PICKABLE, S, D, DBNOW, DomainError, Replan, Signal, add_replan, add_stock, effective, find_tag,
                   has_role, in_list, insert, location, lock, lock_stock, locked, locked_each, move, new_status, one, own_places, parse_tag,
                   QTY_MAX, SUM_MAX, normalize_code, quantity, require_role, set_status, setting, signal, snapshot,
                   take_stock, update, Msg)
from .differences import UNSENT, release_waiting

COMMANDS = ("create_count", "count_scan", "finish_location", "close_count", "count_checks")
COUNT_ROLES = ("counter", "supervisor")


def _new_count_location(c, ctx, doc_id, wh, loc, *, scope="full", item_id=None, parent_id=None, status="pending"):
    if effective(c, loc.id).effective_kind == "loan":     # M4: every way to counting (also a recount from a signal)
        raise DomainError("bad_location", "A loan location is not counted — the loan overview is its check")
    vals = dict(count_id=doc_id, warehouse_id=wh, location_id=loc.id, location_kind=loc.kind, parent_id=parent_id,
                scope=scope, item_id=item_id, status=status)
    if status == "counting":
        vals["started_at"] = DBNOW
    clid = insert(c, "count_location", vals)
    new_status(c, ctx, "count_location", clid, status)
    return clid


def ensure_recount(c, ctx, wh, location_id, item_id, kind="recount", only_if_free=False):
    """A recount of one item (Z19) on a shelf location; if an open round covering it is already there, returns it
    (only_if_free: then None — a cycle count is not offered when counting already runs on the location)."""
    row = c.one(f"SELECT id FROM {S}.count_location WHERE location_id = %(l)s AND parent_id IS NULL "
                "AND status IN ('pending', 'counting') AND (scope = 'full' OR item_id = %(i)s) ORDER BY id",
                {"l": location_id, "i": item_id})
    if row:
        return None if only_if_free else row.id
    loc = location(c, location_id)
    doc = insert(c, "count_doc", dict(warehouse_id=wh, kind=kind, created_by=ctx.user_id))
    new_status(c, ctx, "count_doc", doc, "planned")
    return _new_count_location(c, ctx, doc, wh, loc, scope="item", item_id=item_id)


ROUND_MAX = 20000      # B3.5: a round by zone or aisle (a whole building of warehouse A has about 14 000 places)


def _places(c, wh, zone_code, code_prefix):
    """B3.5: the places of a round by zone and/or the start of the code (an aisle) — active places that are counted,
    without those an open round of the whole place already covers."""
    p, where = {"w": wh, "t": True}, ["l.warehouse_id = %(w)s", "l.kind NOT IN ('tag', 'loan', 'cart')",
                                      "l.is_active = %(t)s"]
    if zone_code:
        p["z"] = normalize_code(zone_code)
        if not c.scalar(f"SELECT COUNT(*) FROM {S}.zone WHERE warehouse_id = %(w)s AND code = %(z)s", p):
            raise DomainError("not_found", "Zone {code} does not exist", code=p["z"])
        where.append(f"l.zone_id = (SELECT z.id FROM {S}.zone z WHERE z.warehouse_id = %(w)s AND z.code = %(z)s)")
    if code_prefix:
        p["q"] = normalize_code(code_prefix)
        p["n"] = len(p["q"])
        where.append("LEFT(l.code, %(n)s) = %(q)s")     # not LIKE: in Slovak_CI_AS "ch" is one letter, C% leaves out CH-01
    rows = c.all(f"""SELECT l.id FROM {S}.location l WHERE {' AND '.join(where)}
   AND NOT EXISTS (SELECT 1 FROM {S}.count_location cl WHERE cl.location_id = l.id AND cl.parent_id IS NULL
                      AND cl.scope = 'full' AND cl.status IN ('pending', 'counting'))
 ORDER BY l.id""", p)
    if len(rows) > ROUND_MAX:
        raise DomainError("invalid_value", "At most {n} places in one round — choose a smaller zone or aisle",
                          n=ROUND_MAX)
    return [r.id for r in rows]


def create_count(c, ctx, *, warehouse_id, location_ids=None, kind="cyclic", scope="full", item_id=None,
                 zone_code=None, code_prefix=None):
    """A count round on the given places (location_ids), or B3.5 on every place of a zone and/or with a code starting
    with code_prefix (an aisle) — places an open round already covers whole are left out."""
    require_role(c, ctx, *COUNT_ROLES)
    if (scope == "item") != (item_id is not None):
        raise DomainError("bad_scope", "Scope 'item' requires an item")
    by_area = bool(zone_code or code_prefix)
    if (location_ids is not None) == by_area:
        raise DomainError("invalid_value", "Give either the places (location_ids) or a zone or the start of the code")
    if by_area:
        location_ids = _places(c, warehouse_id, zone_code, code_prefix)
        if not location_ids:
            raise DomainError("not_found", "No place to count — there is none, or each is already in an open round")
    cid = insert(c, "count_doc", dict(warehouse_id=warehouse_id, kind=kind, created_by=ctx.user_id))
    new_status(c, ctx, "count_doc", cid, "planned")
    rows = []
    for lid in sorted(set(location_ids)):
        loc = location(c, lid)
        if loc.warehouse_id != warehouse_id:
            raise DomainError("bad_location", "Location {code} is not in the warehouse of the count (Z7)", code=loc.code)
        if loc.kind == "tag":
            raise DomainError("bad_location", "A tag is counted in the round of the location it is on (Z32)")
        if loc.kind == "loan":
            raise DomainError("bad_location", "A loan location is not counted — the loan overview is its check")
        rows.append(_new_count_location(c, ctx, cid, warehouse_id, loc, scope=scope, item_id=item_id))
    return {"count_id": cid, "count_location_ids": rows}


LATE_S = 5      # B2 offline: a count step whose scan is older than this came from the queue of a device


def _moved_since_scan(c, ctx, location_id, item_id):
    """B2 offline (design 20, 4.3): a count that comes late (from the queue of a device without the network) is not
    compared with the stock after movements that came meanwhile — a movement of the place × item between the scan and
    now (other than of this step) = count the whole item again (as Z20). A movement of the same person on the same device
    scanned before the count waited in the same queue: the counter saw the place after it. On a shared scanner the queue of
    each person waits for that person, so the steps of a colleague do not come in order."""
    t = ctx.scanned
    if t is None or item_id is None:
        return False
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    if datetime.now(timezone.utc) - t < timedelta(seconds=LATE_S):
        return False
    p = {"i": item_id, "l": location_id, "t": t, "st": ctx.client_step_id, "d": ctx.device_id, "u": ctx.user_id}
    own = "" if ctx.client_step_id is None else (
        " AND (m.client_step_id IS NULL OR m.client_step_id <> %(st)s)"
        " AND (m.device_id IS NULL OR m.device_id <> %(d)s OR m.user_id <> %(u)s "
        "OR COALESCE(k.scan_time, m.client_time) IS NULL OR COALESCE(k.scan_time, m.client_time) > %(t)s)")
    # goods not on a receipt put here meanwhile by someone else: expected on the place, but not a movement
    if c.scalar(f"SELECT COUNT(*) FROM {S}.new_goods WHERE status = 'waiting' AND item_id = %(i)s AND location_id = %(l)s "
                "AND created_at > %(t)s AND created_by <> %(u)s", p):
        return True
    # review v22 A2: a step of someone else scanned before the count and refused, dropped or settled after it - its goods
    # were off the place although nothing was booked, or they are back only now. An own one only when it was dropped after
    # the count (found by the generator): the person counted the goods where the step had put them and took them back then
    steps = c.all(f"SELECT user_id, client_time, args, step_lines FROM {S}.refused_step WHERE (refused_at > %(t)s "
                  "OR dropped_at > %(t)s OR settled_at > %(t)s) AND (client_time IS NULL OR client_time <= %(t)s) "
                  "AND (device_id <> %(d)s OR user_id <> %(u)s OR dropped_at > %(t)s)", p)
    here = (location_id, item_id)
    for who, since in {(r.user_id, r.client_time) for r, goods in zip(steps, goods_of_each(c, [kept_args(r) for r in steps]))
                       if here in goods}:
        if own_places(c, who, {here}, since):
            return True
    return bool(c.scalar(f"SELECT COUNT(*) FROM {S}.stock_movement m LEFT JOIN {S}.client_command k "
                         "ON k.step_scope = m.device_id AND k.client_step_id = m.client_step_id "
                         "WHERE m.item_id = %(i)s AND m.occurred_at > %(t)s "
                         f"AND (m.from_location_id = %(l)s OR m.to_location_id = %(l)s){own}", p))


def _open_check(c, ctx, wh, location_id, item_id, count_location_id):
    """An open check of the item on the place (once): the office gives it a round (count_checks). Its differences
    leave a batch in progress. One opened for a tag becomes one of the loose goods: a tag may leave with its reason."""
    rows = locked_each(c, "stock_check", "location_id = %(l)s AND item_id = %(i)s AND status = 'open' "   # one just being
                                         "AND reason = 'incomplete_count'", {"l": location_id, "i": item_id})   # closed is over
    if not rows:
        insert(c, "stock_check", dict(warehouse_id=wh, location_id=location_id, item_id=item_id,
                                      reason="incomplete_count", opened_by=ctx.user_id,
                                      count_location_id=count_location_id))
    elif rows[0].count_location_id != count_location_id:
        at = {r.id: r.location_id for r in c.all(
            f"SELECT id, location_id FROM {S}.count_location WHERE id IN (%(a)s, %(b)s)",
            {"a": rows[0].count_location_id, "b": count_location_id})}
        if at.get(count_location_id) == location_id and at.get(rows[0].count_location_id) != location_id:
            update(c, "stock_check", rows[0].id, {"count_location_id": count_location_id})
    release_waiting(c, location_id, item_id)


def carry_check(c, ctx, tag, from_id, to_id):
    """A tag whose difference waits for a new count (Z101) was carried on: it waits where the tag lies now too. The check
    of the place it left stays, its other goods may need it."""
    p = {"t": tag.id, "l": from_id, "i": tag.tag_item_id}
    k = c.one(f"SELECT MAX(count_location_id) AS cl, COUNT(*) AS n FROM {S}.stock_check WHERE location_id = %(l)s "
              "AND item_id = %(i)s AND status = 'open' AND reason = 'incomplete_count'", p)
    if k.n and c.scalar(f"SELECT COUNT(*) FROM {S}.stock_difference d WHERE d.location_id = %(t)s AND d.item_id = %(i)s "
                        f"AND {UNSENT}", p):
        _open_check(c, ctx, tag.warehouse_id, to_id, tag.tag_item_id, k.cl)


def late_moves(c, ctx, moved, refused=False):
    """The other way round (review v20): goods moved before a count whose step comes after it. The counter saw the place
    without them (or with them), the difference was written, and the step now changes the stock a second time. An open
    round counts the item again; after a finished one the place × item gets an open check and its difference waits for
    it (differences._WAITS), also when the office already has it in a batch in progress. A count of the same person on
    the same device scanned before this step came in the right order. The step takes the open rounds of its places before
    it looks: a count being entered or finished at the same moment waits for it, or it for the count.
    refused: the step was not written and may come again; it asks for each place × item once."""
    if not moved or ctx.device_id is None or ctx.scanned is None:
        return
    pairs = set(moved) | _under_new_tags(c, ctx, moved)
    hold_rounds(c, pairs)
    for loc, item in sorted(pairs):
        rows = c.all(f"""
SELECT cl.id, cl.status, cl.warehouse_id, e.id AS entry_id
  FROM {S}.count_location cl JOIN {S}.count_entry e ON e.count_location_id = cl.id AND e.item_id = %(i)s
 WHERE cl.location_id = %(l)s AND cl.status IN ('counting', 'done', 'incomplete')
   AND EXISTS (SELECT 1 FROM {S}.count_entry_log g
                 LEFT JOIN {S}.client_command k ON k.step_scope = g.device_id AND k.client_step_id = g.client_step_id
                WHERE g.count_entry_id = e.id AND g.entered_at > %(t)s
                  AND (g.client_step_id IS NULL OR g.client_step_id <> %(st)s)
                  AND (g.device_id IS NULL OR g.device_id <> %(d)s OR g.user_id <> %(u)s
                       OR COALESCE(k.scan_time, k.client_time) IS NULL OR COALESCE(k.scan_time, k.client_time) > %(t)s))
 ORDER BY cl.id""", {"i": item, "l": loc, "t": ctx.scanned, "st": ctx.client_step_id, "d": ctx.device_id,
                     "u": ctx.user_id})
        if refused and rows and _asked(c, ctx, rows[0].warehouse_id, loc, item):
            continue
        for r in rows:
            eff = effective(c, loc).effective_id
            if r.status == "counting":
                update(c, "count_entry", r.entry_id, {"needs_recount": True, "check_qty": None, "check_by": None})
            if r.status != "counting" or refused:
                signal(c, ctx, r.warehouse_id, eff, item, "incomplete_count", note="late step", count_location_id=r.id)
            if r.status != "counting":
                _open_check(c, ctx, r.warehouse_id, eff, item, r.id)


def hold_rounds(c, goods):
    """Review v22 A31: a late step takes the open rounds of its places before the stock, in the order of finish_location -
    late_moves looks at them only after the step has the stock, and the two would wait for each other."""
    p = {}
    if goods:
        # with the places the tags lie on: the first scan there makes the row of a tag, nobody sees it before its commit
        places = {x for x, _ in goods}
        q = {}
        places |= set(c.column(f"SELECT parent_id FROM {S}.location WHERE kind = 'tag' AND id IN ({in_list('t', sorted(places), q)})", q))
        locked_each(c, "count_location", f"location_id IN ({in_list('l', sorted(places - {None}), p)}) "
                                         "AND status IN ('pending', 'counting')", p)


def _asked(c, ctx, wh, location_id, item_id):
    """Whether this step, refused before, already asked for a new count of the item on the place: its signal tells."""
    return ctx.client_step_id is not None and bool(c.scalar(
        f"SELECT COUNT(*) FROM {S}.stock_signal s JOIN {S}.count_location cl ON cl.id = s.count_location_id "
        "WHERE s.warehouse_id = %(w)s AND s.occurred_at >= %(t)s AND s.client_step_id = %(st)s AND s.item_id = %(i)s "
        "AND s.kind = 'incomplete_count' AND cl.location_id = %(l)s",
        {"w": wh, "t": ctx.scanned, "st": ctx.client_step_id, "i": item_id, "l": location_id}))


def row_id(v):
    """The number of a row among the kept arguments of a step (Z104: those of another version of the app may not fit)."""
    if isinstance(v, str) and v.isascii() and v.isdigit() and len(v) < 19:
        v = int(v)
    return v if type(v) is int and 0 < v < 2 ** 63 else None


def kept_args(row):
    """The arguments of a refused_step with its lines (a row of an older version has them, shortened, among args)."""
    return {**json.loads(row.args), **json.loads(row.step_lines or "{}")}


CHUNK = 1000                    # SQL Server: at most 2 100 parameters in a statement
# what an argument of a step names -> its places and items
_GOODS = {
    "stock_id": "SELECT id AS k, location_id, item_id FROM {S}.stock WHERE id",
    "task_id": "SELECT a.task_id AS k, s.location_id, a.item_id FROM {S}.allocation a JOIN {S}.stock s ON s.id = a.stock_id "
               "WHERE a.task_id",
    "tag_code": "SELECT code AS k, id AS location_id, parent_id, tag_item_id AS item_id FROM {S}.location WHERE kind = 'tag' "
                "AND code",
    "inbound_line_id": "SELECT id AS k, item_id FROM {S}.inbound_line WHERE id",
    "loan_id": "SELECT id AS k, item_id FROM {S}.loan WHERE id",
}


def goods_of(c, kw):
    """Places × items the arguments of a step speak of; each line of an issue or a receipt on its own."""
    return goods_of_each(c, [kw])[0]


def goods_of_each(c, steps):
    """goods_of of every step (its arguments); the number of statements does not grow with the number of steps (review v23
    A4: hundreds of refused steps come back at once when the network does)."""
    parts = []                                      # (the step, the arguments of it or of one of its lines)
    todo = list(enumerate(steps))
    while todo:
        n, kw = todo.pop()
        parts.append((n, {k: row_id(v) if k.endswith("_id") else v for k, v in kw.items()}))
        todo += [(n, line) for lines in (kw.get("issue_lines"), kw.get("receipt_lines"))
                 if isinstance(lines, (list, tuple)) for line in lines if isinstance(line, dict)]
    for _, kw in parts:
        kw["tag_code"] = normalize_code(kw["tag_code"]) if isinstance(kw.get("tag_code"), str) else None
    named = {}
    for k, sql in _GOODS.items():
        ids = sorted({kw[k] for _, kw in parts if kw.get(k)})
        for i in range(0, len(ids), CHUNK):
            p = {}
            for r in c.all(f"{sql.format(S=S)} IN ({in_list('v', ids[i:i + CHUNK], p)})", p):
                named.setdefault((k, r.k), []).append(r)
    out = [set() for _ in steps]
    for n, kw in parts:
        rows = [r for k in _GOODS if kw.get(k) for r in named.get((k, kw[k]), ())]
        places = {kw.get("location_id"), kw.get("to_location_id")} | {r.get(x) for r in rows for x in ("location_id", "parent_id")}
        items = {kw.get("item_id")} | {r.item_id for r in rows}
        out[n] |= {(x, i) for x in places for i in items if x and i}
    return out


def _under_new_tags(c, ctx, moved):
    """A tag this step made: the counter could not scan it (the system did not know it) and counted its goods as loose
    ones of the place it lies on, so the counts of that place are compared too."""
    out = set()
    for loc, item in moved:
        p = {"l": loc, "i": item, "st": ctx.client_step_id}
        parent = c.scalar(f"SELECT parent_id FROM {S}.location WHERE id = %(l)s AND kind = 'tag'", p)
        if parent is not None and not c.scalar(
                f"SELECT COUNT(*) FROM {S}.stock_movement WHERE item_id = %(i)s AND (from_location_id = %(l)s "
                "OR to_location_id = %(l)s) AND (client_step_id IS NULL OR client_step_id <> %(st)s)", p):
            out.add((parent, item))
    return out


# A check k opened by a late step for goods that were counted on the place or tag {loc}: they may lie there although nothing
# is booked any more and the ERP has the difference (review v21 A14) — an item never entered has no such entry.
_COUNTED_BEFORE = f"""EXISTS (SELECT 1 FROM {S}.count_location kc JOIN {S}.count_entry ke ON ke.count_location_id = kc.id
                       WHERE kc.id = k.count_location_id AND kc.location_id = {{loc}} AND ke.item_id = k.item_id
                         AND ke.entries > 0)"""


def _to_count(c, check):
    """Places (the location of a check, its tags) where goods of the check are booked, or a difference or a late step says
    that they may lie: empty = nothing of the item is left to count there."""
    return set(c.column(f"""
SELECT s.location_id FROM {S}.stock s JOIN {S}.location l ON l.id = s.location_id
 WHERE (l.id = %(l)s OR l.parent_id = %(l)s) AND s.item_id = %(i)s AND s.qty > 0
 UNION SELECT d.location_id FROM {S}.stock_difference d JOIN {S}.location l ON l.id = d.location_id
 WHERE (l.id = %(l)s OR l.parent_id = %(l)s) AND d.item_id = %(i)s AND {UNSENT}
 UNION SELECT l.id FROM {S}.stock_check k JOIN {S}.location l ON l.id = %(l)s OR l.parent_id = %(l)s
 WHERE k.id = %(k)s AND {_COUNTED_BEFORE.format(loc="l.id")}""",
                        {"l": check.location_id, "i": check.item_id, "k": check.id}))


def _ensure_entry(c, clid, item_id):
    rows = locked_each(c, "count_entry", "count_location_id = %(c)s AND item_id = %(i)s", {"c": clid, "i": item_id})
    if rows:
        return rows[0]
    eid = insert(c, "count_entry", dict(count_location_id=clid, item_id=item_id))
    return one(c, f"SELECT * FROM {S}.count_entry WHERE id = %(id)s", {"id": eid}, Msg("Count assignment"))


def _claim_tag(c, ctx, doc, parent_row, tag):
    """Z32: a tag in a round = its own row; a unique index (location_id WHERE counting) ensures one round at a time."""
    other = c.one(f"SELECT * FROM {S}.count_location WHERE location_id = %(t)s AND status = 'counting'", {"t": tag.id})
    if other:
        return other
    clid = _new_count_location(c, ctx, doc.id, doc.warehouse_id, tag, scope=parent_row.scope,
                               item_id=parent_row.item_id, parent_id=parent_row.id, status="counting")
    _ensure_entry(c, clid, tag.tag_item_id)
    return one(c, f"SELECT * FROM {S}.count_location WHERE id = %(id)s", {"id": clid}, Msg("Count round"))


def _start(c, ctx, doc, row):
    """The first scan of a location: the round starts (Z2 — no other round may run on it) and the recorded items and
    tags are remembered (Z4, N7: those that had stock at the first scan)."""
    if row.status != "pending":
        return row
    busy = c.one(f"SELECT count_id FROM {S}.count_location WHERE location_id = %(l)s AND status = 'counting'",
                 {"l": row.location_id})
    if busy:
        raise DomainError("location_busy", "The location is being counted by count {id}", id=busy.count_id)
    set_status(c, ctx, "count_doc", doc.id, doc.status, "counting")
    set_status(c, ctx, "count_location", row.id, "pending", "counting",
               extra={"started_at": DBNOW, "counted_by": ctx.user_id})
    p = {"l": row.location_id}
    item_filter = ""
    if row.scope == "item":
        p["i"] = row.item_id
        item_filter = "AND k.item_id = %(i)s"
    # also an item with nothing booked here any more whose difference waits for this count (Z101)
    for item_id in c.column(f"SELECT k.item_id FROM {S}.stock k WHERE k.location_id = %(l)s AND k.qty > 0 {item_filter} "
                            f"UNION SELECT k.item_id FROM {S}.stock_check k WHERE k.location_id = %(l)s {item_filter} "
                            "AND k.status = 'open' AND k.reason = 'incomplete_count' "
                            f"AND (EXISTS (SELECT 1 FROM {S}.stock_difference d WHERE d.location_id = k.location_id "
                            f"AND d.item_id = k.item_id AND {UNSENT}) OR {_COUNTED_BEFORE.format(loc='k.location_id')}) "
                            "ORDER BY item_id", p):
        _ensure_entry(c, row.id, item_id)
    row = one(c, f"SELECT * FROM {S}.count_location WHERE id = %(id)s", {"id": row.id}, Msg("Count round"))
    for tag in c.all(f"SELECT l.* FROM {S}.location l WHERE l.parent_id = %(l)s AND l.kind = 'tag' "
                     f"{'AND l.tag_item_id = %(i)s' if row.scope == 'item' else ''} "
                     f"AND (EXISTS (SELECT 1 FROM {S}.stock s WHERE s.location_id = l.id AND s.qty > 0) "
                     f"OR EXISTS (SELECT 1 FROM {S}.stock_check k WHERE k.location_id = %(l)s "     # counted as gone, its
                     "AND k.item_id = l.tag_item_id AND k.status = 'open' AND k.reason = 'incomplete_count' "   # difference
                     f"AND (EXISTS (SELECT 1 FROM {S}.stock_difference d WHERE d.location_id = l.id "           # waits (Z101)
                     f"AND d.item_id = l.tag_item_id AND {UNSENT}) OR {_COUNTED_BEFORE.format(loc='l.id')}))) "
                     "ORDER BY l.id", p):
        _claim_tag(c, ctx, doc, row, tag)
    return row


def _parent_row(c, count_id, location_id):
    rows = locked_each(c, "count_location", "count_id = %(c)s AND location_id = %(l)s AND parent_id IS NULL "
                                            "AND status IN ('pending', 'counting')", {"c": count_id, "l": location_id})
    if not rows:
        raise DomainError("not_found", "Location {loc} has no open round in count {count}", loc=location_id,
                          count=count_id)
    return rows[0]


def _other_counter(c, ctx, row):
    """Z81: an uncertain item is recounted by someone else than who counted it twice (a supervisor may do it too)."""
    who = c.all(f"SELECT entered_by, check_by FROM {S}.count_entry WHERE recount_location_id = %(r)s", {"r": row.id})
    if any(ctx.user_id in (w.entered_by, w.check_by) for w in who) and not has_role(c, ctx.user_id, "supervisor"):
        raise DomainError("other_counter", "You have counted this item twice already — someone else recounts it")


def count_scan(c, ctx, *, count_id, location_id, qty, item_id=None, mode="set", from_qty=None, tag_code=None):
    """Entering a count (blind). mode: add = add to it, set = correct to, recount = the whole item again (Z18, Z20);
    Z81: check = a check count of a mismatching count (the sum does not change), not_found = a recorded item that was
    not entered, the worker looked for it and did not find it (0, a check at the same time). from_qty = the sum the
    worker saw; if it changed meanwhile, the step is refused (N8)."""
    require_role(c, ctx, *COUNT_ROLES)
    q = quantity(qty, zero=True, maximum=SUM_MAX, what=Msg("Count"))
    seen = None if from_qty is None else quantity(from_qty, zero=True, maximum=SUM_MAX, what="from_qty")
    if mode not in ("add", "set", "recount", "check", "not_found"):
        raise DomainError("bad_mode", "The mode is add, set, recount, check or not_found")
    if mode == "not_found" and q != 0:
        raise DomainError("bad_qty", "Not found = count 0")
    doc = lock(c, "count_doc", count_id, Msg("Stock count"))
    if doc.status not in ("planned", "counting"):
        raise DomainError("bad_state", "Count {id} is {status}", id=count_id, status=doc.status)
    row = _parent_row(c, count_id, location_id)
    _other_counter(c, ctx, row)
    parent = _start(c, ctx, doc, row)
    target = parent
    if tag_code:
        code = parse_tag(c, tag_code, wh=doc.warehouse_id, lookup=True)   # a count never adopts a code (A3)
        tag = find_tag(c, code)
        if tag is None:
            raise DomainError("unknown_tag", "Tag {code} is not in the system — count the goods without the tag",
                              code=code,
                              signals=[Signal(doc.warehouse_id, location_id, item_id, "found_here", note=code)])
        if item_id is not None and item_id != tag.tag_item_id:
            raise DomainError("wrong_item", "Tag {code} belongs to another item", code=code)
        item_id = tag.tag_item_id
        if parent.scope == "item" and parent.item_id != item_id:
            raise DomainError("out_of_scope", "The round counts another item")
        if mode in ("check", "not_found") and tag.parent_id != location_id:
            raise DomainError("bad_state", "By the system tag {code} is elsewhere — it is not counted here", code=code)
        from .stockops import tag_move, tag_moved_since
        if tag.parent_id != location_id and tag_moved_since(c, ctx, tag.id):
            # a late count: the tag was here at the scan, someone carried it on meanwhile — it is counted where it is now
            return {"entry_id": None, "count_location_id": parent.id, "qty_counted": q, "needs_recount": False,
                    "tag_elsewhere": True}
        child = _claim_tag(c, ctx, doc, parent, tag)
        if tag.parent_id != location_id:                 # found elsewhere than the system records — a move, not a difference
            tag_move(c, ctx, tag_code=code, to_location_id=location_id, reason="found_in_count",
                     count_location_id=child.id)
        target = lock(c, "count_location", child.id, Msg("Round of the tag"))
    else:
        if item_id is None:
            raise DomainError("item_required", "The item is missing")
        if parent.scope == "item" and parent.item_id != item_id:
            raise DomainError("out_of_scope", "The round counts another item")
    entry = _ensure_entry(c, target.id, item_id)
    # a count without from_qty = the worker saw "not counted yet"; someone else counted the item meanwhile (review v20)
    blind = (mode == "set" and seen is None and entry.entries > 0 and not entry.needs_recount
             and entry.entered_by != ctx.user_id)
    if blind or (seen is not None and seen != entry.qty_counted):
        raise DomainError("count_conflict", "Someone else entered it meanwhile — the sum is {sum}",
                          sum=entry.qty_counted,
                          data={"qty_counted": entry.qty_counted})
    exp, ver = snapshot(c, target.location_id, item_id)
    # Z90: goods not on a receipt lie on the place until the office pairs them (receipt = then) — they are expected
    # here, so the count does not book them as a surplus and pairing does not receive them a second time
    exp += D(c.scalar(f"SELECT COALESCE(SUM(qty), 0) FROM {S}.new_goods WHERE status = 'waiting' "
                      "AND location_id = %(l)s AND item_id = %(i)s", {"l": target.location_id, "i": item_id}))
    entered = entry.entries > 0 and not entry.needs_recount
    if mode == "check":
        return _check(c, ctx, target, entry, q, exp, ver, entered)
    if mode == "not_found" and entered:
        raise DomainError("bad_state", "The item is counted already — correct the count")
    first = entry.entries == 0 or mode in ("recount", "not_found")
    new = quantity(entry.qty_counted + q if mode == "add" and not first else q, zero=True, maximum=SUM_MAX,
                   what=Msg("Sum of the count"))
    if new - exp > QTY_MAX:                              # a surplus goes by one movement into one stock row
        raise DomainError("bad_qty", "Count {new} is more than {max} over the stock ({exp}) — check the entry",
                          new=new, max=QTY_MAX, exp=exp)
    moved = ((not first) and ver != entry.first_ver) or _moved_since_scan(c, ctx, target.location_id, item_id)
    if mode == "not_found" and tag_code is not None and not moved:      # the tag came back after the scan: no stock movement
        moved = tag_moved_since(c, ctx, target.location_id)
    vals = dict(qty_counted=new, entries=entry.entries + 1, expected_qty=exp, expected_ver=ver,
                entered_by=ctx.user_id, entered_at=DBNOW,       # Z81: a new sum = check again; looked for = a check
                check_qty=new if mode == "not_found" else None,
                check_by=ctx.user_id if mode == "not_found" else None)
    if first:
        vals.update(first_ver=ver, needs_recount=moved)
    elif moved:
        vals["needs_recount"] = True                     # Z20/Z33: a movement between entries -> recount the whole item
    if mode == "set" and entry.entries > 0:
        vals["edits"] = entry.edits + 1
    update(c, "count_entry", entry.id, vals)
    insert(c, "count_entry_log", dict(count_entry_id=entry.id, mode=mode, qty=q, from_qty=entry.qty_counted,
                                      to_qty=new, expected_qty=exp, expected_ver=ver, moved_between=moved,
                                      user_id=ctx.user_id, device_id=ctx.device_id, session_id=ctx.session_id,
                                      client_step_id=ctx.client_step_id))
    needs = vals.get("needs_recount", entry.needs_recount and not first)
    return {"entry_id": entry.id, "count_location_id": target.id, "qty_counted": new, "needs_recount": needs}


def _check(c, ctx, target, entry, q, exp, ver, entered):
    """Z81: a check count (blind) of an item whose sum does not match the stock; the sum does not change. A movement
    since the entry = count the whole item again (Z20)."""
    if not entered:
        raise DomainError("bad_state", "The goods moved meanwhile — count the whole item again" if entry.needs_recount
                          else "The item is not counted yet — enter the count first")
    moved = ver != entry.first_ver or _moved_since_scan(c, ctx, target.location_id, entry.item_id)
    vals = ({"needs_recount": True, "check_qty": None, "check_by": None} if moved
            else {"check_qty": q, "check_by": ctx.user_id})
    update(c, "count_entry", entry.id, vals)
    insert(c, "count_entry_log", dict(count_entry_id=entry.id, mode="check", qty=q, from_qty=entry.qty_counted,
                                      to_qty=entry.qty_counted, expected_qty=exp, expected_ver=ver, moved_between=moved,
                                      user_id=ctx.user_id, device_id=ctx.device_id, session_id=ctx.session_id,
                                      client_step_id=ctx.client_step_id))
    return {"entry_id": entry.id, "count_location_id": target.id, "qty_counted": entry.qty_counted,
            "needs_recount": moved}


# ------------------------------------------------------------------ finishing a location

def _threshold_hit(c, wh, expected, net):
    if net <= 0:
        return False
    if expected <= 0:
        return net > D(setting(c, wh, "surplus_qty"))
    return net * 100 / expected > D(setting(c, wh, "surplus_pct"))


def _ensure_hold_code(c, code, name):
    if not c.scalar(f"SELECT COUNT(*) FROM {S}.hold_code WHERE code = %(c)s", {"c": code}):
        insert(c, "hold_code", dict(code=code, name=name), returning=False)


def _surplus_lot(c, item_id, live):
    """Lot of a surplus (R4): the lot of live stock of the item on the location if it is not waiting for ERP
    confirmation; otherwise the count's own lot without a receipt — allocatable at once, FIFO date of the oldest live
    lot of the item (else today) and the best-before date of the one that expires first (P1: the more careful guess).
    Another receipt's lot would block the found goods and credit the receipt with pieces that did not arrive."""
    if live:
        p = {}
        ok = c.scalar(f"SELECT MAX(id) FROM {S}.lot WHERE id IN ({in_list('l', [r.lot_id for r in live], p)}) "
                      "AND (receipt_part_id IS NULL OR erp_confirmed_at IS NOT NULL)", p)
        if ok is not None:
            return ok
    r = c.one(f"SELECT MIN(lt.fifo_date) AS fifo, MIN(lt.best_before) AS bb FROM {S}.lot lt "
              f"JOIN {S}.stock st ON st.lot_id = lt.id WHERE lt.item_id = %(i)s AND st.qty > 0 "
              "AND (lt.receipt_part_id IS NULL OR lt.erp_confirmed_at IS NOT NULL)", {"i": item_id})
    return insert(c, "lot", dict(item_id=item_id, best_before=r.bb, **({"fifo_date": r.fifo} if r.fifo else {})))


def _apply(c, ctx, doc, cl, e, counted, rows, hold_surplus, seen):
    """Difference of one item on a location/tag: new stock = current + (counted − snapshot of the last entry).
    A shortage on allocated stock goes to a replan request (Z5, N2) — finishing does not lock orders.
    seen = (location, item) pairs this round counted: a check of an unfinished count closes only when nothing of the
    item on the place, loose or on a tag, was left out (Z101), nor a waiting difference where nothing is booked now."""
    delta = counted - e.expected_qty
    eff = effective(c, cl.location_id)
    held = deferred = Decimal(0)
    # review v19 K1: the expected count holds goods not on a receipt waiting in the queue of new goods (Z90) — they are
    # not booked stock. A shortage falls on them first (they shrink, none left = rejected): the booked stock and the
    # ERP lose only what is missing beyond them, and pairing later receives only what really lies there.
    waiting = locked(c, "new_goods", "status = 'waiting' AND location_id = %(l)s AND item_id = %(i)s",
                     {"l": cl.location_id, "i": e.item_id}) if cl.parent_id is None else []
    waiting_qty = sum((g.qty for g in waiting), Decimal(0))
    booked_expected = e.expected_qty - waiting_qty
    if delta < 0 and waiting_qty:
        short = min(-delta, waiting_qty)
        _shrink_waiting(c, ctx, doc, sorted(waiting, key=lambda g: -g.id), short)
        delta += short
        counted_booked = counted - waiting_qty + short
    else:
        counted_booked = counted - waiting_qty
    here = sorted((r for r in rows if r.location_id == cl.location_id and r.item_id == e.item_id),
                  key=lambda r: r.id, reverse=True)
    if delta > 0:
        live = [r for r in here if r.qty > 0]
        hold = None
        codes = {r.hold_code for r in live}
        if live and len(codes) == 1 and None not in codes:
            hold = codes.pop()                                         # N13: a surplus takes over the hold
        if hold is None and (eff.effective_kind == "quarantine" or hold_surplus):
            _ensure_hold_code(c, "COUNT", "Count surplus over the threshold")
            hold = "COUNT"
        lot_id = _surplus_lot(c, e.item_id, [r for r in live if r.hold_code == hold])
        to_id = add_stock(c, ctx, doc.warehouse_id, e.item_id, lot_id, delta, location_id=cl.location_id, hold=hold)
        move(c, ctx, "count", doc.warehouse_id, e.item_id, lot_id, delta, to_location_id=cl.location_id, to_hold=hold,
             count_id=doc.id, stock_to_id=to_id)
        held = delta if hold else Decimal(0)
    elif delta < 0:
        missing = -delta
        for r in here:
            fresh = c.one(f"SELECT qty, allocated_qty FROM {S}.stock WHERE id = %(id)s", {"id": r.id})
            take = min(fresh.qty - fresh.allocated_qty, missing)
            if take <= 0:
                continue
            take_stock(c, r.id, take)
            move(c, ctx, "count", doc.warehouse_id, e.item_id, r.lot_id, take, from_location_id=cl.location_id,
                 from_hold=r.hold_code, count_id=doc.id, stock_from_id=r.id)
            missing -= take
            if not missing:
                break
        if missing:
            add_replan(c, ctx, Replan(doc.warehouse_id, cl.location_id, e.item_id, None, "count_shortage",
                                      writeoff_qty=missing, count_id=doc.id))
            deferred = missing
    if delta != 0:
        insert(c, "stock_difference", dict(warehouse_id=doc.warehouse_id, count_location_id=cl.id,
                                           location_id=cl.location_id, item_id=e.item_id, expected_qty=booked_expected,
                                           counted_qty=counted_booked, delta=delta, edited=e.entries > 1,
                                           held_qty=held, deferred_qty=deferred, user_id=ctx.user_id))
        signal(c, ctx, doc.warehouse_id, eff.effective_id, e.item_id, "count_difference", note=str(delta),
               count_location_id=cl.id)
    for sc in locked_each(c, "stock_check", "location_id = %(l)s AND item_id = %(i)s AND status = 'open'",
                          {"l": eff.effective_id, "i": e.item_id}):
        if sc.reason == "incomplete_count" and any((x, e.item_id) not in seen for x in _to_count(c, sc)):
            continue
        update(c, "stock_check", sc.id, {"status": "closed", "closed_at": DBNOW, "count_location_id": cl.id,
                                         "result": "difference" if delta != 0 else "was_there"})
    # expected/counted: after closing the scanner says what was written (paper test 16.12.: after the check count
    # the worker did not know the difference)
    return {"location_id": cl.location_id, "item_id": e.item_id, "delta": delta, "held": held, "deferred": deferred,
            "expected": e.expected_qty, "counted": counted}


def _shrink_waiting(c, ctx, doc, rows, short):
    """K1: `short` pieces of waiting goods not on a receipt were not found by count doc — the newest rows shrink first;
    a row with nothing left is rejected with the reason. Recorded in the event log of new goods."""
    from .new_goods import _log
    for g in rows:
        if short <= 0:
            break
        x = min(g.qty, short)
        short -= x
        if x == g.qty:
            update(c, "new_goods", g.id, {"status": "rejected", "resolved_by": ctx.user_id, "resolved_at": DBNOW,
                                          "resolve_note": f"Count {doc.id}: not found on the place"})
        else:
            update(c, "new_goods", g.id, {"qty": g.qty - x})
        _log(c, ctx, {"new_goods_id": g.id, "action": "count_shortage", "count_id": doc.id, "qty": str(x),
                      "left": str(g.qty - x)})


def _verdict(e, check):
    """Z81: which count of an item holds — (count, uncertain). Without a check or when it matches the stock, the first
    count; a check equal to the first count confirms it; a check equal to the stock = the first was a mistake; else
    there are three different numbers."""
    if not check or e.qty_counted == e.expected_qty or e.check_qty == e.qty_counted:
        return e.qty_counted, False
    if e.check_qty == e.expected_qty:
        return e.expected_qty, False
    return None, True


def _items(c, pairs):
    """Items (and tags) of a round for the answer to the scanner — without quantities (blind)."""
    out = []
    for cl, e in pairs:
        sku = c.scalar(f"SELECT sku FROM {S}.item WHERE id = %(i)s", {"i": e.item_id})
        tag = location(c, cl.location_id).code if cl.parent_id is not None else None
        out.append({"item_id": e.item_id, "sku": sku, "tag_code": tag})
    return out


def finish_location(c, ctx, *, count_id, location_id, partial=False):
    """A location is counted: the differences of the entered items (also tags of the round) are written at once; a
    carried-away tag does not spoil completeness (E10). A recorded item or tag not entered = an incompletely counted
    location (Z4) and a new round.

    Z81 (setting count_check): first every item not entered is decided (not_found, or partial = skip for now,
    without a change of stock), then every mismatching count is counted once more blind (count_scan mode=check); until
    then, finishing is refused and returns the list. Three different numbers = an uncertain item: stock does not change
    and someone else recounts the item. partial: skipped items (no signal and no new round, except recount rounds)."""
    require_role(c, ctx, *COUNT_ROLES)
    doc = lock(c, "count_doc", count_id, Msg("Stock count"))
    if doc.status not in ("planned", "counting"):
        raise DomainError("bad_state", "Count {id} is {status}", id=count_id, status=doc.status)
    row = _parent_row(c, count_id, location_id)
    _other_counter(c, ctx, row)
    parent = _start(c, ctx, doc, row)
    doc = lock(c, "count_doc", count_id, Msg("Stock count"))
    children = locked_each(c, "count_location", "parent_id = %(p)s AND status = 'counting'", {"p": parent.id})
    rounds = [parent] + children
    p = {}
    locs = [cl.location_id for cl in rounds]
    rows = list(lock_stock(c, c.column(f"SELECT id FROM {S}.stock WHERE location_id IN ({in_list('l', locs, p)})",
                                       p)).values())
    # after the stock is locked: a late move that finished before marked its item to be counted again (late_moves)
    entries = {cl.id: c.all(f"SELECT * FROM {S}.count_entry WHERE count_location_id = %(c)s ORDER BY item_id",
                            {"c": cl.id}) for cl in rounds}

    valid = {cl.id: [e for e in entries[cl.id] if e.entries > 0 and not e.needs_recount] for cl in rounds}
    gone = set()
    for cl in children:
        if not valid[cl.id]:
            tag = location(c, cl.location_id)
            if tag.parent_id != parent.location_id and c.scalar(
                    f"SELECT COUNT(*) FROM {S}.tag_move WHERE tag_id = %(t)s AND from_parent_id = %(p)s",
                    {"t": tag.id, "p": parent.location_id}):
                gone.add(cl.id)
    live = [cl for cl in rounds if cl.id not in gone]
    missing = {cl.id: [e for e in entries[cl.id] if e not in valid[cl.id]] for cl in live}
    check = setting(c, doc.warehouse_id, "count_check") == "1"
    if check:
        todo = [(cl, e) for cl in live for e in missing[cl.id]]
        if todo and not partial:
            raise DomainError("count_open", "Items not counted: {n} — choose Not found or Skip for now for each",
                              n=len(todo), data={"items": _items(c, todo)})
        todo = [(cl, e) for cl in live for e in valid[cl.id] if e.qty_counted != e.expected_qty and e.check_qty is None]
        if todo:
            items = _items(c, todo)                   # paper test 16.12.: "Count does not match: 1" does not say which item
            raise DomainError("count_check", "The count does not match the stock: {items} — count once more",
                              items=", ".join(str(i.get("sku") or i.get("item_id")) for i in items),
                              data={"items": items})

    verdict = {e.id: _verdict(e, check) for cl in live for e in valid[cl.id]}
    net, expected = {}, {}
    for cl in live:
        for e in valid[cl.id]:
            counted, unsure = verdict[e.id]
            if not unsure:
                net[e.item_id] = net.get(e.item_id, 0) + (counted - e.expected_qty)
                expected[e.item_id] = expected.get(e.item_id, 0) + e.expected_qty
    hold_items = {i for i in net if _threshold_hit(c, doc.warehouse_id, expected[i], net[i])}   # Z21, E15

    seen = {(cl.location_id, e.item_id) for cl in live for e in valid[cl.id] if not verdict[e.id][1]}
    changes, uncertain, incomplete, again = [], [], False, False
    keep = doc.kind in ("recount", "short_pick")     # a skipped item of a recount round is not lost
    for cl in rounds:
        if cl.id in gone:
            set_status(c, ctx, "count_location", cl.id, "counting", "cancelled", "carried away by a regular move")
            continue
        unsure_here = False
        for e in valid[cl.id]:
            counted, unsure = verdict[e.id]
            if unsure:
                uncertain.append((cl, e))
                unsure_here = True
                continue
            ch = _apply(c, ctx, doc, cl, e, counted, rows, e.item_id in hold_items, seen)
            if ch["delta"]:
                changes.append(ch)
        for e in missing[cl.id]:
            if partial:
                update(c, "count_entry", e.id, {"outcome": "skipped"})
                continue
            eff = effective(c, cl.location_id).effective_id
            signal(c, ctx, doc.warehouse_id, eff, e.item_id, "incomplete_count", count_location_id=cl.id)
            _open_check(c, ctx, doc.warehouse_id, eff, e.item_id, cl.id)
        if missing[cl.id] and (keep or not partial):
            again = True
        status = "incomplete" if missing[cl.id] or unsure_here else "done"
        incomplete = incomplete or status == "incomplete"
        if cl.parent_id is not None:
            set_status(c, ctx, "count_location", cl.id, "counting", status, extra={"done_at": DBNOW})
    listed = {e.item_id for cl in live for e in entries[cl.id]}
    for sc in locked_each(c, "stock_check", "location_id = %(l)s AND status = 'open' AND reason = 'incomplete_count'",
                          {"l": parent.location_id}):      # its goods left the place and nothing waits: no round would list
        if sc.item_id not in listed and parent.item_id in (None, sc.item_id) and not _to_count(c, sc):      # them again
            update(c, "stock_check", sc.id, {"status": "closed", "closed_at": DBNOW, "count_location_id": parent.id,
                                             "result": "superseded"})
    status = "incomplete" if incomplete else "done"
    set_status(c, ctx, "count_location", parent.id, "counting", status,
               extra={"done_at": DBNOW, "counted_by": ctx.user_id})
    recount = None
    if again:                                         # Z4: an incompletely counted location gets a new round
        loc = location(c, parent.location_id)
        nd = insert(c, "count_doc", dict(warehouse_id=doc.warehouse_id, kind="recount", created_by=ctx.user_id))
        new_status(c, ctx, "count_doc", nd, "planned")
        recount = _new_count_location(c, ctx, nd, doc.warehouse_id, loc, scope=parent.scope, item_id=parent.item_id)
    for cl, e in uncertain:                           # Z81: recount of the item by someone else, both counts stay with the entry
        rc = ensure_recount(c, ctx, doc.warehouse_id, parent.location_id, e.item_id)
        update(c, "count_entry", e.id, {"outcome": "uncertain", "recount_location_id": rc})
    left = c.scalar(f"SELECT COUNT(*) FROM {S}.count_location WHERE count_id = %(c)s "
                    "AND status IN ('pending', 'counting')", {"c": doc.id})
    doc_status = doc.status
    if not left:
        set_status(c, ctx, "count_doc", doc.id, doc.status, "closed", extra={"closed_at": DBNOW})
        doc_status = "closed"
    return {"count_id": doc.id, "location_id": location_id, "status": status, "changes": changes,
            "recount_count_location_id": recount, "count_status": doc_status,
            "uncertain": _items(c, uncertain), "skipped": sum(len(m) for m in missing.values()) if partial else 0}


CLOSE_REASON = 255


def close_count(c, ctx, *, count_id, reason):
    """B3.5: the office stops a round — places not finished yet are cancelled (nothing entered on them changes the
    stock), the differences of the finished places stay. A round with a finished place is closed, otherwise cancelled."""
    require_role(c, ctx, "supervisor")
    reason = (reason or "").strip()[:CLOSE_REASON]
    if not reason:
        raise DomainError("reason_required", "Give the reason why the round ends")
    doc = lock(c, "count_doc", count_id, Msg("Stock count"))
    if doc.status not in ("planned", "counting"):
        raise DomainError("bad_state", "Count {id} is {status}", id=count_id, status=doc.status)
    rows = locked_each(c, "count_location", "count_id = %(c)s AND status IN ('pending', 'counting')", {"c": count_id})
    for r in sorted(rows, key=lambda r: (r.parent_id is None, r.id)):     # the tags of a place before the place
        set_status(c, ctx, "count_location", r.id, r.status, "cancelled", reason)
    done = c.scalar(f"SELECT COUNT(*) FROM {S}.count_location WHERE count_id = %(c)s AND parent_id IS NULL "
                    "AND status IN ('done', 'incomplete')", {"c": count_id})
    if done and doc.status == "counting":
        set_status(c, ctx, "count_doc", doc.id, doc.status, "closed", extra={"closed_at": DBNOW})
        status = "closed"
    else:
        set_status(c, ctx, "count_doc", doc.id, doc.status, "cancelled", reason)
        status = "cancelled"
    return {"count_id": doc.id, "count_status": status, "places_done": done,
            "places_cancelled": sum(1 for r in rows if r.parent_id is None)}


def count_checks(c, ctx, *, warehouse_id):
    """B3.5: one recount round for the open stock checks of a warehouse (Not found in picking, an unfinished count) —
    an item on a place no open round covers yet; the check closes when the item is counted there."""
    require_role(c, ctx, *COUNT_ROLES)
    lock(c, "warehouse", warehouse_id, Msg("Warehouse"))
    todo = c.all(f"""
SELECT DISTINCT k.location_id, k.item_id FROM {S}.stock_check k
 WHERE k.warehouse_id = %(w)s AND k.status = 'open'
   AND NOT EXISTS (SELECT 1 FROM {S}.count_location cl WHERE cl.location_id = k.location_id AND cl.parent_id IS NULL
                      AND cl.status IN ('pending', 'counting') AND (cl.scope = 'full' OR cl.item_id = k.item_id))
 ORDER BY k.location_id, k.item_id""", {"w": warehouse_id})
    todo = [t for t in todo if effective(c, t.location_id).effective_kind != "loan"]
    if not todo:
        raise DomainError("not_found", "No open check without a round")
    doc = insert(c, "count_doc", dict(warehouse_id=warehouse_id, kind="recount", created_by=ctx.user_id))
    new_status(c, ctx, "count_doc", doc, "planned")
    rows = [_new_count_location(c, ctx, doc, warehouse_id, location(c, t.location_id), scope="item", item_id=t.item_id)
            for t in todo]
    return {"count_id": doc, "count_location_ids": rows}
