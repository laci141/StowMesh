"""Settings of a warehouse on the web (review v19 #287): every setting of waves.SETTINGS with its meaning, default and
current value, changed through the domain command set_setting (the same check as through the API), and the history
of changes — who, when, from what to what (event_log 'setting', written by set_setting)."""
import json
import uuid

from fastapi import Request
from fastapi.responses import RedirectResponse
from starlette.concurrency import run_in_threadpool

from ..api.reads import LIMIT, TOP
from ..core import PROFILES, S, default_of, in_list, receipt_location_id
from ..i18n import Msg
from ..waves import SETTINGS
from . import csrf_ok, current_user, render, router, to_login
from .master import SHEETS
from .orders import EXPIRED, can, do, posted
from .reports import _int, warehouses, zone_of

HISTORY_MAX = 500
YES_NO = {"0": Msg("no"), "1": Msg("yes")}

# name: (title, what it does, choices or None = free text)
INFO = {
    "profile": (Msg("Profile of the warehouse"), Msg("Changes only the defaults of the settings marked “from the profile”: "
                "workshop = a small store with a label on every piece, issues and loans without a document; distribution = "
                "many people, zones, ERP documents for everything leaving. A value set by hand stays. Empty = no profile."),
                {"": Msg("none"), "workshop": Msg("workshop"), "distribution": Msg("distribution")}),
    "live": (Msg("Operation is live"), Msg("Once yes, the initial stock (opening) can no longer be written."), YES_NO),
    "tags_enabled": (Msg("Tags"), Msg("The warehouse uses tags (labels on goods or packages)."), YES_NO),
    "foreign_tag_pattern": (Msg("Labels printed elsewhere"), Msg("A regular expression of a whole code of labels printed "
                            "outside Stowmesh; such a code becomes a tag on its first use. A barcode with a valid check "
                            "digit (EAN-8, EAN-13) is never taken. Empty = only own and adopted tags."), None),
    "label_sheet": (Msg("Labels from the web"), Msg("Sheet or roll offered first when printing labels from the web."),
                    {k: v[0] for k, v in SHEETS.items()}),
    "label_printer": (Msg("Printer of parcel labels"), Msg("Code of the printer of parcel labels printed at release."), None),
    "release_labels": (Msg("Parcel labels at release"), Msg("0 = none, N labels per order, auto = estimate from the goods."),
                       None),
    "sscc_prefix": (Msg("Parcel code prefix"), Msg("Extension digit and GS1 company prefix of parcel codes (SSCC)."), None),
    "receipt_location": (Msg("Place of received goods"), Msg("Location of goods received without a scanned place. Empty = "
                         "the receiver scans the place."), None),
    "receipt_damaged_hold": (Msg("Hold of damaged receipt"), Msg("Hold code of goods damaged at receipt from a supplier."),
                             None),
    "surplus_pct": (Msg("Surplus over %"), Msg("A surplus over this percentage of the expected quantity is written as "
                    "held."), None),
    "surplus_qty": (Msg("Surplus with nothing expected"), Msg("With nothing expected, a surplus over this many pieces is "
                    "written as held."), None),
    "putaway_reserve_min": (Msg("Hold of a suggested place (min)"), Msg("An empty place suggested to an item is kept for "
                            "it this many minutes, so two workers do not get it. 0 = not kept."), None),
    "batch_move": (Msg("Batch move"), Msg("Several pieces to one place on the scanner: items = tags and items (one piece "
                   "or a count), tags = tags only, off = not offered."),
                   {"items": Msg("tags and items"), "tags": Msg("tags only"), "off": Msg("off")}),
    "receipt_location_shelf": (Msg("Receipt location on a shelf"), Msg("The place of received goods may be a shelf place "
                               "(its goods are not allocated until moved). No = only a receiving place."), YES_NO),
    "putaway_new_item": (Msg("Place of a new item"), Msg("An item lying nowhere that no putaway rule sends to a zone: "
                         "none = the worker scans a place; nearest = the empty place nearest to its goods."),
                         {"none": Msg("the worker scans a place"), "nearest": Msg("the nearest empty place")}),
    "abc_days": (Msg("ABC over days"), Msg("The ABC class of an item (putaway rules) counts its picks and issues of this "
                 "many days."), None),
    "abc_split": (Msg("ABC split (%)"), Msg("A,B: class A are the items making the first A % of pick lines, B up to B %, "
                  "C the rest and items not picked."), None),
    "offline_max_steps": (Msg("Steps kept without network"), Msg("How many steps a scanner keeps for a person while it "
                          "has no network; they are sent in order when it is back. 0 = none: every step waits for the "
                          "network."), None),
    "offline_max_hours": (Msg("Steps kept without network (h)"), Msg("A scanner takes no more steps without network "
                          "once its oldest kept step is this many hours old."), None),
    "notify_emails": (Msg("E-mail notifications to"), Msg("Addresses of the office separated by commas: they get an e-mail "
                      "about each new problem below once (the server needs a mail server, STOWMESH_SMTP_HOST). Only what "
                      "happens after the addresses are set is mailed. Empty = no e-mails."), None),
    "notify_events": (Msg("Notify about"), Msg("Separated by commas: erp = a message to the ERP rejected or given up, "
                      "short = a picked line short, new_goods = new goods waiting longer than the limit below, refused = "
                      "work on a scanner that did not get through (page Not through)."), None),
    "notify_erp_wait_hours": (Msg("ERP adapter stopped (h)"), Msg("With erp above: an e-mail once a day while messages wait "
                              "this many hours and the ERP adapter does not take them."), None),
    "receipt_part_min": (Msg("Part of a receipt to the ERP (min)"), Msg("Goods of an open receipt go to the ERP this many "
                         "minutes after the first scan of the part; once the ERP confirms them, they can be allocated. "
                         "0 = only by hand and when the receipt is closed."), None),
    "notify_new_goods_hours": (Msg("New goods waiting (h)"), Msg("New goods waiting in the queue longer than this many "
                               "hours are notified."), None),
    "returns_unannounced": (Msg("Return without a document"), Msg("A worker may take a return without a document from the "
                            "ERP."), YES_NO),
    "return_damaged_hold": (Msg("Hold of a damaged return"), Msg("Hold code of damaged goods from a return."), None),
    "issue_unannounced": (Msg("Issue without a document"), Msg("The supervisor and the office may issue goods without a "
                          "document from the ERP."), YES_NO),
    "loans_enabled": (Msg("Loans"), Msg("Equipment may be lent. No = no new loan; a loan made before is still "
                      "returned."), YES_NO),
    "loan_days": (Msg("Loan days"), Msg("Default due date of a loan in days. 0 = no due date."), None),
    "hold_erp_codes": (Msg("Holds told to the ERP"), Msg("Hold codes whose change the ERP is told about, separated by "
                       "commas."), None),
    "pick_assign": (Msg("Who takes a run"), Msg("pull = a picker takes the next run on the scanner; push = the "
                    "supervisor gives each run to a picker by name (Waves → run) — the picker sees only runs given to him, "
                    "a stale run stays his until the supervisor gives it to someone else."),
                    {"pull": Msg("the picker takes it (pull)"), "push": Msg("the supervisor assigns it (push)")}),
    "pick_release": (Msg("Release of orders"), Msg("manual = the office releases waves; continuous = “Next work” makes a "
                     "run from waiting orders."), {"manual": Msg("manual (waves)"), "continuous": Msg("continuous")}),
    "pick_abandon_min": (Msg("Idle run (min)"), Msg("A run nobody worked on this many minutes goes back to the pool (with "
                         "pull) or is shown as stale (with push)."), None),
    "pick_grouping": (Msg("Merging shipments"), Msg("The highest level at which orders of one shipment are merged."),
                      {"none": Msg("none"), "pick": Msg("in picking"), "handling_unit": Msg("on a pallet"),
                       "parcel": Msg("in a parcel")}),
    "pick_group_key": (Msg("What makes a shipment"), Msg("Fields of the order that must be the same, separated by commas "
                       "(customer, ship_to, ship_date, carrier, channel, kind, attrs.X)."), None),
    "pick_alloc": (Msg("Choice of stock"), Msg("fifo = the oldest lot first; distance = closer to the route within a "
                   "tolerance of days."), {"fifo": Msg("oldest first (FIFO)"), "distance": Msg("closer to the route")}),
    "pick_alloc_days": (Msg("Tolerance of days"), Msg("With “closer to the route”: how many days newer a lot may overtake "
                        "an older one."), None),
    "pick_min_life_days": (Msg("Minimum shelf life (days)"), Msg("Only a lot with at least this many days to its "
                           "best-before date is allocated."), None),
    "short_release": (Msg("An order lacking goods"), Msg("now = released shortened at once, wait = waits for the goods, "
                      "N = released shortened after N hours."), None),
    "pick_help_places": (Msg("Help with a large order"), Msg("An order in progress with at least this many open places is "
                         "offered to another picker as help. 0 = off."), None),
    "low_qty_confirm": (Msg("Question about what is left"), Msg("With at most this many pieces left after a pick, the "
                        "scanner asks “X pcs left?”."), None),
    "parcel_check_block": (Msg("Parcel with a difference"), Msg("A parcel with a check difference is not packed or shipped "
                           "until resolved."), YES_NO),
    "later_limit": (Msg("“Later” at one place"), Msg("“Later” from this many different people in a day means a recount "
                    "of the place."), None),
    "route_start": (Msg("Start of a run"), Msg("Code of the location where a run starts. Empty = the first stop."), None),
    "route_end": (Msg("End of a run"), Msg("Code of the location where a run ends. Empty = the last stop."), None),
    "pick_stop_s": (Msg("Time per stop (s)"), Msg("Estimated time per stop until the space model sets it."), None),
    "pick_speed_mps": (Msg("Walking speed (m/s)"), Msg("Speed for paths given only in metres."), None),
    "count_check": (Msg("Count with checks"), Msg("A count decides missing items and recounts a mismatch blind."), YES_NO),
    "pick_count_pct": (Msg("Counts during picking (%)"), Msg("Percentage of picks with a count of the place where the "
                       "picker stands."), None),
    "pick_count_cooldown_days": (Msg("Whole place counted after (days)"), Msg("A whole place is offered during picking if "
                                 "nobody counted it this many days."), None),
    "recount_daily": (Msg("Recounts a day"), Msg("Capacity of the daily list of suspicious places."), None),
    "recount_min_score": (Msg("Recount from score"), Msg("A place gets on the list from this suspicion score."), None),
    "signal_half_life_days": (Msg("Half-life of suspicion (days)"), Msg("After this many days a signal counts half."),
                              None),
}
GROUPS = [
    (Msg("Operation and labels"), ("profile", "live", "tags_enabled", "foreign_tag_pattern", "label_sheet", "label_printer",
                                   "release_labels", "sscc_prefix", "offline_max_steps", "offline_max_hours")),
    (Msg("Receiving and putaway"), ("receipt_location", "receipt_part_min", "receipt_damaged_hold", "surplus_pct", "surplus_qty",
                                    "receipt_location_shelf", "putaway_reserve_min", "putaway_new_item", "batch_move",
                                    "abc_days", "abc_split")),
    (Msg("Returns, issues and loans"), ("returns_unannounced", "return_damaged_hold", "issue_unannounced", "loans_enabled",
                                        "loan_days",
                                        "hold_erp_codes")),
    (Msg("Picking"), ("pick_assign", "pick_release", "pick_abandon_min", "pick_grouping", "pick_group_key", "pick_alloc",
                      "pick_alloc_days", "pick_min_life_days", "short_release", "pick_help_places", "low_qty_confirm",
                      "parcel_check_block", "later_limit")),
    (Msg("Route"), ("route_start", "route_end", "pick_stop_s", "pick_speed_mps")),
    (Msg("Counting"), ("count_check", "pick_count_pct", "pick_count_cooldown_days", "recount_daily",
                       "recount_min_score", "signal_half_life_days")),
    (Msg("Notifications"), ("notify_emails", "notify_events", "notify_erp_wait_hours", "notify_new_goods_hours")),
]


def _payload(v):
    return json.loads(v) if isinstance(v, str) else (v or {})


def history(c, wh, limit=HISTORY_MAX):
    """Changes of settings of the warehouse, newest first: Row-like dicts name, from, to, at, user."""
    rows = c.all(f"""
SELECT {TOP[c.dialect]} e.occurred_at, e.payload, u.display_name
  FROM {S}.event_log e LEFT JOIN {S}.app_user u ON u.id = e.user_id
 WHERE e.event_type = 'setting'
 ORDER BY e.occurred_at DESC, e.id DESC {LIMIT[c.dialect]}""", {"limit": limit * 4})
    out = []
    for r in rows:
        p = _payload(r.payload)
        if p.get("warehouse_id") == wh:
            out.append({"name": p.get("name"), "from": p.get("from"), "to": p.get("to"), "at": r.occurred_at,
                        "user": r.display_name})
    return out[:limit]


def _page(request, me, status=200, errors=None, wh=None, form=None):
    q = request.query_params
    with request.app.state.db.connect() as c:
        whs = warehouses(c, me)
        ids = [w.id for w in whs]
        wh = wh if wh in ids else _int(q.get("warehouse"))
        wh = wh if wh in ids else next(iter(ids), None)
        stored, hist = {}, []
        if wh is not None:
            p = {"w": wh}
            stored = {r.name: r.value for r in c.all(
                f"SELECT name, value FROM {S}.setting WHERE warehouse_id = %(w)s "
                f"AND name IN ({in_list('n', sorted(SETTINGS), p)})", p)}
            hist = history(c, wh)
            # review v19 #2 A27: a receipt location deactivated or renamed outside Stowmesh is not shown as set
            if stored.get("receipt_location") and receipt_location_id(c, wh) is None:
                errors = [*(errors or []), Msg("The receipt location {code} (setting receipt_location) is no longer a "
                                               "location of the warehouse — fix the setting",
                                               code=stored["receipt_location"])]
    last = {}
    for h in hist:
        last.setdefault(h["name"], h)
    only = q.get("name") if q.get("name") in SETTINGS else None
    prof = stored.get("profile")                    # B4: the default of a setting comes from the profile
    groups = [(title, [dict(name=n, title=INFO[n][0], help=INFO[n][1], choices=INFO[n][2],
                            value=(form or {}).get(n, stored.get(n, default_of(prof, n))), default=default_of(prof, n),
                            own=n in stored, profiled=n in PROFILES.get(prof or "", {}), last=last.get(n))
                       for n in names]) for title, names in GROUPS]
    return render(request, "settings.html", status, me=me, whs=whs, wh=wh, groups=groups, tz=zone_of(whs, wh),
                  history=[h for h in hist if only is None or h["name"] == only], only=only,
                  titles={n: INFO[n][0] for n in INFO}, errors=errors or [], step=str(uuid.uuid4()),
                  can_setting=can(me, "set_setting"), can_reset=can(me, "reset_setting"), saved=q.get("done") == "saved")


@router.get("/settings")
def settings_page(request: Request):
    me = current_user(request)
    if me is None:
        return to_login(request)
    return _page(request, me)


def _save(request, me, form):
    wh, name = _int(form.get("warehouse")), form.get("name") or ""
    if name not in SETTINGS:
        return _page(request, me, 400, [Msg("The form is not valid, load the page again.")], wh)
    value = form.get("value") or ""
    if form.get("reset"):                           # B4: back to the default (of the profile)
        _, err = do(request, me, "reset_setting", form.get("step"), warehouse_id=wh, name=name)
    else:
        keep = {"keep": form.get("keep") == "1"} if name == "profile" else {}
        _, err = do(request, me, "set_setting", form.get("step"), warehouse_id=wh, name=name, value=value.strip(),
                    **keep)
    if err is None:
        return RedirectResponse(f"/web/settings?warehouse={wh}&done=saved#s-{name}", status_code=303)
    return _page(request, me, 400, [err], wh, {name: value})


@router.post("/settings")
async def settings_submit(request: Request):
    me, form = await posted(request)
    if me is None:
        return to_login(request)
    if not csrf_ok(request, form):
        return await run_in_threadpool(_page, request, me, 400, [EXPIRED], _int(form.get("warehouse")))
    return await run_in_threadpool(_save, request, me, form)
