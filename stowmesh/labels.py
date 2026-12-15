"""Z76: štítky do PDF (labels_pdf) — nálepky kusov a balíkov, štítky artiklov a QR štítky lokácií. Iba čítanie:
čísla nových nálepiek prideľuje print_tags, tu sa tlačia (aj znova) kódy, ktoré systém pozná."""
from .core import S, DomainError, in_list, normalize_code, parse_tag
from .labels_pdf import MAX_LABELS, Label, Line


def _date(v):
    return f"{v.day}. {v.month}. {v.year}" if v else ""


def _codes(codes):
    out = list(dict.fromkeys(normalize_code(x) for x in codes or () if str(x).strip()))
    if not out:
        raise DomainError("bad_payload", "Zadaj aspoň jeden kód")
    if len(out) > MAX_LABELS:
        raise DomainError("bad_payload", f"Najviac {MAX_LABELS} štítkov naraz")
    return out


def tag_labels(c, codes):
    """Nálepky podľa kódov (TG… z tlače alebo prevzaté, Z72) v zadanom poradí: QR + kód, a ak už nálepka nesie
    tovar, SKU, názov a dátum prvého príjmu. Nepoužitá nálepka (ešte bez tovaru) má iba QR a kód."""
    codes = _codes(codes)
    bad = []
    for code in codes:
        try:
            parse_tag(c, code)
        except DomainError:
            bad.append(code)
    if bad:
        raise DomainError("bad_tag", f"Nie sú kódy nálepiek tohto systému: {', '.join(bad[:20])}", data={"codes": bad})
    p = {}
    rows = {r.code: r for r in c.all(f"""
SELECT l.code, i.sku, i.name,
       (SELECT MIN(lt.received_at) FROM {S}.stock st JOIN {S}.lot lt ON lt.id = st.lot_id
         WHERE st.location_id = l.id) AS received_at
  FROM {S}.location l LEFT JOIN {S}.item i ON i.id = l.tag_item_id
 WHERE l.kind = 'tag' AND l.code IN ({in_list('c', codes, p)})""", p)}
    out = []
    for code in codes:
        r = rows.get(code)
        lines = [Line(code, 11, True)]
        if r is not None and r.sku is not None:
            lines += [Line(r.sku, 9), Line(r.name, 8, wrap=2), Line(_date(r.received_at), 7)]
        out.append(Label(code, lines))
    return out


def item_labels(c, item_ids):
    """Štítky artiklov (napr. na prepravku s voľnou zásobou): QR = SKU (sken ho nájde ako artikel), SKU, názov,
    prvý čiarový kód."""
    ids = list(dict.fromkeys(int(x) for x in item_ids or ()))
    if not ids or len(ids) > MAX_LABELS:
        raise DomainError("bad_payload", f"Zadaj 1 až {MAX_LABELS} artiklov")
    p = {}
    rows = {r.id: r for r in c.all(f"""
SELECT i.id, i.sku, i.name, (SELECT MIN(b.barcode) FROM {S}.item_barcode b WHERE b.item_id = i.id) AS barcode
  FROM {S}.item i WHERE i.id IN ({in_list('i', ids, p)})""", p)}
    missing = [x for x in ids if x not in rows]
    if missing:
        raise DomainError("not_found", f"Artikle neexistujú: {', '.join(map(str, missing[:20]))}")
    return [Label(rows[i].sku, [Line(rows[i].sku, 11, True), Line(rows[i].name, 8, wrap=2),
                                Line(rows[i].barcode or "", 7)]) for i in ids]


def location_labels(c, warehouse_id, codes=None, prefix=None):
    """QR štítky lokácií skladu (police, miesta): zadané kódy v ich poradí, inak všetky aktívne lokácie (nie
    nálepky) podľa kódu, voliteľne iba s kódom začínajúcim prefix. QR = kód lokácie, veľký kód, názov zóny."""
    p = {"w": warehouse_id}
    where = "l.warehouse_id = %(w)s AND l.kind <> 'tag'"
    if codes:
        codes = _codes(codes)
        where += f" AND l.code IN ({in_list('c', codes, p)})"
    else:
        where += " AND l.is_active = %(t)s"
        p["t"] = True
        if prefix:
            where += " AND l.code LIKE %(pre)s"
            p["pre"] = normalize_code(prefix).replace("%", "").replace("_", "") + "%"
    rows = c.all(f"""
SELECT l.code, z.name AS zone FROM {S}.location l LEFT JOIN {S}.zone z ON z.id = l.zone_id
 WHERE {where} ORDER BY l.code""", p)
    if codes:
        found = {r.code: r for r in rows}
        missing = [x for x in codes if x not in found]
        if missing:
            raise DomainError("not_found", f"Lokácie nie sú v sklade: {', '.join(missing[:20])}",
                              data={"codes": missing})
        rows = [found[x] for x in codes]
    if not rows:
        raise DomainError("not_found", "Žiadna lokácia na tlač")
    if len(rows) > MAX_LABELS:
        raise DomainError("bad_payload", f"Najviac {MAX_LABELS} štítkov naraz — zúž výber (prefix)")
    return [Label(r.code, [Line(r.code, 20, True), Line(r.zone or "", 8)]) for r in rows]
