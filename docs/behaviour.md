# Behaviour and functions

What Stowmesh does, how each warehouse process works and which rules hold for all of them.
The data model behind it is in [data-model.md](data-model.md), the exchange with an ERP in
[erp-protocol.md](erp-protocol.md).

## 1. What Stowmesh is and is not

**It is** a warehouse management system for one operator, running on the operator's own server. It knows
**where every piece is**, guides the warehouse workers on handheld scanners (receiving, putaway, picking, packing,
moves, counting) and exchanges documents with any ERP through an adapter.

**It is not** an ERP. It knows no prices, taxes, invoices, accounting, purchasing or sales. ERP documents come in
as requests to the warehouse; Stowmesh sends back what physically happened. Tax and commercial rules belong to the
ERP or its adapter.

**It also works without an ERP** (Z70). A warehouse whose ERP system has the adapter `none` keeps its own master
data: the office creates and edits items in Stowmesh (`save_item`), nothing is sent anywhere, and every receipt
scan is confirmed at once. The warehouse can later be connected to a real ERP by changing the adapter.

**It is universal.** Nothing is designed for one particular warehouse: picking methods, waves, routing, tags,
counting while picking, returns without a document — everything is a setting of the warehouse. With no settings,
the warehouse works the simplest way: order by order, in walk order, released by hand.

Design target: ten times the peak load of a busy mid-size warehouse (about 15 000 locations, 2 000 pick lines a
day, tens of workers) on a single server, without changes to the design.

## 2. Concepts

| Concept | Table | Meaning |
|---|---|---|
| Warehouse | `warehouse` | a building; every location and document carries its warehouse from day one |
| Zone, location | `zone`, `location` | an addressable place (shelf, receiving area, cart, shipping, quarantine, loan) with a kind and a walk sequence |
| Item | `item` | a stock-keeping unit; ERP codes are mapped explicitly, also 1:N; several barcodes |
| Lot | `lot` | what was received together; carries the FIFO date and optional attributes (batch, best before) |
| Stock | `stock` | quantity of one lot on one location or in one parcel, free or on hold |
| Movement | `stock_movement` | an immutable record of every stock change: from, to, how much, who, why, based on what |
| Outbound order | `outbound_order` | a request from the ERP to ship goods (sales order, transfer) |
| Inbound order | `inbound_order` | expected receipt (purchase, customer return, transfer) |
| Allocation | `allocation` | how much of which stock belongs to which outbound line |
| Task | `task` | work for a worker; a pick task = one outbound line, a stable id for the scanner |
| Parcel | `parcel` | a carton or tote with an SSCC and its contents |
| Tag | `location` of kind `tag` | an optional label on a box, pack or single piece, with the quantity under it |
| Wave, run | `wave`, `pick_run` | orders released together; one worker's trip through the warehouse |
| Count | `count_doc`, `count_location` | a stock count document and the locations in it |
| Message | `inbox_message`, `outbox_message` | exchange with the ERP |
| Device, session | `device`, `work_session` | who works on which device |

## 3. Processes

Each process: trigger → steps → result → rules.

### 3.1 Receiving

- **Trigger:** an inbound order from the ERP (purchase/container, customer return, transfer). An unknown item stops
  only its own line, never the whole document.
- **Steps:** the worker opens the receipt on the scanner, scans the item and enters the quantity → a movement to the
  receiving location and a lot. Several workers can receive the same document at once.
- **Differences:** over, short and unordered goods are kept per line; closing the receipt shows them and asks for
  confirmation.
- **Damaged on arrival** (Z67): the worker marks the scan as damaged (`receive` with `condition = damaged`). The
  goods may go only to a quarantine location, are put on hold (`receipt_damaged_hold`) as a lot of their own and
  count as received. The ERP gets the damaged quantity per line in `receipt.progress` and `receipt.closed`; a claim
  to the supplier or a credit note is up to the adapter — Stowmesh creates no document for it.
- **Partial receipts to the ERP.** `receipt_part_min` minutes (60) after the first scan of a part the scheduler sends the
  ERP a partial receipt (`receipt.progress`) with everything received since the previous part; the office can send it
  sooner, 0 = only by hand and at closing. A correction after a part
  was sent goes into the next part as a negative line. Closing the receipt sends the last part and the differences
  (`receipt.closed`).
- **Closed by mistake.** While the ERP has not taken `receipt.closed`, the office opens the receipt again
  (`reopen_receipt` with a reason, web: the receipt): the message is taken back, the rest is received on the same
  document and the next closing sends the final numbers. Later only a new document from the ERP helps.
- **Goods are sellable once the ERP confirms them.** An ERP will not sell goods it does not officially have yet, so
  stock of a received part is not allocated until the ERP confirms that part. Each part is its own lot, so the
  confirmation releases exactly its pieces even after they were moved or split. It never releases a quality hold.
- **Without an ERP** (adapter `none`, Z70, Z71) every scan is a confirmed part at once. Goods that came without any
  document are received with `receive_free`: one call creates, receives and closes a receipt `PR…`. A line received
  per piece (default for items tracked by tags) gives every piece its own new tag with quantity 1.
- **Valuation** (landed costs spread over a partial receipt) is done by the ERP or adapter; Stowmesh knows no prices.
- A receipt open longer than N days is reported. A big receipt never blocks shipping: receiving and shipping share no
  locks and no message queue.

### 3.2 Putaway and moves

- The system suggests a location: where the item already lies (the place nearest to the source first — the same
  building, then the way — then the most of it) → when all its places are full, an empty place near them in the
  building of the source: with a space model in the smallest area holding one of its places (its parent area when that
  has none free, up to the building), the one nearest to the source by the way; without a model, or for places outside
  the model's areas, the one nearest by the location code. What is not mapped yet uses its zone and the code, so a
  warehouse can go live as a whole before its map is complete. With more buildings the suggestion names its building
  ("H1 · A-12-03"). **Putaway zones** (optional, web Putaway zones): the first active rule of the warehouse whose every
  given criterion fits an item without a free place of its own — category, ABC class (its pick and issue lines of
  `abc_days`, split by `abc_split`; an item not picked is C), volume and weight of a piece (an item without the measure
  does not fit such a criterion) — gives it an empty place of the rule's zone: the nearest by the way from the source,
  without a model by its places' codes, then the nearest to the source in the walk order (a new item: the start of the
  walk when the ramp has none). A place of the item that is not full still goes first; a zone without a free place or
  no fitting rule = as without zones. An item lying nowhere without a fitting rule has no suggestion — the worker scans
  any place — or, with `putaway_new_item` = `nearest`, the empty place nearest to its goods. The worker may choose
  another place and confirms it by scanning it.
  Reading the list writes nothing; taking a row holds its suggested empty place for the item a while
  (`putaway_reserve_min`).
- Every putaway and move is a movement; the lot (FIFO) travels with the stock.
- A move needs no reason (the worker may decide to move goods); when it belongs to a task it refers to it.
- One-step move (scan source and target) and two-step move through a cart (a cart is a mobile location).
- Moving allocated stock moves the allocation as well, or the move is refused — an allocation never stays on an
  empty location.

### 3.3 Allocation

- **One reservation, only in the WMS.** The ERP sees free quantity through the adapter.
- Allocation reserves concrete stock (location + lot) for an outbound line, FIFO and in walk order, or by distance
  within a tolerance of days, or FEFO with a minimum remaining shelf life (settings).
- **A best-before date is a day of the warehouse.** "Today" for allocation and for the last check at picking is the
  current time of the database turned into `warehouse.time_zone`, never the calendar of the database server — after
  local midnight in Bratislava yesterday's lot is expired even while the UTC date is still yesterday.
- **Never more than is free** — enforced in the database (CHECK on the balance, row lock on the stock), not only in
  the program.
- **Unverified stock is not allocated:** an item a picker reported as "not found" (3.4) is not allocated until
  someone recounts it. An item that a count merely left uncounted is still allocated; if pickers then do not find
  it, that is a signal (3.10).
- Missing goods: the line waits for goods with the missing quantity; allocation is repeated when goods arrive or
  when a cancelled or changed order releases them, in order of priority, due time and age. Open replan requests of
  the item that compete for free goods are processed first — a released order that lost its allocation comes before
  orders not yet released. A request of a released allocation is cancelled with it. Refilling right after a step
  allocates only the items that step freed or received; other waiting lines of the same order get their goods on
  the next scheduler tick (about a minute). A new version of an order that is not released yet keeps the goods it is
  releasing for items nobody competes for. Rivals are those refilling serves first: every competing replan request
  of the item whatever its order's rank (an allocation of another order waiting for a replan, or a count write-off
  that the free goods on its location do not cover), then a short order ranked before it (priority, due time, age)
  missing the item. For an item with rivals
  the new version takes at most the free goods of the item (including those it releases) minus what the rivals
  still need; the rest stays free for them. A released order's new version may reuse its own goods.
- **Nothing guarantees the goods will ever come**, so by default a short order does not wait (setting `short_release`,
  Z87). `now` (default): the office may release it at once and the pool takes it like an allocated order. At release
  the missing rest of every line is written as undelivered (the release result lists it under `shortened`), the
  picker picks what is allocated and `pick.confirmed` reports the rest to the ERP as short; goods that arrive later
  do not go to it. An order with nothing allocated is done at once. `N` (hours): the automatic pool (continuous
  release, wave templates) takes a short order only N hours after it became short; the office may release it
  earlier. `wait`: the order waits for goods as described above and shows under "Goods missing" on the web.
- Every allocation has an age and a holder; cancelling the order in the ERP releases allocations at once.
- Free quantity is **never copied** to the item or location card.

### 3.4 Picking

- **A line with an item Stowmesh does not know** does not block the order. The line is stored in state `error` with
  the ERP code and a message, the ERP gets it back as not served with the reason, and the rest of the order is
  allocated, picked and closed without it. When the item arrives later, waiting lines of open orders are mapped.
- A released order creates **pick tasks**: one task per outbound line, a stable id the scanner works with, even
  when the allocations behind it change.
- **One scan = one short transaction:** movement from the location into the parcel, lower stock and allocation,
  picked quantity on the line, parcel contents. All or nothing.
- Every step carries a **step id from the scanner**; sending it again (lost Wi-Fi answer, double tap) changes
  nothing and returns the original result.
- **"Not found" instead of skipping.** The worker does not have to claim a shortage outright:
  - **"Not found"** (or "found only X"): nothing is written off. The item on that location becomes **unverified** —
    it is no longer allocated, other tasks for it are replanned elsewhere and a priority recount of that item is
    created. Only a recount by an authorised person changes the stock.
  - **"Later"** (a pallet in the way, other work): the task goes to the end of the list. If several different
    people postpone the same location (configurable), a recount is created as with "not found".
  - Report: who did not find what, where and when, and what the recount showed.
- **Picking from another location:** if the worker finds the goods elsewhere (e.g. the next shelf), he scans the
  place he really takes them from and the system accepts it. If there is enough free stock there, the allocation
  moves in the same step. If the stock there is allocated to another order, the other allocation is replanned first
  (a separate step, so two workers can never deadlock each other) and the scanner repeats the step by itself.
  The original location gets a recount task.
- **Short pick:** what is not anywhere is recorded as not delivered. The order is shipped with what there is; it
  closes only when no replanning of its lines is running.
- Lines may be picked in any order: scanning the place or item of another line of the same order switches to that
  line.

### 3.5 Waves and picking methods

Picking method is a setting, not code. The last step is always the same `pick` into a customer parcel; everything
before it (cart, sorting table, hand-over between zones) is a **move in which the allocation travels with the
goods**.

| Method | What the worker does |
|---|---|
| By order (discrete) | one order straight into its parcel — the default |
| Cluster | a cart with N slots, each slot a parcel of another order; "3 pcs into slot 2" |
| Batch + sort | collect the total of an item for all orders of the run; at the sorting place scan a piece → "into parcel X" |
| Zone, pick-and-pass | the parcel travels from zone to zone, each worker adds his part |
| Zone, pick-and-merge | each zone picks its part at the same time; parts are merged at a merge location |

- **Release:** by hand, at set times, by carrier departure, continuously ("next work" builds one run), or when N
  orders wait or the oldest waits longer than T minutes. Every release is a `wave` record.
- **Consolidation:** none, common picking, common handling unit, or common parcel — by customer, ship-to address,
  ship date or any ERP attribute.
- **Runs** respect cart limits (slots, lines, volume, weight, estimated time) and are sorted along the route.
- **Assignment:** pull (the worker takes the next run he is allowed to: zones, travel mode) or push (the supervisor
  assigns). An abandoned run returns to the pool after a set time; if nobody took it meanwhile, the next collecting
  step of its picker (who worked without the network) gives it back to him.
- **Route:** from a spatial model of the warehouse (buildings, halls, aisles, route graph with distances and travel
  modes) in as much detail as the warehouse wants; without a model, the walk sequence of locations.

### 3.6 Packing

- A parcel with an SSCC is opened when the worker needs it, not in advance. Weight and volume are **computed** from
  contents and parcel type.
- `pack_order`: a picked order with no open parcel becomes packed and confirmed in one transaction, together with the
  `shipment.confirmed` message (parcels with SSCC, weight and contents per ERP line).

### 3.7 Shipping

- Picked and packed → **confirmed** to the ERP (per line and parcel, in the same transaction as the state change) →
  **shipped** when the carrier takes it (`ship_order` or a whole shipment with `ship_shipment`).
- Rows never move between tables; history is the same rows in state "shipped".
- Carriers (Z89): a warehouse has carriers with a connection (adapter), rules that choose one for an order the ERP
  sent no carrier for, and the printer of their labels. Packing gives the parcels the carrier and, for a carrier
  with labels, creates the shipment after the commit: tracking numbers to the parcels, the carrier's labels to the
  printer; a carrier that is down does not roll back packing and the scheduler tries again. Without a connection the
  number is scanned from a label printed elsewhere (`set_parcel_tracking`).

### 3.8 Customer returns

- **Two inputs, one procedure:** a return announced by the ERP, or a return created in the warehouse (optional
  reference to the original invoice or order; can be switched off with `returns_unannounced = 0`).
- A return is received only with a **reason** (from a code list) and a **condition** (`sellable` / `damaged`).
  Damaged goods go only to a quarantine location and are put on hold.
- To the ERP it goes like any receipt, plus kind, origin, reason and condition per line. What the ERP makes of it
  (credit note, receipt, nothing) is up to the adapter.
- **Cancellation after picking:** an order cancelled in the ERP after picking started waits in `cancel_pending`
  until the goods are taken back from the parcel to a location (`unpick`).

### 3.9 Issues without a document and loans

- **Issue without a document** (`issue_stock`): goods leave without an ERP order — damaged, sample, own use, loss.
  A reason from a code list is required; only free stock of a confirmed lot unless a hold is named explicitly.
  The ERP gets `stock.issued`. It is not a stock correction — corrections are done only by counting.
- **Loans:** tools and equipment go to a person and come back. A borrower has a name and a unique id; a loan has a
  due date; return in parts, damaged back to quarantine, a lost loan becomes an issue. Nothing goes to the ERP —
  the stock stays ours. A `loan` location ("with borrowers") holds the goods meanwhile.
- **Local items:** equipment that the ERP does not know can be created in the warehouse for an owner without an ERP.

### 3.10 Counting

- A count document: planned → counting → closed (or cancelled). Plans: cyclic by coverage, ad hoc, from a short
  pick, from the daily recount list.
- **Counting is the only way to change stock outside receiving, moves and picking.** There are no manual stock
  adjustments. Only a user with the counting role may count; there is no second approval.
- **Surplus threshold:** a surplus above a user-set limit (percent of expected; pieces when expected is 0) is written
  but **on hold** — not allocated until it is confirmed by another recount or a person with the role.
- A location is in **at most one open count** at a time.
- **Two modes:** whole location (all items; also shows what disappeared) or one item (only that item changes; the
  location does not count as fully counted).
- **The location is not blocked while counting.** At each entry the server remembers, in the same transaction, how
  much it has on the location (a snapshot). Movements after the entry are subtracted from the counted number:
  10 counted, then 3 picked → new stock 7.
- **Late steps** (a scanner that worked without the network, Z101): a count scanned before a movement written meanwhile
  is entered again as a whole. A movement scanned before a count and written after it marks the item in an open round
  to be counted again; after a finished round the place and item get an open check, and their differences wait outside
  the batch for the ERP until it is counted. If the office has them in a batch in progress, they leave it and the
  version checked before is refused (`batch_changed`); a batch already confirmed stays as sent. A tag
  carried on takes its waiting with it: the new place gets an open check too. The check closes only by a round that
  counted all of the item there, loose and on tags, also a tag counted as gone or loose goods booked to 0 whose
  difference still waits (the round asks for them). A tag someone carried on meanwhile stays where it is now,
  also when he brought it back to the place where the system still had it.
- **Counting in parts:** if the item moved between two entries of the same item (any movement, even one out and
  one in), the system cannot know whether the piece left the counted or uncounted part — the scanner asks to recount
  that item as a whole. Everything else goes on.
- **Blind count**, session kept on the server — every entry is stored at once, an interruption loses nothing.
- **Repeated entry is never silent:** the worker sees what he has counted so far and chooses "Add" or
  "Correct to" — both on purpose, Enter does nothing. Every entry and correction is logged; a difference where the
  worker added or corrected is marked "edited while counting".
- **Whole location: an item not scanned is never zeroed.** Before finishing, the scanner lists items the system has
  there but that were not entered; the worker enters each one, also 0. If he finishes anyway, the location is
  **incomplete**: those items stay unchanged but unverified, the location does not count for coverage and gets a new
  count.
- **Counting with a check** (setting `count_check`, on by default, Z81). "Place counted" goes in two steps:
  1. Items the system has there and nobody entered: the worker looks once more and answers each **Not found** (0) or
     **Skip for now** (stock unchanged, no new count). He does not have to count the whole place — but an item he
     counts, he counts whole.
  2. Items whose total differs from the stock: **count once more**, blind (the first total is not shown either).
     The same number again → written. The stock's number → the first count was a mistake, nothing changes. A third
     number → **uncertain**: the stock does not change, all three numbers are kept with the entry, and that one
     item is recounted later by someone else.
  This catches the classic mistake of adding a second box instead of correcting (2 + 3 = 5 where there are 3).
- **A difference changes WMS stock at once** (a `count` movement) and is kept as an immutable record (item,
  location, expected, counted, who, device, time). Differences are **never sent to the ERP automatically or one by
  one** (Z69). A supervisor or the office creates a **difference batch** from the differences not yet in a batch
  (`create_difference_batch`, one ERP system, optionally up to a time), checks it, assigns each line a category
  (`set_difference_category`, e.g. the kind of correction document in the ERP) and confirms it
  (`confirm_difference_batch`; `version` = the version of the batch the person checked, another one is refused with
  `batch_changed`; `categories` filled in the same form are saved in the same transaction). The web shows a batch
  page by page with sums per category and item and an export of every line, and confirms only the version it showed.
  Only the confirmation writes one message `stock.adjusted` with the sum per item and
  category; a batch whose differences cancel out sends nothing. A cancelled batch (`cancel_difference_batch`) frees
  its differences for the next batch; a difference in a confirmed batch never goes into another. Only one batch per
  warehouse and ERP system is open at a time. The full count difference goes into the batch, also the part that
  becomes a write-off of reserved goods later.

### 3.11 Holds

- No manual stock adjustment exists. Stock changes only by receiving, moving, picking, issuing and counting.
- Holding stock: a code (quality check, damaged, claim, count), who, when, why; held stock is never allocated.
- A supervisor or the office puts stock on hold and releases it by hand (`hold_stock`, `release_stock`, Z68): only
  the free part of a stock row, the goods stay where they are, a `hold` / `release` movement records the change.
  Released goods on a storage or pick location go at once to orders that were short of them.
- The ERP learns about a hold only for codes in `hold_erp_codes` (`stock.hold_changed`); other holds stay internal.

### 3.12 Tagged goods (optional)

- A tag marks a box, a pack or a single piece and carries the quantity under it. Tags are switched on per warehouse
  (`tags_enabled`) and per item.
- A tag is a nested location of kind `tag` under a shelf location. One tag = one item.
- **Allocation stays on the location and item, not the tag:** the worker scans any tag of that item on the location
  and takes as many pieces as he needs. If another order had that tag allocated, the allocations are swapped
  silently — for the other worker nothing changes (he goes to the same location).
- **An empty tag is inactive automatically.** Scanning an empty tag with goods under it raises a signal and a recount.
- **Moving a tag** moves its whole contents in one step; moving it to a place that is not picked from replans its
  allocations.
- **Printing:** codes come only from one central sequence; every printed series is recorded, so two printers never
  print the same code, and a code that was never printed is refused.
- **Counting:** each tag has its own entry in a count round and is in at most one open count; a tag carried away
  during counting takes its entry with it and does not make the old location incomplete.

### 3.13 Finding errors early

Errors happen in every warehouse: a wrong item, a wrong location, a wrong putaway. A count finds them late; the
system is good when it finds them early and says what to recount. Three layers:

1. **Prevent at the scan.** Picking and putaway scan both the location and the goods; a mismatch is refused at once.
   Typing a code by hand is allowed but recorded as a signal.
2. **Catch cheaply during normal work** (the worker is at the location anyway):
   - on emptying a location or tag: "is it empty now?" → "No" is a signal;
   - at a low remaining quantity (≤ N, configurable): "X left?" → mismatch is a signal;
   - "not found", repeated "later", short pick, picking from another location;
   - "found here" — goods on a location where the system does not have them;
   - scanning an empty tag with goods under it; a refused scan of another item.

   A signal never changes stock; it only raises suspicion.
3. **Suspicion score and a daily recount list.** Each (location, item) pair has a score from signals that fades
   with time (half-life). The system also looks for the **other side of the error**: a shortage on L raises
   suspicion on neighbouring locations with the same item (wrong putaway) and on items the same worker took from L
   and around at that time (wrong item). Every day a list of single-item recounts is made: highest scores plus cyclic
   counts by coverage, in the number the warehouse can handle. Counted blind.

**Counting while picking** (optional, `pick_count_pct`): after that percentage of picks the worker gets a task to
count one item on the location where he stands — the one with the highest score there, otherwise the item just
picked.

## 4. Rules for all processes

| # | Rule |
|---|---|
| B1 | **A physical action is one short transaction** that changes everything belonging to it, or nothing. |
| B2 | **Idempotency:** every writing command (scanner, office, adapter) and every ERP message carries an id. Repeating it with the same data returns the original result; the same id with different data is an error, never a silent old result. |
| B3 | **A transaction never waits for a person.** No transaction is open between two scans. |
| B4 | **A movement is immutable.** Stock is the sum of movements, with the balance kept in the same transaction. Stock rows at zero are not deleted. |
| B5 | **Audit:** every change carries user, device, session, client and server time and reason or document. |
| B6 | **One status** per header and line with allowed transitions enforced in the database, plus a history of transitions. |
| B7 | **Integrity in the database:** foreign keys, unique keys on real values, CHECK on quantities and states. |
| B8 | **Derived values are not stored** (free quantity, parcel totals, order summaries), or kept in one place in the same transaction. |
| B9 | **Outbox:** a message for the ERP is written in the same transaction as the change; a separate process delivers it. The ERP never holds warehouse locks. |
| B10 | **One lock order:** outbound order → line → (task) → allocation → stock (by id) → parcel; a replan request only after the allocations and stock the step holds, all of a step's requests in one batch by id (a swap request may be locked while holding only one of its two orders). Locations are not locked. A step that would need another order's lock asks for a replan as a separate step instead. |
| B11 | **Reading never blocks writing** (MVCC); lists read without locks. |
| B12 | **Bulk operations in batches** (≤ 200 rows per transaction). |
| B13 | **Time always with time zone and seconds**, never a bare date or text. |
| B14 | **Unambiguous event meaning:** allocation ≠ shortage ≠ write-off; one sign convention for quantities. |
| B15 | **Nothing disappears without a trace:** cancelling is a state with a reason. |

Codes are **case-insensitive**: `abc`, `ABC` and `ABC ` are the same code, on both databases. Every code type has an
allowed character set; codes are trimmed and upper-cased (ASCII only) at the input, anything else is refused.
Barcodes are kept as they are (EAN: digits only).

## 5. Non-functional requirements

| Area | Requirement |
|---|---|
| Performance | scanner step p95 < 150 ms on the server; order list < 1 s; allocation of 100 lines < 2 s |
| Concurrency | no deadlocks and no lock wait > 1 s when replaying real traffic with parallel workers, also at 10× speed |
| Availability | backup and restore of the database is the operator's job, not part of the design |
| Scanner resilience | scanners write online and see a failed write at once; a lost answer breaks nothing (B2): after a written move only reading is repeated, never the move; the line over the 100-line limit waits apart from the sent step; a started line (item with a typed count) is never dropped by the next scan or Back without a question; leaving a screen with an unanswered step keeps it and the home screen offers to send it again with its own id |
| Integrity | every stock balance is explained by movements; an invariant checker verifies the rules the database cannot |
| Operability | open source; PostgreSQL or MariaDB (no licences) or SQL Server; installation and updates without a vendor; built-in diagnostics of slow queries, locks and scanner errors |
| Security | roles and permissions per command; login on the device with name + PIN; audit of every change |
| Devices | Android scanners and phones (native app); scanner as intent or keyboard; camera; ZPL printing |
| Data | 10+ years of history; movements can be partitioned by month without changing the core |

## 6. Settings

Settings are per warehouse (`setting` table, command `set_setting`, read `GET /v1/settings`). Defaults:

| Setting | Default | Meaning |
|---|---|---|
| `tags_enabled` | 0 | tags are used in this warehouse |
| `surplus_pct`, `surplus_qty` | 100, 50 | a count surplus above this percent of expected (pieces at expected 0) is written on hold |
| `low_qty_confirm` | 3 | at a remaining quantity ≤ N the scanner asks "X left?" (web page Picking areas; 0 = ask only when the place is empty) |
| `later_limit` | 3 | "later" from this many different people creates a recount |
| `signal_half_life_days` | 14 | half-life of the suspicion score |
| `recount_daily`, `recount_min_score` | 20, 1 | capacity and threshold of the daily recount list |
| `pick_count_pct` | 0 | percent of picks followed by a one-item count on the spot |
| `pick_count_cooldown_days` | 90 | a whole location is offered for counting while picking if nobody counted it for this many days |
| `returns_unannounced` | 1 | workers may create a return without an ERP document |
| `return_damaged_hold` | DAMAGED | hold code for damaged returned goods |
| `receipt_damaged_hold` | DAMAGED | hold code for goods damaged on arrival from a supplier |
| `issue_unannounced` | 1 | issues without an ERP document are allowed |
| `hold_erp_codes` | (none) | hold codes, comma separated, whose hold and release go to the ERP as `stock.hold_changed` |
| `loan_days` | 0 | default loan period in days (0 = no due date) |
| `count_check` | 1 | counting with a check: decide items not entered, count differing totals once more (Z81) |
| `short_release` | now | an order lacking goods: `now` = released shortened, the rest undelivered; `N` = the automatic pool waits N hours (1–720); `wait` = waits for goods (Z87) |
| `release_labels` | 0 | parcel labels printed at release: `0` = none, `N` = N per order (1–20), `auto` = estimated from the volume and weight of the goods and the largest parcel type (Z88) |
| `label_printer` | (none) | printer code for parcel labels printed at release; without it the only active printer of the warehouse (Z88) |
| `receipt_location` | (none) | location code of goods received without a scanned place, e.g. `NEZARADENE`; a receipt (`receive`, `receive_free`) without a place and new goods recorded without a place are received there — without the setting the place must be scanned and such a row of new goods cannot be processed (Z92) |
| `label_sheet` | a4_3x8 | format of label PDFs from the web the page Labels offers first: `a4_3x8`, `a4_2x7`, `a4_4x10`, `roll_62x29`, `roll_62x40`, `roll_62x60`, `roll_100x50` — the sheet or roll of the warehouse's printer (Z94) |
| `putaway_reserve_min` | 15 | minutes an empty place suggested to an item in the list of a move is held for it, so another worker does not get it for another item; 0 = not held (review v19 M3) |
| `putaway_new_item` | none | an item lying nowhere that no putaway rule sends to a zone: `none` = no suggestion (the worker scans a place), `nearest` = the empty place nearest to its goods (B1 variant 3) |
| `abc_days`, `abc_split` | 90, 80,95 | ABC class of an item for putaway rules: its pick and issue lines of the last `abc_days` days; class A are the items making the first 80 % of the lines, B up to 95 %, C the rest and items not picked (counted once an hour) |
| `offline_max_steps`, `offline_max_hours` | 2000, 8 | the queue of steps a scanner keeps for a person without network (B2): at most this many steps, and none taken once the oldest is this many hours old; `0` steps = no queue, every step waits for the network as before. With more warehouses the scanner uses the strictest one (`GET /v1/auth/me` → `offline`) |
| `receipt_part_min` | 60 | a part of an open receipt goes to the ERP this many minutes after its first scan; 0 = only by hand and at closing |
| `notify_emails`, `notify_events`, `notify_erp_wait_hours`, `notify_new_goods_hours` | empty, `erp,short,new_goods,refused`, 2, 24 | e-mail notifications of the office (B3.9, Z98): the addresses (separated by commas; empty = off) get one e-mail per scheduler round with the new problems — `erp` a message to the ERP rejected or given up, and once a day an adapter that takes no messages or does not run for `notify_erp_wait_hours`, `refused` a late step of a scanner the server refused (Z104), `short` a picked line short, `new_goods` new goods waiting longer than the hours; every event once, only events after the addresses were set. The server needs a mail server (`STOWMESH_SMTP_*`, docs/deployment.md) and the scheduler |
| `profile` | empty | the profile of the warehouse (B4, Z99): `workshop` or `distribution` changes only the defaults of `tags_enabled`, `putaway_reserve_min`, `putaway_new_item`, `issue_unannounced`, `loans_enabled`, `batch_move`, `receipt_location_shelf`, `pick_abandon_min` (`core.PROFILES`); a value set by hand wins, `reset_setting` goes back to the default of the profile, `keep` takes a profile without changing anything |
| `loans_enabled`, `batch_move`, `receipt_location_shelf` | 1, `items`, 1 | loans of equipment (0 = no new loan, returning works); Batch move on the scanner (`items` tags and items, `tags` tags only, `off` not offered); the receipt location may be a shelf place (0 = only a receiving place) — B4, Z99 |
| `sscc_prefix` | 0000000 | extension digit + GS1 company prefix of parcel codes (SSCC) printed by the system; the rest of 17 digits is a serial number (Z88) |
| `pick_grouping` | none | highest consolidation level: none, pick, handling_unit, parcel |
| `pick_group_key` | customer,ship_to,ship_date | what forms a shipment (order fields, `attrs.X`) |
| `pick_release` | manual | manual, or continuous ("next work" builds a run) |
| `pick_assign` | pull | pull (worker takes a run) or push (supervisor assigns) |
| `pick_abandon_min` | 30 | an idle run returns to the pool after this many minutes (profile `distribution`: 120, a picker may be without network) |
| `route_start`, `route_end` | — | location codes where a run starts and ends |
| `pick_alloc`, `pick_alloc_days` | fifo, 0 | stock selection: FIFO, or distance with a tolerance of days |
| `pick_min_life_days` | 0 | FEFO: allocate only lots with at least this many days to best-before |
| `pick_stop_s`, `pick_speed_mps` | 15, 1.0 | time per stop and walking speed until the spatial model says otherwise |
| `live` | 0 | after go-live, opening stock can no longer be written |

Pick rules (`set_pick_rules`), wave templates, carrier departures, cart types, travel modes, work scopes of workers
and the spatial model are further commands of the same kind.
