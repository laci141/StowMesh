"""Z80: warehouse administration from the app — creating locations (role locations or admin) and users with roles (admin).

A location code must not be an adopted label, an item barcode or have the form of a tag TG… — a scan would be ambiguous.
The zone is given by its code; if the warehouse does not have it, it is created (name = code). The warehouse need not be
given when it is the only one in the system. Several locations at once (create_locations) from a list of codes or a
rack layout — all or nothing.
"""
import json
import re
from collections import Counter
from decimal import Decimal, InvalidOperation

from .core import NOW, S, DomainError, Msg, insert, in_list, lock, normalize_code, one, require_role, setting, update

COMMANDS = ("create_location", "create_locations", "update_location", "save_user", "set_pick_area")

KINDS = ("storage", "pick", "receiving", "shipping", "quarantine")   # cart (cart type), loans and tags otherwise
MAX_BULK = 1000
_LOC_CODE = re.compile(r"[A-Z0-9-]{1,20}")                         # location_ck1
_ZONE_CODE = re.compile(r"[A-Z0-9_-]{1,10}")
_TAG_FORM = re.compile(r"TG[0-9]{10}")                             # location_ck4
_RACK = re.compile(r"[A-Z0-9]{1,6}")
_LAYOUT = re.compile(r"\{(rack|section|shelf)(?::(0?[1-9]?)d)?\}")

# roles the administrator gives in the app; integration (ERP adapter) only from the command line with a service token
ASSIGNABLE = ("picker", "receiver", "counter", "packer", "supervisor", "office", "lender", "locations", "admin")
_LOGIN = re.compile(r"[A-Za-z0-9._-]{2,64}")


def _warehouse(c, warehouse_id):
    if warehouse_id is not None:
        return one(c, f"SELECT id FROM {S}.warehouse WHERE id = %(w)s", {"w": warehouse_id},
                   Msg("Warehouse {id}", id=warehouse_id)).id
    ids = c.column(f"SELECT id FROM {S}.warehouse ORDER BY id")
    if len(ids) != 1:
        raise DomainError("warehouse_required", "There are several warehouses in the system — choose the warehouse")
    return ids[0]


def _zone_code(zone_code):
    z = normalize_code(zone_code)
    if not _ZONE_CODE.fullmatch(z):
        raise DomainError("bad_code", "A zone code has 1–10 characters A–Z, 0–9, _ and hyphen")
    return z


def _kind(kind):
    if kind not in KINDS:
        raise DomainError("invalid_value", "Location kind: {kinds}", kinds=", ".join(KINDS))


def _zone(c, wh, zone_code):
    zone = c.scalar(f"SELECT id FROM {S}.zone WHERE warehouse_id = %(w)s AND code = %(z)s", {"w": wh, "z": zone_code})
    if zone is not None:
        return zone, False
    return insert(c, "zone", dict(warehouse_id=wh, code=zone_code, name=zone_code)), True


def _conflicts(c, wh, codes):
    """Codes a location must not have: {code: (error, message)} — the form, an existing location or tag, an adopted
    label (Z72), an item barcode."""
    bad = {}
    for code in codes:
        if not _LOC_CODE.fullmatch(code):
            bad[code] = ("bad_code", Msg("Location code {code} must have 1–20 characters A–Z, 0–9 and hyphen",
                                         code=repr(code)))
        elif _TAG_FORM.fullmatch(code):
            bad[code] = ("bad_code", Msg("{code} has the form of a tag TG… — a location cannot have such a code",
                                         code=code))
    rest = [x for x in codes if x not in bad]
    for i in range(0, len(rest), 1000):               # at most 2 100 parameters in SQL Server
        p = {"w": wh}
        keys = in_list("k", rest[i:i + 1000], p)
        for x in c.column(f"SELECT code FROM {S}.location WHERE code IN ({keys}) "
                          "AND (warehouse_id = %(w)s OR kind = 'tag')", p):
            bad.setdefault(x, ("duplicate", Msg("Location {code} already exists", code=x)))
        for x in c.column(f"SELECT code FROM {S}.tag_import WHERE code IN ({keys})", p):
            bad.setdefault(x, ("code_taken", Msg("{code} is an adopted label — a scan would be ambiguous", code=x)))
        for x in c.column(f"SELECT barcode FROM {S}.item_barcode WHERE barcode IN ({keys})", p):
            bad.setdefault(x, ("code_taken", Msg("{code} is an item barcode — a scan would be ambiguous", code=x)))
    return bad


def create_location(c, ctx, *, code, zone_code, warehouse_id=None, kind="storage"):
    """A new location (rack, shelf, receiving place …). Returns location_id, code, zone and whether the zone was created."""
    require_role(c, ctx, "locations", "admin")
    wh = _warehouse(c, warehouse_id)
    code, zone_code = normalize_code(code), _zone_code(zone_code)
    _kind(kind)
    lock(c, "warehouse", wh, Msg("Warehouse"))         # two creations of the same code or zone at once
    bad = _conflicts(c, wh, [code])
    if bad:
        raise DomainError(*bad[code])
    zone, new_zone = _zone(c, wh, zone_code)
    lid = insert(c, "location", dict(warehouse_id=wh, zone_id=zone, code=code, kind=kind))
    return {"location_id": lid, "warehouse_id": wh, "code": code, "kind": kind, "zone_code": zone_code,
            "zone_created": new_zone}


WALK_MAX = 10**9
PLACE_SETTINGS = ("receipt_location", "route_start", "route_end")   # settings naming a place by its code


CAPACITY = (("max_qty", Decimal("1000000000"), Msg("Capacity: quantity")),
            ("max_volume_l", Decimal("9999999.999"), Msg("Capacity: volume (l)")),
            ("max_weight_kg", Decimal("9999999.999"), Msg("Capacity: weight (kg)")))


def _capacity(vals):
    """B1 variant 4: what a place takes — the sum of the quantities, litres, kg; None = no limit."""
    out = {}
    for col, top, what in CAPACITY:
        v = vals.get(col)
        if v is not None and str(v).strip() != "":
            try:
                v = Decimal(str(v).strip().replace(",", "."))
            except InvalidOperation:
                v = None
            if v is None or not v.is_finite() or not 0 < v <= top:
                raise DomainError("invalid_value", "{what}: a number above 0, at most {top}", what=what, top=top)
            v = v.quantize(Decimal("0.001"))
        else:
            v = None
        out[col] = v
    return out


def update_location(c, ctx, *, location_id, code=None, zone_code=None, walk_seq=None, clear_walk_seq=False,
                    is_active=None, set_capacity=False, max_qty=None, max_volume_l=None, max_weight_kg=None):
    """B3.6: change a place — a new code (the same checks as a new place; the label has to be printed again), another
    zone (= building, created when the warehouse does not have it), its order on the walk (clear_walk_seq = none),
    retired or active again. A place with stock, tags or an open count round cannot be retired. None = unchanged.
    set_capacity (B1 variant 4): max_qty, max_volume_l and max_weight_kg are written as given, None = no limit."""
    require_role(c, ctx, "locations", "supervisor", "admin")
    loc = lock(c, "location", location_id, Msg("Location {id}", id=location_id))
    if loc.kind == "tag":
        raise DomainError("bad_location", "A tag is not a place — it moves with the goods")
    lock(c, "warehouse", loc.warehouse_id, Msg("Warehouse"))
    vals, out = {}, {"location_id": loc.id, "warehouse_id": loc.warehouse_id}
    named = [n for n in PLACE_SETTINGS if setting(c, loc.warehouse_id, n) == loc.code]
    if code is not None and normalize_code(code) != loc.code:
        code = normalize_code(code)
        bad = _conflicts(c, loc.warehouse_id, [code])
        if bad:
            raise DomainError(*bad[code])
        vals["code"] = out["code"] = code
    if zone_code is not None:
        zone, out["zone_created"] = _zone(c, loc.warehouse_id, _zone_code(zone_code))
        if zone != loc.zone_id:
            vals["zone_id"], out["zone_code"] = zone, _zone_code(zone_code)
    if clear_walk_seq or walk_seq is not None:
        if walk_seq is not None and (clear_walk_seq or not 0 <= walk_seq <= WALK_MAX):
            raise DomainError("invalid_value", "The order on the walk: a whole number 0–{n}", n=WALK_MAX)
        vals["walk_seq"] = out["walk_seq"] = walk_seq
    if is_active is not None and bool(is_active) != bool(loc.is_active):
        if not is_active:
            p = {"l": loc.id}
            if c.scalar(f"SELECT COUNT(*) FROM {S}.stock s WHERE s.qty > 0 AND (s.location_id = %(l)s OR s.location_id "
                        f"IN (SELECT t.id FROM {S}.location t WHERE t.parent_id = %(l)s))", p):
                raise DomainError("bad_state", "Location {code} has stock — move it away first", code=loc.code)
            if c.scalar(f"SELECT COUNT(*) FROM {S}.count_location WHERE location_id = %(l)s "
                        "AND status IN ('pending', 'counting')", p):
                raise DomainError("location_busy", "Location {code} is in an open count round", code=loc.code)
            if named:
                raise DomainError("bad_state", "Location {code} is the {name} of the warehouse (Settings) — choose another "
                                  "place there first", code=loc.code, name=named[0])
        vals["is_active"] = out["is_active"] = bool(is_active)
    if set_capacity:
        cap = _capacity({"max_qty": max_qty, "max_volume_l": max_volume_l, "max_weight_kg": max_weight_kg})
        if loc.kind not in ("storage", "pick") and any(v is not None for v in cap.values()):
            raise DomainError("bad_location", "Only a shelf place has a capacity")
        for k, v in cap.items():
            if v != getattr(loc, k):
                vals[k] = out[k] = v
    if vals:
        update(c, "location", loc.id, vals)
    if "code" in vals and named:     # the settings name a place by its code: they follow it, with their history
        from .waves import set_setting
        for n in named:
            set_setting(c, ctx, warehouse_id=loc.warehouse_id, name=n, value=vals["code"])
        out["settings"] = named
    return out | {"changed": sorted(vals)}


def set_pick_area(c, ctx, *, zone_code, pick_area=None, warehouse_id=None):
    """V-D1: a zone belongs to a picking area (e.g. "B" = building B); empty = the main area. Orders with places in
    several areas are then picked in parts at the same time (docs/decisions.md, V-D1)."""
    require_role(c, ctx, "supervisor", "admin")
    wh = _warehouse(c, warehouse_id)
    zone = c.scalar(f"SELECT id FROM {S}.zone WHERE warehouse_id = %(w)s AND code = %(z)s",
                    {"w": wh, "z": _zone_code(zone_code)})
    if zone is None:
        raise DomainError("not_found", "Zone {code} does not exist", code=zone_code)
    area = (pick_area or "").strip() or None
    if area is not None and len(area) > 40:
        raise DomainError("invalid_value", "A picking area has at most 40 characters")
    update(c, "zone", zone, {"pick_area": area})
    return {"zone_id": zone, "pick_area": area}


def _int(t, key, lo, hi, default):
    v = t.get(key, default)
    if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
        raise DomainError("invalid_value", "template.{key}: a whole number {lo}–{hi}", key=key, lo=lo, hi=hi)
    return v


def layout_codes(t):
    """Shelf codes from a rack layout: racks × sections × shelves by a pattern with {rack}, {section}, {shelf}
    (number format like {section:02d}). Sections and shelves are numbered from 1; sections = 0 = a rack without sections."""
    if not isinstance(t, dict):
        raise DomainError("invalid_value", "template must be an object")
    unknown = sorted(set(t) - {"racks", "sections", "shelves", "pattern"})
    if unknown:
        raise DomainError("invalid_value", "Unknown layout parameter: {names}", names=", ".join(map(str, unknown)))
    racks = t.get("racks")
    if not isinstance(racks, list) or not 1 <= len(racks) <= 100:
        raise DomainError("invalid_value", "template.racks: a list of 1–100 rack labels")
    racks = [normalize_code(r) for r in racks]
    wrong = [r for r in racks if not _RACK.fullmatch(r)]
    if wrong:
        raise DomainError("bad_code", "A rack label has 1–6 characters A–Z and 0–9: {labels}",
                          labels=", ".join(wrong[:10]))
    sections = _int(t, "sections", 0, 99, 0)
    shelves = _int(t, "shelves", 1, 99, 1)
    pattern = t.get("pattern") or ("{rack}-{section:02d}-{shelf}" if sections else "{rack}-{shelf}")
    if not isinstance(pattern, str) or len(pattern) > 60:
        raise DomainError("invalid_value", "template.pattern: text up to 60 characters")
    leftover = _LAYOUT.sub("", pattern)
    if "{" in leftover or "}" in leftover:
        raise DomainError("invalid_value", "template.pattern: only {rack}, {section}, {shelf} are allowed "
                                           "(e.g. {section:02d})")
    if "{rack" not in pattern:
        raise DomainError("invalid_value", "template.pattern must contain {rack}")
    if sections and "{section" not in pattern or not sections and "{section" in pattern:
        raise DomainError("invalid_value", "template.pattern: {section} exactly when sections > 0")
    if len(racks) * max(sections, 1) * shelves > MAX_BULK:
        raise DomainError("invalid_value", "The layout would give more than {n} locations at once", n=MAX_BULK)

    def fmt(**vals):
        def sub(m):
            v = vals[m.group(1)]
            return format(v, (m.group(2) or "") + "d") if m.group(2) is not None else str(v)
        return normalize_code(_LAYOUT.sub(sub, pattern))
    return [fmt(rack=r, section=s, shelf=p)
            for r in racks for s in (range(1, sections + 1) if sections else (0,)) for p in range(1, shelves + 1)]


def create_locations(c, ctx, *, zone_code, codes=None, template=None, warehouse_id=None, kind="storage",
                     preview=False):
    """Several locations at once: a list of codes (codes) or a rack layout (template = {"racks": ["A", "B"],
    "sections": 12, "shelves": 4, "pattern": "{rack}-{section:02d}-{shelf}"}; without sections the pattern "{rack}-{shelf}").
    All or nothing: if a scan could not tell some code apart, no location is created and data.conflicts lists the
    collisions. preview = only returns the codes and collisions, creates nothing."""
    require_role(c, ctx, "locations", "admin")
    wh = _warehouse(c, warehouse_id)
    zone_code = _zone_code(zone_code)
    _kind(kind)
    if (codes is None) == (template is None):
        raise DomainError("invalid_value", "Give either a list of codes (codes) or a rack layout (template)")
    codes = [normalize_code(x) for x in codes] if codes is not None else layout_codes(template)
    if not 1 <= len(codes) <= MAX_BULK:
        raise DomainError("invalid_value", "1–{n} locations at once", n=MAX_BULK)
    twice = sorted(x for x, n in Counter(codes).items() if n > 1)
    if twice:
        raise DomainError("invalid_value", "A code repeats: {codes} — add {{section}} or {{shelf}} to the pattern",
                          codes=", ".join(twice[:10]))
    lock(c, "warehouse", wh, Msg("Warehouse"))
    bad = _conflicts(c, wh, codes)
    conflicts = [{"code": x, "error": bad[x][0], "message": bad[x][1]} for x in codes if x in bad]
    out = {"warehouse_id": wh, "zone_code": zone_code, "kind": kind, "codes": codes, "conflicts": conflicts[:50],
           "conflicts_total": len(conflicts)}
    if preview:
        return out | {"created": 0}
    if conflicts:
        first = conflicts[0]
        raise DomainError(first["error"], "{n} of {total} codes cannot be created, e.g. {first} — no location was created",
                          n=len(conflicts), total=len(codes), first=first["message"],
                          data={"conflicts": conflicts[:50], "conflicts_total": len(conflicts)})
    zone, new_zone = _zone(c, wh, zone_code)
    for x in codes:
        insert(c, "location", dict(warehouse_id=wh, zone_id=zone, code=x, kind=kind), returning=False)
    return out | {"created": len(codes), "zone_created": new_zone}


def save_user(c, ctx, *, login, name, roles, is_active=True, warehouse_ids=None):
    """Creates or changes a user by login: name, roles (the whole list replaces the current one) and whether they may
    work. An inactive user cannot log in and their open sessions end. An administrator must not take away their own
    admin role or deactivate themselves (nobody could set rights then); service accounts (role integration) are not changed here.
    warehouse_ids (B3.4): the warehouses the person works in — the whole list replaces the current one, an empty list =
    every warehouse, not given = unchanged. An administrator limited to some warehouses changes only the people who work
    only there (check_manages), never gives every warehouse, and a new person of theirs works where they do."""
    require_role(c, ctx, "admin")
    login = str(login).strip()
    mine = user_warehouses(c, ctx.user_id)
    if mine:
        uid = c.scalar(f"SELECT id FROM {S}.app_user WHERE login = %(l)s", {"l": login})
        if uid is not None:
            check_manages(c, ctx.user_id, uid)
        elif warehouse_ids is None:
            warehouse_ids = mine
        if warehouse_ids is not None and not warehouse_ids:
            raise DomainError("warehouse_required", "Choose at least one warehouse — you do not manage every warehouse")
        if set(warehouse_ids or ()) - set(mine):
            raise DomainError("forbidden", "You do not work in this warehouse")
    return put_user(c, login=login, name=name, roles=roles, is_active=is_active, acting_user_id=ctx.user_id,
                    warehouse_ids=warehouse_ids)


def user_warehouses(c, user_id):
    """The warehouses of a person (B3.4); [] = every warehouse."""
    return c.column(f"SELECT warehouse_id FROM {S}.user_warehouse WHERE user_id = %(u)s ORDER BY warehouse_id",
                    {"u": user_id})


def manages(mine, theirs):
    """May an administrator of the warehouses `mine` change a person of the warehouses `theirs` ([] = every one)?"""
    return not mine or (bool(theirs) and set(theirs) <= set(mine))


def check_manages(c, admin_id, user_id):
    """Name, roles, PIN and card of a person belong to the administrator of all their warehouses: with a new PIN a
    limited administrator could sign in as somebody who works elsewhere."""
    if not manages(user_warehouses(c, admin_id), user_warehouses(c, user_id)):
        raise DomainError("forbidden", "This person also works in a warehouse you do not manage")


def _set_warehouses(c, uid, warehouse_ids, acting_user_id=None, created=False):
    """The change is kept in event_log: steps the person scanned before it may still wait on a scanner (own_places)."""
    want = sorted(set(warehouse_ids))
    p = {}
    known = set(c.column(f"SELECT id FROM {S}.warehouse WHERE id IN ({in_list('w', want, p)})", p)) if want else set()
    bad = [w for w in want if w not in known]
    if bad:
        raise DomainError("not_found", "Warehouse {id} does not exist", id=", ".join(map(str, bad)))
    have = set(c.column(f"SELECT warehouse_id FROM {S}.user_warehouse WHERE user_id = %(u)s", {"u": uid}))
    gone = sorted(have - set(want))
    if gone:
        p = {"u": uid}
        c.execute(f"DELETE FROM {S}.user_warehouse WHERE user_id = %(u)s AND warehouse_id IN ({in_list('w', gone, p)})", p)
    for w in sorted(set(want) - have):
        insert(c, "user_warehouse", dict(user_id=uid, warehouse_id=w), returning=False)
    if have != set(want) and not created:
        insert(c, "event_log", dict(event_type="user_warehouses", user_id=uid,
                                    payload=json.dumps({"from": sorted(have), "to": want, "by": acting_user_id})), returning=False)
    return want


def put_user(c, *, login, name, roles, is_active=True, acting_user_id=None, warehouse_ids=None):
    """save_user without checking the caller's role: the server command line (the first administrator of a new installation)."""
    login, name = str(login).strip(), str(name).strip()
    if not _LOGIN.fullmatch(login):
        raise DomainError("invalid_value", "A login has 2–64 characters A–Z, a–z, 0–9, dot, underscore and hyphen")
    if not 1 <= len(name) <= 200:
        raise DomainError("invalid_value", "A name has 1–200 characters")
    want = sorted(set(roles or ()))
    bad = [r for r in want if r not in ASSIGNABLE]
    if bad:
        raise DomainError("invalid_value", "Unknown role {roles} (allowed: {allowed})", roles=", ".join(map(str, bad)),
                          allowed=", ".join(ASSIGNABLE))
    row = c.one(f"SELECT id FROM {S}.app_user WHERE login = %(l)s", {"l": login})
    if row is None:
        uid = insert(c, "app_user", dict(login=login, display_name=name, is_active=bool(is_active)))
        created = True
    else:
        uid, created = row.id, False
        lock(c, "app_user", uid, Msg("User"))
        p = {"u": uid}
        if c.scalar(f"SELECT COUNT(*) FROM {S}.user_role WHERE user_id = %(u)s AND role = 'integration'", p):
            raise DomainError("service_account", "{login} is a service account — it is changed only from the command line",
                              login=login)
        if uid == acting_user_id and ("admin" not in want or not is_active):
            raise DomainError("own_admin", "You cannot take away your own admin role or deactivate yourself")
        update(c, "app_user", uid, {"display_name": name, "is_active": bool(is_active)})
    have = set(c.column(f"SELECT role FROM {S}.user_role WHERE user_id = %(u)s", {"u": uid}))
    gone = sorted(have - set(want))
    if gone:
        p = {"u": uid}
        c.execute(f"DELETE FROM {S}.user_role WHERE user_id = %(u)s AND role IN ({in_list('r', gone, p)})", p)
    for r in sorted(set(want) - have):
        insert(c, "user_role", dict(user_id=uid, role=r), returning=False)
    whs = _set_warehouses(c, uid, warehouse_ids, acting_user_id, created) if warehouse_ids is not None else user_warehouses(c, uid)
    if not is_active:
        _end_sessions(c, uid)
    return {"user_id": uid, "login": login, "created": created, "roles": want, "is_active": bool(is_active),
            "warehouse_ids": whs}


def _end_sessions(c, uid):
    now, p = NOW[c.dialect], {"u": uid}
    mine = f"SELECT id FROM {S}.work_session WHERE user_id = %(u)s AND ended_at IS NULL"
    c.execute(f"UPDATE {S}.api_token SET revoked_at = {now} WHERE revoked_at IS NULL AND session_id IN ({mine})", p)
    c.execute(f"UPDATE {S}.work_session SET ended_at = {now} WHERE id IN ({mine})", p)
