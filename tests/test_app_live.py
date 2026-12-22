"""Review v19 T12: the scanner app against a real server — the fake server of the app tests can differ from the real
one (P-6), so one path runs over real HTTP: receipt → Move → FULL → the second piece of the same item
(app/test_live/receive_move_live_test.dart). Needs Flutter; runs with STOWMESH_APP_LIVE=1 (the app gate sets it)."""
import os
import shutil
import socket
import subprocess
import threading
import time
from decimal import Decimal
from pathlib import Path

import pytest

from stowmesh.api import create_app
from stowmesh.api.auth import issue_token, set_pin
from stowmesh.db import PG
from stowmesh.ddl import install
from stowmesh.domain import _insert
from stowmesh.invariants import check
from tests.conftest import World
from tests.dbs import fresh_db

S = "stowmesh"
APP = Path(__file__).resolve().parent.parent / "app"
FLUTTER = shutil.which("flutter")
BARCODE = "8580000000099"

# review v19 #2 A16: asked for (the gate, CI) it never skips — without Flutter it fails instead of passing as green
pytestmark = pytest.mark.skipif(os.environ.get("STOWMESH_APP_LIVE") != "1",
                                reason="the app against a real server: STOWMESH_APP_LIVE=1 (the app gate)")


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _serve(db):
    import uvicorn
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(create_app(db, tick_seconds=0), host="127.0.0.1", port=port,
                                           log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started:
        if time.monotonic() > deadline or not thread.is_alive():
            raise RuntimeError("the server did not start")
        time.sleep(0.05)
    return server, thread, f"http://127.0.0.1:{port}"


def test_app_receives_and_moves_against_the_real_server():
    assert FLUTTER, "flutter is not on PATH — the app against a real server did not run"
    db = fresh_db(PG, db="sm_app_live")
    install(db)
    w = World(db)
    with db.begin() as c:
        zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(id)s", {"id": w.a1})
        full, other = (_insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code=code, kind="storage"))
                       for code in ("A-01-02", "B-05-01"))
        _insert(c, "item_barcode", dict(item_id=w.x, barcode=BARCODE), returning=False)
    for n, loc in enumerate((full, other), 1):          # the item lies on both places already
        w.do("opening", ctx=w.boss_ctx, location_id=loc, item_id=w.x, qty=1, migration_id=n)
    order = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id="PR-LIVE",
                 erp_doc_no="PR-LIVE", lines=[("1", "X100", 2)])["order_id"]
    set_pin(db, "jano", "123456")
    with db.begin() as c:                               # the texts the app test expects
        c.execute(f"UPDATE {S}.app_user SET lang = 'sk' WHERE login = 'jano'")
    token = issue_token(db, "RF-01")
    server, thread, url = _serve(db)
    try:
        r = subprocess.run([FLUTTER, "test", "test_live/receive_move_live_test.dart",
                            f"--dart-define=STOWMESH_URL={url}", f"--dart-define=STOWMESH_TOKEN={token}",
                            "--dart-define=STOWMESH_PIN=123456", f"--dart-define=STOWMESH_ORDER={order}",
                            f"--dart-define=STOWMESH_BARCODE={BARCODE}"],
                           cwd=APP, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900,
                           shell=os.name == "nt")
    finally:
        server.should_exit = True
        thread.join(20)
    log = APP.parent / "build" / "app_live.log"
    log.parent.mkdir(exist_ok=True)
    log.write_text(r.stdout + r.stderr, encoding="utf-8")
    assert r.returncode == 0, f"the app against the real server failed — the whole run in {log}"
    assert (w.stock(w.dock, w.x), w.stock(full, w.x), w.stock(other, w.x)) == (
        (Decimal(0), Decimal(0)), (Decimal(1), Decimal(0)), (Decimal(3), Decimal(0)))
    with db.connect() as c:
        assert c.scalar(f"SELECT status FROM {S}.inbound_order WHERE id = %(o)s", {"o": order}) != "receiving"
        assert check(c) == {}
    db.close()
