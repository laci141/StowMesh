"""Which commit of the code this server runs (review v19 #2 A15) — /v1/health, /v1/auth/me, tools/app_gate --verify.

In order: STOWMESH_COMMIT (an installation that writes it itself), stowmesh/COMMIT written by `git archive`
(.gitattributes export-subst), the git checkout the server runs from (`-dirty` when tracked files differ from it).
None when nothing says it — the gate then refuses to vouch for the server."""
import os
import re
import subprocess
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_SHA = re.compile(r"[0-9a-f]{7,40}(-dirty)?")


def _git(*args):
    try:
        r = subprocess.run(["git", *args], cwd=_HERE, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def server_commit():
    env = os.environ.get("STOWMESH_COMMIT", "").strip().lower()
    if env:
        return env if _SHA.fullmatch(env) else None
    try:
        written = (_HERE / "COMMIT").read_text(encoding="ascii").strip().lower()
    except (OSError, UnicodeDecodeError):
        written = ""
    if _SHA.fullmatch(written):                        # an archive: the placeholder was replaced by the commit
        return written
    top = _git("rev-parse", "--show-toplevel")         # a package installed inside another repository is not its commit
    if not top or Path(top).resolve() != _HERE.parent:
        return None
    sha = _git("rev-parse", "--short", "HEAD")
    if not sha or not _SHA.fullmatch(sha):
        return None
    dirty = _git("status", "--porcelain", "--untracked-files=no", "--", str(_HERE.parent))
    return sha + ("-dirty" if dirty else "")
