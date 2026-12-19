"""Z88: label templates made of blocks (JSON). A template is laid out for one label and its data into primitives in mm
(text lines, bars, matrices, lines, boxes) that label_zpl turns into ZPL for a thermal printer and labels_pdf into a PDF
page. The same layout goes to both, so the PDF preview shows what the printer prints.

Template:
  {"kind": "parcel", "name": "…", "size_mm": [100, 150], "decimal": ",", "defs": {"address": [blocks]},
   "blocks": [blocks], "match": {"order.carrier": "DPD"}}
kind = the data the label prints; "match" (optional) is used by printing.py to choose among variants of one kind.
Block (positions in mm from the top left corner of the label, or of the group it is in):
  text   {"type": "text", "at": [x, y], "text": "To: {ship_to.name}", "height": 4, "width": 60, "lines": 2,
          "align": "left|center|right", "bold": false, "invert": false}
  code   {"type": "code", "at": [x, y], "symbology": "qr|datamatrix|gs1-datamatrix|code128|gs1-128",
          "data": "{parcel.sscc}", "module": 0.5, "height": 15, "width": 80, "human": true}
  line   {"type": "line", "at": [x, y], "to": [x2, y2], "thickness": 0.3}
  box    {"type": "box", "at": [x, y], "size": [w, h], "thickness": 0.3, "fill": false}
  group  {"type": "group", "at": [x, y], "blocks": [blocks]}       — moving the group moves everything in it
  use    {"type": "use", "at": [x, y], "def": "address"}           — a group from "defs" of the template
Every block may have "if": "field" (only when the field is not empty) or "unless": "field" (only when empty).
Text and data take fields in braces with optional filters: {order.date|date}, {order.weight_kg|num:1},
{ship_to.name|upper}, {order.note|max:40}; a missing field is empty; {{ and }} are literal braces.
"""
import datetime as dt
import json
import re
from dataclasses import dataclass, field
from decimal import Decimal

import segno

from . import barcodes
from .i18n import Msg
from .labels_pdf import _Enc

KINDS = ("parcel", "item", "location", "tag")
SYMBOLOGIES = ("qr", "datamatrix", "gs1-datamatrix", "code128", "gs1-128")
TYPES = ("text", "code", "line", "box", "group", "use")
MAX_BLOCKS = 300
LEADING = 1.15                     # line height = font height × LEADING


class TemplateError(ValueError):
    pass


@dataclass
class Text:
    x: float
    y: float                       # top of the line
    width: float
    size: float                    # font height in mm
    text: str
    bold: bool = False
    align: str = "left"
    invert: bool = False


@dataclass
class Bars:
    x: float
    y: float
    module: float                  # mm per module (a whole number of printer dots)
    height: float
    widths: list[int]
    data: str
    gs1: bool
    human: bool


@dataclass
class Matrix:
    x: float
    y: float
    module: float
    rows: list[list[int]]
    data: str
    symbology: str                 # qr | datamatrix | gs1-datamatrix


@dataclass
class Rule:
    x: float
    y: float
    x2: float
    y2: float
    thickness: float


@dataclass
class Box:
    x: float
    y: float
    w: float
    h: float
    thickness: float
    fill: bool = False


@dataclass
class Layout:
    width: float
    height: float
    dpi: int
    items: list = field(default_factory=list)
    decimal: str = "."


# ---------------------------------------------------------------- template check

def _num(v, where, name, lo, hi, default=None):
    if v is None:
        if default is None:
            raise TemplateError(Msg("{where}: {name} is missing", where=where, name=name))
        return default
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
        raise TemplateError(Msg("{where}: {name} must be a number {lo}–{hi}", where=where, name=name, lo=lo, hi=hi))
    return float(v)


def _point(v, where, name):
    if not isinstance(v, (list, tuple)) or len(v) != 2:
        raise TemplateError(Msg("{where}: {name} must be [x, y] in mm", where=where, name=name))
    return _num(v[0], where, name, -1000, 1000), _num(v[1], where, name, -1000, 1000)


_ALLOWED = {
    "text": {"text", "height", "width", "lines", "align", "bold", "invert"},
    "code": {"symbology", "data", "module", "height", "width", "human"},
    "line": {"to", "thickness"},
    "box": {"size", "thickness", "fill"},
    "group": {"blocks"},
    "use": {"def"},
}


def _check_blocks(blocks, where, defs, depth, count):
    if not isinstance(blocks, list):
        raise TemplateError(Msg("{where}: blocks must be a list", where=where))
    if depth > 6:
        raise TemplateError(Msg("{where}: groups nested too deep", where=where))
    for i, b in enumerate(blocks):
        w = f"{where}[{i}]"
        if not isinstance(b, dict):
            raise TemplateError(Msg("{where}: a block must be an object", where=w))
        t = b.get("type")
        if t not in TYPES:
            raise TemplateError(Msg("{where}: unknown type {type} (text, code, line, box, group, use)", where=w,
                                    type=t))
        extra = set(b) - _ALLOWED[t] - {"type", "at", "if", "unless", "note"}
        if extra:
            raise TemplateError(Msg("{where}: unknown keys {keys}", where=w, keys=", ".join(sorted(extra))))
        _point(b.get("at", [0, 0]), w, "at")
        for k in ("if", "unless"):
            if k in b and not isinstance(b[k], str):
                raise TemplateError(Msg("{where}: {name} must be a field name", where=w, name=k))
        count[0] += 1
        if count[0] > MAX_BLOCKS:
            raise TemplateError(Msg("A template has at most {n} blocks", n=MAX_BLOCKS))
        if t == "text":
            if not isinstance(b.get("text"), str):
                raise TemplateError(Msg("{where}: text is missing", where=w))
            _num(b.get("height"), w, "height", 1, 100, 3)
            _num(b.get("width"), w, "width", 1, 1000, 1)
            _num(b.get("lines"), w, "lines", 1, 20, 1)
            if b.get("align", "left") not in ("left", "center", "right"):
                raise TemplateError(Msg("{where}: align is left, center or right", where=w))
        elif t == "code":
            if b.get("symbology") not in SYMBOLOGIES:
                raise TemplateError(Msg("{where}: symbology is one of {list}", where=w, list=", ".join(SYMBOLOGIES)))
            if not isinstance(b.get("data"), str):
                raise TemplateError(Msg("{where}: data is missing", where=w))
            _num(b.get("module"), w, "module", 0.1, 5, 0.5)
            _num(b.get("height"), w, "height", 2, 300, 10)
            _num(b.get("width"), w, "width", 5, 1000, 5)
        elif t == "line":
            _point(b.get("to"), w, "to")
            _num(b.get("thickness"), w, "thickness", 0.1, 20, 0.3)
        elif t == "box":
            if not isinstance(b.get("size"), (list, tuple)) or len(b["size"]) != 2:
                raise TemplateError(Msg("{where}: size must be [width, height] in mm", where=w))
            _num(b["size"][0], w, "size", 0.1, 1000)
            _num(b["size"][1], w, "size", 0.1, 1000)
            _num(b.get("thickness"), w, "thickness", 0.1, 100, 0.3)
        elif t == "group":
            _check_blocks(b.get("blocks"), w + ".blocks", defs, depth + 1, count)
        elif t == "use":
            if b.get("def") not in defs:
                raise TemplateError(Msg("{where}: unknown def {name}", where=w, name=b.get("def")))


def check(template):
    """A template (dict or JSON text) checked and normalised; TemplateError says where the mistake is."""
    if isinstance(template, (str, bytes)):
        try:
            template = json.loads(template)
        except ValueError as e:
            raise TemplateError(Msg("The template is not valid JSON: {err}", err=str(e))) from None
    if not isinstance(template, dict):
        raise TemplateError(Msg("The template must be a JSON object"))
    extra = set(template) - {"kind", "name", "size_mm", "decimal", "defs", "blocks", "note", "match"}
    if extra:
        raise TemplateError(Msg("Unknown keys of the template: {keys}", keys=", ".join(sorted(extra))))
    if template.get("decimal", ".") not in (".", ","):
        raise TemplateError(Msg("decimal is \".\" or \",\""))
    if template.get("kind") not in KINDS:
        raise TemplateError(Msg("kind is one of {list}", list=", ".join(KINDS)))
    size = template.get("size_mm")
    if not isinstance(size, (list, tuple)) or len(size) != 2:
        raise TemplateError(Msg("size_mm must be [width, height] in mm"))
    _num(size[0], "size_mm", "width", 10, 300)
    _num(size[1], "size_mm", "height", 10, 1000)
    defs = template.get("defs") or {}
    if not isinstance(defs, dict):
        raise TemplateError(Msg("defs must be an object of named block lists"))
    count = [0]
    for name, blocks in defs.items():
        _check_blocks(blocks, f"defs.{name}", defs, 1, count)
    _check_blocks(template.get("blocks"), "blocks", defs, 0, count)
    return template


# ---------------------------------------------------------------- fields

_FIELD = re.compile(r"\{\{|\}\}|\{([A-Za-z_][\w.]*)((?:\|[a-z]+(?::[^|}]*)?)*)\}")


def lookup(data, path):
    v = data
    for part in path.split("."):
        if isinstance(v, dict):
            v = v.get(part)
        else:
            return None
    return v


def _plain(v, decimal="."):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "X" if v else ""
    if isinstance(v, Decimal):
        return f"{v.normalize():f}".replace(".", decimal)
    if isinstance(v, float):
        return f"{v:g}".replace(".", decimal)
    if isinstance(v, dt.datetime):
        return f"{v.day}. {v.month}. {v.year} {v.hour}:{v.minute:02d}"
    if isinstance(v, dt.date):
        return f"{v.day}. {v.month}. {v.year}"
    if isinstance(v, (list, tuple)):
        return " ".join(_plain(x, decimal) for x in v if _plain(x, decimal))
    return str(v)


def _filter(v, name, arg, decimal):
    if name == "date":
        if isinstance(v, dt.datetime):
            v = v.date()
        return _plain(v)
    if name == "num":
        try:
            n = Decimal(str(v))
            places = max(0, min(int(arg or 0), 6))
        except Exception:
            return _plain(v, decimal)
        return f"{n:.{places}f}".replace(".", decimal)
    if name == "upper":
        return _plain(v, decimal).upper()
    if name == "lower":
        return _plain(v, decimal).lower()
    if name == "max":
        s = _plain(v, decimal)
        n = int(arg or 0)
        return s if n <= 0 or len(s) <= n else s[:max(n - 1, 0)] + "…"
    raise TemplateError(Msg("Unknown filter {name} (date, num, upper, lower, max)", name=name))


def fill(text, data, decimal="."):
    """Fields in braces replaced by the data of the label."""
    def one(m):
        tok = m.group(0)
        if tok in ("{{", "}}"):
            return tok[0]
        v = lookup(data, m.group(1))
        filters = [f for f in m.group(2).split("|") if f]
        if not filters:
            return _plain(v, decimal)
        for f in filters:
            name, _, arg = f.partition(":")
            v = _filter(v, name, arg, decimal)
        return v
    return _FIELD.sub(one, text)


def _present(data, path):
    v = lookup(data, path)
    return _plain(v).strip() != ""


# ---------------------------------------------------------------- layout

def _dot(dpi):
    return 25.4 / dpi


def _wrap(enc, para, size, bold, width):
    words, out, cur = para.split(), [], ""
    for wd in words:
        t = f"{cur} {wd}".strip()
        if cur and _w(enc, t, size, bold) > width:
            out.append(cur)
            cur = wd
        else:
            cur = t
    out.append(cur)
    return out


def _w(enc, text, size, bold):
    return sum(enc.width(ch, size, bold) for ch in text)


def _shorten(enc, text, size, bold, width):
    if _w(enc, text, size, bold) <= width:
        return text
    while text and _w(enc, text + "…", size, bold) > width:
        text = text[:-1]
    return text.rstrip() + "…"


def fit_text(enc, text, size, bold, width, lines):
    """Lines of a text block: paragraphs (\\n) wrapped by words to the width, the font shrinks at most to 60 %,
    then the last allowed line ends with an ellipsis. Returns (lines, font height)."""
    paras = [" ".join(p.split()) for p in text.split("\n")]
    paras = [p for p in paras if p] or [""]
    s, low = size, size * 0.6
    while True:
        out = [ln for p in paras for ln in (_wrap(enc, p, s, bold, width) if lines > 1 else [p])]
        if len(out) <= lines and all(_w(enc, ln, s, bold) <= width for ln in out):
            return out, s
        if s <= low:
            break
        s = max(low, s * 0.95)
    keep = out[:lines]
    if len(out) > lines:
        keep[-1] = keep[-1] + " " + " ".join(out[lines:])
    return [_shorten(enc, ln, s, bold, width) for ln in keep], s


def _qr_rows(data):
    """QR rows with a quiet zone of 2 modules (a phone camera needs it; the scanner reads it either way)."""
    return [[1 if v else 0 for v in row] for row in segno.make_qr(data, error="m").matrix_iter(scale=1, border=2)]


def _blocks(lay, enc, blocks, defs, data, ox, oy, right):
    dot = _dot(lay.dpi)
    for b in blocks:
        if "if" in b and not _present(data, b["if"]):
            continue
        if "unless" in b and _present(data, b["unless"]):
            continue
        ax, ay = b.get("at", [0, 0])
        x, y = ox + ax, oy + ay
        t = b["type"]
        if t == "group":
            _blocks(lay, enc, b["blocks"], defs, data, x, y, right)
        elif t == "use":
            _blocks(lay, enc, defs[b["def"]], defs, data, x, y, right)
        elif t == "text":
            size = float(b.get("height", 3))
            width = float(b.get("width") or max(right - x, 1))
            bold = bool(b.get("bold"))
            text = fill(b["text"], data, lay.decimal)
            if not text.strip() and not b.get("invert"):
                continue
            rows, s = fit_text(enc, text, size, bold, width, int(b.get("lines", 1)))
            if b.get("invert"):
                lay.items.append(Box(x, y, width, len(rows) * s * LEADING, 0, True))
            for i, row in enumerate(rows):
                lay.items.append(Text(x, y + i * s * LEADING, width, s, row, bold, b.get("align", "left"),
                                      bool(b.get("invert"))))
        elif t == "code":
            value = fill(b["data"], data, lay.decimal).strip()
            if not value:
                continue
            sym = b["symbology"]
            try:
                if sym in ("code128", "gs1-128"):
                    widths = barcodes.code128_bars(value, gs1=sym == "gs1-128")
                    if "width" in b:
                        dots = max(1, int(float(b["width"]) / dot / sum(widths)))
                    else:
                        dots = max(1, round(float(b.get("module", 0.33)) / dot))
                    lay.items.append(Bars(x, y, dots * dot, float(b.get("height", 10)), widths, value,
                                          sym == "gs1-128", bool(b.get("human", True))))
                else:
                    rows = _qr_rows(value) if sym == "qr" else barcodes.datamatrix(value, gs1=sym == "gs1-datamatrix")
                    if "width" in b:
                        dots = max(1, int(float(b["width"]) / dot / len(rows[0])))
                    else:
                        dots = max(1, round(float(b.get("module", 0.5)) / dot))
                    lay.items.append(Matrix(x, y, dots * dot, rows, value, sym))
            except ValueError as e:
                raise TemplateError(Msg("Code {sym} cannot carry {value}: {err}", sym=sym, value=value[:40],
                                        err=str(e))) from None
        elif t == "line":
            tx, ty = b["to"]
            lay.items.append(Rule(x, y, ox + tx, oy + ty, float(b.get("thickness", 0.3))))
        elif t == "box":
            w, h = b["size"]
            lay.items.append(Box(x, y, float(w), float(h), float(b.get("thickness", 0.3)), bool(b.get("fill"))))


def layout(template, data, dpi=203):
    """One label: the checked template filled with the data → Layout of primitives in mm."""
    template = check(template)
    w, h = (float(v) for v in template["size_mm"])
    lay = Layout(w, h, int(dpi), decimal=template.get("decimal", "."))
    _blocks(lay, _Enc(), template["blocks"], template.get("defs") or {}, data, 0.0, 0.0, w)
    return lay
