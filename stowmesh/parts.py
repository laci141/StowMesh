"""Časti výdajky pri vychystávaní po výdajkách (docs/decisions.md, V-D1–V-D4).

Sklad si určí celky vychystávania: zóna patrí do celku (zone.pick_area, napr. „B" = budova B), zóny bez celku
tvoria hlavný celok (None). Výdajka s miestami vo viacerých celkoch sa vychystáva po častiach súbežne: časť =
výdajka × celok × skladník (order_part). Výdajka nedostane jedného skladníka (picker_id ostane prázdny), každý
zamkne iba svoju časť; balíky patria časti (parcel.order_part_id) a pravidlo jedného otvoreného balíka platí
v rámci časti. Sklad bez celkov sa správa ako doteraz.
"""
from .core import S, DomainError, in_list, insert, setting
from .db import Row

ZONE_OF = "COALESCE(l.zone_id, pl.zone_id)"         # nálepka berie zónu od rodiča


def has_areas(c, wh):
    return bool(c.scalar(f"SELECT COUNT(*) FROM {S}.zone WHERE warehouse_id = %(w)s AND pick_area IS NOT NULL",
                         {"w": wh}))


def area_of(c, location_id):
    return c.scalar(f"""
SELECT z.pick_area FROM {S}.location l
  LEFT JOIN {S}.location pl ON pl.id = l.parent_id
  JOIN {S}.zone z ON z.id = {ZONE_OF}
 WHERE l.id = %(l)s""", {"l": location_id})


def order_areas(c, order_id):
    """Celky, v ktorých výdajka má (alebo mala) miesta — zrušené rezervácie sa nerátajú."""
    return {r.pick_area for r in c.all(f"""
SELECT DISTINCT z.pick_area FROM {S}.allocation a
  JOIN {S}.stock s ON s.id = a.stock_id
  JOIN {S}.location l ON l.id = s.location_id
  LEFT JOIN {S}.location pl ON pl.id = l.parent_id
  JOIN {S}.zone z ON z.id = {ZONE_OF}
 WHERE a.order_id = %(o)s AND a.status <> 'cancelled'""", {"o": order_id})}


def is_split(c, order):
    """Výdajka sa robí po častiach: má miesta vo viacerých celkoch, alebo jej už pomáha iný skladník (V-D5)."""
    if c.scalar(f"SELECT COUNT(*) FROM {S}.order_part WHERE outbound_order_id = %(o)s", {"o": order.id}):
        return True
    return has_areas(c, order.warehouse_id) and len(order_areas(c, order.id)) > 1


def part_of(c, order_id, area, user_id):
    for r in c.all(f"SELECT id, pick_area FROM {S}.order_part WHERE outbound_order_id = %(o)s "
                   "AND picker_id = %(u)s ORDER BY id", {"o": order_id, "u": user_id}):
        if r.pick_area == area:
            return r.id
    return None


def _part(c, order, area, user_id):
    pid = part_of(c, order.id, area, user_id)
    if pid is None:
        pid = insert(c, "order_part", dict(warehouse_id=order.warehouse_id, outbound_order_id=order.id,
                                           pick_area=area, picker_id=user_id))
    return pid


def claim(c, ctx, order, area):
    """Časť skladníka v celku (výdajka je zamknutá volajúcim) — založí ju pri prvom kroku."""
    return _part(c, order, area, ctx.user_id)


def help_places(c, wh):
    return int(setting(c, wh, "pick_help_places") or 0)


def open_places(c, order_id):
    return c.scalar(f"SELECT COUNT(*) FROM {S}.allocation WHERE order_id = %(o)s AND status = 'open' "
                    "AND qty > picked_qty + short_qty", {"o": order_id})


def join_help(c, ctx, order):
    """V-D5: iný skladník pomôže s rozrobenou výdajkou, ktorá má aspoň pick_help_places otvorených miest.
    Pôvodný skladník aj pomocník dostanú časť v hlavnom celku; otvorené balíky pôvodného patria jeho časti.
    Miesta sa nedelia — pomocník ide od konca trasy, pôvodný od začiatku."""
    n = help_places(c, order.warehouse_id)
    if not n or open_places(c, order.id) < n:
        raise DomainError("no_help", f"Výdajku {order.erp_doc_no} robí iný skladník")
    own = _part(c, order, None, order.picker_id)
    c.execute(f"UPDATE {S}.parcel SET order_part_id = %(p)s WHERE outbound_order_id = %(o)s "
              "AND order_part_id IS NULL AND status = 'open'", {"p": own, "o": order.id})
    return claim(c, ctx, order, None)


def touch(c, ctx, order, location_id):
    """Krok skladníka na mieste výdajky: pri delenej výdajke si vezme časť celku toho miesta. Vráti skladníka
    pre hlavičku výdajky — pri delenej None (výdajka nepatrí jednému)."""
    if not is_split(c, order):
        return ctx.user_id
    claim(c, ctx, order, area_of(c, location_id))
    return None


def parcel_part(c, ctx, order, pick_area):
    """Časť, ku ktorej sa zakladá balík (V-D3). pick_area zo zoznamu na čítačke ('' = hlavný celok);
    bez neho alebo pri nedelenej výdajke žiadna — balík patrí celej výdajke ako doteraz."""
    if pick_area is None:
        return None
    if is_split(c, order):
        return claim(c, ctx, order, pick_area.strip() or None)
    if order.picker_id is not None and order.picker_id != ctx.user_id:
        return join_help(c, ctx, order)
    return None


def summary(c, order_ids):
    """V-D6: časti výdajok pre kanceláriu — {výdajka: [Row(area, pickers, done, total)]} iba pre výdajky s časťami;
    miesta (rezervácie bez zrušených) po celkoch, hotové = vychystané alebo skrátené."""
    ids = sorted(set(order_ids))
    out, names = {}, {}
    for k in range(0, len(ids), 500):
        p = {}
        chunk = in_list("o", ids[k:k + 500], p)
        for r in c.all(f"SELECT op.outbound_order_id, op.pick_area, u.display_name FROM {S}.order_part op "
                        f"JOIN {S}.app_user u ON u.id = op.picker_id WHERE op.outbound_order_id IN ({chunk}) "
                        "ORDER BY op.id", p):
            names.setdefault(r.outbound_order_id, {}).setdefault(r.pick_area, []).append(r.display_name)
        named = [o for o in ids[k:k + 500] if o in names]
        if not named:
            continue
        p = {}
        chunk = in_list("o", named, p)
        for r in c.all(f"""
SELECT a.order_id, z.pick_area, SUM(CASE WHEN a.status = 'done' THEN 1 ELSE 0 END) AS done, COUNT(*) AS total
  FROM {S}.allocation a JOIN {S}.stock s ON s.id = a.stock_id JOIN {S}.location l ON l.id = s.location_id
  LEFT JOIN {S}.location pl ON pl.id = l.parent_id JOIN {S}.zone z ON z.id = {ZONE_OF}
 WHERE a.order_id IN ({chunk}) AND a.status <> 'cancelled'
 GROUP BY a.order_id, z.pick_area""", p):
            out.setdefault(r.order_id, {})[r.pick_area] = (int(r.done), int(r.total))
    res = {}
    for o, by_area in names.items():
        areas = set(by_area) | set(out.get(o, {}))
        res[o] = [Row(area=a, pickers=by_area.get(a, []), done=out.get(o, {}).get(a, (0, 0))[0],
                      total=out.get(o, {}).get(a, (0, 0))[1])
                  for a in sorted(areas, key=lambda a: (a is not None, a or ""))]
    return res


def check_parcel(c, parcel, location_id):
    """Tovar z miesta smie do balíka časti iba z jej celku (V-D3)."""
    if getattr(parcel, "order_part_id", None) is None:
        return
    want = c.scalar(f"SELECT pick_area FROM {S}.order_part WHERE id = %(p)s", {"p": parcel.order_part_id})
    have = area_of(c, location_id)
    if want != have:
        raise DomainError("parcel_other_part", f"Tento balík patrí inej časti výdajky (celok {want or 'hlavný'})",
                          data={"pick_area": want})
