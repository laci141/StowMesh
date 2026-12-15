"""Z80: používatelia a ich roly pre správcu (rola admin) — zoznam a nastavenie PIN.

Založenie a zmena používateľa je príkaz save_user (POST /v1/commands/save_user). PIN nejde cez príkaz: príkaz si
ukladá odtlačok argumentov kroku, PIN nesmie byť nikde uložený inak ako odtlačkom PBKDF2.
"""
import logging

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from ..core import S
from ..admin import ASSIGNABLE
from . import auth
from .auth import Principal, user
from .errors import ApiError

log = logging.getLogger("stowmesh.api")

router = APIRouter(prefix="/v1/users", tags=["správa"])


def admin(who: Principal = Depends(user)) -> Principal:
    if "admin" not in who.roles:
        raise ApiError(403, "forbidden", "Používateľov spravuje iba rola admin")
    return who


@router.get("", summary="Používatelia s rolami (iba admin); roles_assignable = roly, ktoré sa dajú nastaviť v aplikácii")
def users(request: Request, who: Principal = Depends(admin)):
    with request.app.state.db.connect() as c:
        rows = c.all(f"SELECT id, login, display_name, is_active, "
                     "CASE WHEN pin_hash IS NULL THEN 0 ELSE 1 END AS has_pin, "
                     f"CASE WHEN badge IS NULL THEN 0 ELSE 1 END AS has_badge FROM {S}.app_user ORDER BY display_name, id")
        roles = {}
        for r in c.all(f"SELECT user_id, role FROM {S}.user_role ORDER BY role"):
            roles.setdefault(r.user_id, []).append(r.role)
    out = [{"user_id": r.id, "login": r.login, "display_name": r.display_name, "is_active": bool(r.is_active),
            "has_pin": bool(r.has_pin), "has_badge": bool(r.has_badge), "roles": roles.get(r.id, []),
            "service": "integration" in roles.get(r.id, [])}
           for r in rows if r.login != "scheduler"]
    return {"rows": out, "roles_assignable": list(ASSIGNABLE), "me": who.user_id}


class PinRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pin: str = Field(min_length=auth.PIN_MIN_LEN, max_length=32)


@router.post("/{login}/pin", summary="Nový PIN používateľa (iba admin); odhlási ho zo všetkých zariadení")
def set_pin(login: str, body: PinRequest, request: Request, who: Principal = Depends(admin)):
    db = request.app.state.db
    with db.connect() as c:
        u = c.one(f"SELECT id FROM {S}.app_user WHERE login = %(l)s", {"l": login})
        service = u is not None and c.scalar(f"SELECT COUNT(*) FROM {S}.user_role WHERE user_id = %(u)s "
                                             "AND role = 'integration'", {"u": u.id})
    if u is None:
        raise ApiError(404, "not_found", f"Používateľ {login} neexistuje")
    if service:
        raise ApiError(409, "service_account", f"{login} je služobný účet — PIN nemá")
    if not body.pin.isdigit():
        raise ApiError(422, "bad_pin", "PIN sú iba číslice")
    auth.set_pin(db, login, body.pin)
    log.info("PIN nastavený: %s (správca %s)", login, who.user_id)
    return {"login": login, "pin_set": True}
