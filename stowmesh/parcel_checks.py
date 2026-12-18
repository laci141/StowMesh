"""Kontrola balíka (docs/decisions.md, V-C1): skladník preskenuje obsah balíka naslepo — iba artikle (stačí každý
druh raz) alebo aj s počtom kusov — a server ho porovná so zásobou v balíku. Kontrolu urobí skladník sám na svojom
balíku, alebo ju kancelária zadá konkrétnemu človeku (alebo komukoľvek).

Rozdiel je iba upozornenie pre kanceláriu: zásoba, balík ani ERP sa nemenia (rovnako ako pri inventúre). Nastavenie
skladu parcel_check_block = 1 zastaví zabalenie a odoslanie balíka s rozdielom, kým ho niekto nevyrieši
(resolve_parcel_check) alebo kým ďalšia kontrola neprejde bez rozdielu.
"""
import json
from decimal import Decimal

from .db import Row
from .core import DBNOW, S, DomainError, has_role, in_list, insert, j, lock, one, quantity, setting, update

COMMANDS = ("assign_parcel_check", "finish_parcel_check", "resolve_parcel_check")

MODES = ("items", "qty")
CHECKABLE = ("open", "closed")            # odoslaný balík už v sklade nie je
ANY_PARCEL = ("packer", "supervisor", "office")
NOTE_MAX = 500
CODE_MAX = 100


def _mode(mode):
    if mode not in MODES:
        raise DomainError("invalid_value", "Režim kontroly je items (len artikle) alebo qty (s počtom kusov)")
    return mode


def _note(note, required=False):
    n = (note or "").strip()
    if required and not n:
        raise DomainError("reason_required", "Napíš, ako sa rozdiel vyriešil")
    if len(n) > NOTE_MAX:
        raise DomainError("invalid_value", f"Poznámka má najviac {NOTE_MAX} znakov")
    return n or None


def _parcel(c, parcel_id):
    p = one(c, f"SELECT id, warehouse_id, sscc, status, outbound_order_id, order_part_id FROM {S}.parcel "
               "WHERE id = %(p)s", {"p": parcel_id}, f"Balík {parcel_id}")
    if p.status not in CHECKABLE:
        raise DomainError("bad_state", f"Balík {p.sscc} je {'odoslaný' if p.status == 'shipped' else 'zrušený'} "
                                       "— kontroluje sa balík v sklade")
    return p


def _log(c, ctx, payload):
    insert(c, "event_log", dict(event_type="parcel_check", user_id=ctx.user_id, device_id=ctx.device_id,
                                session_id=ctx.session_id, payload=json.dumps(payload)), returning=False)


def _own(c, user_id, p):
    """Skladníkov balík: otvoril ho, uzavrel alebo znova otvoril, alebo je skladníkom jeho časti výdajky."""
    if c.scalar(f"SELECT COUNT(*) FROM {S}.status_history WHERE entity = 'parcel' AND entity_id = %(p)s "
                "AND user_id = %(u)s", {"p": p.id, "u": user_id}):
        return True
    return p.order_part_id is not None and bool(c.scalar(
        f"SELECT COUNT(*) FROM {S}.order_part WHERE id = %(o)s AND picker_id = %(u)s",
        {"o": p.order_part_id, "u": user_id}))


def assign_parcel_check(c, ctx, *, parcel_id, mode="items", user_id=None, note=None):
    """Kancelária zadá kontrolu balíka: komu (user_id; bez neho ju vezme ktokoľvek zo skladu), v akom režime
    (items = len artikle, qty = s počtom kusov) a prečo (note). Balík čaká na najviac jednu zadanú kontrolu."""
    p = _parcel(c, parcel_id)
    _mode(mode)
    if user_id is not None:
        u = one(c, f"SELECT id, is_active FROM {S}.app_user WHERE id = %(u)s", {"u": user_id}, f"Používateľ {user_id}")
        if not u.is_active:
            raise DomainError("invalid_value", "Používateľ nie je aktívny")
    lock(c, "parcel", p.id, "Balík")                    # dve súbežné zadania toho istého balíka za sebou
    if c.scalar(f"SELECT COUNT(*) FROM {S}.parcel_check WHERE parcel_id = %(p)s AND status = 'assigned'",
                {"p": p.id}):
        raise DomainError("duplicate", f"Balík {p.sscc} už čaká na kontrolu")
    cid = insert(c, "parcel_check", dict(warehouse_id=p.warehouse_id, parcel_id=p.id, mode=mode, status="assigned",
                                         assigned_to=user_id, created_by=ctx.user_id, note=_note(note)))
    _log(c, ctx, {"check_id": cid, "parcel_id": p.id, "action": "assigned", "mode": mode, "assigned_to": user_id})
    return {"check_id": cid, "parcel_id": p.id, "sscc": p.sscc, "status": "assigned", "mode": mode}


def _counted(counts, mode):
    out = {}
    for x in counts or []:
        item, qty = (x.get("item_id"), x.get("qty")) if isinstance(x, dict) else (x.item_id, x.qty)
        if not isinstance(item, int) or isinstance(item, bool):
            raise DomainError("invalid_value", "Artikel kontroly je číslo artikla")
        out[item] = out.get(item, Decimal(0)) + (quantity(qty) if mode == "qty" else Decimal(1))
    return out


def _codes(codes):
    out = []
    for code in codes or []:
        s = str(code).strip()
        if not s or len(s) > CODE_MAX:
            raise DomainError("invalid_value", f"Neznámy kód má 1–{CODE_MAX} znakov")
        if s not in out:
            out.append(s)
    return out


def compare(expected, counted, mode, names, unknown):
    """Výsledok kontroly: čo chýba, čo je navyše, kde nesedí počet (iba qty) a neznáme kódy."""
    def head(i):
        return {"item_id": i, "sku": names[i].sku, "name": names[i].name, "uom": names[i].uom}
    missing = [{**head(i), "expected": expected[i]} for i in sorted(expected) if i not in counted]
    extra = [{**head(i), "counted": counted[i] if mode == "qty" else None} for i in sorted(counted) if i not in expected]
    qty = [{**head(i), "expected": expected[i], "counted": counted[i]} for i in sorted(expected)
           if mode == "qty" and i in counted and counted[i] != expected[i]]
    ok = len([i for i in expected if i in counted]) - len(qty)
    return {"missing": missing, "extra": extra, "qty": qty, "unknown": unknown, "ok_items": ok}


def finish_parcel_check(c, ctx, *, parcel_id, mode, counts, codes=None, check_id=None):
    """Výsledok kontroly z čítačky: counts = čo skladník v balíku naskenoval [{item_id, qty}] (v režime items stačí
    každý artikel raz, počet sa neporovnáva), codes = naskenované kódy, ktoré nie sú žiadny artikel. check_id =
    kontrola zadaná kanceláriou (inak ide o vlastnú kontrolu — iba na skladníkovom balíku, baliar, vedúci
    a kancelária na ktoromkoľvek). Zásoba sa nemení; rozdiel je upozornenie, kontrola bez rozdielu vyrieši staršie
    rozdiely balíka."""
    _mode(mode)
    p = _parcel(c, parcel_id)
    if check_id is not None:
        k = lock(c, "parcel_check", check_id, "Kontrola balíka")
        if k.parcel_id != p.id:
            raise DomainError("invalid_value", f"Kontrola {check_id} je kontrola iného balíka")
        if k.status != "assigned":
            raise DomainError("bad_state", f"Kontrola balíka {p.sscc} už je {k.status}")
        if k.mode != mode:
            raise DomainError("invalid_value", "Kontrola je zadaná v inom režime")
        if k.assigned_to not in (None, ctx.user_id) and not has_role(c, ctx.user_id, "supervisor", "office"):
            raise DomainError("forbidden", "Kontrolu tohto balíka má zadanú iný človek")
    elif not _own(c, ctx.user_id, p) and not has_role(c, ctx.user_id, *ANY_PARCEL):
        raise DomainError("forbidden", f"Balík {p.sscc} nie je tvoj — skontrolovať ho môžeš, keď ti ho zadá kancelária")
    counted, unknown = _counted(counts, mode), _codes(codes)
    expected = {r.item_id: r.qty for r in c.all(
        f"SELECT item_id, SUM(qty) AS qty FROM {S}.stock WHERE parcel_id = %(p)s AND qty > 0 GROUP BY item_id",
        {"p": p.id})}
    ids = sorted(set(expected) | set(counted))
    names = {}
    if ids:
        q = {}
        names = {r.id: r for r in c.all(f"SELECT id, sku, name, uom FROM {S}.item WHERE id IN ({in_list('i', ids, q)})", q)}
        missing_items = [i for i in ids if i not in names]
        if missing_items:
            raise DomainError("not_found", f"Artikel {missing_items[0]} neexistuje")
    result = compare(expected, counted, mode, names, unknown)
    status = "diff" if result["missing"] or result["extra"] or result["qty"] or result["unknown"] else "ok"
    stored = json.dumps(j(result))
    if check_id is None:
        check_id = insert(c, "parcel_check", dict(warehouse_id=p.warehouse_id, parcel_id=p.id, mode=mode,
                                                  status=status, created_by=ctx.user_id, checked_by=ctx.user_id,
                                                  checked_at=DBNOW, result=stored))
    else:
        update(c, "parcel_check", check_id, {"status": status, "checked_by": ctx.user_id, "checked_at": DBNOW,
                                             "result": stored})
    resolved = []
    if status == "ok":                       # nová kontrola bez rozdielu vyrieši staršie rozdiely balíka
        for old in c.column(f"SELECT id FROM {S}.parcel_check WHERE parcel_id = %(p)s AND status = 'diff' "
                            "AND id <> %(k)s ORDER BY id", {"p": p.id, "k": check_id}):
            update(c, "parcel_check", old, {"status": "resolved", "resolved_by": ctx.user_id, "resolved_at": DBNOW,
                                            "resolve_note": f"Kontrola {check_id} bez rozdielu"})
            resolved.append(old)
    _log(c, ctx, {"check_id": check_id, "parcel_id": p.id, "action": "checked", "mode": mode, "status": status,
                  "resolved": resolved})
    blocked = status == "diff" and setting(c, p.warehouse_id, "parcel_check_block") == "1"
    return {"check_id": check_id, "parcel_id": p.id, "sscc": p.sscc, "mode": mode, "status": status,
            "blocked": blocked, **result}


def resolve_parcel_check(c, ctx, *, check_id, note):
    """Kancelária uzavrie kontrolu: rozdiel je vyriešený (napr. balík prebalený, zásoba opravená inventúrou) —
    balík sa potom smie zabaliť a odoslať; zadaná a ešte neurobená kontrola sa zruší. Dôvod je povinný."""
    n = _note(note, required=True)
    k = lock(c, "parcel_check", check_id, "Kontrola balíka")
    if k.status == "diff":
        status = "resolved"
    elif k.status == "assigned":
        status = "cancelled"
    else:
        raise DomainError("bad_state", f"Kontrola {check_id} je {k.status} — nie je čo vyriešiť")
    update(c, "parcel_check", k.id, {"status": status, "resolved_by": ctx.user_id, "resolved_at": DBNOW,
                                     "resolve_note": n})
    _log(c, ctx, {"check_id": k.id, "parcel_id": k.parcel_id, "action": status})
    return {"check_id": k.id, "parcel_id": k.parcel_id, "status": status}


def require_checked(c, parcel_ids):
    """Zabalenie a odoslanie: balík s nevyriešeným rozdielom kontroly neprejde, ak to sklad zapol
    (parcel_check_block)."""
    if not parcel_ids:
        return
    q = {}
    rows = c.all(f"SELECT DISTINCT p.sscc, p.warehouse_id FROM {S}.parcel_check k JOIN {S}.parcel p ON p.id = k.parcel_id "
                 f"WHERE k.status = 'diff' AND k.parcel_id IN ({in_list('p', list(parcel_ids), q)}) ORDER BY p.sscc", q)
    blocked = [r.sscc for r in rows if setting(c, r.warehouse_id, "parcel_check_block") == "1"]
    if blocked:
        raise DomainError("parcel_check_diff", f"Balík {', '.join(blocked)} má pri kontrole rozdiel — kancelária ho "
                                               "musí vyriešiť, alebo ho skontroluj znova", data={"sscc": blocked})


def checks_of(c, parcel_ids):
    """Kontroly balíkov (V-C1), najnovšia prvá: {balík: [kontrola s menami ľudí a výsledkom]}."""
    if not parcel_ids:
        return {}
    p = {}
    rows = c.all(f"""
SELECT k.id AS check_id, k.parcel_id, k.mode, k.status, k.note, k.created_at, k.assigned_to,
       ua.display_name AS assigned_name, uc.display_name AS created_name, k.checked_at, uk.display_name AS checked_name,
       k.result, k.resolved_at, ur.display_name AS resolved_name, k.resolve_note
  FROM {S}.parcel_check k
  JOIN {S}.app_user uc ON uc.id = k.created_by
  LEFT JOIN {S}.app_user ua ON ua.id = k.assigned_to
  LEFT JOIN {S}.app_user uk ON uk.id = k.checked_by
  LEFT JOIN {S}.app_user ur ON ur.id = k.resolved_by
 WHERE k.parcel_id IN ({in_list('p', parcel_ids, p)})
 ORDER BY k.id DESC""", p)
    out = {}
    for r in rows:
        res = json.loads(r.result) if isinstance(r.result, str) else r.result
        out.setdefault(r.parcel_id, []).append(Row({**r, "result": res}))
    return out
