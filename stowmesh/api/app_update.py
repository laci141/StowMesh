"""Updating the scanner app right from the app (without a browser and without the Play Store).

The server offers an APK from the directory STOWMESH_APP_DIR: app.apk and app.json {"version": "0.1.0+10", "sha256": "…"}.
A release uploads app.apk first, then app.json. While the SHA-256 of the file does not match app.json (e.g. it is still uploading),
the server does not offer the update. Without STOWMESH_APP_DIR the server never offers an update.
Only a connected device may download (a device token is enough — the update works even before logging in with a PIN).
"""
import hashlib
import json
import logging
import os
import re
import threading
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse

from .auth import Principal, principal
from .errors import ApiError

log = logging.getLogger("stowmesh.api")
router = APIRouter(prefix="/v1/app", tags=["auth"])
_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+\+[0-9]+")
_lock = threading.Lock()
_hashed = {}          # (path, mtime_ns, size) → sha256; an APK has tens of MB, computed once after the file changes


def _sha256(path, stat):
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    with _lock:
        if key not in _hashed:
            h = hashlib.sha256()
            with open(path, "rb") as f:
                for block in iter(lambda: f.read(1 << 20), b""):
                    h.update(block)
            _hashed.clear()
            _hashed[key] = h.hexdigest()
        return _hashed[key]


def latest(app_dir=None):
    """The offered version {version, sha256, size}, or None (not set, the file is missing, the SHA-256 does not match)."""
    app_dir = app_dir or os.environ.get("STOWMESH_APP_DIR")
    if not app_dir:
        return None
    apk, meta = Path(app_dir) / "app.apk", Path(app_dir) / "app.json"
    try:
        info = json.loads(meta.read_text(encoding="utf-8"))
        stat = apk.stat()
    except (OSError, ValueError) as e:
        log.warning("app update: %s", e)
        return None
    info = info if isinstance(info, dict) else {}
    version, sha = info.get("version"), info.get("sha256")
    if not (isinstance(version, str) and _VERSION.fullmatch(version) and isinstance(sha, str)):
        log.warning("app update: %s has no valid version and sha256", meta)
        return None
    actual = _sha256(apk, stat)
    if actual != sha.lower():
        log.warning("app update: SHA-256 %s does not match app.json (still uploading?)", apk)
        return None
    return {"version": version, "sha256": actual, "size": stat.st_size}


@router.get("/latest", summary="The newest version of the scanner app; version null = the server does not offer an update")
def app_latest(who: Principal = Depends(principal)):
    offer = latest()
    return offer or {"version": None}


@router.get("/apk", summary="The APK file of the newest version (the app downloads it when updating)")
def app_apk(request: Request, who: Principal = Depends(principal)):
    offer = latest()
    if offer is None:
        raise ApiError(404, "not_found", "The server does not offer an app update")
    log.info("app update %s downloaded: device=%s agent=%r", offer["version"], who.device_id,
             (request.headers.get("user-agent") or "-")[:100])
    return FileResponse(Path(os.environ["STOWMESH_APP_DIR"]) / "app.apk",
                        media_type="application/vnd.android.package-archive", filename="stowmesh.apk",
                        headers={"X-Stowmesh-Sha256": offer["sha256"]})
