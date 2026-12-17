"""Časti výdajky pri vychystávaní po výdajkách (docs/decisions.md, V-D1–V-D4).

Sklad si určí celky vychystávania: zóna patrí do celku (zone.pick_area, napr. „B" = budova B), zóny bez celku
tvoria hlavný celok (None). Výdajka s miestami vo viacerých celkoch sa vychystáva po častiach súbežne: časť =
výdajka × celok × skladník (order_part). Výdajka nedostane jedného skladníka (picker_id ostane prázdny), každý
zamkne iba svoju časť; balíky patria časti (parcel.order_part_id) a pravidlo jedného otvoreného balíka platí
v rámci časti. Sklad bez celkov sa správa ako doteraz.
"""
from .core import S, DomainError, insert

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
    return has_areas(c, order.warehouse_id) and len(order_areas(c, order.id)) > 1


def part_of(c, order_id, area, user_id):
    for r in c.all(f"SELECT id, pick_area FROM {S}.order_part WHERE outbound_order_id = %(o)s "
                   "AND picker_id = %(u)s ORDER BY id", {"o": order_id, "u": user_id}):
        if r.pick_area == area:
            return r.id
    return None


def claim(c, ctx, order, area):
    """Časť skladníka v celku (výdajka je zamknutá volajúcim) — založí ju pri prvom kroku."""
    pid = part_of(c, order.id, area, ctx.user_id)
    if pid is None:
        pid = insert(c, "order_part", dict(warehouse_id=order.warehouse_id, outbound_order_id=order.id,
                                           pick_area=area, picker_id=ctx.user_id))
    return pid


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
    if pick_area is None or not is_split(c, order):
        return None
    return claim(c, ctx, order, pick_area.strip() or None)


def check_parcel(c, parcel, location_id):
    """Tovar z miesta smie do balíka časti iba z jej celku (V-D3)."""
    if getattr(parcel, "order_part_id", None) is None:
        return
    want = c.scalar(f"SELECT pick_area FROM {S}.order_part WHERE id = %(p)s", {"p": parcel.order_part_id})
    have = area_of(c, location_id)
    if want != have:
        raise DomainError("parcel_other_part", f"Tento balík patrí inej časti výdajky (celok {want or 'hlavný'})",
                          data={"pick_area": want})
