"""Synthetic warehouse for tests, other instances and CI — a whole database from one number (seed) and a few parameters.

Like the planets in Elite: nothing is stored, everything is derived. Same seed + parameters + GENERATOR_VERSION = same
warehouse on any computer and Python version (own random number generator, only addition, multiplication and division —
no log/sin, which may differ in the last bit per platform). The scenario fingerprint (digest) is printed; when a test
fails in CI, the seed and parameters are enough to reproduce the bug at home.

    .venv\\Scripts\\python tools\\synth.py show --size tiny --seed 1              # summary, sample names, fingerprint
    .venv\\Scripts\\python tools\\synth.py bulk --size medium --seed 7            # bulk into stowmesh_synth
    .venv\\Scripts\\python tools\\synth.py domain --size small --seed 3 --only pg # via domain commands
    .venv\\Scripts\\python tools\\synth.py bulk --size large --set days=400       # large warehouse, shorter history
    .venv\\Scripts\\python tools\\synth.py show --profile books --size small      # other profile (tools/synth_profiles.py)

Profile (tools/synth_profiles.py) = type of operation: items, zones, customers and channels, carriers, carts and picking
rules; size = how much of it there is. The warehouse described below is the parts profile (auto parts).

What gets created (all invented, in English, without personal data or third-party licences):
- warehouse workers with syllable names (about a third with diacritics: á, č, ö, ø …), login without diacritics,
  varying speed, on two shifts, occasionally absent;
- auto parts items ("Hex bolt M8x40 zinc", "Brake pad set front") with a code and EAN-13 with prefix 20–29 (GS1
  reserves it for internal use, it does not match any real product);
- locations as a grid: zone A shelving (A07-12-3), zone B pallet racks; customers and towns from syllables;
- operations by day: orders with hot items (≈ 20 % of items make most lines), weekdays vs.
  Saturday, seasonality by month; supplier purchase orders with lead time, partial deliveries, deliveries over two
  days, surplus to a pallet slot and replenishment from it; cancelled orders and new document versions;
- orders with an ERP header: customer channel (b2b service shops with route delivery, e-shop with parcel
  carriers, self-pickup at the counter), carrier, ship time by pickups and attrs; overnight after the last day
  orders wait for morning picking (backlog for waves, every profile channel at least once); pre-orders
  are allocated by ERP immediately (stay short) and again on release day;
- picking (configure): spatial model (hall with receiving, a rack block per zone, walk_seq from the model),
  cart types, carrier pickups, wave templates, settings and profile rules — the same for bulk and domain;
- planted shortages: goods physically disappear and the system does not know. The generator remembers them, so one can
  measure whether the warehouse found them (picking "Not found", scanner question, recount, count).

Two ways to load the same scenario:
  bulk   — history as when migrating from another system (tools/fill_builder.py): fast, even millions of movements;
           a final count settles planted shortages to the real state; invariant checker and stock = real state.
  domain — every step via domain commands (stowmesh.domain.run), so every row is created through the real
           rules; daily recount list and counting it; at the end the invariant checker and how many planted
           shortages the warehouse found. Times are "now" (the domain sets time itself), days are only step order.
"""
import argparse
import bisect
import hashlib
import heapq
import json
import os
import re
import sys
import time
import unicodedata
import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tools.synth_profiles import PROFILES  # noqa: E402 — after adding the repository root to the path

GENERATOR_VERSION = 4
M64 = (1 << 64) - 1
FRESH_DAYS = 30           # shorter shelf life = fresh goods: daily orders, next-day delivery

PRESETS = {
    # tiny = CI and tests (seconds even via domain), small = development via domain, medium = regular measurement,
    # large = big real warehouse (33 600 items, 14 000 locations, 81 000 orders, ~2 M movements)
    "tiny": dict(workers=4, items=60, locations=90, customers=15, suppliers=3, days=3, orders_per_day=12,
                 lines_per_order=2.5, shrink_per_day=1.0, start="2026-03-02"),
    "small": dict(workers=8, items=400, locations=500, customers=80, suppliers=6, days=10, orders_per_day=40,
                  lines_per_order=3.0, shrink_per_day=2.0, start="2026-03-02"),
    "medium": dict(workers=20, items=5000, locations=4000, customers=1500, suppliers=25, days=120,
                   orders_per_day=150, lines_per_order=4.0, shrink_per_day=3.0, start="2025-09-01"),
    "large": dict(workers=36, items=33600, locations=14000, customers=6000, suppliers=5, days=1620,
                   orders_per_day=65, lines_per_order=21.0, shrink_per_day=3.0, start="2022-06-27"),
}
INT_PARAMS = ("workers", "items", "locations", "customers", "suppliers", "days", "orders_per_day")

FLOAT_PARAMS = ("lines_per_order", "shrink_per_day")


# ------------------------------------------------------------------ random numbers (splitmix64)

class Rng:
    """Independent stream for each area (names, items, operations): changing the order count does not change names."""

    def __init__(self, seed, *labels):
        h = hashlib.sha256(repr((GENERATOR_VERSION, seed) + labels).encode()).digest()
        self.s = int.from_bytes(h[:8], "little")

    def u64(self):
        self.s = (self.s + 0x9E3779B97F4A7C15) & M64
        z = self.s
        z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & M64
        z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & M64
        return z ^ (z >> 31)

    def random(self):
        return (self.u64() >> 11) / 9007199254740992.0

    def below(self, n):
        return (self.u64() >> 11) % n

    def randint(self, a, b):
        return a + self.below(b - a + 1)

    def choice(self, seq):
        return seq[self.below(len(seq))]

    def chance(self, p):
        return self.random() < p

    def pick(self, cum):
        """Index by cumulative weights."""
        return min(bisect.bisect_right(cum, self.random() * cum[-1]), len(cum) - 1)


def cumulative(weights):
    out, t = [], 0.0
    for w in weights:
        t += w
        out.append(t)
    return out


def ceil(x):
    i = int(x)
    return i + (1 if x > i else 0)


# ------------------------------------------------------------------ names (syllables as in Elite)

ONSETS = ["b", "d", "f", "g", "h", "k", "l", "m", "n", "p", "r", "s", "t", "v", "z", "br", "dr", "kr", "st", "tr",
          "sh", "ch", "j", "gr", "pl", "sk", "th", "w"]
VOWELS = ["a", "e", "i", "o", "u", "a", "e", "o", "ai", "ea", "io", "ou", "y"]
CODAS = ["", "", "", "n", "r", "l", "s", "k", "m", "th", "nd", "st", "x"]
ACCENT = {"a": "áàåä", "e": "éèë", "i": "íï", "o": "óöøô", "u": "úüů", "c": "č", "s": "š", "z": "ž", "n": "ňñ",
          "r": "ř", "y": "ý", "t": "ť", "d": "ď", "l": "ľł"}
ASCII = {"ø": "o", "ł": "l", "ß": "ss"}
SURNAME_ENDS = ["", "", "son", "er", "ski", "ová", "ez", "ini", "berg", "sen", "ič", "ard"]
CITY_ENDS = ["ville", "burg", "ton", "stad", "ice", "ovo", "berg", "field", "ov", "any", "heim", ""]
COUNTRIES = [("SK", 60), ("CZ", 20), ("AT", 8), ("HU", 7), ("PL", 5)]


def word(rng, syllables):
    w = "".join(rng.choice(ONSETS) + rng.choice(VOWELS) for _ in range(syllables)) + rng.choice(CODAS)
    return w[:1].upper() + w[1:]


def accented(rng, w, n):
    chars = list(w)
    spots = [i for i, ch in enumerate(chars) if ch.lower() in ACCENT and chars[i + 1:i + 2] != ["h"]]
    for _ in range(min(n, len(spots))):
        i = spots.pop(rng.below(len(spots)))
        alt = rng.choice(ACCENT[chars[i].lower()])
        chars[i] = alt.upper() if chars[i].isupper() else alt
    return "".join(chars)


def to_ascii(s):
    s = "".join(ASCII.get(ch, ch) for ch in s)
    return "".join(ch for ch in unicodedata.normalize("NFKD", s) if not unicodedata.combining(ch))


def person(rng):
    first = word(rng, rng.randint(1, 2))
    last = word(rng, rng.randint(1, 2)) + rng.choice(SURNAME_ENDS)
    if rng.chance(1 / 3):                                  # about a third of names with diacritics
        first, last = accented(rng, first, rng.randint(0, 1)), accented(rng, last, rng.randint(1, 2))
    return first, last


def ean13(body12):
    s = sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(body12))
    return body12 + str((10 - s % 10) % 10)


def sscc18(body17):
    s = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(body17))
    return body17 + str((10 - s % 10) % 10)




# ------------------------------------------------------------------ world: people, items, locations, customers

@dataclass
class Item:
    sku: str
    name: str
    weight: Decimal
    volume: Decimal
    zone: str
    step: int                     # pack size: ordered in multiples
    eans: list
    supplier: int
    home: str = ""
    demand: float = 0.0           # expected pieces per calendar day
    release: date | None = None   # new release: first delivery on release day, only pre-orders before
    shelf_days: int = 0           # shelf life (days); 0 = no expiry date


@dataclass
class Worker:
    login: str
    display: str
    shift: int                    # 0 morning 6–14, 1 afternoon 14–22
    speed: float
    roles: list


@dataclass
class World:
    params: dict
    seed: int
    workers: list
    staff: dict                   # login -> (name, roles) including non-workers (office, ERP, migration)
    items: list
    locations: list               # [(code, zone)]
    customers: list               # [ship_to]
    lead_days: list               # supplier -> lead time (working days)
    item_cum: list = field(default_factory=list)
    cust_cum: list = field(default_factory=list)
    terms: list = field(default_factory=list)   # customer -> (channel, carrier, attrs)
    profile: object = None        # synth_profiles.Profile
    quarantine: str | None = None  # quarantine location for damaged goods from returns (only profile with returns)


def make_world(seed, p, prof):
    rng = Rng(seed, "people")
    used_logins, people = set(), []

    def new_person():
        first, last = person(rng)
        base = to_ascii(first[0] + last).lower()[:12]
        login, k = base, 1
        while login in used_logins:
            k += 1
            login = f"{base}{k}"
        used_logins.add(login)
        return login, f"{first} {last}"

    workers = []
    for i in range(p["workers"]):
        login, display = new_person()
        roles = ["picker", "receiver", "counter", "packer"] + (["supervisor"] if i == 0 else [])
        workers.append(Worker(login, display, i % 2, 0.7 + rng.random() * 0.7, roles))
    office, office_name = new_person()
    staff = {w.login: (w.display, w.roles) for w in workers}
    staff[office] = (office_name, ["office"])
    staff["erp"] = ("ERP interface", ["integration"])
    staff["migration"] = ("Data migration", ["admin", "integration"])

    rng = Rng(seed, "items")
    cat_cum = cumulative([w for _, _, w in prof.categories])
    items, skus, eans = [], set(), set()
    for _ in range(p["items"]):
        prefix, make, _w = prof.categories[rng.pick(cat_cum)]
        name, (w0, w1), (v0, v1), step, zone = make(rng)
        sku = f"{prefix}-{rng.randint(10000, 99999)}"
        while sku in skus:
            sku = f"{prefix}-{rng.randint(10000, 99999)}"
        skus.add(sku)
        codes = []
        for _ in range(1 if rng.chance(0.8) else 2):
            e = ean13(f"2{rng.randint(0, 9)}{rng.randint(0, 9999999999):010d}")
            if e not in eans:
                eans.add(e)
                codes.append(e)
        items.append(Item(sku, name, Decimal(str(round(w0 + rng.random() * (w1 - w0), 3))),
                          Decimal(str(round(v0 + rng.random() * (v1 - v0), 3))), zone, step, codes,
                          rng.below(p["suppliers"])))

    # locations by profile zones: aisle-rack-level grid (A01-07-3); the first zone gets the remainder
    counts = [max(1, p["locations"] * z.tenths // 10) for z in prof.zones[1:]]
    counts.insert(0, p["locations"] - sum(counts))
    locations = []
    for z, n in zip(prof.zones, counts):
        for k in range(n):
            aisle, rest = divmod(k, z.racks * z.levels)
            rack, level = divmod(rest, z.levels)
            locations.append((f"{z.code}{aisle + 1:02d}-{rack + 1:02d}-{level + 1}", z.code))
    by_zone = {z.code: [c for c, zz in locations if zz == z.code] for z in prof.zones}
    for it in items:
        it.home = rng.choice(by_zone[it.zone])

    # demand: random popularity rank, weight 1/rank (≈ 20 % of items make most lines)
    order = list(range(len(items)))
    for i in range(len(order) - 1, 0, -1):
        j = rng.below(i + 1)
        order[i], order[j] = order[j], order[i]
    weights = [0.0] * len(items)
    for rank, idx in enumerate(order):
        weights[idx] = 1.0 / (rank + prof.popularity_offset)
    total = sum(weights)
    lines_per_day = p["orders_per_day"] * p["lines_per_order"] * sum(prof.weekday_factor) / 7
    for it, w in zip(items, weights):
        it.demand = lines_per_day * w / total * it.step * 1.5 * prof.demand_scale
    if prof.new_release_share:                         # new releases among popular items, released during the scenario
        rr = Rng(seed, "releases")
        top = order[:max(1, len(items) // 5)]
        start = datetime.strptime(p["start"], "%Y-%m-%d").date()
        for _ in range(max(1, round(len(items) * prof.new_release_share))):
            it = items[top[rr.below(len(top))]]
            it.release = start + timedelta(days=rr.randint(1, max(1, p["days"] - 1)))
    if prof.shelf_life:                                # shelf life by category, own stream
        for it in items:
            lo, hi = prof.shelf_life[it.sku.split("-")[0]]
            it.shelf_days = Rng(seed, "shelf", it.sku).randint(lo, hi)

    rng = Rng(seed, "customers")
    customers = []
    ctry_cum = cumulative([w for _, w in COUNTRIES])
    for _ in range(p["customers"]):
        city = word(rng, rng.randint(1, 2)) + rng.choice(CITY_ENDS)
        if rng.chance(1 / 3):
            city = accented(rng, city, 1)
        country = COUNTRIES[rng.pick(ctry_cum)][0]
        customers.append({"name": f"{word(rng, rng.randint(1, 2))} {rng.choice(prof.company_ends)}", "city": city,
                          "zip": f"{rng.randint(10000, 99999)}", "country": country})
    lead = [Rng(seed, "supplier", s).randint(2, 6) for s in range(p["suppliers"])]
    w = World(p, seed, workers, staff, items, locations, customers, lead, profile=prof,
              quarantine="QUAR-01" if prof.returns else None)
    w.item_cum = cumulative(weights)
    w.cust_cum = cumulative([1.0 / (k + 1) for k in range(len(customers))])
    # own stream: trade terms do not change names or addresses
    w.terms = [prof.terms(Rng(seed, "terms", k)) for k in range(len(customers))]
    return w


# ------------------------------------------------------------------ space: model for configure() and pick times

PARK_M = 30.0              # from hall receiving to the car park
PARK_TRANSFER_S = 60.0     # walk ↔ car transfer at the car park
_LOC = re.compile(r"^([A-Z]+)(\d{2})-(\d{2})-(\d+)$")


def space_plan(w):
    """Shape of the synthetic spatial model: in each building (hall HALL and others from the profile) a star of
    edges from the entrance (HALL-DOCK, else the building car park) to zone blocks (generate_layout) or to hall unit
    doors; car edges join the buildings' car parks. Returns {"aisles": {zone: aisles}, "edges": model edges,
    "path": {zone: [(node, metres, mode)] from HALL-DOCK to the block entrance}} — configure() builds the model from it
    and Layout computes pick times, so history and the model have the same shape."""
    prof = w.profile
    walk, car = prof.travel_modes[0][0], prof.travel_modes[-1][0]
    unit_of = {z: u for u, _, zs in prof.units for z in zs}
    bld_of = {z: b for b, _, zs, _ in prof.buildings for z in zs}
    edges, path, aisles, door_at = [], {}, {}, {}
    dist = {None: 6.0}
    root = {None: []}
    if prof.buildings:
        edges.append({"from": "HALL-DOCK", "to": "HALL-PARK", "meters": PARK_M})
    for b, _, _, meters in prof.buildings:
        edges.append({"from": "HALL-PARK", "to": f"{b}-PARK", "meters": meters, "modes": car})
        dist[b] = 6.0
        root[b] = [("HALL-PARK", PARK_M, walk), (f"{b}-PARK", meters, car)]
    for z in prof.zones:
        n = sum(1 for _, zz in w.locations if zz == z.code)
        if not n:
            continue
        aisles[z.code] = a = ceil(n / (z.racks * z.levels))
        b, unit = bld_of.get(z.code), unit_of.get(z.code)
        start = "HALL-DOCK" if b is None else f"{b}-PARK"
        d = dist[b]
        if unit is None:
            edges.append({"from": start, "to": f"{z.code}-IN", "meters": d})
            path[z.code] = root[b] + [(f"{z.code}-IN", d, walk)]
        else:
            if unit not in door_at:
                door_at[unit] = d
                edges.append({"from": start, "to": f"{unit}-DOOR", "meters": d})
            edges.append({"from": f"{unit}-DOOR", "to": f"{z.code}-IN", "meters": 2.0})
            path[z.code] = root[b] + [(f"{unit}-DOOR", door_at[unit], walk), (f"{z.code}-IN", 2.0, walk)]
        dist[b] = d + a * z.pitch_m + 4
    return {"aisles": aisles, "edges": edges, "path": path}


class Layout:
    """Travel time between synthetic locations by space_plan and the generate_layout grid (location in aisle at
    y = (rack − 0.5) × width, height (level − 1) × level height, aisle to aisle at the front by spacing). Walking is
    divided by the worker pace, car and lift are not. Unknown location (receiving, quarantine) = hall receiving."""

    def __init__(self, w):
        prof = w.profile
        self.speed = {c: s for c, _, s in prof.travel_modes}
        self.walk = prof.travel_modes[0][0]
        self.zones = {z.code: z for z in prof.zones}
        self.path = space_plan(w)["path"]

    def _place(self, code):
        m = _LOC.match(code or "")
        if not m or m.group(1) not in self.path:
            return None
        z = self.zones[m.group(1)]
        return z, int(m.group(2)), (int(m.group(3)) - 0.5) * z.bay_m, (int(m.group(4)) - 1) * z.level_h_m

    def seconds(self, a, b, pace=1.0):
        pa, pb = self._place(a), self._place(b)
        v = self.speed[self.walk] * pace
        if pa == pb:
            return 0.0
        if pa and pb and pa[0] == pb[0]:
            z = pa[0]
            if pa[1] == pb[1]:
                return abs(pa[2] - pb[2]) / v + abs(pa[3] - pb[3]) * z.lift_s_per_m
            return (pa[2] + abs(pa[1] - pb[1]) * z.pitch_m + pb[2]) / v + (pa[3] + pb[3]) * z.lift_s_per_m
        s = 0.0
        for p in (pa, pb):
            if p:
                s += (p[2] + (p[1] - 1) * p[0].pitch_m) / v + p[3] * p[0].lift_s_per_m
        ca, cb = (self.path[p[0].code] if p else [] for p in (pa, pb))
        k = 0
        while k < min(len(ca), len(cb)) and ca[k] == cb[k]:
            k += 1
        for _, meters, mode in ca[k:] + cb[k:]:
            s += meters / v if mode == self.walk else meters / self.speed[mode] + 2 * PARK_TRANSFER_S
        return s


def due_at(prof, carrier, t):
    """Ship time of an order created at time t: the nearest carrier pickup that can still be made (lead time);
    self-pickup within counter_due_min minutes."""
    if carrier is None:
        return t + timedelta(minutes=prof.counter_due_min)
    times, days, lead = prof.carriers[carrier]
    for d in range(8):
        day = t.date() + timedelta(days=d)
        if str(day.isoweekday()) not in days:
            continue
        for hm in times:
            dep = datetime.combine(day, datetime.min.time()) + timedelta(hours=int(hm[:2]), minutes=int(hm[3:]))
            if dep - timedelta(minutes=lead) >= t:
                return dep
    raise RuntimeError(f"carrier {carrier} has no pickup")


# ------------------------------------------------------------------ scenario: operations by day

@dataclass
class Inbound:
    doc: str
    created: datetime
    supplier: int | None
    lines: dict                   # line no. -> (sku, expected)
    puts: list                    # [(time, line no., location, pieces, login)]
    kind: str = "purchase"        # customer_return = return from a customer (document from ERP)
    returns: dict | None = None   # return: line no. -> (reason, goods condition)
    orig: str | None = None       # return: original order
    best_before: dict = field(default_factory=dict)   # line no. -> expiry date of the delivered lot (food profile)


@dataclass
class Order:
    doc: str
    created: datetime
    ship_to: dict
    lines: dict                   # position -> (sku, pieces) — final version
    first_lines: dict | None      # original version if ERP sent a change (domain: change after allocation)
    start: datetime | None        # picking start (None = stays open)
    picker: str | None
    picks: list                   # [(time, position, location, sku, pieces, login, parcel)]
    shipped: datetime | None
    cancel: str | None            # None | "before" | "during"
    parcels: int
    sscc: list
    channel: str | None = None    # header from ERP (docs/behaviour.md 3.5)
    carrier: str | None = None
    due_at: datetime | None = None
    attrs: dict | None = None


@dataclass
class Scenario:
    world: World
    go_live: datetime
    horizon: datetime
    inbound: list
    orders: list
    moves: list                   # [(time, from, to, sku, pieces, login)]
    shrink: list                  # [(time, location, sku, pieces)] — planted shortages (unknown to the system)
    counts: list                  # [(time, location, sku, difference, login)] — recounts after "Not found" (bulk)
    physical: dict                # (location, sku) -> real pieces at the end
    stats: Counter
    digest: str = ""


class Sim:
    """Replays days in time (event heap). A stock deduction is recorded at the moment picking starts and the line
    time is always later, additions exactly at their time — so replaying by time, stock never drops below 0."""

    def __init__(self, world, seed):
        self.w, self.p = world, world.params
        self.rng = Rng(seed, "ops")
        self.seed = seed
        self.start = datetime.strptime(self.p["start"], "%Y-%m-%d")
        self.days = self.p["days"]
        self.horizon = self.start + timedelta(days=self.days - 1, hours=21)
        self.sys = defaultdict(int)          # (location, sku) -> pieces in the system
        self.phys = defaultdict(int)         # (location, sku) -> actual pieces
        self.locs_of = defaultdict(list)     # sku -> locations (home first)
        self.on_order = defaultdict(int)
        self.clock = {wk.login: self.start - timedelta(days=2) for wk in world.workers}
        self.items = {it.sku: it for it in world.items}
        self.inbound, self.orders, self.moves, self.shrink = [], [], [], []
        self.stats = Counter()
        self.po_no = self.so_no = self.sscc_no = 0
        self.heap = []                       # (time, sequence, kind, data)
        self.seq = 0
        self._absent = {}
        self.by_supplier = defaultdict(list)
        for it in world.items:
            self.by_supplier[it.supplier].append(it)
        self.counts = []                     # [(time, location, sku, diff, login)] recounts after a detected shortage
        self.count_pending = set()
        self.held = defaultdict(int)         # (location, sku) -> pieces on hold (damaged goods from returns)
        self.rt_no = 0
        self.fresh = any(0 < it.shelf_days < FRESH_DAYS for it in world.items)
        self.dated = defaultdict(list)       # sku -> [[expiry date, pieces]] (FEFO like the core; expired not shipped)
        ov = world.profile.overflow_zone
        self.pallet_places = [c for c, z in world.locations if z == ov]
        self.layout = Layout(world)
        self.remote_zones = {z for _, _, zs, _ in world.profile.buildings for z in zs}
        self.zone_of = dict(world.locations)

    # ---------- time and shifts
    def working(self, wk, day):
        key = (wk.login, day)
        v = self._absent.get(key)
        if v is None:
            wd = day.weekday()
            v = self._absent[key] = wd == 6 or (wd == 5 and wk.shift == 1) or \
                Rng(self.seed, "absent", wk.login, day.toordinal()).chance(0.04)
        return not v

    def window(self, wk, t):
        """Nearest time from t when the worker is on shift, and the end of that shift."""
        day = t.date()
        for _ in range(21):
            if self.working(wk, day):
                s = datetime.combine(day, datetime.min.time()) + timedelta(hours=6 + 8 * wk.shift)
                e = s + timedelta(hours=8)
                if t < e:
                    return max(t, s), e
            day += timedelta(days=1)
            t = datetime.combine(day, datetime.min.time())
        raise RuntimeError("nobody is at work for 3 weeks")

    def free_worker(self, t, role="picker"):
        best = None
        for wk in self.w.workers:
            if role not in wk.roles:
                continue
            s, e = self.window(wk, max(t, self.clock[wk.login]))
            if best is None or s < best[0]:
                best = (s, e, wk)
        return best

    def push(self, t, kind, data):
        self.seq += 1
        heapq.heappush(self.heap, (t, self.seq, kind, data))

    # ---------- stock
    def put(self, loc, sku, q):
        k = (loc, sku)
        if loc not in self.locs_of[sku]:
            if loc == self.items[sku].home:
                self.locs_of[sku].insert(0, loc)
            else:
                self.locs_of[sku].append(loc)
        self.sys[k] += q
        self.phys[k] += q

    def total(self, sku):
        return sum(self.sys[(loc, sku)] for loc in self.locs_of[sku])

    def usable(self, sku, day):
        """Stock for ordering: goods with an expiry date only if not yet expired a day after day."""
        if not self.items[sku].shelf_days:
            return self.total(sku)
        return min(self.total(sku), sum(q for bb, q in self.dated[sku] if bb > day + timedelta(days=1)))

    def take_dated(self, sku, q, day):
        """Issue of q pieces: first the lot that expires soonest (expired lots stay put)."""
        for lot in sorted(self.dated[sku]):
            if q <= 0:
                break
            if lot[0] >= day:
                x = min(q, lot[1])
                lot[1] -= x
                q -= x
        self.dated[sku] = [x for x in self.dated[sku] if x[1] > 0]

    # ---------- supplier purchase orders: each supplier once a week (its own day), by system state
    def reorder(self, day_end, sup, fresh=False):
        """Supplier purchase order by system state; fresh = daily order of fresh goods (short
        shelf life, next-day delivery, stock for a few days)."""
        lines = []
        cover = 3 if fresh else self.w.lead_days[sup] * 1.4 + 7 + 3   # lead time + until next order + buffer
        extra = 2 if fresh else 14
        for it in self.by_supplier[sup]:
            if fresh != (0 < it.shelf_days < FRESH_DAYS):
                continue
            have = self.usable(it.sku, day_end.date()) + self.on_order[it.sku]
            if have <= max(it.demand * cover, 2 * it.step):              # minimum stock even for the tail
                want = ceil(max(it.demand * (cover + extra), 4 * it.step) - have)
                q = max(it.step, ceil(want / it.step) * it.step)
                self.on_order[it.sku] += q
                lines.append((it.sku, q))
        if lines:
            self.purchase(day_end, sup, lines, lead=1 if fresh else None)

    def purchase(self, t, sup, lines, initial=False, lead=None):
        self.po_no += 1
        doc = Inbound(f"PO{t.year % 100:02d}{self.po_no:06d}", t, sup,
                      {str(n): (sku, q) for n, (sku, q) in enumerate(lines, 1)}, [])
        self.inbound.append(doc)
        if initial:
            return doc
        day = t.date() + timedelta(days=1)
        left = lead or self.w.lead_days[sup]
        while left > 0:
            if day.weekday() < 5:
                left -= 1
            if left:
                day += timedelta(days=1)
        self.push(datetime.combine(day, datetime.min.time()) + timedelta(hours=7, minutes=self.rng.below(120)),
                  "arrive", (doc, None))
        return doc

    def arrive(self, t, doc, rest):
        """Delivery: receipt and putaway to the home location, large packs of pallet items partly to a
        free pallet slot; 3 % of lines arrive short, 2 % of deliveries span two days (rest = day-one remainder)."""
        rng = self.rng
        s, e, wk = self.free_worker(t, "receiver")
        if s >= self.horizon:
            return
        todo = rest if rest is not None else [(n, q) for n, (_, q) in doc.lines.items()]
        late = []
        if rest is None and len(todo) > 1 and rng.chance(0.02):
            late = [x for x in todo if rng.chance(0.4)]
            if 0 < len(late) < len(todo):
                todo = [x for x in todo if x not in late]
            else:
                late = []
        tt = s
        for n, q in todo:
            sku = doc.lines[n][0]
            it = self.items[sku]
            self.on_order[sku] -= q
            if rest is None and q > 1 and rng.chance(0.03):
                q -= rng.randint(1, max(1, q // 3))
                self.stats["deliveries: a line came short"] += 1
            places = [(it.home, q)]
            if self.pallet_places and q >= 4 * it.step and \
                    rng.chance(0.5 if it.zone == self.w.profile.overflow_zone else 0.15):   # surplus to a pallet slot
                over = rng.choice(self.pallet_places)
                if over != it.home:
                    half = q // 2 // it.step * it.step or it.step
                    places = [(it.home, half), (over, q - half)]
            for loc, x in places:
                tt += timedelta(seconds=int(25 / wk.speed) + rng.below(20))
                doc.puts.append((tt, n, loc, x, wk.login))
                self.put(loc, sku, x)
                self.expiry(doc, n, tt)
                if n in doc.best_before:
                    self.dated[sku].append([doc.best_before[n], x])
        self.clock[wk.login] = tt + timedelta(minutes=2)
        if late:
            self.push(datetime.combine(tt.date() + timedelta(days=1), datetime.min.time()) + timedelta(hours=8),
                      "arrive", (doc, late))
            self.stats["deliveries over two days"] += 1

    def expiry(self, doc, n, t):
        """Expiry date of the delivered lot (own stream): fresh goods, or the supplier sends older ones (shortened
        shelf life) — such a lot expires sooner than goods received before it."""
        it = self.items[doc.lines[n][0]]
        if not it.shelf_days or n in doc.best_before:
            return
        r, life = Rng(self.seed, "expiry", doc.doc, n), it.shelf_days
        if r.chance(self.w.profile.short_dated):
            age = life // 2 + r.below(life // 4 + 1)
            self.stats["lots with a short shelf life"] += 1
        else:
            age = r.below(life // 6 + 1)
        doc.best_before[n] = t.date() + timedelta(days=life - age)
        self.stats["lots with a use-by date"] += 1

    # ---------- orders
    def new_order(self, t, channel=None):
        rng, w = self.rng, self.w
        prof = w.profile
        self.so_no += 1
        cust = None
        if channel is not None:                    # forced channel: a random customer of that channel
            cands = [k for k in range(len(w.customers)) if w.terms[k][0] == channel]
            cust = cands[rng.below(len(cands))]
        if prof.lines is None:                     # shared line-count distribution (geometric)
            n_lines, p = 1, 1 - 1 / self.p["lines_per_order"]
            while n_lines < 6 * self.p["lines_per_order"] and rng.chance(p):
                n_lines += 1
        else:                                      # profile: order shape by customer channel
            if cust is None:
                cust = rng.pick(w.cust_cum)
            channel = w.terms[cust][0]
            n_lines = prof.lines(rng, channel, self.p["lines_per_order"])
        chosen = []
        for _ in range(n_lines):
            for _try in range(5):
                it = w.items[rng.pick(w.item_cum)]
                if it.sku not in chosen:
                    chosen.append(it.sku)
                    break
        lines = {}
        for seq, sku in enumerate(chosen, 1):
            if prof.qty is None:
                k = 1 if rng.chance(0.7) else (2 if rng.chance(0.7) else rng.randint(3, 4))
            else:
                k = prof.qty(rng, channel)
            lines[str(seq)] = (sku, self.items[sku].step * k)
        first = None
        if rng.chance(0.03):                       # ERP sends a new version: quantity change or an extra line
            first = dict(lines)
            if rng.chance(0.5) or len(w.items) < 2:
                seq = rng.choice(sorted(lines))
                sku, q = lines[seq]
                lines[seq] = (sku, q + self.items[sku].step)
            else:
                it = w.items[rng.pick(w.item_cum)]
                if it.sku not in chosen:
                    lines[str(len(lines) + 1)] = (it.sku, it.step)
            if lines == first:
                first = None
        cancel = None
        if rng.chance(0.015):
            cancel = "before" if rng.chance(0.7) else "during"
        k = rng.pick(w.cust_cum) if cust is None else cust
        channel, carrier, attrs = w.terms[k]
        o = Order(f"SO{t.year % 100:02d}{self.so_no:07d}", t, w.customers[k], lines, first,
                  None, None, [], None, cancel, 1 + (len(lines) - 1) // 6, [], channel, carrier, due_at(w.profile, carrier, t),
                  attrs)
        self.stats[f"orders channel {channel}"] += 1
        self.orders.append(o)
        ready = t + timedelta(minutes=5 + rng.below(40))
        rel = max((self.items[sku].release for sku, _ in lines.values()
                   if self.items[sku].release is not None and self.items[sku].release >= t.date()), default=None)
        if rel is not None:                        # pre-order: picked on release day after the goods arrive
            ready = max(ready, datetime.combine(rel, datetime.min.time()) + timedelta(hours=10, minutes=rng.below(60)))
            self.stats["orders with a preorder"] += 1
        s, e, wk = self.free_worker(ready)
        if s <= self.horizon - timedelta(hours=1):
            self.push(s, "pick", o)

    def pick(self, t, o):
        rng = self.rng
        s, e, wk = self.free_worker(t)
        if s > t:                                  # the worker got busy meanwhile — wait for a free one
            if s <= self.horizon - timedelta(hours=1):
                self.push(s, "pick", o)
            return
        o.start, o.picker = t, wk.login
        if o.cancel:                               # cancelled: no movements (the domain plays "during" itself)
            self.clock[wk.login] = t + timedelta(minutes=2)
            self.stats[f"orders cancelled ({o.cancel})"] += 1
            return
        tt, prev = t, None
        for k in range(o.parcels):
            self.sscc_no += 1
            o.sscc.append(sscc18(f"020{self.seed % 100000:05d}{self.sscc_no:09d}"))
        for i, (seq, (sku, q)) in enumerate(o.lines.items()):
            need = q
            for loc in list(self.locs_of[sku]):
                if need == 0:
                    break
                key = (loc, sku)
                if self.sys[key] <= 0:
                    continue
                take = min(need, self.phys[key])
                if self.phys[key] < min(need, self.sys[key]) and key not in self.count_pending:
                    self.stats["pick: the picker did not find everything → recount"] += 1
                    self.count_pending.add(key)
                    self.push(t + timedelta(minutes=60 + rng.below(120)), "count", key)
                if take <= 0:
                    continue
                # travel from the previous place (first from receiving) + pick by quantity, worker pace
                tt += timedelta(seconds=int(self.layout.seconds(prev, loc, wk.speed)
                                            + (8 + 4 * min(take // self.items[sku].step, 5)) / wk.speed)
                                + rng.below(10))
                prev = loc
                o.picks.append((tt, seq, loc, sku, take, wk.login, f"{o.doc}/{i % o.parcels}"))
                if self.zone_of.get(loc) in self.remote_zones:
                    self.stats["picks in another building"] += 1
                self.sys[key] -= take
                self.phys[key] -= take
                self.take_dated(sku, take, t.date())
                need -= take
                if self.sys[key] == 0 and loc == self.items[sku].home:
                    self.replenish(tt, sku)
            if need:
                self.stats["lines not delivered (no goods)"] += 1
        self.clock[wk.login] = tt + timedelta(minutes=1)
        if not o.picks:
            o.cancel = "before"
            self.stats["orders without goods (cancelled)"] += 1
            return
        o.shipped = tt + timedelta(minutes=30 + rng.below(120))
        prof = self.w.profile
        if prof.returns:                           # own stream: returns do not change the rest of operations
            rr = Rng(self.seed, "return", o.doc)
            if rr.chance(prof.returns):
                got = defaultdict(int)
                for p in o.picks:
                    got[p[3]] += p[4]
                back = [(sku, q) for sku, q in sorted(got.items()) if rr.chance(0.6)] or [sorted(got.items())[0]]
                lines = [(sku, q, rr.choice(prof.return_reasons)[0],
                          "damaged" if rr.chance(prof.damaged_share) else "sellable") for sku, q in back]
                at = o.shipped + timedelta(days=rr.randint(1, 6), minutes=rr.below(8 * 60))
                if at <= self.horizon - timedelta(hours=2):
                    self.push(at, "return", (o, lines))

    def customer_return(self, t, o, lines):
        """Return from a customer: ERP sends a document when the parcel arrives; sellable goods go back to the home
        location, damaged ones to quarantine and on hold (not shipped)."""
        s, e, wk = self.free_worker(t, "receiver")
        if s >= self.horizon:
            return
        self.rt_no += 1
        doc = Inbound(f"RT{t.year % 100:02d}{self.rt_no:06d}", t, None,
                      {str(n): (sku, q) for n, (sku, q, _, _) in enumerate(lines, 1)}, [], kind="customer_return",
                      returns={str(n): (r, c) for n, (_, _, r, c) in enumerate(lines, 1)}, orig=o.doc)
        tt = s
        for n, (sku, q, _, cond) in enumerate(lines, 1):
            tt += timedelta(seconds=int(40 / wk.speed) + self.rng.below(20))
            if cond == "damaged":
                doc.puts.append((tt, str(n), self.w.quarantine, q, wk.login))
                self.held[(self.w.quarantine, sku)] += q
                self.stats["returns: damaged pieces"] += q
            else:
                home = self.items[sku].home
                doc.puts.append((tt, str(n), home, q, wk.login))
                self.put(home, sku, q)
                self.stats["returns: pieces back to stock"] += q
        self.inbound.append(doc)
        self.clock[wk.login] = tt + timedelta(minutes=2)
        self.stats["returns"] += 1

    def replenish(self, t, sku):
        """Home is empty, goods are at another location → move (the worker moves what they actually see)."""
        home = self.items[sku].home
        for loc in self.locs_of[sku]:
            if loc != home and self.phys[(loc, sku)] > 0:
                self.push(t + timedelta(minutes=20 + self.rng.below(40)), "move", (loc, home, sku))
                return

    def move(self, t, src, dst, sku):
        q = self.phys[(src, sku)]
        if q <= 0 or self.sys[(src, sku)] < q:
            return
        s, e, wk = self.free_worker(t)
        self.moves.append((t, src, dst, sku, q, wk.login))
        self.sys[(src, sku)] -= q
        self.phys[(src, sku)] -= q
        self.put(dst, sku, q)
        self.stats["moves (replenishment)"] += 1

    def count(self, t, key):
        """Location recount after "Not found": system = reality."""
        self.count_pending.discard(key)
        delta = self.phys[key] - self.sys[key]
        if delta:
            s, e, wk = self.free_worker(t, "counter")
            self.counts.append((t, key[0], key[1], delta, wk.login))
            self.sys[key] += delta
            self.stats["recounts with a difference"] += 1

    def plant_shrink(self, t, day_keys):
        """Goods physically disappear (theft, damage, wrong putaway) — the system does not know."""
        cands = [k for k in day_keys if self.phys[k] > 0]
        if not cands:
            return
        k = cands[self.rng.below(len(cands))]
        q = min(self.phys[k], self.rng.randint(1, 3))
        self.phys[k] -= q
        self.shrink.append((t, k[0], k[1], q))

    # ---------- whole run
    def run(self):
        w, rng = self.w, self.rng
        # initial state: deliveries the day before the start, stock for ~25 days
        t0 = self.start - timedelta(days=1)
        by_sup = defaultdict(list)
        for it in w.items:
            if it.release is None:
                days = 4 if 0 < it.shelf_days < FRESH_DAYS else 25        # fresh goods only for a few days
                by_sup[it.supplier].append((it.sku, max(2 * it.step, ceil(it.demand * days / it.step) * it.step)))
        crew = {wk.login: t0 + timedelta(hours=6) for wk in w.workers}
        logins = [wk.login for wk in w.workers]
        speed = {wk.login: wk.speed for wk in w.workers}
        for sup, lines in sorted(by_sup.items()):
            for k in range(0, len(lines), 200):
                doc = self.purchase(t0 - timedelta(days=1), sup, lines[k:k + 200], initial=True)
                for n, (sku, q) in doc.lines.items():
                    login = min(logins, key=lambda x: (crew[x], x))
                    crew[login] += timedelta(seconds=int(25 / speed[login]) + rng.below(10))
                    doc.puts.append((crew[login], n, self.items[sku].home, q, login))
                    self.put(self.items[sku].home, sku, q)
                    self.expiry(doc, n, crew[login])
                    if n in doc.best_before:
                        self.dated[sku].append([doc.best_before[n], q])
        for login, t in crew.items():
            self.clock[login] = max(self.clock[login], t)
        self.go_live = t0
        for it in w.items:                         # new releases: ordered ahead, arrive on release-day morning
            if it.release is not None:
                q = max(2 * it.step, ceil(it.demand * 25 / it.step) * it.step)
                self.on_order[it.sku] += q
                doc = self.purchase(t0, it.supplier, [(it.sku, q)], initial=True)
                self.push(datetime.combine(it.release, datetime.min.time()) + timedelta(hours=6, minutes=rng.below(60)),
                          "arrive", (doc, None))

        for d in range(self.days):
            day = self.start + timedelta(days=d)
            factor = w.profile.weekday_factor[day.weekday()] * w.profile.month_factor[day.month - 1]
            x = self.p["orders_per_day"] * factor * (0.9 + 0.2 * rng.random())
            n = int(x) + (1 if rng.chance(x - int(x)) else 0)
            times = sorted(day + timedelta(hours=6, minutes=rng.below(14 * 60)) for _ in range(n))
            for t in times:
                self.push(t, "order", None)
            self.push(day + timedelta(hours=21, minutes=30), "day_end", d)
            day_keys = []
            while self.heap and self.heap[0][0] <= day + timedelta(hours=23, minutes=59):
                t, _, kind, data = heapq.heappop(self.heap)
                if kind == "order":
                    self.new_order(t)
                elif kind == "pick":
                    before = len(data.picks)
                    self.pick(t, data)
                    day_keys += [(p[2], p[3]) for p in data.picks[before:]]
                elif kind == "arrive":
                    self.arrive(t, *data)
                elif kind == "move":
                    self.move(t, *data)
                elif kind == "count":
                    self.count(t, data)
                elif kind == "return":
                    self.customer_return(t, *data)
                elif kind == "day_end":
                    x = self.p["shrink_per_day"]
                    for _ in range(int(x) + (1 if rng.chance(x - int(x)) else 0)):
                        self.plant_shrink(t, day_keys)
                    if d < self.days - 1 and day.weekday() < 5:
                        for sup in range(self.p["suppliers"]):
                            if sup % 5 == day.weekday():
                                self.reorder(t, sup)
                            if self.fresh:
                                self.reorder(t, sup, fresh=True)
        # night after the last day: orders wait for morning picking (backlog for waves and rule preview)
        for t in sorted(self.horizon + timedelta(minutes=1 + rng.below(8 * 60))
                        for _ in range(max(1, self.p["orders_per_day"] // 2))):
            self.new_order(t)
        # every channel is in the backlog so that the preview checks the rule of every profile channel
        night = [o for o in self.orders if o.created > self.horizon]
        for ch in sorted({x[0] for x in self.w.terms} - {o.channel for o in night}):
            self.new_order(self.horizon + timedelta(minutes=8 * 60 + 1 + rng.below(60)), channel=ch)
        self.stats["orders open at the end"] = sum(1 for o in self.orders if o.start is None)
        self.stats["receipts awaiting delivery"] = sum(1 for d in self.inbound if not d.puts)
        phys = {k: v for k, v in self.phys.items() if v > 0}
        sc = Scenario(w, self.go_live, self.horizon, self.inbound, self.orders, self.moves, self.shrink, self.counts,
                      phys, self.stats)
        sc.digest = digest(sc)
        return sc


def params_for(size, overrides=()):
    p = dict(PRESETS[size])
    for kv in overrides:
        k, v = kv.split("=", 1)
        if k not in p:
            raise SystemExit(f"unknown parameter {k} (known: {', '.join(p)})")
        p[k] = int(v) if k in INT_PARAMS else float(v) if k in FLOAT_PARAMS else v
    return p


def generate(seed, size="tiny", overrides=(), profile="parts"):
    p = params_for(size, overrides)
    return Sim(make_world(seed, p, PROFILES[profile]), seed).run()


def digest(sc):
    """Fingerprint of the whole scenario (world + operations) — same seed + parameters + version = same fingerprint."""
    h = hashlib.sha256()

    def up(*v):
        h.update(repr(v).encode())

    w = sc.world
    up(GENERATOR_VERSION, w.seed, sorted(w.params.items()))
    if w.profile.code != "parts":                  # auto parts = original warehouse, fingerprint without profile
        up(w.profile.code, [(it.sku, it.release) for it in w.items])
    for wk in w.workers:
        up(wk.login, wk.display, wk.shift, wk.speed, wk.roles)
    up(sorted(w.staff.items()))
    for it in w.items:
        up(it.sku, it.name, it.weight, it.volume, it.zone, it.step, it.eans, it.supplier, it.home)
    up(w.locations, w.customers, w.lead_days, w.terms)
    for d in sc.inbound:
        up(d.doc, d.created, d.supplier, sorted(d.lines.items()), d.puts)
        if d.kind != "purchase":
            up(d.kind, sorted(d.returns.items()), d.orig)
        if d.best_before:
            up(sorted(d.best_before.items()))
    for o in sc.orders:
        up(o.doc, o.created, o.ship_to, o.lines, o.first_lines, o.start, o.picker, o.picks, o.shipped, o.cancel,
           o.sscc, o.channel, o.carrier, o.due_at, o.attrs)
    up(sc.moves, sc.shrink, sc.counts, sorted(sc.physical.items()))
    return h.hexdigest()


# ------------------------------------------------------------------ source for bulk loading (fill_builder)

class SynthSource:
    erp = ("ERP", "synthetic")
    uom = "pcs"
    lang = "en"
    migration_login = "migration"
    no_pick_reason = "Cancelled by customer"

    def __init__(self, sc):
        self.sc = sc
        prof = sc.world.profile
        self.warehouse = ("SYN", prof.warehouse_name)
        self.owner = ("DEMO", prof.owner_name)
        self.zones = [(z.code, z.name) for z in prof.zones]
        self.default_zone = prof.zones[0].code
        self.hold_codes = [("QC", "Quality check")] + ([("DAMAGED", "Damaged return")] if prof.returns else [])
        self.return_reasons = list(prof.return_reasons)
        self.go_live = sc.go_live
        self.closing = sc.horizon + timedelta(hours=8)          # after the last parcels are shipped
        self.stats = Counter({f"scenario: {k}": v for k, v in sc.stats.items()})
        self.stats["scenario: planted shortages"] = len(sc.shrink)
        self.stats["scenario: planted shortages pieces"] = sum(x[3] for x in sc.shrink)

    def master(self):
        w = self.sc.world
        created = self.sc.go_live - timedelta(days=30)
        items = {it.sku: (it.name, it.weight, it.volume, True, created) for it in w.items}
        barcodes = [(it.sku, e) for it in w.items for e in it.eans]
        locations = {code: (zone, True, created) for code, zone in w.locations}
        if w.quarantine:
            locations[w.quarantine] = (w.profile.zones[0].code, True, created, "quarantine")
        return items, barcodes, locations, dict(w.staff)

    def inbound(self):
        out = []
        for d in self.sc.inbound:
            if not d.puts:
                continue
            doc = {"doc": d.doc, "kind": d.kind, "created": d.created, "lines": d.lines,
                   "puts": [(t, n, loc, Decimal(q), u) for t, n, loc, q, u in d.puts]}
            if d.best_before:                                  # lot expiry date (P1, lot.best_before)
                doc["best_before"] = dict(d.best_before)
            if d.returns:
                doc["returns"] = d.returns
                doc["hold"] = {n: "DAMAGED" for n, (_, cond) in d.returns.items() if cond == "damaged"}
            out.append(doc)
        return out

    def outbound(self):
        docs, sscc = [], {}
        for o in self.sc.orders:
            if o.start is None:
                continue                                       # open at the end — bulk loads only closed ones
            picks = sorted(o.picks)
            for k, code in enumerate(o.sscc):
                sscc[f"{o.doc}/{k}"] = code
            docs.append({"doc": o.doc, "created": o.created, "shipped": o.shipped, "ship_to": o.ship_to,
                         "channel": o.channel, "carrier_code": o.carrier, "due_at": o.due_at, "attrs": o.attrs,
                         "lines": {seq: (sku, Decimal(q), seq) for seq, (sku, q) in o.lines.items()},
                         "picks": [(t, seq, loc, sku, Decimal(q), u, lab) for t, seq, loc, sku, q, u, lab in picks]})
        return docs, sscc

    def moves(self):
        return [(t, a, b, sku, Decimal(q), u) for t, a, b, sku, q, u in self.sc.moves]

    def counts(self):
        return [(t, loc, sku, Decimal(q), u) for t, loc, sku, q, u in self.sc.counts]

    def target(self):
        return {k: Decimal(v) for k, v in self.sc.physical.items()}, {}


def rows_dir(name):
    return os.path.join(ROOT, "build", "synth", name, "rows")


def bulk(sc, name="stowmesh_synth", dialects=None, quiet=False, rows=None, then=None):
    """Bulk load of database name (rows into the rows folder, default build/synth/<name>/rows);
    returns {dialect: (ok, findings), "stats": build statistics}; then(db) is called before closing the database
    (results in "then" per dialect)."""
    from stowmesh.db import MS, PG
    from tools.fill_builder import Builder, load_db, verify
    rd = rows or rows_dir(name)
    b = Builder(SynthSource(sc), rd)
    if quiet:
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()):
            b.build()
    else:
        b.build()
    out = {}
    for dialect in dialects or (PG, MS):
        db = load_db(dialect, name, rd, quiet=quiet)
        try:
            configure(db, sc)
            out[dialect] = verify(dialect, db, b.target, "actual state")
            if then is not None:
                out.setdefault("then", {})[dialect] = then(db)
        finally:
            db.close()
    out["stats"] = dict(b.stats)
    return out


# ------------------------------------------------------------------ picking: model, carts, pickups, rules



def _rule_places(prof):
    """Sort and merge location codes referenced by profile rules."""
    return {r[k] for r in prof.pick_rules for k in ("sort_at", "merge_at") if k in r}


def configure(db, sc):
    """Picking setup of the synthetic warehouse (docs/behaviour.md 3.5) via domain commands: travel mode, spatial model
    (hall with receiving and a rack block per zone, walk_seq from the model), cart types, carrier pickups, wave
    templates, settings and rules. Creates receiving location DOCK-01 if missing (bulk loading does not have it)."""
    from stowmesh.domain import Ctx, _insert, run
    w = sc.world
    prof = w.profile
    boss = next(wk.login for wk in w.workers if "supervisor" in wk.roles)
    with db.begin() as c:
        wh = c.scalar("SELECT id FROM stowmesh.warehouse WHERE code = 'SYN'")
        uid = c.scalar("SELECT id FROM stowmesh.app_user WHERE login = %(l)s", {"l": boss})
        if not c.scalar("SELECT COUNT(*) FROM stowmesh.location WHERE warehouse_id = %(w)s AND code = 'DOCK-01'",
                        {"w": wh}):
            zone = c.scalar("SELECT id FROM stowmesh.zone WHERE warehouse_id = %(w)s AND code = %(z)s",
                            {"w": wh, "z": prof.zones[0].code})
            _insert(c, "location", dict(warehouse_id=wh, zone_id=zone, code="DOCK-01", kind="receiving", walk_seq=0),
                    returning=False)
        # sort and merge locations from rules at dispatch, carts for picking (batch, merge): for each type
        # as many carts as there are workers
        zone = c.scalar("SELECT id FROM stowmesh.zone WHERE warehouse_id = %(w)s AND code = %(z)s",
                        {"w": wh, "z": prof.zones[0].code})
        have = set(c.column("SELECT code FROM stowmesh.location WHERE warehouse_id = %(w)s", {"w": wh}))
        for code in _rule_places(prof) - have:
            _insert(c, "location", dict(warehouse_id=wh, zone_id=zone, code=code, kind="shipping", walk_seq=0),
                    returning=False)
        for ct in prof.cart_types:
            for i in range(1, 3 * len(w.workers) + 1):      # handed-over carts wait for merging — more than people
                if f"{ct[0]}-{i:02d}" not in have:
                    _insert(c, "location", dict(warehouse_id=wh, zone_id=zone, code=f"{ct[0]}-{i:02d}", kind="cart"),
                            returning=False)
    ctx = Ctx(user_id=uid)

    def do(command, **kw):
        return run(db, ctx, command, **kw)

    plan = space_plan(w)
    bld = prof.buildings                             # extra buildings: campus SITE, hall + buildings at building level
    spaces = [{"code": "SITE", "name": "Site", "level": "site", "inner_rule": "graph"}] if bld else []
    spaces.append({"code": "HALL", "name": "Hall", "level": "building" if bld else "hall", "inner_rule": "graph",
                   **({"parent": "SITE"} if bld else {})})
    spaces += [{"code": b, "name": name, "level": "building", "parent": "SITE", "inner_rule": "graph"}
               for b, name, _, _ in bld]
    nodes = [{"code": "HALL-DOCK", "space": "HALL", "kind": "dock", "entry": True}]
    if bld:
        nodes += [{"code": f"{b}-PARK", "space": b, "kind": "parking", "entry": True, "transfer_s": PARK_TRANSFER_S}
                  for b in ["HALL", *(b for b, _, _, _ in bld)]]
    do("import_space_model", warehouse_id=wh, model={
        "travel_modes": [{"code": c, "name": n, "speed_mps": s} for c, n, s in prof.travel_modes],
        "spaces": spaces, "nodes": nodes,
        "locations": [{"code": x, "node": "HALL-DOCK"} for x in ["DOCK-01", *sorted(_rule_places(prof))]]})
    unit_of = {z: u for u, _, zs in prof.units for z in zs}
    bld_of = {z: b for b, _, zs, _ in bld for z in zs}
    if prof.units:                                   # hall units (cooler, freezer …) with their own doors
        do("import_space_model", warehouse_id=wh, model={
            "spaces": [{"code": u, "name": name, "level": "unit", "parent": bld_of.get(zs[0], "HALL"),
                        "inner_rule": "graph"} for u, name, zs in prof.units],
            "nodes": [{"code": f"{u}-DOOR", "space": u, "kind": "door", "entry": True} for u, _, _ in prof.units]})
    for z in prof.zones:
        if z.code not in plan["aisles"]:
            continue
        parent = unit_of.get(z.code) or bld_of.get(z.code, "HALL")
        do("generate_layout", warehouse_id=wh, code=z.code, name=z.name, parent_code=parent, template={
            "aisles": plan["aisles"][z.code], "bays": z.racks, "levels": z.levels, "both_sides": False,
            "bay_m": z.bay_m, "aisle_pitch_m": z.pitch_m, "level_h_m": z.level_h_m, "lift_s_per_m": z.lift_s_per_m,
            "pattern": "{block}{aisle:02d}-{bay:02d}-{level}"})
    do("import_space_model", warehouse_id=wh, model={"edges": plan["edges"]})
    for name, value in (("route_start", "DOCK-01"), ("route_end", "DOCK-01")) + prof.settings:
        do("set_setting", warehouse_id=wh, name=name, value=value)
    do("derive_walk_seq", warehouse_id=wh)
    for code, name, slots, vol, kg, *mode in prof.cart_types:       # cart travel mode, else default
        do("upsert_cart_type", code=code, name=name, slots=slots, max_volume_l=vol, max_weight_kg=kg,
           travel_mode=mode[0] if mode else prof.travel_modes[0][0])
    for carrier, (times, days, lead) in prof.carriers.items():
        do("set_carrier_departures", warehouse_id=wh, carrier_code=carrier, times=",".join(times), days=days,
           lead_min=lead)
    for code, name, mode, carrier in prof.templates:
        do("upsert_wave_template", warehouse_id=wh, code=code, name=name, release_mode=mode, carrier_code=carrier)
    if prof.restricted_zones:                        # e.g. a cage with expensive goods: only the first two workers
        with db.connect() as c:
            uids = {r.login: r.id for r in c.all("SELECT login, id FROM stowmesh.app_user")}
        for i, wk in enumerate(w.workers):
            do("set_work_scope", user_id=uids[wk.login], warehouse_id=wh,
               zone_codes=[z.code for z in prof.zones if i < 2 or z.code not in prof.restricted_zones])
    return do("set_pick_rules", warehouse_id=wh, rules=prof.pick_rules, reason="synthetic warehouse")


# ------------------------------------------------------------------ loading via domain commands

class DomainRun:
    """Replays the scenario with domain commands in time order. The domain decides itself (FIFO allocation, replan);
    the worker "sees" the real state = system minus planted shortages nobody has found yet."""

    def __init__(self, db, sc, log=None):
        self.db, self.sc, self.w = db, sc, sc.world
        self.log = log or (lambda *a: None)
        self.calls = Counter()
        self.errors = Counter()
        self.missing = defaultdict(int)       # (location_id, item_id) -> pieces the system has but are not there
        self.found = Counter()                # how the planted shortage was found
        self.release = {it.sku: it.release for it in sc.world.items if it.release is not None}
        self.rng = Rng(sc.world.seed, "domain")
        self.steps = Rng(sc.world.seed, "steps")

    # ---------- master data
    def master(self):
        from stowmesh.core import TODAY
        from stowmesh.domain import _insert
        w = self.w
        with self.db.begin() as c:
            self.wh = _insert(c, "warehouse", dict(code="SYN", name=w.profile.warehouse_name))
            owner = _insert(c, "owner", dict(code="DEMO", name=w.profile.owner_name))
            self.erp_id = _insert(c, "erp_system", dict(code="ERP", adapter="synthetic", owner_id=owner))
            _insert(c, "hold_code", dict(code="QC", name="Quality check"), returning=False)
            zones = {z.code: _insert(c, "zone", dict(warehouse_id=self.wh, code=z.code, name=z.name))
                     for z in w.profile.zones}
            self.dock = _insert(c, "location", dict(warehouse_id=self.wh, zone_id=zones[w.profile.zones[0].code],
                                                    code="DOCK-01",
                                                    kind="receiving", walk_seq=0))
            self.loc = {}
            if w.quarantine:
                self.loc[w.quarantine] = _insert(c, "location", dict(
                    warehouse_id=self.wh, zone_id=zones[w.profile.zones[0].code], code=w.quarantine,
                    kind="quarantine"))
            for seq, (code, zone) in enumerate(sorted(w.locations), 1):
                self.loc[code] = _insert(c, "location", dict(warehouse_id=self.wh, zone_id=zones[zone], code=code,
                                                             kind="storage", walk_seq=seq * 10))
            self.item = {}
            for it in w.items:
                iid = self.item[it.sku] = _insert(c, "item", dict(owner_id=owner, sku=it.sku, name=it.name, uom="pcs",
                                                                  weight_kg=it.weight, volume_l=it.volume))
                _insert(c, "erp_item_ref", dict(erp_system_id=self.erp_id, owner_id=owner, erp_code=it.sku,
                                                item_id=iid),
                        returning=False)
                for e in it.eans:
                    _insert(c, "item_barcode", dict(item_id=iid, barcode=e), returning=False)
            self.user = {}
            for login, (display, roles) in sorted(w.staff.items()):
                uid = _insert(c, "app_user", dict(login=login, display_name=display, lang="en"))
                did = _insert(c, "device", dict(code=f"RF-{login}"[:40], kind="scanner"))
                self.user[login] = (uid, did)
                for r in roles:
                    _insert(c, "user_role", dict(user_id=uid, role=r), returning=False)
            # the domain judges expiry by the database clock (today does not change during replay): the expiry date
            # is written shifted by (today − scenario day) and with each further scenario day all lots "age" by a day
            # (pass_days) — the remaining shelf life is at every moment as in the scenario
            self.db_today = c.scalar(f"SELECT {TODAY[c.dialect]}")
            self.day = self.sc.horizon.date() - timedelta(days=self.w.params["days"] - 1)
        self.boss = next(wk.login for wk in w.workers if "supervisor" in wk.roles)
        configure(self.db, self.sc)
        for code, name in w.profile.return_reasons:
            self.do(self.boss, "upsert_return_reason", device=False, code=code, name=name)

    # ---------- command call
    def ctx(self, login, device=True):
        from stowmesh.domain import Ctx
        uid, did = self.user[login]
        return Ctx(user_id=uid, device_id=did, client_step_id=self.step_id()) if device else Ctx(user_id=uid)

    def step_id(self):
        """Step ID from the seed's own stream — the domain derives randomness from it (pick_count_pct); runs repeat."""
        return uuid.UUID(int=(self.steps.u64() << 64) | self.steps.u64())

    def do(self, login, command, device=True, **kw):
        from stowmesh.domain import run
        self.calls[command] += 1
        return run(self.db, self.ctx(login, device), command, **kw)

    def erp(self, command, **kw):
        return self.do("erp", command, device=False, **kw)

    def q(self, sql, p=None):
        with self.db.connect() as c:
            return c.all(sql, p or {})

    # ---------- receipt
    def inbound(self, d):
        from stowmesh.domain import DomainError
        if d.kind == "customer_return":
            return self.customer_return(d)
        if not d.puts:                                         # not delivered yet: only the ERP document
            self.erp("create_inbound_order", warehouse_id=self.wh, erp_system_id=self.erp_id, erp_doc_id=d.doc,
                     erp_doc_no=d.doc, lines=[(n, sku, q) for n, (sku, q) in d.lines.items()])
            return
        o = self.erp("create_inbound_order", warehouse_id=self.wh, erp_system_id=self.erp_id, erp_doc_id=d.doc,
                     erp_doc_no=d.doc, lines=[(n, sku, q) for n, (sku, q) in d.lines.items()])
        line_id = {n: x["line_id"] for n, x in zip(d.lines, o["lines"])}
        day = None
        for t, n, loc, q, login in sorted(d.puts):
            if day is not None and t.date() != day:
                self.ack(o["order_id"])
            day = t.date()
            r = self.do(login, "receive", inbound_line_id=line_id[n], qty=q, location_id=self.dock,
                        best_before=d.best_before[n] + (self.db_today - self.day) if n in d.best_before else None)
            try:
                self.do(login, "putaway", stock_id=r["stock_id"], to_location_id=self.loc[loc], qty=q)
            except DomainError as e:
                self.errors[f"putaway:{e.code}"] += 1
        self.ack(o["order_id"])
        diff = any(sum(q for _, n2, _, q, _ in d.puts if n2 == n) != exp for n, (_, exp) in d.lines.items())
        self.do(self.boss, "close_receipt", device=False, order_id=o["order_id"], confirm_discrepancies=diff)

    def customer_return(self, d):
        """Return from ERP: sellable goods to receiving and back to the home location, damaged ones to quarantine."""
        from stowmesh.domain import DomainError
        o = self.erp("create_inbound_order", warehouse_id=self.wh, erp_system_id=self.erp_id, erp_doc_id=d.doc,
                     erp_doc_no=d.doc, kind="customer_return",
                     lines=[(n, sku, q) for n, (sku, q) in d.lines.items()])
        for t, n, loc, q, login in sorted(d.puts):
            reason, cond = d.returns[n]
            item = self.item[d.lines[n][0]]
            if cond == "damaged":
                self.do(login, "receive_return", order_id=o["order_id"], item_id=item, qty=q,
                        location_id=self.loc[loc], reason=reason, condition=cond)
                continue
            r = self.do(login, "receive_return", order_id=o["order_id"], item_id=item, qty=q,
                        location_id=self.dock, reason=reason, condition=cond)
            try:
                self.do(login, "putaway", stock_id=r["stock_id"], to_location_id=self.loc[loc], qty=q)
            except DomainError as e:
                self.errors[f"putaway:{e.code}"] += 1
        self.ack(o["order_id"])
        self.do(self.boss, "close_receipt", device=False, order_id=o["order_id"])
        self.calls["return"] += 1

    def ack(self, order_id):
        part = self.erp("close_receipt_part", order_id=order_id)["part_id"]
        if part:
            self.erp("ack_receipt_part", part_id=part)

    # ---------- order
    def order_create(self, o):
        from tools.fill_builder import local
        first = o.first_lines or o.lines
        r = self.erp("create_outbound_order", warehouse_id=self.wh, erp_system_id=self.erp_id, erp_doc_id=o.doc,
                     erp_doc_no=o.doc, lines=[(seq, sku, q) for seq, (sku, q) in first.items()],
                     ship_to=o.ship_to, channel=o.channel, carrier_code=o.carrier, due_at=local(o.due_at),
                     attrs=o.attrs)
        o._id, o._version, o._parcels, o._preshort = r["order_id"], 1, None, False
        if any(self.release.get(sku, date.min) >= o.created.date() for sku, _ in first.values()):
            # pre-order: ERP allocates immediately; without stock it stays short and on release day the warehouse
            # re-allocates it itself when the goods are put away (re-allocation)
            if self.erp("allocate", order_id=o._id)["status"] == "short":
                o._preshort = True
                self.calls["preorder: short"] += 1

    def version(self, o, lines):
        o._version += 1
        return self.erp("change_outbound_order", order_id=o._id, erp_version=o._version, lines=lines)

    def allocations(self, oid):
        return self.q("SELECT a.id, a.task_id, a.item_id, a.qty - a.picked_qty - a.short_qty AS rest, s.location_id "
                      "FROM stowmesh.allocation a JOIN stowmesh.stock s ON s.id = a.stock_id "
                      "WHERE a.order_id = %(o)s AND a.status = 'open' ORDER BY a.id", {"o": oid})

    def order_process(self, o):
        from stowmesh.domain import DomainError
        login = o.picker
        if o._preshort and self.q("SELECT status FROM stowmesh.outbound_order WHERE id = %(o)s",
                                  {"o": o._id})[0].status == "allocated":
            st = "allocated"                                  # re-allocated by the warehouse at receipt, not ERP
            self.calls["preorder: allocated later"] += 1
        else:
            st = self.erp("allocate", order_id=o._id)["status"]
        if o.first_lines:
            st = self.version(o, [(seq, sku, q) for seq, (sku, q) in o.lines.items()])["status"]
        if st == "short":                                     # ERP confirms what is in stock (new version)
            have = {r.erp_line_id: r.qty_allocated for r in self.q(
                "SELECT erp_line_id, qty_allocated FROM stowmesh.outbound_line WHERE order_id = %(o)s "
                "AND status <> 'cancelled'", {"o": o._id})}
            keep = [(seq, sku, have[seq]) for seq, (sku, q) in o.lines.items() if have.get(seq, 0) > 0]
            if not keep:
                self.erp("cancel_order", order_id=o._id, reason="Out of stock")
                self.calls["order: cancelled (no goods)"] += 1
                return
            st = self.version(o, keep)["status"]
            self.calls["order: reduced to stock"] += 1
        if o.cancel == "before":
            self.erp("cancel_order", order_id=o._id, reason="Cancelled by customer")
            return
        if st != "allocated":
            self.errors[f"order:{st}"] += 1
            return
        self.erp("release", order_id=o._id)
        sh = self.q("SELECT s.id FROM stowmesh.outbound_order o JOIN stowmesh.shipment s ON s.id = o.shipment_id "
                    "WHERE o.id = %(o)s AND s.merge_level = 'parcel'", {"o": o._id})
        if sh:                                   # parcel merging: the order pieces in the shared shipment parcel
            code = o.sscc[0] if o.sscc else sscc18(f"021{self.rng.below(10**14):014d}")
            parcels = [self.do(login, "open_parcel", shipment_id=sh[0].id, sscc=code)["parcel_id"]]
            self.calls["shared parcel of a shipment"] += 1
        else:
            parcels = [self.do(login, "open_parcel", order_id=o._id, sscc=code)["parcel_id"] for code in o.sscc] or \
                [self.do(login, "open_parcel", order_id=o._id, sscc=sscc18(f"021{self.rng.below(10**14):014d}"))
                 ["parcel_id"]]
        picked = []                                          # (parcel, item, pieces, location) for the return
        stop_at = len(o.lines) // 2 if o.cancel == "during" else None
        k, tried = 0, set()
        for _round in range(20):
            allocs = [a for a in self.allocations(o._id) if a.id not in tried]
            if not allocs:
                break
            for a in allocs:
                tried.add(a.id)
                if stop_at is not None and k >= stop_at:
                    break
                pid = parcels[k % len(parcels)]
                k += 1
                if self.rng.chance(0.02):
                    self.do(login, "pick_later", task_id=a.task_id, location_id=a.location_id)
                self.pick_one(login, a, pid, picked)
            if stop_at is not None and k >= stop_at:
                break
        if o.cancel == "during":
            r = self.erp("cancel_order", order_id=o._id, reason="Cancelled by customer")
            if r["status"] == "cancel_pending":
                for pid, item, qty, loc in picked:
                    self.do(login, "unpick", parcel_id=pid, item_id=item, qty=qty, location_id=loc)
            return
        for pid in parcels:
            self.do(login, "close_parcel", parcel_id=pid)  # an empty parcel is cancelled by closing it
        st = self.q("SELECT status FROM stowmesh.outbound_order WHERE id = %(o)s", {"o": o._id})[0].status
        if st != "picked":
            self.errors[f"pack:{st}"] += 1
            return
        self.do(login, "pack_order", device=False, order_id=o._id)
        o._parcels = parcels

    def pick_one(self, login, a, pid, picked):
        from stowmesh.domain import DomainError
        key = (a.location_id, a.item_id)
        sys_here = sum(r.qty for r in self.q("SELECT qty FROM stowmesh.stock WHERE location_id = %(l)s "
                                             "AND item_id = %(i)s", {"l": a.location_id, "i": a.item_id}))
        real = max(Decimal(0), sys_here - self.missing[key])
        take = min(a.rest, real)
        if take > 0:
            step = self.step_id()
            from stowmesh.domain import Ctx, run
            uid, did = self.user[login]
            ctx = Ctx(user_id=uid, device_id=did, client_step_id=step)
            self.calls["pick"] += 1
            try:
                out = run(self.db, ctx, "pick", task_id=a.task_id, location_id=a.location_id, qty=take,
                          parcel_id=pid)
                if out.get("status") == "pending_replan":
                    for rid in out["replan_ids"]:
                        self.do(self.boss, "process_replan", device=False, request_id=rid)
                    out = run(self.db, ctx, "pick", task_id=a.task_id, location_id=a.location_id, qty=take,
                          parcel_id=pid)
            except DomainError as e:
                self.errors[f"pick:{e.code}"] += 1
                return
            if out.get("status") == "pending_replan":
                self.errors["pick:pending_replan"] += 1
                return
            picked.append((pid, a.item_id, take, a.location_id))
            ask = out.get("ask")
            if ask:
                m = self.missing[(ask["location_id"], ask["item_id"])]
                if ask["question"] == "remaining" and m:
                    self.do(login, "answer_check", location_id=ask["location_id"], item_id=ask["item_id"],
                            question="remaining", ok=False, seen_qty=max(Decimal(0), Decimal(ask["qty"]) - m))
                    self.found["reader question (remainder does not match)"] += 1
                else:
                    self.do(login, "answer_check", location_id=ask["location_id"], item_id=ask["item_id"],
                            question=ask["question"], ok=True)
        if take < a.rest:                                    # the rest is not there: "Not found"
            self.do(login, "pick_short", task_id=a.task_id, location_id=a.location_id, reason="not_found")
            if self.missing[key]:
                self.found["pick: Not found"] += 1

    def ship(self, o):
        if getattr(o, "_parcels", None) is None:
            return
        closed = [r.id for r in self.q("SELECT id FROM stowmesh.parcel WHERE outbound_order_id = %(o)s "
                                       "AND status = 'closed' ORDER BY id", {"o": o._id})]
        tracking = {str(p): f"TRK{o.doc[2:]}{i}" for i, p in enumerate(closed)}
        sh = self.q("SELECT s.id, s.merge_level, s.status FROM stowmesh.outbound_order o "
                    "JOIN stowmesh.shipment s ON s.id = o.shipment_id WHERE o.id = %(o)s", {"o": o._id})
        if sh and sh[0].merge_level in ("handling_unit", "parcel"):
            # the shipment leaves whole at once — with the last order handed over to ERP
            waiting = self.q("SELECT COUNT(*) AS n FROM stowmesh.outbound_order WHERE shipment_id = %(s)s "
                             "AND status NOT IN ('confirmed', 'shipped', 'cancelled')", {"s": sh[0].id})[0].n
            if not waiting and sh[0].status == "open":
                self.do(o.picker, "ship_shipment", device=False, shipment_id=sh[0].id,
                        carrier_doc_no=f"CMR{o.doc[2:]}", tracking=tracking)
            return
        self.do(o.picker, "ship_order", device=False, order_id=o._id, tracking=tracking)

    # ---------- morning wave: cart runs by rules (docs/behaviour.md 3.5)
    def work_wave(self):
        """Morning wave: the supervisor releases all allocated orders, workers take "Next work" and do cart runs by
        picking mode — per order and cluster straight into parcels, batch picking onto a cart and sorting, concurrent
        parts picked into a tote and handed over at the merge location, then merge; finally packing. In each round every
        worker first takes a run and only then does it, so the last part (last_parts) must wait for the others.
        Returns step counts and checker findings (the same on both databases)."""
        from stowmesh.invariants import check
        st = Counter()
        ids = [r.id for r in self.q("SELECT id FROM stowmesh.outbound_order WHERE status = 'allocated' "
                                    "AND wave_id IS NULL ORDER BY id")]
        if ids:
            self.do(self.boss, "create_wave", device=False, warehouse_id=self.wh, order_ids=ids, release=True)
        pickers = [wk.login for wk in self.w.workers if "picker" in wk.roles]
        parcels, merge = {}, set()
        for _round in range(1000):
            taken = []
            for login in pickers:
                rid = self.do(login, "take_next_run", device=False, warehouse_id=self.wh).get("run_id")
                if rid:
                    taken.append((login, rid))
                    self._check_last(rid, st)
            if not taken:
                break
            st["last part waits (rounds)"] += self.q(
                "SELECT COUNT(*) AS n FROM stowmesh.pick_run WHERE status = 'open' AND merge_location_id IS NOT NULL "
                "AND after_run_id IS NOT NULL")[0].n
            for login, rid in taken:
                self.work_run(login, rid, parcels, merge, st)
        for oid in sorted(merge):
            r = self.do(self.boss, "merge_order", order_id=oid, parcel_id=self.wave_parcel(self.boss, oid, parcels))
            st["merge: orders"] += 1
            st["merge: pieces"] += int(r["qty"])
        for pid in sorted(set(parcels.values())):
            self.do(self.boss, "close_parcel", parcel_id=pid)
        for r in self.q("SELECT id FROM stowmesh.outbound_order WHERE status = 'picked' ORDER BY id"):
            self.do(self.boss, "pack_order", device=False, order_id=r.id)
            st["packed orders"] += 1
        st["shared parcels: pieces"] = int(self.q(
            "SELECT COALESCE(SUM(s.qty), 0) AS n FROM stowmesh.stock s JOIN stowmesh.parcel p ON p.id = s.parcel_id "
            "WHERE p.shipment_id IS NOT NULL")[0].n)
        st["runs not finished"] = self.q("SELECT COUNT(*) AS n FROM stowmesh.pick_run "
                                      "WHERE status IN ('open', 'assigned', 'in_progress')")[0].n
        with self.db.connect() as c:
            return {"steps": dict(st), "invariants": check(c)}

    def _check_last(self, run_id, st):
        """The last part (last_parts) at merge may be taken only once the other parts of its orders are handed over."""
        r = self.q("SELECT merge_location_id, after_run_id, part_no FROM stowmesh.pick_run WHERE id = %(r)s",
                   {"r": run_id})[0]
        if r.merge_location_id is None or r.after_run_id is None:
            return
        st["last part"] += 1
        st["last part before the others"] += self.q(
            "SELECT COUNT(DISTINCT p2.id) AS n FROM stowmesh.task t JOIN stowmesh.task t2 "
            "ON t2.outbound_order_id = t.outbound_order_id AND t2.pick_run_id <> t.pick_run_id "
            "JOIN stowmesh.pick_run p2 ON p2.id = t2.pick_run_id WHERE t.pick_run_id = %(r)s "
            "AND p2.part_no < %(n)s AND p2.cart_dropped_at IS NULL AND p2.status IN ('open', 'assigned', 'in_progress')",
            {"r": run_id, "n": r.part_no})[0].n

    def wave_parcel(self, login, order_id, parcels):
        """Order parcel in the morning wave: shared shipment parcel (parcel merging), otherwise its own parcel."""
        sh = self.q("SELECT s.id FROM stowmesh.outbound_order o JOIN stowmesh.shipment s ON s.id = o.shipment_id "
                    "WHERE o.id = %(o)s AND s.merge_level = 'parcel'", {"o": order_id})
        key = ("shipment", sh[0].id) if sh else ("order", order_id)
        if key not in parcels:
            sscc = sscc18(f"022{self.rng.below(10**14):014d}")
            parcels[key] = self.do(login, "open_parcel", sscc=sscc, **({"shipment_id": sh[0].id} if sh else
                                                                       {"order_id": order_id}))["parcel_id"]
        return parcels[key]

    def work_run(self, login, run_id, parcels, merge, st):
        from stowmesh.carts import sort_targets
        run = self.q("SELECT method, merge_location_id, sort_location_id FROM stowmesh.pick_run WHERE id = %(r)s",
                     {"r": run_id})[0]
        on_cart = run.method == "batch" or run.merge_location_id is not None
        if on_cart:
            cart = self.q("SELECT l.code FROM stowmesh.location l WHERE l.warehouse_id = %(w)s AND l.kind = 'cart' "
                          "AND NOT EXISTS (SELECT 1 FROM stowmesh.pick_run r WHERE r.cart_location_id = l.id "
                          "AND r.status IN ('open', 'assigned', 'in_progress')) "
                          "AND NOT EXISTS (SELECT 1 FROM stowmesh.stock s WHERE s.location_id = l.id AND s.qty > 0) "
                          "ORDER BY l.code", {"w": self.wh})[0].code
            self.do(login, "start_run", run_id=run_id, cart_code=cart)
        else:
            self.do(login, "start_run", run_id=run_id)
        stops = self.q("SELECT t.id AS task_id, t.outbound_order_id AS order_id, a.item_id, s.location_id, "
                       "a.qty - a.picked_qty - a.short_qty AS rest FROM stowmesh.task t "
                       "JOIN stowmesh.allocation a ON a.task_id = t.id AND a.status = 'open' "
                       "JOIN stowmesh.stock s ON s.id = a.stock_id WHERE t.pick_run_id = %(r)s "
                       "AND t.status IN ('open', 'assigned', 'in_progress') AND a.qty > a.picked_qty + a.short_qty "
                       "ORDER BY t.stop_seq, t.id, a.id", {"r": run_id})
        orders = sorted({s.order_id for s in stops})
        if not on_cart:                                   # per order, cluster, sequential parts: into the parcel
            for s in stops:
                self.do(login, "pick", task_id=s.task_id, location_id=s.location_id, qty=s.rest,
                        parcel_id=self.wave_parcel(login, s.order_id, parcels))
            st[f"{run.method}: runs"] += 1
            return
        groups = {}
        for s in stops:
            groups[(s.location_id, s.item_id)] = groups.get((s.location_id, s.item_id), Decimal(0)) + s.rest
        for (loc, item), q in groups.items():           # stop total onto the cart (allocations move with goods)
            self.do(login, "collect_stop", run_id=run_id, item_id=item, qty=q, location_id=loc)
        if run.merge_location_id is not None:             # part: tote to the merge location
            self.do(login, "drop_cart", run_id=run_id, location_id=run.merge_location_id)
            merge.update(orders)
            st["merge: parts"] += 1
            return
        st["batch: runs"] += 1
        st["batch: orders"] += len(orders)
        for item in sorted({s.item_id for s in stops}):   # sorting: piece from the cart into the order parcel
            with self.db.connect() as c:
                targets = sort_targets(c, run_id, item)
            for t in targets:
                self.do(login, "sort_item", run_id=run_id, item_id=item, qty=t["qty"],
                        parcel_id=self.wave_parcel(login, t["order_id"], parcels))
                st["batch: sorted pieces"] += int(Decimal(t["qty"]))

    # ---------- move, shortage, count
    def move(self, src, dst, sku, q, login):
        from stowmesh.domain import DomainError
        item = self.item[sku]
        left = Decimal(q)
        for r in self.q("SELECT id, qty - allocated_qty AS free FROM stowmesh.stock WHERE location_id = %(l)s "
                        "AND item_id = %(i)s AND qty > allocated_qty ORDER BY id", {"l": self.loc[src], "i": item}):
            x = min(left, r.free - self.missing[(self.loc[src], item)])
            if x <= 0:
                continue
            try:
                self.do(login, "putaway", stock_id=r.id, to_location_id=self.loc[dst], qty=x, reason="replenish")
            except DomainError as e:
                self.errors[f"move:{e.code}"] += 1
                return
            left -= x
            if left <= 0:
                return

    def shrink(self, loc, sku, q):
        key = (self.loc[loc], self.item[sku])
        sys_here = sum(r.qty for r in self.q("SELECT qty FROM stowmesh.stock WHERE location_id = %(l)s "
                                             "AND item_id = %(i)s", {"l": key[0], "i": key[1]}))
        x = min(Decimal(q), sys_here - self.missing[key])
        if x > 0:
            self.missing[key] += x
            self.calls["planted shortage"] += 1

    def finish_count(self, counter, cl, real):
        """Z81: the worker counts a mismatching quantity once more blind (counts the same); tags not counted
        are skipped for now."""
        from stowmesh.domain import DomainError
        partial = False
        for _ in range(3):
            try:
                return self.do(counter, "finish_location", count_id=cl.count_id, location_id=cl.location_id,
                               **({"partial": True} if partial else {}))
            except DomainError as e:
                if e.code == "count_open":
                    partial = True
                elif e.code == "count_check":
                    for it in e.data["items"]:
                        self.do(counter, "count_scan", count_id=cl.count_id, location_id=cl.location_id, mode="check",
                                qty=real[it["item_id"]], item_id=it["item_id"])
                else:
                    raise
        raise RuntimeError(f"count {cl.count_id} could not be finished")

    def counts(self):
        """Daily recount list (signals + cycle count) and counting all pending rounds."""
        counter = self.boss
        self.do(counter, "recount_list", device=False, warehouse_id=self.wh, limit=max(3, len(self.w.locations) // 30))
        for cl in self.q("SELECT count_id, location_id, scope, item_id FROM stowmesh.count_location "
                         "WHERE status = 'pending' AND parent_id IS NULL ORDER BY id"):
            rows = self.q("SELECT item_id, SUM(qty) AS q FROM stowmesh.stock WHERE location_id = %(l)s AND qty > 0 "
                          "GROUP BY item_id ORDER BY item_id", {"l": cl.location_id})
            if cl.scope == "item":
                rows = [r for r in rows if r.item_id == cl.item_id]
            real = {r.item_id: max(Decimal(0), r.q - self.missing[(cl.location_id, r.item_id)]) for r in rows}
            for item, q in real.items():
                self.do(counter, "count_scan", count_id=cl.count_id, location_id=cl.location_id, item_id=item, qty=q)
            res = self.finish_count(counter, cl, real)
            for ch in res["changes"]:
                key = (ch["location_id"], ch["item_id"])
                if self.missing[key] and Decimal(ch["delta"]) < 0:
                    self.found["recount / count"] += 1
                    self.missing[key] = Decimal(ch["deferred"])
        for r in self.q("SELECT id FROM stowmesh.replan_request WHERE status = 'open' ORDER BY id"):
            self.do(self.boss, "process_replan", device=False, request_id=r.id)

    # ---------- whole run
    def pass_days(self, day):
        """The scenario day moved: lots with an expiry date age by the elapsed days (the DB clock stands still)."""
        if day <= self.day:
            return
        n = (day - self.day).days
        self.day = day
        with self.db.begin() as c:
            c.execute("UPDATE stowmesh.lot SET best_before = " +
                      {"postgresql": "best_before - %(n)s", "mariadb": "best_before - INTERVAL %(n)s DAY"}.get(
                          c.dialect, "DATEADD(day, -%(n)s, best_before)") +
                      " WHERE best_before IS NOT NULL", {"n": n})

    def run(self):
        from stowmesh.domain import DomainError
        t0 = time.time()
        self.master()
        sc = self.sc
        tl = []
        for d in sc.inbound:
            tl.append((d.puts[0][0] if d.puts else d.created, 0, "inbound", d))
        for o in sc.orders:
            tl.append((o.created, 1, "create", o))
            if o.start is not None:
                tl.append((o.start, 2, "process", o))
            if o.shipped is not None and o.shipped <= sc.horizon:
                tl.append((o.shipped, 3, "ship", o))
        for m in sc.moves:
            tl.append((m[0], 2, "move", m))
        for s in sc.shrink:
            tl.append((s[0], 4, "shrink", s))
        day = sc.horizon.date() - timedelta(days=sc.world.params["days"] - 1)
        while day <= sc.horizon.date():
            tl.append((datetime.combine(day, datetime.min.time()) + timedelta(hours=21, minutes=45), 5, "counts", None))
            day += timedelta(days=1)
        tl.sort(key=lambda e: (e[0], e[1]))
        for t, _, kind, x in tl:
            self.pass_days(t.date())
            try:
                if kind == "inbound":
                    self.inbound(x)
                elif kind == "create":
                    self.order_create(x)
                elif kind == "process":
                    self.order_process(x)
                elif kind == "ship":
                    self.ship(x)
                elif kind == "move":
                    self.move(x[1], x[2], x[3], x[4], x[5])
                elif kind == "shrink":
                    self.shrink(x[1], x[2], x[3])
                elif kind == "counts":
                    self.counts()
            except DomainError as e:
                self.errors[f"{kind}:{e.code}"] += 1
                self.log(f"{kind}: {e.code} {e}")
        self.pass_days(sc.horizon.date() + timedelta(days=1))   # morning after scenario (_morning_preview, work_wave)
        planted = len(sc.shrink)
        left = sum(1 for v in self.missing.values() if v > 0)
        return {"seconds": round(time.time() - t0, 1), "commands": sum(self.calls.values()),
                "calls": dict(self.calls), "errors": dict(self.errors), "planted": planted,
                "found": dict(self.found), "still_missing": left}


def domain(sc, name="stowmesh_synth_domain", dialects=None, log=None, then=None):
    """Empty database name, schema and scenario via domain commands; returns {dialect: result + invariants}.
    then(db, run) is called at the end while the database is open (result in "then")."""
    from stowmesh.db import MS, PG
    from stowmesh.ddl import install
    from stowmesh.invariants import check
    from tests.dbs import fresh_db
    out = {}
    for dialect in dialects or (PG, MS):
        db = fresh_db(dialect, name)
        try:
            install(db)
            dr = DomainRun(db, sc, log)
            res = dr.run()
            with db.connect() as c:
                res["invariants"] = check(c)
            if then is not None:
                res["then"] = then(db, dr)
            out[dialect] = res
        finally:
            db.close()
    return out


# ------------------------------------------------------------------ output

def summary(sc):
    w = sc.world
    picks = sum(len(o.picks) for o in sc.orders)
    lines = [f"profile {w.profile.code} ({w.profile.title}), seed {w.seed}, generator version {GENERATOR_VERSION}, "
             f"fingerprint {sc.digest[:16]}",
             "parameters: " + ", ".join(f"{k}={v}" for k, v in w.params.items()),
             f"workers {len(w.workers)}, items {len(w.items)}, locations {len(w.locations)}, "
             f"customers {len(w.customers)}",
             f"receipts {len(sc.inbound)}, orders {len(sc.orders)}, picks {picks}, moves {len(sc.moves)}, "
             f"planted shortages {len(sc.shrink)} ({sum(x[3] for x in sc.shrink)} pcs), recounts {len(sc.counts)}",
             "workers: " + ", ".join(f"{wk.display} ({wk.login})" for wk in w.workers[:8]),
             "artikle: " + "; ".join(f"{it.sku} {it.name}" for it in w.items[:6]),
             "odberatelia: " + "; ".join(f"{c['name']}, {c['city']} {c['country']}" for c in w.customers[:4])]
    lines += [f"  {k}: {v}" for k, v in sorted(sc.stats.items())]
    return "\n".join(lines)


def main():
    from stowmesh.db import MS, MY, PG
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, hlp in (("show", "only generates the scenario and prints a summary"),
                      ("bulk", "bulk fill (history as when migrating from another system)"),
                      ("domain", "fill through domain commands")):
        p = sub.add_parser(name, help=hlp)
        p.add_argument("--profile", choices=sorted(PROFILES), default="parts",
                       help="kind of warehouse (tools/synth_profiles.py)")
        p.add_argument("--size", choices=sorted(PRESETS), default="tiny")
        p.add_argument("--seed", type=int, default=1)
        p.add_argument("--set", action="append", default=[], metavar="PARAM=VALUE",
                       help="change of a size parameter, e.g. days=30 (repeatable)")
        if name != "show":
            p.add_argument("--db", help="database name (default stowmesh_synth / stowmesh_synth_domain)")
            p.add_argument("--only", choices=("pg", "mssql", "mariadb"), help="only one database")
    a = ap.parse_args()
    sys.stdout.reconfigure(errors="replace")             # Windows console (cp1250) lacks some letters of the names
    t0 = time.time()
    sc = generate(a.seed, a.size, a.set, a.profile)
    print(summary(sc))
    print(f"scenario in {time.time() - t0:.1f} s; fingerprint {sc.digest}", flush=True)
    if a.cmd == "show":
        return
    dialects = {"pg": (PG,), "mssql": (MS,), "mariadb": (MY,)}.get(a.only)
    if a.cmd == "bulk":
        res = bulk(sc, a.db or "stowmesh_synth", dialects)
        ok = all(v[0] for k, v in res.items() if k != "stats")
    else:
        res = domain(sc, a.db or "stowmesh_synth_domain", dialects, log=print)
        for d, r in res.items():
            print(f"{d}: {json.dumps(r, ensure_ascii=False, default=str)}")
        ok = all(not r["invariants"] for r in res.values())
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
