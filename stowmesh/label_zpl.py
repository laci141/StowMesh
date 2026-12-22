"""Z88: a laid-out label (label_layout.Layout) as ZPL II for Zebra and compatible thermal printers. Text in UTF-8 (^CI28)
with the scalable font 0, codes by the printer itself (^BC Code 128 / GS1-128, ^BX Data Matrix, ^BQ QR)."""
from .barcodes import gs1_flat
from .label_layout import Bars, Box, Matrix, Rule, Text

_ALIGN = {"left": "L", "center": "C", "right": "R"}


def _esc(text):
    """Field data for ^FH\\: the control characters ^ ~ and the backslash as hex."""
    return str(text).replace("\\", "\\5C").replace("^", "\\5E").replace("~", "\\7E")


def label(lay):
    """One label as a ^XA … ^XZ block."""
    d = lay.dpi / 25.4                       # dots per mm

    def p(v):
        return max(0, round(v * d))

    out = ["^XA", "^CI28", f"^PW{p(lay.width)}", f"^LL{p(lay.height)}", "^LH0,0"]
    for it in lay.items:
        if isinstance(it, Text):
            h = max(10, p(it.size))
            w = max(8, round(h * 0.9))
            rev = "^FR" if it.invert else ""
            passes = (0, 1) if it.bold and not it.invert else (0,)
            for dx in passes:
                out.append(f"^FO{p(it.x) + dx},{p(it.y)}^A0N,{h},{w}^FB{p(it.width)},1,0,{_ALIGN[it.align]}"
                           f"{rev}^FH\\^FD{_esc(it.text)}^FS")
        elif isinstance(it, Bars):
            mod = max(1, round(it.module * d))
            h = max(1, p(it.height))
            mode = "D" if it.gs1 else "A"
            out.append(f"^FO{p(it.x)},{p(it.y)}^BY{mod},3,{h}^BCN,{h},{'Y' if it.human else 'N'},N,N,{mode}"
                       f"^FH\\^FD{_esc(it.data)}^FS")
        elif isinstance(it, Matrix):
            mod = max(1, round(it.module * d))
            if it.symbology == "qr":
                out.append(f"^FO{p(it.x)},{p(it.y)}^BQN,2,{min(mod, 10)}^FH\\^FDMA,{_esc(it.data)}^FS")
            elif it.symbology == "gs1-datamatrix":
                # '#' as the ^BX escape character: it is outside the GS1 character set, so no value can contain it
                data = "#1" + "".join("#1" if x is None else x for x in gs1_flat(it.data))
                out.append(f"^FO{p(it.x)},{p(it.y)}^BXN,{mod},200,,,,#^FH\\^FD{_esc(data)}^FS")
            else:
                out.append(f"^FO{p(it.x)},{p(it.y)}^BXN,{mod},200^FH\\^FD{_esc(it.data)}^FS")
        elif isinstance(it, Rule):
            t = max(1, p(it.thickness))
            x1, y1, x2, y2 = p(it.x), p(it.y), p(it.x2), p(it.y2)
            if y1 == y2 or x1 == x2:
                out.append(f"^FO{min(x1, x2)},{min(y1, y2)}^GB{max(abs(x2 - x1), t)},{max(abs(y2 - y1), t)},{t}^FS")
            else:
                lean = "R" if (x2 - x1) * (y2 - y1) < 0 else "L"
                out.append(f"^FO{min(x1, x2)},{min(y1, y2)}^GD{abs(x2 - x1)},{abs(y2 - y1)},{t},B,{lean}^FS")
        elif isinstance(it, Box):
            w, h = max(1, p(it.w)), max(1, p(it.h))
            t = min(w, h) if it.fill else max(1, p(it.thickness))
            out.append(f"^FO{p(it.x)},{p(it.y)}^GB{w},{h},{min(t, w, h)}^FS")
    out.append("^XZ")
    return "\n".join(out) + "\n"


def document(layouts):
    """More labels for one print job."""
    return "".join(label(x) for x in layouts)
