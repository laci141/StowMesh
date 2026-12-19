"""The approved commands of each role, kept apart from the code (review v17 B2): docs/role-permissions.txt.

    python -m tools.role_permissions            # what the code allows now, in the format of the file
    python -m tools.role_permissions --write    # take it as the new approved list (after the change is approved)

tests/test_role_permissions.py compares stowmesh/api/commands.py ROLES with the file and prints the commands added to
and removed from each role, so a change of competences is seen and approved, not taken over silently.
"""
import sys
from collections import defaultdict
from pathlib import Path

from stowmesh.api.commands import ROLES

FILE = Path(__file__).resolve().parent.parent / "docs" / "role-permissions.txt"
HEADER = ("# Approved commands of each role (python -m tools.role_permissions; review v17 B2).\n"
          "# A change of stowmesh/api/commands.py ROLES fails tests/test_role_permissions.py until it is approved here.\n")


def current():
    by_role = defaultdict(set)
    for command, roles in ROLES.items():
        for role in roles:
            by_role[role].add(command)
    return dict(by_role)


def render(by_role):
    return HEADER + "".join(f"\n[{role}]\n" + "".join(f"{c}\n" for c in sorted(by_role[role]))
                            for role in sorted(by_role))


def parse(text):
    by_role, role = {}, None
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            role = line[1:-1]
            by_role[role] = set()
        else:
            by_role[role].add(line)
    return by_role


def diff(approved, now):
    """{role: (added, removed)} for every role whose commands differ."""
    return {role: (sorted(now.get(role, set()) - approved.get(role, set())),
                   sorted(approved.get(role, set()) - now.get(role, set())))
            for role in sorted(set(approved) | set(now)) if approved.get(role, set()) != now.get(role, set())}


if __name__ == "__main__":
    text = render(current())
    if "--write" in sys.argv:
        FILE.write_text(text, encoding="utf-8", newline="\n")
        print(f"-> {FILE}")
    else:
        sys.stdout.write(text)
