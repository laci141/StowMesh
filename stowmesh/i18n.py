"""Texts for people: written in English in the code, translated to the language of the person who reads them.

A message is an English template with named fields, e.g. Msg("Location {code} is not active", code=loc.code).
str(msg) is the English text (logs, command line, MCP, tests); tr(msg, "sk") renders it from the catalog
stowmesh/locale/<lang>.py (English template -> translated template with the same fields). A field may itself be
a Msg; it is translated too. Number fields (Decimal, float) are written for people: 1.000 -> 1, 2.500 -> 2.5 (2,5
in languages with a decimal comma); text fields stay exactly as they are. A template without a translation is shown
in English.
"""
import importlib
import pkgutil
import re
from decimal import Decimal

DEFAULT_LANG = "en"
DECIMAL_POINT = {"en"}                 # every other language of the catalogs writes a decimal comma

_DECIMAL = re.compile(r"(?<![\w.,])(\d+)\.(\d+)(?![\w.])")


def human_numbers(text, lang=DEFAULT_LANG):
    """Quantities in a text for people: 1.000 -> 1, 2.500 -> 2.5 / 2,5 (pilot 16.12.: "has 1.000 to pick, not 2.000").
    Codes and dates with dots (A.01.002, 16.12.2026) stay — the number must not touch another dot or a letter."""
    sep = "." if lang in DECIMAL_POINT else ","

    def one(m):
        frac = m.group(2).rstrip("0")
        return m.group(1) + (sep + frac if frac else "")
    return _DECIMAL.sub(one, text)


_catalogs = {}


def catalog(lang):
    """Translations of one language (English template -> template); empty for English and unknown languages."""
    if lang not in _catalogs:
        try:
            _catalogs[lang] = importlib.import_module(f"{__package__}.locale.{lang}").MESSAGES
        except ModuleNotFoundError:
            _catalogs[lang] = {}
    return _catalogs[lang]


def languages():
    """Languages the server can write its messages in: English and every catalog in stowmesh/locale."""
    from . import locale
    return [DEFAULT_LANG] + sorted(m.name for m in pkgutil.iter_modules(locale.__path__))


def pick_language(*candidates):
    """First supported language among candidates (Accept-Language entries, the user's language, the default):
    "sk-SK" and "SK" mean sk. None when none of them is supported."""
    known = set(languages())
    for c in candidates:
        if c:
            code = str(c).strip().replace("_", "-").split("-")[0].lower()
            if code in known:
                return code
    return None


def accept_language(header):
    """Language codes from an Accept-Language header, best first (q=0 entries left out)."""
    out = []
    for i, part in enumerate((header or "").split(",")):
        tag, _, params = part.strip().partition(";")
        q = 1.0
        for p in params.split(";"):
            k, _, v = p.strip().partition("=")
            if k == "q":
                try:
                    q = float(v)
                except ValueError:
                    q = 0.0
        if tag and tag != "*" and q > 0:
            out.append((-q, i, tag))
    return [t for _, _, t in sorted(out)]


CONTEXT = "\x04"     # "line\x04Cancelled": the same English text with another translation (gettext's msgctxt)


def _field(v, lang):
    """Only a number field is written as a quantity; a text field (location code 01.020, SKU, document number) stays
    exactly as it is (review v17 S2)."""
    if isinstance(v, Msg):
        return tr(v, lang)
    if isinstance(v, (Decimal, float)):
        return human_numbers(str(v), lang)
    return v


def _render(template, params, lang):
    text = (catalog(lang).get(template, template) if lang != DEFAULT_LANG else template).rpartition(CONTEXT)[2]
    if params:
        text = text.format(**{k: _field(v, lang) for k, v in params.items()})
    return text


class Msg(str):
    """English text that remembers its template and fields, so that it can be rendered in another language."""

    def __new__(cls, template, /, **params):
        self = super().__new__(cls, _render(template, params, DEFAULT_LANG))
        self.template, self.params = template, params
        return self

    def __reduce__(self):
        return _restore, (self.template, self.params)


def _restore(template, params):
    return Msg(template, **params)


def to_json(msg):
    """A Msg as JSON (stored results of steps are translated when they are sent): {"t": template, "p": fields}."""
    if not isinstance(msg, Msg):
        return None if msg is None else {"t": str(msg), "p": {}}
    return {"t": msg.template, "p": {k: to_json(v) if isinstance(v, Msg) else _plain(v) for k, v in msg.params.items()}}


def _plain(v):
    if isinstance(v, Decimal):
        return {"n": str(v)}           # stays a quantity after a restore, not a text
    return v if v is None or isinstance(v, (str, int, float, bool)) else str(v)


def _unplain(v):
    if isinstance(v, dict) and "t" in v:
        return from_json(v)
    if isinstance(v, dict) and "n" in v:
        return Decimal(v["n"])
    return v


def from_json(obj):
    """The Msg saved by to_json."""
    return Msg(obj["t"], **{k: _unplain(v) for k, v in (obj.get("p") or {}).items()})


def localize(result, lang):
    """A result of a step for the caller: "message" in the caller's language when the result carries "message_i18n"
    (to_json of the message), "lang" = the language of "message". Other results are returned as they are."""
    if not isinstance(result, dict) or not isinstance(result.get("message_i18n"), dict):
        return result
    out = {k: v for k, v in result.items() if k != "message_i18n"}
    out["message"] = tr(from_json(result["message_i18n"]), lang)
    out["lang"] = lang
    return out


def tr(text, lang):
    """Text in the language lang: a Msg from its template, a plain string as it is (catalog entry if there is one)."""
    if isinstance(text, Msg):
        return _render(text.template, text.params, lang)
    if lang == DEFAULT_LANG or not isinstance(text, str):
        return text
    return catalog(lang).get(text, text)
