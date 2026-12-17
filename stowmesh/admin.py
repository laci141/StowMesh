"""Z80: správa skladu z aplikácie — založenie lokácií (rola locations alebo admin) a používatelia s rolami (admin).

Kód lokácie nesmie byť prevzatý štítok, čiarový kód artikla ani mať tvar nálepky TG… — sken by nebol jednoznačný.
Zóna sa zadá kódom; ak v sklade nie je, založí sa (názov = kód). Sklad netreba zadať, ak je v systéme jediný.
Viac lokácií naraz (create_locations) zo zoznamu kódov alebo z rozloženia regálov — všetko alebo nič.
"""
import re
from collections import Counter

from .core import NOW, S, DomainError, insert, in_list, lock, normalize_code, one, require_role, update

COMMANDS = ("create_location", "create_locations", "save_user", "set_pick_area")

KINDS = ("storage", "pick", "receiving", "shipping", "quarantine")   # vozík (typ vozíka), výpožičky a nálepky inak
MAX_BULK = 1000
_LOC_CODE = re.compile(r"[A-Z0-9-]{1,20}")                         # location_ck1
_ZONE_CODE = re.compile(r"[A-Z0-9_-]{1,10}")
_TAG_FORM = re.compile(r"TG[0-9]{10}")                             # location_ck4
_RACK = re.compile(r"[A-Z0-9]{1,6}")
_LAYOUT = re.compile(r"\{(rack|section|shelf)(?::(0?[1-9]?)d)?\}")

# role, ktoré dá správca v aplikácii; integration (adaptér ERP) iba cez príkazový riadok so služobným tokenom
ASSIGNABLE = ("picker", "receiver", "counter", "packer", "supervisor", "office", "lender", "locations", "admin")
_LOGIN = re.compile(r"[A-Za-z0-9._-]{2,64}")


def _warehouse(c, warehouse_id):
    if warehouse_id is not None:
        return one(c, f"SELECT id FROM {S}.warehouse WHERE id = %(w)s", {"w": warehouse_id}, f"Sklad {warehouse_id}").id
    ids = c.column(f"SELECT id FROM {S}.warehouse ORDER BY id")
    if len(ids) != 1:
        raise DomainError("warehouse_required", "V systéme je viac skladov — zadaj sklad")
    return ids[0]


def _zone_code(zone_code):
    z = normalize_code(zone_code)
    if not _ZONE_CODE.fullmatch(z):
        raise DomainError("bad_code", "Kód zóny má 1–10 znakov A–Z, 0–9, _ a pomlčku")
    return z


def _kind(kind):
    if kind not in KINDS:
        raise DomainError("invalid_value", f"Druh lokácie: {', '.join(KINDS)}")


def _zone(c, wh, zone_code):
    zone = c.scalar(f"SELECT id FROM {S}.zone WHERE warehouse_id = %(w)s AND code = %(z)s", {"w": wh, "z": zone_code})
    if zone is not None:
        return zone, False
    return insert(c, "zone", dict(warehouse_id=wh, code=zone_code, name=zone_code)), True


def _conflicts(c, wh, codes):
    """Kódy, ktoré lokácia mať nesmie: {kód: (chyba, správa)} — tvar, existujúca lokácia alebo nálepka,
    prevzatý štítok (Z72), čiarový kód artikla."""
    bad = {}
    for code in codes:
        if not _LOC_CODE.fullmatch(code):
            bad[code] = ("bad_code", f"Kód lokácie {code!r} má mať 1–20 znakov A–Z, 0–9 a pomlčku")
        elif _TAG_FORM.fullmatch(code):
            bad[code] = ("bad_code", f"{code} má tvar nálepky TG… — lokácia taký kód mať nesmie")
    rest = [x for x in codes if x not in bad]
    for i in range(0, len(rest), 1000):               # najviac 2 100 parametrov v SQL Serveri
        p = {"w": wh}
        keys = in_list("k", rest[i:i + 1000], p)
        for x in c.column(f"SELECT code FROM {S}.location WHERE code IN ({keys}) "
                          "AND (warehouse_id = %(w)s OR kind = 'tag')", p):
            bad.setdefault(x, ("duplicate", f"Lokácia {x} už existuje"))
        for x in c.column(f"SELECT code FROM {S}.tag_import WHERE code IN ({keys})", p):
            bad.setdefault(x, ("code_taken", f"{x} je prevzatý štítok — sken by nebol jednoznačný"))
        for x in c.column(f"SELECT barcode FROM {S}.item_barcode WHERE barcode IN ({keys})", p):
            bad.setdefault(x, ("code_taken", f"{x} je čiarový kód artikla — sken by nebol jednoznačný"))
    return bad


def create_location(c, ctx, *, code, zone_code, warehouse_id=None, kind="storage"):
    """Nová lokácia (regál, polica, miesto príjmu …). Vráti location_id, kód, zónu a či sa zóna založila."""
    require_role(c, ctx, "locations", "admin")
    wh = _warehouse(c, warehouse_id)
    code, zone_code = normalize_code(code), _zone_code(zone_code)
    _kind(kind)
    lock(c, "warehouse", wh, "Sklad")                 # dve založenia toho istého kódu alebo zóny naraz
    bad = _conflicts(c, wh, [code])
    if bad:
        raise DomainError(*bad[code])
    zone, new_zone = _zone(c, wh, zone_code)
    lid = insert(c, "location", dict(warehouse_id=wh, zone_id=zone, code=code, kind=kind))
    return {"location_id": lid, "warehouse_id": wh, "code": code, "kind": kind, "zone_code": zone_code,
            "zone_created": new_zone}


def set_pick_area(c, ctx, *, zone_code, pick_area=None, warehouse_id=None):
    """V-D1: zóna patrí do celku vychystávania (napr. „B" = budova B); prázdny = hlavný celok. Výdajky s miestami
    vo viacerých celkoch sa potom vychystávajú po častiach súbežne (docs/decisions.md, V-D1)."""
    require_role(c, ctx, "supervisor", "admin")
    wh = _warehouse(c, warehouse_id)
    zone = c.scalar(f"SELECT id FROM {S}.zone WHERE warehouse_id = %(w)s AND code = %(z)s",
                    {"w": wh, "z": _zone_code(zone_code)})
    if zone is None:
        raise DomainError("not_found", f"Zóna {zone_code} neexistuje")
    area = (pick_area or "").strip() or None
    if area is not None and len(area) > 40:
        raise DomainError("invalid_value", "Celok vychystávania má najviac 40 znakov")
    update(c, "zone", zone, {"pick_area": area})
    return {"zone_id": zone, "pick_area": area}


def _int(t, key, lo, hi, default):
    v = t.get(key, default)
    if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
        raise DomainError("invalid_value", f"template.{key}: celé číslo {lo}–{hi}")
    return v


def layout_codes(t):
    """Kódy políc z rozloženia regálov: racks × sections × shelves podľa vzoru s {rack}, {section}, {shelf}
    (formát čísla ako {section:02d}). Sekcie aj police sa číslujú od 1; sections = 0 = regál bez sekcií."""
    if not isinstance(t, dict):
        raise DomainError("invalid_value", "template musí byť objekt")
    unknown = sorted(set(t) - {"racks", "sections", "shelves", "pattern"})
    if unknown:
        raise DomainError("invalid_value", f"Neznámy parameter rozloženia: {', '.join(map(str, unknown))}")
    racks = t.get("racks")
    if not isinstance(racks, list) or not 1 <= len(racks) <= 100:
        raise DomainError("invalid_value", "template.racks: zoznam 1–100 označení regálov")
    racks = [normalize_code(r) for r in racks]
    wrong = [r for r in racks if not _RACK.fullmatch(r)]
    if wrong:
        raise DomainError("bad_code", f"Označenie regálu má 1–6 znakov A–Z a 0–9: {', '.join(wrong[:10])}")
    sections = _int(t, "sections", 0, 99, 0)
    shelves = _int(t, "shelves", 1, 99, 1)
    pattern = t.get("pattern") or ("{rack}-{section:02d}-{shelf}" if sections else "{rack}-{shelf}")
    if not isinstance(pattern, str) or len(pattern) > 60:
        raise DomainError("invalid_value", "template.pattern: text do 60 znakov")
    leftover = _LAYOUT.sub("", pattern)
    if "{" in leftover or "}" in leftover:
        raise DomainError("invalid_value", "template.pattern: povolené sú iba {rack}, {section}, {shelf} "
                                           "(napr. {section:02d})")
    if "{rack" not in pattern:
        raise DomainError("invalid_value", "template.pattern musí obsahovať {rack}")
    if sections and "{section" not in pattern or not sections and "{section" in pattern:
        raise DomainError("invalid_value", "template.pattern: {section} práve vtedy, keď sections > 0")
    if len(racks) * max(sections, 1) * shelves > MAX_BULK:
        raise DomainError("invalid_value", f"Rozloženie by dalo viac ako {MAX_BULK} lokácií naraz")

    def fmt(**vals):
        def sub(m):
            v = vals[m.group(1)]
            return format(v, (m.group(2) or "") + "d") if m.group(2) is not None else str(v)
        return normalize_code(_LAYOUT.sub(sub, pattern))
    return [fmt(rack=r, section=s, shelf=p)
            for r in racks for s in (range(1, sections + 1) if sections else (0,)) for p in range(1, shelves + 1)]


def create_locations(c, ctx, *, zone_code, codes=None, template=None, warehouse_id=None, kind="storage",
                     preview=False):
    """Viac lokácií naraz: zoznam kódov (codes) alebo rozloženie regálov (template = {"racks": ["A", "B"],
    "sections": 12, "shelves": 4, "pattern": "{rack}-{section:02d}-{shelf}"}; bez sekcií vzor "{rack}-{shelf}").
    Všetko alebo nič: ak by niektorý kód sken nerozlíšil, nezaloží sa žiadna lokácia a data.conflicts vymenuje
    kolízie. preview = iba vráti kódy a kolízie, nič nezaloží."""
    require_role(c, ctx, "locations", "admin")
    wh = _warehouse(c, warehouse_id)
    zone_code = _zone_code(zone_code)
    _kind(kind)
    if (codes is None) == (template is None):
        raise DomainError("invalid_value", "Zadaj buď zoznam kódov (codes), alebo rozloženie regálov (template)")
    codes = [normalize_code(x) for x in codes] if codes is not None else layout_codes(template)
    if not 1 <= len(codes) <= MAX_BULK:
        raise DomainError("invalid_value", f"Naraz 1–{MAX_BULK} lokácií")
    twice = sorted(x for x, n in Counter(codes).items() if n > 1)
    if twice:
        raise DomainError("invalid_value", f"Kód sa opakuje: {', '.join(twice[:10])} — doplň vo vzore {{section}} "
                                           "alebo {shelf}")
    lock(c, "warehouse", wh, "Sklad")
    bad = _conflicts(c, wh, codes)
    conflicts = [{"code": x, "error": bad[x][0], "message": bad[x][1]} for x in codes if x in bad]
    out = {"warehouse_id": wh, "zone_code": zone_code, "kind": kind, "codes": codes, "conflicts": conflicts[:50],
           "conflicts_total": len(conflicts)}
    if preview:
        return out | {"created": 0}
    if conflicts:
        first = conflicts[0]
        raise DomainError(first["error"], f"{len(conflicts)} z {len(codes)} kódov sa založiť nedá, napr. "
                                          f"{first['message']} — nezaložila sa žiadna lokácia",
                          data={"conflicts": conflicts[:50], "conflicts_total": len(conflicts)})
    zone, new_zone = _zone(c, wh, zone_code)
    for x in codes:
        insert(c, "location", dict(warehouse_id=wh, zone_id=zone, code=x, kind=kind), returning=False)
    return out | {"created": len(codes), "zone_created": new_zone}


def save_user(c, ctx, *, login, name, roles, is_active=True):
    """Založí alebo zmení používateľa podľa loginu: meno, roly (celý zoznam nahradí doterajší) a či smie pracovať.
    Neaktívny používateľ sa neprihlási a jeho otvorené relácie skončia. Správca si nesmie vziať rolu admin ani
    sa vypnúť (nikto by potom práva nenastavil); služobné účty (rola integration) sa tu nemenia."""
    require_role(c, ctx, "admin")
    return put_user(c, login=login, name=name, roles=roles, is_active=is_active, acting_user_id=ctx.user_id)


def put_user(c, *, login, name, roles, is_active=True, acting_user_id=None):
    """save_user bez kontroly roly volajúceho: príkazový riadok servera (prvý správca novej inštalácie)."""
    login, name = str(login).strip(), str(name).strip()
    if not _LOGIN.fullmatch(login):
        raise DomainError("invalid_value", "Login má 2–64 znakov A–Z, a–z, 0–9, bodku, podčiarkovník a pomlčku")
    if not 1 <= len(name) <= 200:
        raise DomainError("invalid_value", "Meno má 1–200 znakov")
    want = sorted(set(roles or ()))
    bad = [r for r in want if r not in ASSIGNABLE]
    if bad:
        raise DomainError("invalid_value", f"Neznáma rola {', '.join(map(str, bad))} (povolené: {', '.join(ASSIGNABLE)})")
    row = c.one(f"SELECT id FROM {S}.app_user WHERE login = %(l)s", {"l": login})
    if row is None:
        uid = insert(c, "app_user", dict(login=login, display_name=name, is_active=bool(is_active)))
        created = True
    else:
        uid, created = row.id, False
        lock(c, "app_user", uid, "Používateľ")
        p = {"u": uid}
        if c.scalar(f"SELECT COUNT(*) FROM {S}.user_role WHERE user_id = %(u)s AND role = 'integration'", p):
            raise DomainError("service_account", f"{login} je služobný účet — mení sa iba cez príkazový riadok")
        if uid == acting_user_id and ("admin" not in want or not is_active):
            raise DomainError("own_admin", "Vlastnú rolu admin si vziať ani sa vypnúť nemôžeš")
        update(c, "app_user", uid, {"display_name": name, "is_active": bool(is_active)})
    have = set(c.column(f"SELECT role FROM {S}.user_role WHERE user_id = %(u)s", {"u": uid}))
    gone = sorted(have - set(want))
    if gone:
        p = {"u": uid}
        c.execute(f"DELETE FROM {S}.user_role WHERE user_id = %(u)s AND role IN ({in_list('r', gone, p)})", p)
    for r in sorted(set(want) - have):
        insert(c, "user_role", dict(user_id=uid, role=r), returning=False)
    if not is_active:
        _end_sessions(c, uid)
    return {"user_id": uid, "login": login, "created": created, "roles": want, "is_active": bool(is_active)}


def _end_sessions(c, uid):
    now, p = NOW[c.dialect], {"u": uid}
    mine = f"SELECT id FROM {S}.work_session WHERE user_id = %(u)s AND ended_at IS NULL"
    c.execute(f"UPDATE {S}.api_token SET revoked_at = {now} WHERE revoked_at IS NULL AND session_id IN ({mine})", p)
    c.execute(f"UPDATE {S}.work_session SET ended_at = {now} WHERE id IN ({mine})", p)
