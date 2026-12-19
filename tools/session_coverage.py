"""Checks that every action of a field-test record has a step in its model session (nothing left out when the
record was rewritten by hand into app/test/field_sessions).

A record is a condensed session of the app interaction log (`HH:MM <screen> <kind> <key> '<label>'`, cut by
build/pilot/_sessions.py and _condense.py in the private repository). A model session names the records it rewrites
by their id in its header (`1218_1502`, the file name without the person). Every tap and scan of a record must fall
near a step of one of those sessions: a step labelled `s.step('HH:MM', …)` (or `'HH:MM-HH:MM'` for one thing done
many times) up to WINDOW_BEFORE minutes before the action or WINDOW_AFTER after it; a tap with a widget key must also have that key among the keys of such a step (its
string literals, also inside local helpers it calls; numbers and `$x` in a key are wildcards). Minutes the model
leaves out on purpose are written in the session as `// not in the model: HH:MM[-HH:MM] why`.

    python tools/session_coverage.py <records dir> [app/test/field_sessions]
"""
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WINDOW_BEFORE, WINDOW_AFTER = 3, 1

LINE = re.compile(r"^(\d\d):(\d\d) (.{14}) (tap|scan|back)\b ?(\S*)")
STEP = re.compile(r"""\bstep\(\s*'(\d\d):(\d\d)(?:\s*[-–]\s*(\d\d):(\d\d))?'""")
TUPLE = re.compile(r"\(\s*'(\d\d):(\d\d)'\s*,([^()]*)\)")
RECORD_ID = re.compile(r"\b(\d{4}_\d{4})\b")
SKIP = re.compile(r"//\s*not in the model:\s*(\d\d):(\d\d)(?:\s*-\s*(\d\d):(\d\d))?")
LITERAL = re.compile(r"'([a-z_]+(?:\.[A-Za-z0-9_$\{\}\[\]]+)+)'")
ANSWER = re.compile(r"\banswer\(\s*'(\w+)'")  # FieldSession.answer('yes') taps ask.yes
# the camera of a phone is the scan itself (s.scan in the model): its taps are not separate actions
CAMERA = ("scan.big", "scan.camera")
LOCAL_FN = re.compile(r"^\s+(?:Future<[^>]*(?:<[^>]*>)?>|void|bool|String|int)\s+(\w+)\(", re.M)


@dataclass
class Action:
    minute: int
    kind: str
    key: str
    line: str


@dataclass
class Step:
    minute: int
    keys: set = field(default_factory=set)
    until: int = -1  # a step over a span ('06:50-06:58': the same thing done many times)

    def near(self, minute):
        return self.minute - WINDOW_AFTER <= minute <= max(self.minute, self.until) + WINDOW_BEFORE


def _minute(h, m):
    return int(h) * 60 + int(m)


def _fmt(minute):
    return f"{minute // 60:02d}:{minute % 60:02d}"


def _segments(key):
    """A key as segments; a segment with a digit or an interpolation is a wildcard."""
    return ["*" if re.search(r"[\d$]", s) else s for s in key.split(".")]


def key_matches(recorded, modelled):
    """The recorded key is the modelled one; a wildcard matches any segment and a key cut short in the record
    (login.key: the PIN digit is not recorded) matches the longer modelled key."""
    a, b = _segments(recorded), _segments(modelled)
    if len(a) > len(b):
        return False
    return all(x == y or "*" in (x, y) for x, y in zip(a, b))


def read_record(path):
    out = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if m := LINE.match(line):
            key = m.group(5)
            kind = m.group(4)
            if key.startswith("'"):  # no key, only the label
                key = ""
            if kind == "tap" and key.startswith(CAMERA):
                kind, key = "scan", ""
            out.append(Action(_minute(m.group(1), m.group(2)), kind, key, line.strip()))
    return out


def _block(src, start):
    """The text of the {...} block that starts at or after start (or of an `=> …;` body)."""
    i = src.find("{", start)
    arrow = src.find("=>", start)
    if i < 0 or 0 <= arrow < i and ";" in src[arrow:i]:
        return src[arrow:src.find(";", arrow) + 1]
    depth = 0
    for j in range(i, len(src)):
        depth += {"{": 1, "}": -1}.get(src[j], 0)
        if depth == 0:
            return src[i:j + 1]
    return src[i:]


def _keys(text, helpers, seen=()):
    keys = set(LITERAL.findall(text)) | {f"ask.{a}" for a in ANSWER.findall(text)}
    for name, body in helpers.items():
        if name not in seen and re.search(rf"\b{name}\(", text):
            keys |= _keys(body, helpers, (*seen, name))
    return keys


def _helpers(src):
    return {m.group(1): _block(src, m.end()) for m in LOCAL_FN.finditer(src)}


def read_model(path, shared=None):
    """(record ids, steps, skipped minutes) of one model session; shared = helpers of FieldSession (s.update())."""
    src = path.read_text(encoding="utf-8")
    head = src[:src.find("void main")] if "void main" in src else src
    helpers = {**(shared or {}), **_helpers(src)}
    steps = []
    for m in STEP.finditer(src):
        open_paren = src.index("(", m.start())
        body = _block(src, open_paren)
        until = _minute(m.group(3), m.group(4)) if m.group(3) else -1
        steps.append(Step(_minute(m.group(1), m.group(2)), _keys(body, helpers), until))
    for m in TUPLE.finditer(src):  # steps in a loop: for (final (at, key, name) in [('15:09', 'menu.history', …), …])
        steps.append(Step(_minute(m.group(1), m.group(2)), _keys(m.group(3), helpers)))
    skipped = set()
    for m in SKIP.finditer(src):
        a = _minute(m.group(1), m.group(2))
        b = _minute(m.group(3), m.group(4)) if m.group(3) else a
        skipped |= set(range(a, b + 1))
    return set(RECORD_ID.findall(head)), steps, skipped


def gaps(actions, steps, skipped):
    """Actions with no step near them (or, for a keyed tap, none with its key)."""
    out = []
    for a in actions:
        if a.minute in skipped:
            continue
        near = [s for s in steps if s.near(a.minute)]
        if not near:
            out.append((a, "no step near this minute"))
        elif a.kind == "tap" and a.key and not any(key_matches(a.key, k) for s in near for k in s.keys):
            out.append((a, f"no step near it taps {a.key}"))
    return out


def check(records_dir, models_dir=ROOT / "app" / "test" / "field_sessions"):
    """{record id: [(action, why)]} for every record; a record no model session names is one gap."""
    common = Path(models_dir) / "field_session.dart"
    shared = _helpers(common.read_text(encoding="utf-8")) if common.exists() else {}
    models = [read_model(p, shared) for p in sorted(Path(models_dir).glob("*_test.dart"))]
    report = {}
    for rec in sorted(Path(records_dir).glob("*.short")):
        rid = rec.name[:9]
        mine = [(steps, skipped) for ids, steps, skipped in models if rid in ids]
        actions = read_record(rec)
        if not actions:
            continue
        if not mine:
            report[rid] = [(None, "no model session names this record")]
            continue
        steps = [s for st, _ in mine for s in st]
        skipped = set().union(*(sk for _, sk in mine))
        report[rid] = gaps(actions, steps, skipped)
    return report


def main(argv=None, out=None):
    out = out or sys.stdout
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        print(__doc__, file=out)
        return 2
    report = check(*argv[:2])
    missing = 0
    for rid, found in report.items():
        for a, why in found:
            missing += 1
            print(f"{rid} {_fmt(a.minute) if a else '--:--'} {why}" + (f"   | {a.line}" if a else ""), file=out)
    print(f"{len(report)} records, {missing} actions without a step", file=out)
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
