"""Starting the API and managing access.

Connection to the database from environment variables:
    STOWMESH_DB_DIALECT (postgresql | mssql | mariadb), STOWMESH_DB_HOST, STOWMESH_DB_PORT, STOWMESH_DB_USER,
    STOWMESH_DB_PASSWORD, STOWMESH_DB_NAME, optionally STOWMESH_POOL_SIZE (20), STOWMESH_SESSION_HOURS (24),
    STOWMESH_TICK_SECONDS (60; the scheduler in the API process, 0 = off),
    STOWMESH_IDLE_MINUTES (30; a session without a request expires after longer, 0 = only STOWMESH_SESSION_HOURS),
    STOWMESH_UI_EVENTS (0; 1 = records the controls of the app, ui_event — people must know about it),
    STOWMESH_UI_EVENTS_DAYS (30; the record older than this is deleted — at start, hourly, purge-ui-events),
    STOWMESH_WEB_PREFIX (the web behind a proxy under a sub-path, e.g. /stowmesh; empty = the web at /web/)

    python -m stowmesh.api serve --host 127.0.0.1 --port 8080   # behind a reverse proxy with TLS
    python -m stowmesh.api serve --docs                       # with the API description too (/docs, /openapi.json) — development, tests
    python -m stowmesh.api device RF-07 --kind scanner        # a device + its token (shown only once)
    python -m stowmesh.api device RF-07 --server https://wms.example.com   # with the connection code for a QR too (app/)
    python -m stowmesh.api service ERP-1 erp_adapter --erp ERP1   # an ERP adapter token bound to its ERP system
    python -m stowmesh.api service PC-KANC ucto               # a service account token without an ERP system
    python -m stowmesh.api user jana --name "Jana" --roles admin,supervisor --new-pin   # the first administrator
    python -m stowmesh.api pin jano                           # sets the PIN (asks for it)
    python -m stowmesh.api badge jano                         # a new personal card (prints the code for printing a barcode)
    python -m stowmesh.api badge jano --code 004711           # a card with an own code (e.g. an attendance card)
    python -m stowmesh.api badge jano --clear                 # cancels the card
    python -m stowmesh.api revoke RF-07                       # a lost device: invalidates the tokens
    python -m stowmesh.api upgrade                            # after installing newer code: the database to its version
    python -m stowmesh.api purge-ui-events                    # from cron: deletes the old record of the app's controls
"""
import argparse
import getpass
import logging
import os
import secrets

from ..core import S
from ..db import Database
from . import auth


def database(serve=True):
    """serve=False: a short subcommand (device, revoke …) — STOWMESH_POOL_SIZE is not read, so a typo in it
    does not block e.g. invalidating a lost device (H5)."""
    from .app import _env_number
    e = os.environ
    pool = _env_number("STOWMESH_POOL_SIZE", None, 20, kind=int, upper=1000, least=1, zero=False) if serve else 2  # T5
    return Database(e["STOWMESH_DB_DIALECT"], host=e["STOWMESH_DB_HOST"], port=e["STOWMESH_DB_PORT"],
                    user=e["STOWMESH_DB_USER"], password=e["STOWMESH_DB_PASSWORD"], dbname=e["STOWMESH_DB_NAME"],
                    pool_size=pool)


def main():
    ap = argparse.ArgumentParser(prog="python -m stowmesh.api", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8080)
    s.add_argument("--docs", action="store_true", help="enables /docs, /redoc and /openapi.json (not on the internet)")
    s.add_argument("--no-docs", action="store_true", help=argparse.SUPPRESS)   # the default; old service units
    # Q7: the environment variable is read only by create_app (a bad value does not break other subcommands and the bounds are in one place)
    # H4: text, not float — create_app checks it the same as the variable (float would accept 1e-400, -0, 1_0 and spaces)
    s.add_argument("--tick-seconds", default=None,
                   help="interval of the scheduler in the API process (wave_tick for every warehouse); 0 = off "
                        "(otherwise STOWMESH_TICK_SECONDS, otherwise 60)")
    d = sub.add_parser("device")
    d.add_argument("code")
    d.add_argument("--kind", default="scanner", choices=("scanner", "printer", "pc", "scale"))
    d.add_argument("--server", help="server address for scanners (e.g. https://wms.example.com) — prints the connection code "
                                    "for a QR too")
    sv = sub.add_parser("service")
    sv.add_argument("device_code")
    sv.add_argument("login")
    sv.add_argument("--erp", help="code of the ERP system (erp_system.code) — required for an ERP adapter")
    es = sub.add_parser("erp", help="settings of an ERP system")
    es.add_argument("code", help="erp_system.code")
    es.add_argument("--cancel", required=True, choices=("erp", "wms"), help="who cancels its orders: the ERP by a message "
                    "(erp), or the office in Stowmesh and the ERP is told (wms)")
    u = sub.add_parser("user", help="creates or changes a user (the first administrator of a new installation too)")
    u.add_argument("login")
    u.add_argument("--name", required=True)
    u.add_argument("--roles", required=True, help="a comma-separated list of roles, e.g. admin,supervisor")
    u.add_argument("--inactive", action="store_true", help="the user does not log in")
    u.add_argument("--new-pin", action="store_true", help="generates a random 6-digit PIN and prints it")
    p = sub.add_parser("pin")
    p.add_argument("login")
    b = sub.add_parser("badge")
    b.add_argument("login")
    bx = b.add_mutually_exclusive_group()
    bx.add_argument("--code", help="code of an existing card (otherwise a random one is generated)")
    bx.add_argument("--clear", action="store_true", help="cancels the card")
    r = sub.add_parser("revoke")
    r.add_argument("code")
    sub.add_parser("upgrade", help="an existing database: everything this version of the code needs (all the upgrade-* "
                   "commands below at once); run it after every installation of newer code, repeating changes nothing")
    sub.add_parser("new-installation", help="a copy of a database (e.g. a trial made from the live one) or one restored from "
                   "a backup: gives it its own number and ends every login, so the scanners do not send it the steps scanned "
                   "for the original; run it before the server starts")
    sub.add_parser("upgrade-roles", help="an existing database: adds user roles from today's schema")
    sub.add_parser("upgrade-web", help="an existing database: app_user.email and sso_pass for the web (docs/web-sso.md), "
                   "user_warehouse (B3.4), notice_sent and the notify_* settings (B3.9), the profile of a "
                   "warehouse (Z99), the capacity of a place (Z100)")
    sub.add_parser("upgrade-count", help="an existing database: count with a check of the count (Z81)")
    sub.add_parser("upgrade-tag-return", help="an existing database: returning an issued tag (Z82)")
    sub.add_parser("upgrade-prefs", help="an existing database: a person's own settings of the app (sounds)")
    sub.add_parser("upgrade-pick17", help="an existing database: picking on the scanner (docs/decisions.md, ch. 6) (parcels, critical items…)")
    sub.add_parser("upgrade-new-goods", help="an existing database: the queue of new goods (Z86)")
    sub.add_parser("upgrade-short-release", help="an existing database: releasing an order shortened (Z87)")
    sub.add_parser("upgrade-labels", help="an existing database: printing labels from the server (Z88)")
    sub.add_parser("upgrade-putaway", help="an existing database: directed putaway with a cart (Z91)")
    sub.add_parser("upgrade-erp-versions", help="an existing database: versions of ERP messages (review v17)")
    sub.add_parser("upgrade-dispatch-queue", help="an existing database: claims of print jobs and carrier requests, "
                                                  "parcels on handover lists (review v18)")
    pu = sub.add_parser("purge-ui-events", help="deletes the record of the app's controls older than the kept days")
    pu.add_argument("--days", type=int, default=None, help="otherwise STOWMESH_UI_EVENTS_DAYS, otherwise 30")
    e = sub.add_parser("email", help="the user's e-mail for single sign-on to the web (docs/web-sso.md)")
    e.add_argument("login")
    e.add_argument("address", nargs="?", help="without an address the e-mail is cancelled")
    a = ap.parse_args()

    db = database(serve=a.cmd == "serve")
    try:
        if a.cmd == "serve":
            import uvicorn
            from .app import create_app, require_schema
            logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
            try:
                require_schema(db)
            except RuntimeError as e:
                raise SystemExit(str(e)) from None
            tick = a.tick_seconds
            if tick is None and "STOWMESH_TICK_SECONDS" not in os.environ:
                tick = 60                                  # serve: the scheduler runs by default (create_app: off)
            uvicorn.run(create_app(db, docs=a.docs, tick_seconds=tick), host=a.host, port=a.port)
        elif a.cmd == "device":
            auth.register_device(db, a.code, a.kind)
            token = auth.issue_token(db, a.code)
            print(token)
            if a.server:
                print(auth.connect_link(a.server, token))
        elif a.cmd == "service":
            auth.register_device(db, a.device_code, "integration")
            print(auth.issue_token(db, a.device_code, a.login, erp_code=a.erp))
        elif a.cmd == "user":
            from ..admin import put_user
            from ..core import DomainError
            roles = [r.strip() for r in a.roles.split(",") if r.strip()]
            try:
                with db.begin() as c:
                    out = put_user(c, login=a.login, name=a.name, roles=roles, is_active=not a.inactive)
            except DomainError as e:
                raise SystemExit(str(e)) from None
            print(f"{'created' if out['created'] else 'changed'}: {out['login']} ({', '.join(out['roles'])})")
            if a.new_pin:
                pin = "".join(secrets.choice("0123456789") for _ in range(6))
                auth.set_pin(db, a.login, pin)
                print(f"PIN: {pin}")
        elif a.cmd == "pin":
            pin = getpass.getpass("PIN: ")
            if pin != getpass.getpass("PIN znova: "):
                raise SystemExit("The PIN does not match")
            auth.set_pin(db, a.login, pin)
        elif a.cmd == "badge":
            try:
                print(auth.set_badge(db, a.login, "" if a.clear else a.code) or "card cancelled")
            except ValueError as e:
                raise SystemExit(str(e)) from None
        elif a.cmd == "revoke":
            print(f"invalidated tokens: {auth.revoke_device(db, a.code)}")
        elif a.cmd == "upgrade":
            from ..schema_state import upgrade_all
            done = upgrade_all(db)
            print(f"added: {', '.join(done)}" if done else "the database is up to date")
        elif a.cmd == "erp":
            with db.begin() as c:
                if not c.execute(f"UPDATE {S}.erp_system SET cancel_source = %(v)s WHERE code = %(c)s", {"v": a.cancel, "c": a.code}):
                    raise SystemExit(f"ERP system {a.code} does not exist")
            print(f"{a.code}: orders are cancelled by the {'ERP' if a.cancel == 'erp' else 'warehouse'}")
        elif a.cmd == "new-installation":
            print(f"installation: {auth.new_installation(db)} (everybody signs in again)")
        elif a.cmd == "upgrade-roles":
            from ..ddl import upgrade_roles
            added = upgrade_roles(db)
            print(f"added roles: {', '.join(added)}" if added else "the roles are up to date")
        elif a.cmd == "upgrade-web":
            from ..ddl import upgrade_web
            done = upgrade_web(db)
            print(f"added: {', '.join(done)}" if done else "the web schema is up to date")
        elif a.cmd == "upgrade-count":
            from ..ddl import upgrade_count
            done = upgrade_count(db)
            print(f"added: {', '.join(done)}" if done else "the count schema is up to date")
        elif a.cmd == "upgrade-tag-return":
            from ..ddl import upgrade_tag_return
            done = upgrade_tag_return(db)
            print(f"added: {', '.join(done)}" if done else "the schema of tag returns is up to date")
        elif a.cmd == "upgrade-prefs":
            from ..ddl import upgrade_prefs
            done = upgrade_prefs(db)
            print(f"added: {', '.join(done)}" if done else "people's settings are in the schema")
        elif a.cmd == "upgrade-pick17":
            from ..ddl import upgrade_pick17
            done = upgrade_pick17(db)
            print(f"added: {', '.join(done)}" if done else "picking on the scanner (docs/decisions.md, ch. 6) is in the schema")
        elif a.cmd == "upgrade-new-goods":
            from ..ddl import upgrade_new_goods
            done = upgrade_new_goods(db)
            print(f"added: {', '.join(done)}" if done else "the queue of new goods is in the schema")
        elif a.cmd == "upgrade-short-release":
            from ..ddl import upgrade_short_release
            done = upgrade_short_release(db)
            print(f"added: {', '.join(done)}" if done else "releasing an order shortened is in the schema")
        elif a.cmd == "upgrade-putaway":
            from ..ddl import upgrade_putaway
            done = upgrade_putaway(db)
            print(f"added: {', '.join(done)}" if done else "directed putaway is in the schema")
        elif a.cmd == "upgrade-labels":
            from ..ddl import upgrade_labels
            done = upgrade_labels(db)
            print(f"added: {', '.join(done)}" if done else "printing labels is in the schema")
        elif a.cmd == "upgrade-erp-versions":
            from ..ddl import upgrade_erp_versions
            done = upgrade_erp_versions(db)
            print(f"added: {', '.join(done)}" if done else "versions of ERP messages are in the schema")
        elif a.cmd == "upgrade-dispatch-queue":
            from ..ddl import upgrade_dispatch_queue
            done = upgrade_dispatch_queue(db)
            print(f"added: {', '.join(done)}" if done else "the claims of print jobs and carrier requests are in the schema")
        elif a.cmd == "purge-ui-events":
            from .app import ui_events_days
            from .ui_events import purge
            print(f"deleted events: {purge(db, ui_events_days(a.days))}")
        elif a.cmd == "email":
            try:
                print(auth.set_email(db, a.login, a.address) or "e-mail cancelled")
            except ValueError as e:
                raise SystemExit(str(e)) from None
    finally:
        db.close()


if __name__ == "__main__":
    main()
