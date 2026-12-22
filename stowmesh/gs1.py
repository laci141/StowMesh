"""GS1 data in a scanned code (review v19 #2 A11): element strings of GS1-128, GS1 DataMatrix/QR and DataBar with the
separator GS (FNC1) kept, the human-readable form with brackets "(01)…(17)…" and GS1 Digital Link URLs.

Application identifiers come in any order (AI 17 or 10 before 01, a carton (02)+(37), a pallet SSCC (00)). A variable
length AI ends at GS or at the end of the code; without GS the rest of the code is its value, so nothing is guessed.
parse() returns {gtin, lot, expiry, serial, count, sscc} or None when the code is not GS1 data.
"""
import calendar
import re
from datetime import date
from urllib.parse import parse_qsl, unquote, urlsplit

GS = "\x1d"
# AI → (fixed length of the value, or None = variable up to the maximum, maximum)
_AI = {"00": (18, 18), "01": (14, 14), "02": (14, 14), "03": (14, 14), "10": (None, 20), "11": (6, 6), "12": (6, 6),
       "13": (6, 6), "15": (6, 6), "16": (6, 6), "17": (6, 6), "20": (2, 2), "21": (None, 20), "22": (None, 20),
       "235": (None, 28), "240": (None, 30), "241": (None, 30), "242": (None, 6), "250": (None, 30), "251": (None, 30),
       "253": (None, 30), "254": (None, 20), "30": (None, 8), "37": (None, 8), "400": (None, 30), "401": (None, 30),
       "402": (17, 17), "403": (None, 30), "420": (None, 20), "421": (None, 12), "422": (3, 3), "4321": (1, 1),
       **{f"41{i}": (13, 13) for i in range(8)}, **{f"{n}{d}": (6, 6) for n in range(310, 370) for d in range(10)},
       "7003": (10, 10), "8005": (6, 6), "8008": (None, 12), "90": (None, 30), **{f"9{i}": (None, 90) for i in range(1, 10)}}
_GS1_AIM = ("]C1", "]d2", "]Q3", "]e0", "]J1")
_AIM = re.compile(r"^\][A-Za-z][0-9A-Za-z]")
_HRI = re.compile(r"\((\d{2,4})\)([^()]*)")
_DL_KEYS = {"00", "01", "02", "10", "17", "21", "22", "37", "414", "8004"}


def _mod10(s):
    total = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(s[:-1])))
    return (10 - total % 10) % 10 == int(s[-1])


def _ai_at(s, i):
    for n in (2, 3, 4):
        if s[i:i + n] in _AI:
            return s[i:i + n]
    return None


def _element_string(s):
    """[(ai, value)] of an element string with GS, or None when it does not parse to the end."""
    out, i = [], 0
    while i < len(s):
        if s[i] == GS:
            i += 1
            continue
        ai = _ai_at(s, i)
        if ai is None:
            return None
        i += len(ai)
        fixed, most = _AI[ai]
        if fixed:
            value = s[i:i + fixed]
            if len(value) != fixed:
                return None
        else:
            end = s.find(GS, i)
            value = s[i:end if end >= 0 else len(s)]
            if not value or len(value) > most:
                return None
        out.append((ai, value))
        i += len(value)
    return out


def _digital_link(s):
    u = urlsplit(s)
    parts = [unquote(x) for x in u.path.split("/") if x]
    pairs = []
    for k in range(len(parts) - 1):
        if parts[k] in ("00", "01", "02", "414", "8004") and parts[k + 1].isdigit():
            pairs = list(zip(parts[k::2], parts[k + 1::2]))
            break
    if not pairs:
        return None
    pairs += [(k, v) for k, v in parse_qsl(u.query) if k in _DL_KEYS]
    return pairs


def _expiry(v):
    if not (len(v) == 6 and v.isdigit()):
        return None
    yy, mm, dd = int(v[:2]), int(v[2:4]), int(v[4:])
    year = 2000 + yy if yy < 51 else 1900 + yy          # GS1 General Specifications 7.12 (the sliding window, simplified)
    if not 1 <= mm <= 12:
        return None
    last = calendar.monthrange(year, mm)[1]
    if dd > last:
        return None
    return date(year, mm, dd or last).isoformat()       # day 00 = the end of the month


def _result(pairs):
    d = dict(pairs)
    gtin = d.get("01") or d.get("02")
    sscc = d.get("00")
    # a GTIN needs digits only, not its check digit: it is compared exactly with the item's codes, and a code of the ERP
    # with a wrong check digit was always found this way; an SSCC (only told, never matched) must be valid
    if gtin is not None and not gtin.isdigit():
        return None
    if sscc is not None and not (sscc.isdigit() and _mod10(sscc)):
        return None
    if gtin is None and sscc is None:
        return None
    count = d.get("37") or d.get("30")
    return {"gtin": gtin, "lot": d.get("10"), "expiry": _expiry(d["17"]) if "17" in d else None,
            "serial": d.get("21"), "count": int(count) if count and count.isdigit() else None, "sscc": sscc}


def parse(code):
    """GS1 data of a scanned code or None (see the module)."""
    s = "".join(ch for ch in str(code).strip() if ch >= " " or ch == GS)
    if s.lower().startswith(("http://", "https://")):
        pairs = _digital_link(s)
        return _result(pairs) if pairs else None
    aim = _AIM.match(s)
    gs1_aim = bool(aim) and aim.group(0) in _GS1_AIM
    if aim:
        s = s[aim.end():]
    if s.startswith("("):
        pairs = _HRI.findall(s)
        if not pairs or "".join(f"({a}){v}" for a, v in pairs) != s:
            return None
        return _result([(a, v.strip()) for a, v in pairs])
    if aim and not gs1_aim:
        return None
    if s.startswith(GS):
        s = s[1:]
    if not s.isascii() or (not gs1_aim and GS not in s and s.isdigit() and len(s) in (8, 11, 12, 13, 14)):
        return None                                      # a plain EAN/UPC/GTIN, not an element string
    pairs = _element_string(s)
    if pairs is None and s[:2] == "01" and s[2:16].isdigit() and len(s) >= 16:
        pairs = [("01", s[2:16])]   # the rest does not parse (a printer without GS): the leading GTIN as always
    return _result(pairs) if pairs else None


def gtin_of_upc11(s):
    """An 11-digit UPC-A without its leading zero (some scanners drop it) as GTIN-14 — only with a valid check digit."""
    if len(s) == 11 and s.isascii() and s.isdigit() and _mod10("000" + s):
        return "000" + s
    return None
