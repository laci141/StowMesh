"""Removes PINs from the stored app interaction log (ui_event): apps before 0.2.0+37 sent the login keypad digit by digit
and a new PIN of a user in the body of the call. Applies the same rule the server applies to new events
(stowmesh.api.ui_events.hide_secret) to the stored ones; nothing else changes.

Connects like the server (STOWMESH_DB_*):
    python tools/ui_redact.py --dry-run     # only count what would change
    python tools/ui_redact.py
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from stowmesh.api.__main__ import database  # noqa: E402
from stowmesh.api.ui_events import SECRET_SCREENS, hide_secret  # noqa: E402
from stowmesh.core import S, in_list  # noqa: E402


def redact(c, write=True):
    """Rewrites the rows whose details hold a secret; returns how many."""
    p = {}
    rows = c.all(f"SELECT id, screen, kind, payload FROM {S}.ui_event "
                 f"WHERE (kind = 'tap' AND screen IN ({in_list('s', sorted(SECRET_SCREENS), p)})) "
                 "OR kind = 'api' OR (kind = 'msg' AND screen = 'UsersScreen')", p)
    changed = 0
    for r in rows:
        d = json.loads(r.payload)
        new = hide_secret(r.screen, r.kind, d)
        if new != d:
            changed += 1
            if write:
                c.execute(f"UPDATE {S}.ui_event SET payload = %(p)s WHERE id = %(id)s",
                          {"p": json.dumps(new, ensure_ascii=False), "id": r.id})
    return changed


def main(argv=None, out=None):
    out = out or sys.stdout
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="only count, write nothing")
    a = ap.parse_args(argv)
    db = database(serve=False)
    try:
        with db.begin() as c:
            n = redact(c, write=not a.dry_run)
    finally:
        db.close()
    print(f"{n} events {'would be' if a.dry_run else 'were'} cleaned of a PIN", file=out)
    return n


if __name__ == "__main__":
    main()
