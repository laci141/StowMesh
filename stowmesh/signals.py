"""Detecting errors (Z30): signals from usual work, a suspicion score with decay, the other side of an error,
a daily recount list. A signal never changes the stock; the score is not stored (B8), it is computed from immutable signals."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from .core import (NOW, S, DBNOW, SIGNAL_WEIGHT, DomainError, Msg, effective, insert, new_status, require_role, setting,
                   one, quantity, signal)
from .counting import COUNT_ROLES, _new_count_location, ensure_recount

COMMANDS = ("report_signal", "found_here", "recount_list")

SHORT_KINDS = ("pick_short", "not_found", "low_qty_mismatch", "other_location_pick", "incomplete_count",
               "later_repeated")
SURPLUS_KINDS = ("found_here", "empty_denied")
_SHORT_SQL = ", ".join(f"'{k}'" for k in SHORT_KINDS + ("count_difference",))
SIDE_WINDOW = timedelta(minutes=30)
SIDE_NEIGHBORS = 2


def _counted_place(c, location_id):
    """M4: a signal belongs to a place that can be recounted — not a loan location (the check there is the loan overview)."""
    loc = effective(c, location_id)
    if loc.effective_kind == "loan":
        raise DomainError("bad_location", "Signals are not reported on a loan location — check the loans")
    return loc


def report_signal(c, ctx, *, location_id, kind, item_id=None, note=None):
    if kind not in SIGNAL_WEIGHT:
        raise DomainError("bad_kind", "Unknown signal kind {kind}", kind=kind)
    loc = _counted_place(c, location_id)
    signal(c, ctx, loc.warehouse_id, loc.effective_id, item_id, kind, note=note)
    return {"location_id": loc.effective_id, "kind": kind}


def found_here(c, ctx, *, location_id, item_id, qty=None):
    """"Found here" — goods on a location where the system does not record them: a signal and a recount of one item."""
    loc = _counted_place(c, location_id)
    signal(c, ctx, loc.warehouse_id, loc.effective_id, item_id, "found_here",
           note=None if qty is None else f"videl {format(quantity(qty, zero=True).normalize(), 'f')}")
    return {"count_location_id": ensure_recount(c, ctx, loc.warehouse_id, loc.effective_id, item_id)}


def _now_utc(c):
    v = c.scalar(f"SELECT {NOW[c.dialect]}")
    return v if v.tzinfo else v.replace(tzinfo=timezone.utc)


def _is_surplus(s):
    return s.kind in SURPLUS_KINDS or (s.kind == "count_difference" and not (s.note or "").startswith("-"))


def _is_short(s):
    return not _is_surplus(s) and (s.kind in SHORT_KINDS or s.kind == "count_difference")


def scores(c, warehouse_id, as_of=None, location_id=None):
    """Suspicion score (location, item) = Σ weight × 2^(−age / half-life) + the other side of the error (Z30):
    a shortage on (L, A) adds half the weight (a) to neighbouring locations in the same zone (±2 by walk_seq) for item A
    — wrong putaway, (b) to items the same person took from L and around ±30 min — an item mix-up,
    (c) to the other locations where the system records A (the goods lie elsewhere). A surplus on (L, A) — "Found here", "Not
    empty", a positive difference — adds half the weight to the other locations where the system records A (probably missing there).
    A count difference (count_difference) adds nothing to the location itself — it was just corrected (backtest 06);
    its other side applies as with a shortage/surplus.

    The number of SQL statements is constant (it does not depend on the number of signals). With location_id only the score of one location
    is computed (continuous counting during picking) and all queries are narrowed to it; the result equals a slice of
    the warehouse-wide score."""
    half = float(setting(c, warehouse_id, "signal_half_life_days"))
    now = as_of or _now_utc(c)
    p = {"w": warehouse_id, "since": now - timedelta(days=half * 6), "now": now, "l": location_id}
    win = {"postgresql": ("s.occurred_at - interval '30 minutes'", "s.occurred_at + interval '30 minutes'"),
           "mariadb": ("s.occurred_at - INTERVAL 30 MINUTE", "s.occurred_at + INTERVAL 30 MINUTE")}.get(
        c.dialect, ("DATEADD(minute, -30, s.occurred_at)", "DATEADD(minute, 30, s.occurred_at)"))
    # upper bound only with as_of: the clock of SQL Server on Linux need not be monotonic between sessions, so
    # "now" read after writing a signal may be a bit earlier than its occurred_at
    in_window = "s.warehouse_id = %(w)s AND s.occurred_at >= %(since)s" + (
        " AND s.occurred_at <= %(now)s" if as_of is not None else "")
    only_l = location_id is not None
    if only_l:
        here = one(c, f"SELECT zone_id, walk_seq FROM {S}.location WHERE id = %(l)s AND warehouse_id = %(w)s", p,
                   Msg("Location"))                                           # U17: a non-existing one = 404, not 500
        p.update(z=here.zone_id, ws=here.walk_seq)
        # signals that can contribute to location L: on it, at neighbours, a surplus of an item L holds,
        # a shortage for which the same person took from L in the window
        sig_filter = (
            " AND (s.location_id = %(l)s"
            + (" OR (le.zone_id = %(z)s AND le.walk_seq BETWEEN %(ws)s - 2 AND %(ws)s + 2)" if here.walk_seq is not None
               else "")
            + f" OR s.item_id IN (SELECT st.item_id FROM {S}.stock st JOIN {S}.location_effective lx "
              "ON lx.id = st.location_id WHERE lx.effective_id = %(l)s AND st.qty > 0)"
            + f" OR EXISTS (SELECT 1 FROM {S}.stock_movement m JOIN {S}.location_effective lm "
              "ON lm.id = m.from_location_id WHERE m.kind = 'pick' AND m.user_id = s.user_id "
              f"AND lm.effective_id = %(l)s AND m.occurred_at BETWEEN {win[0]} AND {win[1]}))")
    else:
        sig_filter = ""
    sig = c.all(f"SELECT s.id, s.location_id, s.item_id, s.kind, s.weight, s.user_id, s.occurred_at, s.note, "
                "le.zone_id, le.walk_seq "
                f"FROM {S}.stock_signal s JOIN {S}.location_effective le ON le.id = s.location_id "
                f"WHERE {in_window} AND s.item_id IS NOT NULL{sig_filter}", p)
    locs = c.all(f"SELECT id, zone_id, walk_seq FROM {S}.location WHERE warehouse_id = %(w)s AND kind <> 'tag' "
                 "AND walk_seq IS NOT NULL" + (" AND id = %(l)s" if only_l else ""), p)
    by_zone = {}
    for r in locs:
        by_zone.setdefault(r.zone_id, []).append(r)
    # item mix-up: all pairs (shortage signal, what the same person took ±30 min) in one query
    mixups = {}
    for m in c.all(f"SELECT DISTINCT s.id AS sid, m.item_id, lm.effective_id FROM {S}.stock_signal s "
                   f"JOIN {S}.stock_movement m ON m.kind = 'pick' AND m.user_id = s.user_id "
                   f"AND m.occurred_at BETWEEN {win[0]} AND {win[1]} AND m.item_id <> s.item_id "
                   f"JOIN {S}.location_effective lm ON lm.id = m.from_location_id "
                   f"WHERE {in_window} AND s.item_id IS NOT NULL AND s.user_id IS NOT NULL AND s.kind IN ({_SHORT_SQL})"
                   + (" AND lm.effective_id = %(l)s" if only_l else ""), p):
        mixups.setdefault(m.sid, []).append(m)
    # surplus and shortage: everywhere the system records the items with a signal
    holders = {}
    for r in c.all(f"SELECT DISTINCT st.item_id, le.effective_id FROM {S}.stock st "
                   f"JOIN {S}.location_effective le ON le.id = st.location_id "
                   "WHERE st.qty > 0 AND le.effective_kind IN ('storage', 'pick') "
                   f"AND st.item_id IN (SELECT s.item_id FROM {S}.stock_signal s WHERE {in_window} "
                   "AND s.item_id IS NOT NULL)"
                   + (" AND le.effective_id = %(l)s" if only_l else ""), p):
        holders.setdefault(r.item_id, []).append(r.effective_id)
    out = {}

    def add(key, w):
        out[key] = out.get(key, 0.0) + w

    for s in sig:
        at = s.occurred_at if s.occurred_at.tzinfo else s.occurred_at.replace(tzinfo=timezone.utc)
        w = float(s.weight) * 2 ** (-max(0.0, (now - at).total_seconds()) / 86400 / half)
        if s.kind != "count_difference":
            # a count difference just corrected the location — it is now the least suspicious itself (06: after a manual change
            # in the backtest a count had a difference in 2.5 % of cases against the average of 12 %); the suspicion goes only to the other side
            add((s.location_id, s.item_id), w)
        if _is_surplus(s):
            # surplus on L: the goods are missing where the system records them (06: 54 % of found goods had a shortage elsewhere)
            for loc in holders.get(s.item_id, ()):
                if loc != s.location_id:
                    add((loc, s.item_id), w / 2)
            continue
        if not _is_short(s):
            continue
        if s.walk_seq is not None:
            for n in by_zone.get(s.zone_id, []):
                if n.id != s.location_id and abs(n.walk_seq - s.walk_seq) <= SIDE_NEIGHBORS:
                    add((n.id, s.item_id), w / 2)
        for m in mixups.get(s.id, ()):
            add((m.effective_id, m.item_id), w / 2)
        # shortage on L: the item may lie on another of its locations (06: a difference in 16 % against the average of 12 % — weak)
        for loc in holders.get(s.item_id, ()):
            if loc != s.location_id:
                add((loc, s.item_id), w / 2)
    if only_l:
        return {k: v for k, v in out.items() if k[0] == location_id}
    return out


def suspicion_at(c, warehouse_id, location_id):
    """The item with the highest score above the threshold on a location (continuous counting during picking); None if nothing.
    A constant number of SQL statements — it runs inside the picking transaction."""
    min_score = float(setting(c, warehouse_id, "recount_min_score"))
    best = [(v, k[1]) for k, v in scores(c, warehouse_id, location_id=location_id).items() if v >= min_score]
    return max(best)[1] if best else None


def recount_list(c, ctx, *, warehouse_id, limit=None):
    """The daily recount list: the highest score above the threshold (one item), the rest of the capacity a cycle count
    by coverage (the longest uncounted locations whole). Locations with an open round are skipped."""
    require_role(c, ctx, *COUNT_ROLES)
    cap = int(limit if limit is not None else setting(c, warehouse_id, "recount_daily"))
    min_score = float(setting(c, warehouse_id, "recount_min_score"))
    busy = set(c.column(f"SELECT location_id FROM {S}.count_location WHERE status IN ('pending', 'counting') "
                        "AND warehouse_id = %(w)s", {"w": warehouse_id}))
    ranked = sorted(((v, k) for k, v in scores(c, warehouse_id).items() if v >= min_score), reverse=True)
    doc = insert(c, "count_doc", dict(warehouse_id=warehouse_id, kind="recount", created_by=ctx.user_id))
    new_status(c, ctx, "count_doc", doc, "planned")
    picked = []
    for v, (loc_id, item_id) in ranked:
        if len(picked) >= cap:
            break
        if loc_id in busy:
            continue
        loc = c.one(f"SELECT * FROM {S}.location WHERE id = %(id)s", {"id": loc_id})
        if effective(c, loc_id).effective_kind == "loan":     # M4: not counted
            continue
        _new_count_location(c, ctx, doc, warehouse_id, loc, scope="item", item_id=item_id)
        busy.add(loc_id)
        picked.append({"location_id": loc_id, "item_id": item_id, "score": round(v, 3), "scope": "item"})
    if len(picked) < cap:
        for r in c.all(f"SELECT location_id, last_counted_at FROM {S}.location_last_count l "
                       f"JOIN {S}.location x ON x.id = l.location_id "
                       "WHERE x.warehouse_id = %(w)s AND x.kind IN ('storage', 'pick') AND x.is_active = %(t)s "
                       f"AND EXISTS (SELECT 1 FROM {S}.stock s WHERE s.location_id = x.id AND s.qty > 0) "
                       "ORDER BY CASE WHEN last_counted_at IS NULL THEN 0 ELSE 1 END, last_counted_at, location_id",
                       {"w": warehouse_id, "t": True}):
            if len(picked) >= cap:
                break
            if r.location_id in busy:
                continue
            loc = c.one(f"SELECT * FROM {S}.location WHERE id = %(id)s", {"id": r.location_id})
            _new_count_location(c, ctx, doc, warehouse_id, loc)
            busy.add(r.location_id)
            picked.append({"location_id": r.location_id, "item_id": None, "score": None, "scope": "full"})
    return {"count_id": doc, "items": picked}
