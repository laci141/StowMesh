"""The space model in CSV (docs/behaviour.md 3.5): one table per part of the model, the same content as JSON.

Parts: travel_modes, spaces, nodes, edges, locations. The first row = a header with column names (any
order, missing columns = empty). The separator is recognized from the header (; , or tab), with ";"
or tab a decimal comma may be written. Inner parameters of an area are separate columns (step_m …),
travel modes of an edge are separated by a comma, yes/no = 1/0 (also accepts true/false, ano/nie, x).
"""
import csv
import io

from .space import INNER_PARAMS, _bad

COLUMNS = {
    "travel_modes": ["code", "name", "speed_mps"],
    "spaces": ["code", "name", "level", "parent", "inner_rule", "stop_s", *INNER_PARAMS],
    "nodes": ["code", "space", "kind", "entry", "transfer_s", "x", "y", "z"],
    "edges": ["from", "to", "meters", "seconds", "one_way", "modes"],
    "locations": ["code", "space", "node", "x", "y", "z"],
}
_NUM = {"speed_mps", "stop_s", "transfer_s", "x", "y", "z", "meters", "seconds",
        *(k for k, v in INNER_PARAMS.items() if v == "num")}
_BOOL = {"entry", "one_way"}
_TRUE, _FALSE = {"1", "true", "ano", "áno", "yes", "x"}, {"0", "false", "nie", "no", ""}


def to_csv(model, delimiter=";"):
    """A model in the shape of export_model → {part: CSV text}. A decimal point, numbers without a needless ".0"."""
    out = {}
    for part, cols in COLUMNS.items():
        buf = io.StringIO()
        wr = csv.writer(buf, delimiter=delimiter, lineterminator="\n")
        wr.writerow(cols)
        for row in model.get(part) or []:
            flat = {**row, **(row.get("inner_params") or {})}
            wr.writerow([_cell(flat.get(k)) for k in cols])
        out[part] = buf.getvalue()
    return out


def _cell(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, float):
        return str(int(v)) if v.is_integer() else repr(v)
    if isinstance(v, (list, tuple)):
        return ",".join(map(str, v))
    return str(v)


def from_csv(parts):
    """{part: CSV text} → a model for import_space_model; all shape errors at once (bad_space)."""
    errors, model = [], {}
    if not isinstance(parts, dict):
        raise _bad("CSV model: an object part: CSV text")
    for part in set(parts) - set(COLUMNS):
        errors.append(f"unknown CSV part {part} (allowed {', '.join(COLUMNS)})")
    for part, cols in COLUMNS.items():
        text = parts.get(part)
        if not text or not str(text).strip():
            continue
        text = str(text).lstrip("\ufeff")
        head = text.splitlines()[0]
        delim = max(";,\t", key=head.count)
        rows = list(csv.reader(io.StringIO(text), delimiter=delim))
        header = [h.strip() for h in rows[0]]
        bad = [h for h in header if h not in cols]
        if bad:
            errors.append(f"{part}: unknown columns {', '.join(bad)} (allowed {', '.join(cols)})")
            continue
        items = []
        for i, r in enumerate(rows[1:], 2):
            if not any(x.strip() for x in r):
                continue
            if len(r) > len(header):
                errors.append(f"{part} row {i}: more values than columns")
                continue
            item, params = {}, {}
            for h, v in zip(header, r):
                v = v.strip()
                if h in _BOOL:
                    if v.lower() not in _TRUE | _FALSE:
                        errors.append(f"{part} row {i}: {h} = {v!r} (1/0)")
                    item[h] = v.lower() in _TRUE
                    continue
                if v == "":
                    continue
                if h in _NUM and delim != ",":
                    v = v.replace(",", ".")
                if part == "spaces" and h in INNER_PARAMS:
                    params[h] = v
                else:
                    item[h] = v
            if params:
                item["inner_params"] = params
            items.append(item)
        model[part] = items
    if errors:
        raise _bad("The CSV model has {n} errors", errors, n=len(errors))
    return model
