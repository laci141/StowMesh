"""The scheduler in the API process: every N seconds wave_tick for every warehouse — abandoned runs, template waves at times and
replan requests not processed after the step (M1). It runs in its own thread; an error of one warehouse
or of one round does not stop the scheduler. More API processes at once do no harm (every part of wave_tick has its own transaction
and locks). Steps are written under the user LOGIN without a PIN and without roles — nobody can log in with it.
"""
import logging
import threading
from datetime import datetime, timezone

from .core import S, Ctx, insert

log = logging.getLogger("stowmesh.scheduler")

LOGIN = "scheduler"


def scheduler_user(db, login=LOGIN):
    """Id of the scheduler user; created at the first start."""
    sql = f"SELECT id FROM {S}.app_user WHERE login = %(l)s"
    with db.connect() as c:
        uid = c.scalar(sql, {"l": login})
    if uid is None:
        try:
            with db.begin() as c:
                uid = insert(c, "app_user", dict(login=login, display_name="Scheduler"))
        except Exception:                       # another API process created it at the same time
            with db.connect() as c:
                uid = c.scalar(sql, {"l": login})
            if uid is None:
                raise
    return uid


def tick_all(db, ctx, started=None):
    """One round: wave_tick for every warehouse; started = since when the server runs. Returns {warehouse: result}; a failed warehouse is written to the log."""
    from .domain import run
    with db.connect() as c:
        whs = c.column(f"SELECT id FROM {S}.warehouse ORDER BY id")
    out = {}
    for wh in whs:
        try:
            out[wh] = res = run(db, ctx, "wave_tick", warehouse_id=wh)
            for e in res["errors"]:
                log.warning("sklad %s: %s %s: %s", wh, e["step"], e["id"], e["message"])
        except Exception:
            log.exception("scheduler: warehouse %s", wh)
    try:                                                    # Z88: print jobs that failed (printer off) again
        from .printing import retry_failed
        retry_failed(db)
    except Exception:
        log.exception("scheduler: print jobs")
    try:                                                    # Z89: calls to carriers that failed again
        from .carriers import retry_failed as retry_carriers
        retry_carriers(db)
    except Exception:
        log.exception("scheduler: carriers")
    try:                                                    # B3.9: e-mail notifications of the office
        from .alerts import send_due
        send_due(db, started=started)
    except Exception:
        log.exception("scheduler: notifications")
    return out


class Scheduler:
    def __init__(self, db, seconds=60, login=LOGIN):
        self.db, self.seconds, self.login = db, seconds, login
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        self._thread = threading.Thread(target=self._loop, name="stowmesh-scheduler", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=30)

    def _loop(self):
        ctx, started = None, datetime.now(timezone.utc)
        while not self._stop.wait(self.seconds):
            try:
                ctx = ctx or Ctx(user_id=scheduler_user(self.db, self.login))
                tick_all(self.db, ctx, started)
            except Exception:                   # the database is not available: try in the next round
                log.exception("scheduler")
