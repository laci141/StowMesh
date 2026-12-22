"""Barcodes for label templates (Z88): Code 128 and GS1-128 as bar widths, Data Matrix (plain and GS1) as a module
matrix. QR codes come from segno. GS1 data is written with application identifiers in brackets: "(00)123…"."""
import re

from ppf.datamatrix import DataMatrix

# Code 128 patterns (bar/space widths) for values 0–105, stop = 106
_PATTERNS = (
    "212222 222122 222221 121223 121322 131222 122213 122312 132212 221213 221312 231212 112232 122132 122231 113222 "
    "123122 123221 223211 221132 221231 213212 223112 312131 311222 321122 321221 312212 322112 322211 212123 212321 "
    "232121 111323 131123 131321 112313 132113 132311 211313 231113 231311 112133 112331 132131 113123 113321 133121 "
    "313121 211331 231131 213113 213311 213131 311123 311321 331121 312113 312311 332111 314111 221411 431111 111224 "
    "111422 121124 121421 141122 141221 112214 112412 122114 122411 142112 142211 241211 221114 413111 241112 134111 "
    "111242 121142 121241 114212 124112 124211 411212 421112 421211 212141 214121 412121 111143 111341 131141 114113 "
    "114311 411113 411311 113141 114131 311141 411131 211412 211214 211232 2331112").split()
START_B, START_C, CODE_B, CODE_C, FNC1, STOP = 104, 105, 100, 99, 102, 106

# GS1 application identifiers with a predefined length (AI + data); the others end with FNC1 unless last
_FIXED = {"00": 20, "01": 16, "02": 16, "03": 16, "04": 18, "11": 8, "12": 8, "13": 8, "14": 8, "15": 8, "16": 8,
          "17": 8, "18": 8, "19": 8, "20": 4, "31": 10, "32": 10, "33": 10, "34": 10, "35": 10, "36": 10, "41": 16}
_AI = re.compile(r"\((\d{2,4})\)([^()]*)")
# GS1 character set 82 (GS1 General Specifications 7.11) — the only characters allowed in an element value
_CSET82 = re.compile(r"[!\"%&'()*+,\-./0-9:;<=>?A-Z_a-z]+")


def gs1_parts(data):
    """'(00)123…(10)AB' → [('00', '123…'), ('10', 'AB')]; ValueError when it is not GS1 element strings."""
    s = str(data).strip()
    parts = _AI.findall(s)
    if not parts or "".join(f"({a}){v}" for a, v in parts) != s:
        raise ValueError("GS1 data is written as (AI)value, e.g. (00)012345678901234567")
    for ai, value in parts:
        if not value or (ai[:2] in _FIXED and len(ai) + len(value) != _FIXED[ai[:2]]):
            raise ValueError(f"GS1 AI ({ai}) has a wrong length")
        if not _CSET82.fullmatch(value):
            raise ValueError(f"GS1 AI ({ai}) takes only the GS1 character set (letters, digits and !\"%&'*+,-./:;<=>?_)")
        if ai in ("00", "01", "02") and (not value.isdigit() or check_digit(value[:-1]) != value[-1]):
            raise ValueError(f"GS1 AI ({ai}) has a wrong check digit")      # the printer would print another number
    return parts


def check_digit(digits):
    """GS1 mod-10 check digit of the digits before it (SSCC, GTIN)."""
    total = sum(int(ch) * (3 if i % 2 == 0 else 1) for i, ch in enumerate(reversed(digits)))
    return str((10 - total % 10) % 10)


def gs1_flat(data):
    """GS1 element strings without brackets, FNC1 (None) after each variable-length field that is not the last."""
    out = []
    parts = gs1_parts(data)
    for i, (ai, value) in enumerate(parts):
        out.append(ai + value)
        if ai[:2] not in _FIXED and i < len(parts) - 1:
            out.append(None)
    return out


def _digits_run(s, i):
    j = i
    while j < len(s) and s[j].isdigit():
        j += 1
    return j - i


def code128_values(data, gs1=False):
    """Symbol values incl. start, check and stop: set C for runs of 4+ digits (2+ at the end), set B otherwise."""
    chunks = gs1_flat(data) if gs1 else [str(data)]
    text = "".join(x if x is not None else "\x00" for x in chunks)
    if not text or any(not (" " <= ch <= "~" or ch == "\x00") for ch in text):
        raise ValueError("Code 128 takes printable ASCII")
    vals, cur, i = [], None, 0
    while i < len(text):
        ch = text[i]
        if ch == "\x00":
            vals.append(FNC1)
            i += 1
            continue
        run = _digits_run(text, i)
        if run >= 4 or (cur == "C" and run >= 2) or (cur is None and run == len(text) == 2):
            if cur != "C":
                vals.append(START_C if cur is None else CODE_C)
                cur = "C"
            n = run - run % 2
            for k in range(i, i + n, 2):
                vals.append(int(text[k:k + 2]))
            i += n
            continue
        if cur != "B":
            vals.append(START_B if cur is None else CODE_B)
            cur = "B"
        vals.append(ord(ch) - 32)
        i += 1
    if gs1:
        vals.insert(1, FNC1)
    check = (vals[0] + sum(v * k for k, v in enumerate(vals[1:], 1))) % 103
    return vals + [check, STOP]


def code128_bars(data, gs1=False):
    """Widths in modules, alternating bar, space, … starting with a bar (no quiet zone)."""
    return [int(w) for v in code128_values(data, gs1) for w in _PATTERNS[v]]


class _Codewords(str):
    """A message whose Data Matrix encoding is given (ppf.datamatrix asks the message to encode itself)."""
    words: bytes

    def encode(self, *_):
        return self.words


def _ascii_words(text):
    out, i = [], 0
    while i < len(text):
        if text[i].isdigit() and i + 1 < len(text) and text[i + 1].isdigit():
            out.append(130 + int(text[i:i + 2]))
            i += 2
            continue
        if not " " <= text[i] <= "~":
            raise ValueError("Data Matrix takes printable ASCII")
        out.append(ord(text[i]) + 1)
        i += 1
    return out


def datamatrix(data, gs1=False):
    """Matrix rows (1 = dark) with the finder pattern, without a quiet zone."""
    if gs1:
        words = [232]
        for x in gs1_flat(data):
            words += [232] if x is None else _ascii_words(x)
    else:
        words = _ascii_words(str(data))
    msg = _Codewords(str(data))
    msg.words = bytes(words)
    rows = DataMatrix(msg, codecs=["ascii"]).matrix
    return [row[:] for row in rows]
