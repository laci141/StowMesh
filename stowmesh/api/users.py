"""Z80: users and their roles (and warehouses, B3.4) for the administrator (role admin) — the list and setting a PIN.

Creating and changing a user is the command save_user (POST /v1/commands/save_user). A PIN does not go through a command: a command
stores a fingerprint of the step's arguments, a PIN must not be stored anywhere other than as a PBKDF2 fingerprint.
"""
import logging

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from ..core import S
from ..admin import ASSIGNABLE, check_manages
from . import auth
from .auth import Principal, user
from .errors import ApiError

log = logging.getLogger("stowmesh.api")

router = APIRouter(prefix="/v1/users", tags=["administration"])


def admin(who: Principal = Depends(user)) -> Principal:
    if "admin" not in who.roles:
        raise ApiError(403, "forbidden", "Users are managed only by the role admin")
    return who


@router.get("", summary="Users with roles (admin only); roles_assignable = roles that can be set in the app")
def users(request: Request, who: Principal = Depends(admin)):
    with request.app.state.db.connect() as c:
        rows = c.all(f"SELECT id, login, display_name, is_active, "
                     "CASE WHEN pin_hash IS NULL THEN 0 ELSE 1 END AS has_pin, "
                     f"CASE WHEN badge IS NULL THEN 0 ELSE 1 END AS has_badge FROM {S}.app_user ORDER BY display_name, id")
        roles = {}
        for r in c.all(f"SELECT user_id, role FROM {S}.user_role ORDER BY role"):
            roles.setdefault(r.user_id, []).append(r.role)
        whs = {}
        for r in c.all(f"SELECT user_id, warehouse_id FROM {S}.user_warehouse ORDER BY warehouse_id"):
            whs.setdefault(r.user_id, []).append(r.warehouse_id)
    out = [{"user_id": r.id, "login": r.login, "display_name": r.display_name, "is_active": bool(r.is_active),
            "has_pin": bool(r.has_pin), "has_badge": bool(r.has_badge), "roles": roles.get(r.id, []),
            "service": "integration" in roles.get(r.id, []),
            "warehouse_ids": whs.get(r.id, [])}         # B3.4: the warehouses of the person; [] = every warehouse
           for r in rows if r.login != "scheduler"]
    return {"rows": out, "roles_assignable": list(ASSIGNABLE), "me": who.user_id}


class PinRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pin: str = Field(min_length=auth.PIN_MIN_LEN, max_length=32)


@router.post("/{login}/pin", summary="A new PIN of a user (admin only); logs them out of all devices")
def set_pin(login: str, body: PinRequest, request: Request, who: Principal = Depends(admin)):
    db = request.app.state.db
    with db.connect() as c:
        u = c.one(f"SELECT id FROM {S}.app_user WHERE login = %(l)s", {"l": login})
        service = u is not None and c.scalar(f"SELECT COUNT(*) FROM {S}.user_role WHERE user_id = %(u)s "
                                             "AND role = 'integration'", {"u": u.id})
        if u is not None:
            check_manages(c, who.user_id, u.id)
    if u is None:
        raise ApiError(404, "not_found", "User {login} does not exist", login=login)
    if service:
        raise ApiError(409, "service_account", "{login} is a service account — it has no PIN", login=login)
    if not body.pin.isdigit():
        raise ApiError(422, "bad_pin", "A PIN is only digits")
    auth.set_pin(db, login, body.pin)
    log.info("PIN set: %s (administrator %s)", login, who.user_id)
    return {"login": login, "pin_set": True}
