"""Aktualizácia aplikácie čítačky priamo z aplikácie (bez prehliadača a bez Obchodu Play).

Server ponúka APK z adresára STOWMESH_APP_DIR: app.apk a app.json {"version": "0.1.0+10", "sha256": "…"}.
Vydanie najprv nahrá app.apk, potom app.json. Kým SHA-256 súboru nesedí s app.json (napr. sa ešte nahráva),
server aktualizáciu neponúka. Bez STOWMESH_APP_DIR server aktualizáciu nikdy neponúka.
Stiahnuť smie iba pripojené zariadenie (token zariadenia stačí — aktualizácia ide aj pred prihlásením PIN).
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
_hashed = {}          # (cesta, mtime_ns, veľkosť) → sha256; APK má desiatky MB, počíta sa raz po zmene súboru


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
    """Ponúkaná verzia {version, sha256, size}, alebo None (nenastavené, chýba súbor, nesedí SHA-256)."""
    app_dir = app_dir or os.environ.get("STOWMESH_APP_DIR")
    if not app_dir:
        return None
    apk, meta = Path(app_dir) / "app.apk", Path(app_dir) / "app.json"
    try:
        info = json.loads(meta.read_text(encoding="utf-8"))
        stat = apk.stat()
    except (OSError, ValueError) as e:
        log.warning("aktualizácia aplikácie: %s", e)
        return None
    info = info if isinstance(info, dict) else {}
    version, sha = info.get("version"), info.get("sha256")
    if not (isinstance(version, str) and _VERSION.fullmatch(version) and isinstance(sha, str)):
        log.warning("aktualizácia aplikácie: %s nemá platné version a sha256", meta)
        return None
    actual = _sha256(apk, stat)
    if actual != sha.lower():
        log.warning("aktualizácia aplikácie: SHA-256 %s nesedí s app.json (nahráva sa?)", apk)
        return None
    return {"version": version, "sha256": actual, "size": stat.st_size}


@router.get("/latest", summary="Najnovšia verzia aplikácie čítačky; version null = server aktualizáciu neponúka")
def app_latest(who: Principal = Depends(principal)):
    offer = latest()
    return offer or {"version": None}


@router.get("/apk", summary="Súbor APK najnovšej verzie (stiahne ho aplikácia pri aktualizácii)")
def app_apk(request: Request, who: Principal = Depends(principal)):
    offer = latest()
    if offer is None:
        raise ApiError(404, "not_found", "Server aktualizáciu aplikácie neponúka")
    log.info("aktualizácia aplikácie %s stiahnutá: zariadenie=%s agent=%r", offer["version"], who.device_id,
             (request.headers.get("user-agent") or "-")[:100])
    return FileResponse(Path(os.environ["STOWMESH_APP_DIR"]) / "app.apk",
                        media_type="application/vnd.android.package-archive", filename="stowmesh.apk",
                        headers={"X-Stowmesh-Sha256": offer["sha256"]})
