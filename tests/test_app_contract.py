"""Review v19 P-6: contract of the reader app. The shapes of real answers of the key GETs the app reads (names of the
fields and their JSON types) are kept in app/test/contract/server_shapes.json; app/test/contract_test.dart checks that the
fake server of the app tests answers no field the real server does not have and no other type. A server change of
these answers fails here until the file is written again: STOWMESH_WRITE_CONTRACT=1 pytest tests/test_app_contract.py
(and then the app test shows what the fake server must follow)."""
import json
import os
from pathlib import Path
from typing import get_args

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from stowmesh.api import create_app
from stowmesh.api.auth import issue_token, set_pin
from stowmesh.api.commands import ROLES, request_model
from stowmesh.domain import COMMANDS, _insert

S = "stowmesh"
FILE = Path(__file__).resolve().parent.parent / "app" / "test" / "contract" / "server_shapes.json"


def shape(v):
    """JSON shape: an object = {field: shape}, a list = [the shapes of its elements merged], a value = its type."""
    if isinstance(v, dict):
        return {k: shape(x) for k, x in sorted(v.items())}
    if isinstance(v, list):
        merged = None
        for x in v:
            merged = merge(merged, shape(x))
        return [merged] if merged is not None else []
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, float)):
        return "number"
    return "string"


def merge(a, b):
    """Two shapes of the same place: objects field by field, a null gives way to a type, different types side by side."""
    if a is None or a == b:
        return b
    if isinstance(a, dict) and isinstance(b, dict):
        return {k: merge(a.get(k), b.get(k)) if k in a and k in b else (a.get(k) if k in a else b[k])
                for k in sorted(set(a) | set(b))}
    if isinstance(a, list) and isinstance(b, list):
        return [merge(a[0] if a else None, b[0] if b else None)] if a or b else []
    if a == "null":
        return b
    if b == "null":
        return a
    return _either(a, b)


def _either(a, b):
    """Different types at one place: kept as {"|": [types]} (e.g. a field that is a number or a text)."""
    got = (a["|"] if isinstance(a, dict) and "|" in a else [a]) + (b["|"] if isinstance(b, dict) and "|" in b else [b])
    out = []
    for x in got:
        if x not in out:
            out.append(x)
    return {"|": sorted(out, key=lambda x: json.dumps(x, sort_keys=True))}


@pytest.fixture(scope="module")
def answers(world):
    """The real answers on a small warehouse: goods on the ramp, a place with goods, an item with a barcode."""
    w = world
    with w.db.begin() as c:
        u = _insert(c, "app_user", dict(login="kontrakt", display_name="Kontrakt Appky"))
        for role in ("picker", "receiver", "counter", "supervisor"):
            _insert(c, "user_role", dict(user_id=u, role=role), returning=False)
    set_pin(w.db, "kontrakt", "135790")
    w.received_stock("X100", 3, to=w.a1)
    w.received_stock("X100", 1, to=w.a2)                          # a second place: the suggestion has others
    w.received_stock("X100", 2)                                   # on the ramp: a row of the putaway list
    client = TestClient(create_app(w.db))
    device = issue_token(w.db, "RF-01")
    token = client.post("/v1/auth/login", json={"login": "kontrakt", "pin": "135790"},
                        headers={"Authorization": f"Bearer {device}"}).json()["token"]
    h = {"Authorization": f"Bearer {token}"}
    asked = {
        "auth_me": ("/v1/auth/me", {}),
        "work_putaway": ("/v1/work/putaway", {}),
        "work_putaway_item": ("/v1/work/putaway", {"item_id": w.x}),
        "items_by_code": ("/v1/items", {"code": "X-100"}),
        "locations_by_code": ("/v1/locations", {"code": "A-01"}),
        "scan_place": ("/v1/scan", {"code": "A-01", "context": "place"}),
        "scan_item": ("/v1/scan", {"code": "X-100", "context": "item"}),
    }
    out = {}
    for name, (path, params) in asked.items():
        r = client.get(path, params=params, headers=h)
        assert r.status_code == 200, (name, r.text)
        out[name] = {"path": path, "shape": shape(r.json())}
    stock = client.get("/v1/work/putaway", headers=h).json()["rows"][0]["stock_id"]    # taking a row (review v19 V5)
    r = client.post("/v1/work/putaway/hold", json={"stock_id": stock}, headers=h)
    assert r.status_code == 200, r.text
    out["work_putaway_hold"] = {"path": "/v1/work/putaway/hold", "shape": shape(r.json())}
    step = "6f1c0c55-2f4e-4d8e-9a57-0b7c1f3a9e01"                  # a written step of the device (review run 256)
    r = client.post("/v1/commands/putaway", headers=h,
                    json={"step_id": step, "stock_id": stock, "qty": 1, "to_location_id": w.a2})
    assert r.status_code == 200, r.text
    r = client.get("/v1/sync/steps", params={"step_id": [step]}, headers=h)
    assert r.status_code == 200 and r.json() == {"written": [step]}, r.text
    out["sync_steps"] = {"path": "/v1/sync/steps", "shape": shape(r.json())}
    return out


def test_the_app_contract_is_up_to_date(answers):
    if os.environ.get("STOWMESH_WRITE_CONTRACT"):
        FILE.parent.mkdir(parents=True, exist_ok=True)
        FILE.write_text(json.dumps(answers, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8",
                        newline="\n")
    kept = json.loads(FILE.read_text(encoding="utf-8"))
    assert kept == answers, ("the answers the reader app reads changed — write the contract again "
                             "(STOWMESH_WRITE_CONTRACT=1) and make app/test/fake_server.dart follow it")

COMMANDS_FILE = FILE.parent / "server_commands.json"


def test_the_commands_the_fake_server_takes_are_those_of_the_server():
    """Review v20 chapter C: the fake server refuses an unknown field, a missing one and a command of another role like
    the real one - from the request models, so that they cannot drift apart."""
    def fields(name):
        model = request_model(name, COMMANDS[name])
        nested = {}
        for f, info in model.model_fields.items():
            for x in (info.annotation, *get_args(info.annotation)):
                for m in get_args(x) or (x,):
                    if isinstance(m, type) and issubclass(m, BaseModel):
                        nested[f] = _names(m)
        return {**_names(model), "lines": nested, "roles": sorted(ROLES[name])}

    now = {name: fields(name) for name in sorted(COMMANDS)}
    text = json.dumps(now, indent=1, sort_keys=True) + "\n"
    if os.environ.get("STOWMESH_WRITE_CONTRACT"):
        COMMANDS_FILE.write_text(text, encoding="utf-8", newline="\n")
    assert json.loads(COMMANDS_FILE.read_text(encoding="utf-8")) == now, (
        "the commands of the server changed — write the contract again (STOWMESH_WRITE_CONTRACT=1)")


def _names(model):
    return {"fields": sorted(model.model_fields), "required": sorted(k for k, i in model.model_fields.items() if i.is_required())}
