"""Z76: a PDF with labels for a usual printer — an A4 sheet split into columns × rows (a sheet of stickers), on every
label a QR code (vector, readable by the scanner and a phone camera) and lines of text. Without a PDF library: Helvetica fonts from the
base 14 (they need not be embedded), characters outside ASCII through an own encoding (Differences, glyph names ccaron …)."""
import unicodedata
import zlib
from dataclasses import dataclass, field

import segno

from .i18n import Msg

PT = 72 / 25.4                     # points per millimetre
A4 = (210.0, 297.0)
MAX_LABELS = 1000

# Helvetica widths (AFM, thousandths of an em) for ASCII 32–126; bold is counted 6 % wider
_W = [278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333, 278, 278] + [556] * 10 + [
    278, 278, 584, 584, 584, 556, 1015, 667, 667, 722, 722, 667, 611, 778, 722, 278, 500, 667, 556, 833, 722, 778,
    667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 278, 278, 278, 469, 556, 333, 556, 556, 500, 556, 556,
    278, 556, 556, 222, 222, 500, 222, 833, 556, 556, 556, 556, 333, 500, 278, 556, 500, 722, 500, 500, 500, 334,
    260, 334, 584]
_ACCENT = {"CARON": "caron", "ACUTE": "acute", "GRAVE": "grave", "CIRCUMFLEX": "circumflex", "DIAERESIS": "dieresis",
           "RING ABOVE": "ring", "TILDE": "tilde", "CEDILLA": "cedilla", "OGONEK": "ogonek", "DOUBLE ACUTE": "hungarumlaut",
           "DOT ABOVE": "dotaccent", "BREVE": "breve", "MACRON": "macron"}
_SPECIAL = {"ß": "germandbls", "ł": "lslash", "Ł": "Lslash", "ø": "oslash", "Ø": "Oslash", "€": "Euro",
            "–": "endash", "—": "emdash", "„": "quotedblbase", "“": "quotedblleft", "”": "quotedblright",
            "‚": "quotesinglbase", "‘": "quoteleft", "’": "quoteright", "…": "ellipsis", "°": "degree",
            "×": "multiply", "·": "periodcentered", "±": "plusminus", "§": "section", "²": "twosuperior",
            "³": "threesuperior", "µ": "mu", "\u00a0": "space"}


def _glyph(ch):
    """Glyph name for a character outside ASCII (a Latin letter with a diacritic), otherwise None."""
    if ch in _SPECIAL:
        return _SPECIAL[ch]
    name = unicodedata.name(ch, "")
    for small, prefix in (("LATIN SMALL LETTER ", True), ("LATIN CAPITAL LETTER ", False)):
        if name.startswith(small):
            base, _, acc = name[len(small):].partition(" WITH ")
            if len(base) == 1 and acc in _ACCENT:
                return (base.lower() if prefix else base) + _ACCENT[acc]
    return None


def _ascii(ch):
    """Replacement of a character the font does not have: the letter without the diacritic, otherwise a question mark."""
    s = unicodedata.normalize("NFKD", ch).encode("ascii", "ignore").decode()
    return s or "?"


@dataclass
class Line:
    text: str
    size: float = 9.0            # body
    bold: bool = False
    wrap: int = 1                # at most this many lines a long text wraps to (e.g. an item name)


@dataclass
class Label:
    qr: str | None               # content of the QR (None = a label without a QR)
    lines: list[Line] = field(default_factory=list)


class _Enc:
    """Encoding of text into font bytes: ASCII stays, other characters get codes 128–255 (Differences)."""

    def __init__(self):
        self.codes, self.names = {}, []

    def char(self, ch):
        if " " <= ch <= "~":
            return [ord(ch)]
        if ch in self.codes:
            return [self.codes[ch]]
        g = _glyph(ch)
        if g is None or len(self.names) >= 128:
            return [ord(x) if " " <= x <= "~" else ord("?") for x in _ascii(ch)]
        self.codes[ch] = 128 + len(self.names)
        self.names.append(g)
        return [self.codes[ch]]

    def width(self, ch, size, bold):
        """Width of a character in points (a character with a diacritic as its base letter)."""
        base = ch if " " <= ch <= "~" else (_ascii(ch)[:1] or "?")
        w = _W[ord(base) - 32] if " " <= base <= "~" else 556
        return w * size / 1000 * (1.06 if bold else 1.0)

    def pdf_string(self, text):
        out = bytearray()
        for ch in text:
            for b in self.char(ch):
                out += b"\\%03o" % b if b > 126 or chr(b) in "()\\" else bytes([b])
        return b"(" + bytes(out) + b")"


def _fit(enc, text, size, bold, width, min_size=5.0):
    """Text to a width: first a smaller font (at most down to min_size), then shortening with an ellipsis."""
    text = " ".join(str(text).split())
    def w(t, s):
        return sum(enc.width(ch, s, bold) for ch in t)
    while size > min_size and w(text, size) > width:
        size = max(min_size, size - 0.5)
    if w(text, size) <= width:
        return text, size
    while text and w(text + "…", size) > width:
        text = text[:-1]
    return text.rstrip() + "…", size


def _lines(enc, ln, width):
    """A line of text to the width of the label: wrapping by words to at most ln.wrap lines (the font gets smaller at most
    to 2/3), the last line is shortened if needed."""
    words = " ".join(str(ln.text).split()).split(" ")
    if ln.wrap <= 1 or _fit(enc, " ".join(words), ln.size, ln.bold, width, ln.size)[0] == " ".join(words):
        return [_fit(enc, " ".join(words), ln.size, ln.bold, width)]
    size = ln.size
    while True:
        out, cur = [], ""
        for wd in words:
            t = f"{cur} {wd}".strip()
            if cur and sum(enc.width(ch, size, ln.bold) for ch in t) > width:
                out.append(cur)
                cur = wd
            else:
                cur = t
        out.append(cur)
        if len(out) <= ln.wrap or size <= ln.size * 2 / 3:
            break
        size -= 0.5
    head = out[:ln.wrap - 1]
    tail = " ".join(out[ln.wrap - 1:])
    return [_fit(enc, t, size, ln.bold, width, size) for t in head] + [_fit(enc, tail, size, ln.bold, width, size)]


def _qr_ops(data, x, y, side):
    """A QR code (always a full QR, not Micro QR — a phone camera often does not read that) as filled rectangles; the quiet zone
    of 2 modules is part of the side. Rows of continuous dark modules go as one rectangle."""
    rows = list(segno.make_qr(data, error="m").matrix_iter(scale=1, border=2))
    m = side / len(rows)
    ops = []
    for r, row in enumerate(rows):
        c = 0
        while c < len(row):
            if row[c]:
                start = c
                while c < len(row) and row[c]:
                    c += 1
                ops.append(f"{x + start * m:.3f} {y + side - (r + 1) * m:.3f} {(c - start) * m:.3f} {m:.3f} re")
            else:
                c += 1
    return ops + ["f"] if ops else []


def _stacked(enc, qr, ln, x0, y0, w, h, pad, ops):
    """A label with a QR and one line of text (an unused tag: only its code) on a roll label: the QR at the top in the
    middle, the text under it across the whole width and bigger. Only when the QR stays nearly as big as beside the text
    (at least 90 %) — otherwise False and the label is laid out with the text beside the QR."""
    beside = min(h - 2 * pad, w * 0.5)
    text, size = _fit(enc, ln.text, max(ln.size, h * 0.14), ln.bold, w - 2 * pad)
    side = min(h - 2 * pad - size * 1.2, w - 2 * pad)
    if size < ln.size or side < 0.9 * beside:
        return False
    ops += _qr_ops(qr, x0 + (w - side) / 2, y0 + h - pad - side, side)
    tw = sum(enc.width(ch, size, ln.bold) for ch in text)
    ops.append(f"BT /F{2 if ln.bold else 1} {size:.1f} Tf {x0 + (w - tw) / 2:.3f} {y0 + pad + size * 0.25:.3f} Td "
               + enc.pdf_string(text).decode("latin-1") + " Tj ET")
    return True


def render(labels, *, cols=3, rows=8, page=A4, margin=(5.0, 5.0), gap=(0.0, 0.0), border=False):
    """A PDF (bytes) with labels by rows from left to right. Dimensions in mm: page = (width, height) of the sheet, margin =
    (left/right, top/bottom), gap = space between labels (horizontal, vertical). border = a thin frame of the label
    (a test print on plain paper)."""
    if not 1 <= cols <= 20 or not 1 <= rows <= 40:
        raise ValueError(Msg("Labels on a sheet are 1–20 columns and 1–40 rows"))
    labels = list(labels)
    if len(labels) > MAX_LABELS:
        raise ValueError(Msg("At most {n} labels at once", n=MAX_LABELS))
    pw, ph = page
    lw = (pw - 2 * margin[0] - (cols - 1) * gap[0]) / cols
    lh = (ph - 2 * margin[1] - (rows - 1) * gap[1]) / rows
    if lw < 10 or lh < 8:
        raise ValueError(Msg("A label is smaller than 10 × 8 mm"))
    enc, per, pages = _Enc(), cols * rows, []
    for first in range(0, max(len(labels), 1), per):
        ops = ["0 g"]
        for i, lab in enumerate(labels[first:first + per]):
            c, r = i % cols, i // cols
            x0 = (margin[0] + c * (lw + gap[0])) * PT
            y0 = (ph - margin[1] - (r + 1) * lh - r * gap[1]) * PT
            w, h, pad = lw * PT, lh * PT, 1.5 * PT
            if border:
                ops.append(f"0.3 w {x0:.3f} {y0:.3f} {w:.3f} {h:.3f} re S")
            tx = x0 + pad
            texts = [ln for ln in lab.lines if str(ln.text).strip()]
            if lab.qr and len(texts) == 1 and _stacked(enc, lab.qr, texts[0], x0, y0, w, h, pad, ops):
                continue
            if lab.qr:
                side = min(h - 2 * pad, w * 0.5)
                ops += _qr_ops(lab.qr, x0 + pad, y0 + (h - side) / 2, side)
                tx = x0 + pad + side + pad
            avail = x0 + w - pad - tx
            if avail <= 0:
                continue
            fitted = [(t, s, ln.bold) for ln in lab.lines if str(ln.text).strip() for t, s in _lines(enc, ln, avail)]
            total = sum(s * 1.2 for _, s, _ in fitted)
            ty = y0 + (h + total) / 2
            for text, size, bold in fitted:
                ty -= size * 1.2
                if ty < y0:
                    break
                ops.append(f"BT /F{2 if bold else 1} {size:.1f} Tf {tx:.3f} {ty + size * 0.25:.3f} Td "
                           + enc.pdf_string(text).decode("latin-1") + " Tj ET")
        pages.append("\n".join(ops).encode("latin-1"))
    return _document(pages, enc.names, pw * PT, ph * PT)


def render_layouts(layouts):
    """Z88: labels laid out from templates (label_layout.Layout), one label per page of its own size — the preview of what
    the thermal printer prints, or a print on a label printer driven by PDF."""
    from .label_layout import Bars, Box, Matrix, Rule, Text
    layouts = list(layouts)
    if not layouts:
        raise ValueError(Msg("No label to print"))
    if len(layouts) > MAX_LABELS:
        raise ValueError(Msg("At most {n} labels at once", n=MAX_LABELS))
    enc, pages = _Enc(), []
    pw, ph = layouts[0].width, layouts[0].height
    for lay in layouts:
        H = lay.height
        ops = ["0 g 0 G"]

        def X(v):
            return v * PT

        def Y(v):
            return (H - v) * PT

        for it in lay.items:
            if isinstance(it, Box):
                if it.fill:
                    ops.append(f"{X(it.x):.3f} {Y(it.y + it.h):.3f} {X(it.w):.3f} {X(it.h):.3f} re f")
                else:
                    t = it.thickness
                    ops.append(f"{X(t):.3f} w {X(it.x + t / 2):.3f} {Y(it.y + it.h - t / 2):.3f} "
                               f"{X(max(it.w - t, 0)):.3f} {X(max(it.h - t, 0)):.3f} re S")
            elif isinstance(it, Rule):
                ops.append(f"{X(it.thickness):.3f} w 0 J {X(it.x):.3f} {Y(it.y):.3f} m {X(it.x2):.3f} {Y(it.y2):.3f} l S")
            elif isinstance(it, Text):
                size = it.size * PT
                tw = sum(enc.width(ch, size, it.bold) for ch in it.text)
                tx = X(it.x) + {"left": 0, "center": (X(it.width) - tw) / 2, "right": X(it.width) - tw}[it.align]
                ty = Y(it.y) - size * 0.8
                color = "1 g " if it.invert else ""
                ops.append(f"{color}BT /F{2 if it.bold else 1} {size:.2f} Tf {tx:.3f} {ty:.3f} Td "
                           + enc.pdf_string(it.text).decode("latin-1") + " Tj ET" + (" 0 g" if it.invert else ""))
            elif isinstance(it, Bars):
                x, rects = it.x, []
                for i, wd in enumerate(it.widths):
                    if i % 2 == 0:
                        rects.append(f"{X(x):.3f} {Y(it.y + it.height):.3f} {X(wd * it.module):.3f} {X(it.height):.3f} re")
                    x += wd * it.module
                ops += rects + ["f"]
                if it.human:
                    size = 2.5 * PT
                    tw = sum(enc.width(ch, size, False) for ch in it.data)
                    cx = X(it.x) + (X(x - it.x) - tw) / 2
                    ops.append(f"BT /F1 {size:.2f} Tf {cx:.3f} {Y(it.y + it.height) - size:.3f} Td "
                               + enc.pdf_string(it.data).decode("latin-1") + " Tj ET")
            elif isinstance(it, Matrix):
                m, rects = it.module, []
                for r, row in enumerate(it.rows):
                    c = 0
                    while c < len(row):
                        if row[c]:
                            s = c
                            while c < len(row) and row[c]:
                                c += 1
                            rects.append(f"{X(it.x + s * m):.3f} {Y(it.y + (r + 1) * m):.3f} {X((c - s) * m):.3f} "
                                         f"{X(m):.3f} re")
                        else:
                            c += 1
                if rects:
                    ops += rects + ["f"]
        pages.append(("\n".join(ops) + "\n").encode("latin-1"))
    return _document(pages, enc.names, pw * PT, ph * PT)


def _document(contents, glyphs, w, h):
    """Builds a PDF 1.4: catalogue, pages, two Helvetica fonts with the same encoding, page content compressed (Flate)."""
    diff = (b" /Differences [128 " + b" ".join(b"/" + g.encode() for g in glyphs) + b"]") if glyphs else b""
    enc = b"<< /Type /Encoding /BaseEncoding /WinAnsiEncoding" + diff + b" >>"
    objs = [None, None,
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding 5 0 R >>",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding 5 0 R >>",
            enc]
    kids = []
    for content in contents:
        data = zlib.compress(content)
        objs.append(b"<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(data) + data + b"\nendstream")
        objs.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %.2f %.2f] /Contents %d 0 R "
                    b"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> >>" % (w, h, len(objs)))
        kids.append(len(objs))
    objs[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objs[1] = b"<< /Type /Pages /Kids [" + b" ".join(b"%d 0 R" % k for k in kids) + b"] /Count %d >>" % len(kids)
    out, offsets = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"), []
    for n, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % n + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return bytes(out)
