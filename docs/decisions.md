# Decision and finding codes

Comments in the code, schema and tests cite short codes such as `Z31`, `B10` or `K14`. This page is the key to
them. Decisions (`Z…`) are the design changes made over time; findings (`F…`, `K…`, `M…` …) are problems found by
code reviews, each resolved by a decision or a fix and guarded by a regression test.

| Prefix | Meaning | Where to look |
|---|---|---|
| `Z` | design decision (data model and behaviour) | [section 1](#1-design-decisions-z) |
| `B` | basic rules every process keeps | [section 2](#2-basic-rules-b-d) |
| `D` | database rule | [section 2](#2-basic-rules-b-d) |
| `W`, `G`, `P` | picking model, picking stage 4 items, warehouse profile features | [section 3](#3-picking-w-g-p) |
| `O` | ERP protocol question | [section 4](#4-erp-protocol-o) |
| `V-…`, `P…`.`…` | picking on the reader: behaviour IDs and requirement numbers | [section 6](#6-picking-on-the-reader-v--p) |
| `F`, `C`, `L` | findings of the first external review | `tests/test_review_findings.py` |
| `N`, `V` | findings of the second review | `tests/test_review_v4.py`, `tests/test_review_v4e.py` |
| `E` | findings of the review of tagged goods and partial receipts | `tests/test_review_v4e.py` |
| `R` | findings of the requirements review and of the review of the first implementation | `tests/test_review_v4f.py`, [section 5](#5-findings) |
| `K` | findings of the code review of the core | `tests/test_review_v5.py` |
| `M` | findings of the code review of the published code | `tests/test_review_v6.py` |
| `U` | findings of the second code review of the published code | `tests/test_review_v7.py` |
| `Y` | findings of the third code review of the published code | `tests/test_review_v8.py` |
| `Q` | findings of the fourth code review of the published code | `tests/test_review_v9.py` |

A regression test is named after its finding (`test_K14_…`, `test_M3_…`) or cites it in its docstring.

## 1. Design decisions (`Z`)

| Code | Decision | Resolves |
|---|---|---|
| Z1 | Counting needs the counting role; there is no second approval. | F2 |
| Z2 | A location is in at most one open counting round at a time. | F1 |
| Z3 | A location is not blocked while it is counted; movements after the count are accounted for through a snapshot. | F10 |
| Z4 | An item not scanned is never zeroed; the location becomes "incomplete" instead. | F8, N7 |
| Z5 | A count difference changes stock at once; the ERP learns about it later. A shortage on allocated stock becomes a replan request. | F2, N2 |
| Z6 | No manual stock adjustments; outside the normal flow only counting changes stock. | F2 |
| Z7 | Only locations of the round's own warehouse are counted; counted quantities have no upper limit beyond the column range. | F4, F9 |
| Z8 | A step id is mandatory and bound to a fingerprint of the command and its arguments. | F3, N9 |
| Z9 | An unknown item stops only its own document line (`error`), not the document. | F5, N12 |
| Z10 | A move needs no reason. | — |
| Z11 | Codes are case-insensitive and normalised the same way on both databases; each code type has an allowed character set. | C1, N10 |
| Z12 | Receipts go to the ERP in parts; goods are allocatable once the ERP confirms the part. | N4 |
| Z13 | Every movement references an existing stock row. | F7, N17 |
| Z14 | A unique-key race, deadlock or serialization failure retries the whole transaction. | F6, N16 |
| Z15 | More invariant checks (received quantity = movements, line and header states, differences recorded). | F7 |
| Z16 | Locks on SQL Server in a guaranteed order; small technical fixes. | L1–L7, C2 |
| Z17 | A picker may pick from another location than planned; a foreign allocation is moved by a separate replan step. | N3 |
| Z18 | A repeated count entry is either "add" or "set"; every entry is logged. | N8 |
| Z19 | Counting mode: whole location or one item. | — |
| Z20 | If an item moved between count entries, it is recounted from scratch. | N1, R1 |
| Z21 | A surplus above a threshold is recorded on hold. | N13, N14 |
| Z22 | "Not found" instead of skipping; unverified stock is not allocated. | N7, R14 |
| Z23 | A difference caused by a counting mistake is not reported. | N11 |
| Z24 | One difference in at most one batch; "sent" is not "booked". | N11, R3 |
| Z25 | Replanning allocations is a separate transaction in the global lock order. | N2, N3, R2 |
| Z26 | Opening stock from a previous system has its own movement kind. | N5 |
| Z27 | One lock order in the whole system. | N18 |
| Z28 | Message catalogue for a generic ERP. | N15 |
| Z29 | Boxes with their own label (replaced by Z31). | — |
| Z30 | Errors are found in three layers; cycle counting runs alongside picking (signals). | — |
| Z31 | Tagged goods (a label on a box, pack or piece) are optional; allocation stays on location and item, any tag of the item may be picked. | E2, E3, E11–E14 |
| Z32 | In a counting round each tag has its own entry; a tag is in at most one open round. | E1, E10 |
| Z33 | Movement between count entries is detected by a content version, not by the balance; the snapshot subtracts pending write-offs. | V1, E4 |
| Z34 | Periodic stock reconciliation with the ERP (withdrawn by Z61). | E6, E15 |
| Z35 | Partial receipt: each part is its own lot; the ERP confirmation releases exactly the confirmed quantity. | E8, E9 |
| Z36 | What cannot be picked is recorded as short; the order does not wait. | R1 |
| Z37 | An incompletely counted item stays allocatable; a signal, not a block. | E7 |
| Z38 | A step rejected because of a pending replan may be repeated with the same step id (`pending_replan`). | E5 |
| Z39 | The scanner picks by task (one task per order line), not by allocation. | — |
| Z40 | Customer returns with reason and condition; what the ERP makes of them is up to the adapter. | — |
| Z41 | An input quantity has the precision and range of its column (`core.quantity`). | K1 |
| Z42 | A broken ERP message does not block the inbox (`rejected` vs `failed`). | K2 |
| Z43 | Reprocessing a message after a crash completes its acknowledgement. | K3 |
| Z44 | A cancellation before the document arrives is a tombstone. | K19 |
| Z45 | A new item maps waiting `error` lines. | K7 |
| Z46 | Concurrent delivery of the same message gives one result. | K25 |
| Z47 | The ERP message envelope has the range of its columns. | K2 |
| Z48 | A cross scan swaps only the quantity needed. | K8 |
| Z49 | An order does not get stuck in picking. | K9, K26 |
| Z50 | A count shortage write-off is reliable; pending write-offs are not free stock. | K14 |
| Z51 | "Not found" and "Later" apply only to the place where the picker stands. | K15 |
| Z52 | Picking only from a pickable place. | K16 |
| Z53 | Locks: verify the set after locking; `FOR NO KEY UPDATE` on PostgreSQL. | K10, K17 |
| Z54 | Small domain fixes. | K26 |
| Z55 | An ERP adapter sees only its own documents. | K12 |
| Z56 | PIN attempts are limited per login and per device. | K13 |
| Z57 | A step belongs to its device; a session token to its device and user. | K11, K26 |
| Z58 | The recount list and "who" in history only for counting roles. | K23 |
| Z59 | Small API fixes. | K24 |
| Z60 | Message envelope, lease token, send number, receipt part messages under the receipt. | K6, K18, K25 |
| Z61 | No stock reconciliation with the ERP inside the WMS; an external tool compares stock. | K4, K20–K22 |
| Z62 | A rejected message holds back later messages of the same document. | K5, K18 |
| Z63 | Issue without an ERP document (damaged, sample, own use, loss). | — |
| Z64 | Loans of tools and equipment to a person. | — |
| Z65 | Equipment that is not in the ERP. | — |
| Z66 | Barcodes from the ERP separately from the item. | — |
| Z67 | Goods damaged on arrival from a supplier are received (they count as received) into quarantine, on hold, as their own lot; the ERP gets the damaged quantity per line, and what follows (a claim, a credit note) is up to the adapter. | — |
| Z68 | A person (supervisor, office) can put stock on hold and release it (`hold_stock`, `release_stock`): only the free part of a stock row, the goods stay on the location, only the hold code changes. Hold codes listed in the setting `hold_erp_codes` (default none) are reported to the ERP as `stock.hold_changed` without `stock_effect` — warehouse stock does not change; whether the ERP books a transfer (e.g. to a claims warehouse) is up to the adapter. | — |
| Z69 | Count differences reach the ERP only in a batch: a supervisor or the office creates it from differences not yet in a batch, assigns categories, and confirms it; the confirmation writes one `stock.adjusted` (sum per item and category, with `stock_effect`). Never automatic, never per difference; a cancelled batch frees its differences, a confirmed one keeps them for good. | — |
| Z70 | A warehouse without an ERP is an ERP system with the adapter `none` ("own master data"), not NULL `erp_system_id` columns: the same code paths, and the warehouse can later be connected to a real ERP by changing the adapter and mapping codes. For `none`: the office creates and edits items in Stowmesh (`save_item`, ERP code = SKU; the SKU changes only while the item has no movements and no document lines), no outbox message is written, and every receipt scan (and correction) is a confirmed receipt part at once, so goods can be allocated and issued immediately. Items carry an optional `category` and `min_qty` (also from the ERP item message). Switching an existing system to `none` needs an empty outbox. | — |
| Z71 | A warehouse without an ERP receives without a document (`receive_free`: supplier, delivery note, note, lines with item, quantity, location): a receipt created in the warehouse (`origin = 'wms'`, `kind = 'purchase'`, number `PR…`), received, confirmed and closed in one step, all or nothing. A line received per piece gives every piece its own new tag `TG…` with quantity 1 (codes returned for printing); items tracked by tags are received per piece by default. Not available where receipts come from the ERP (adapter other than `none` without `doc_source = 'wms'`, Z73). | — |
| Z72 | Tag codes already stuck on goods by a previous system are taken over (`import_tags`, role office/admin: codes + source) and work exactly like own `TG…` tags — opening stock, receipt, putaway into a tag, tag move, count, issue. All or nothing: a code with the `TG…` shape, outside the location code characters, or equal to a location code, an item barcode or an SKU is refused (a scan would be ambiguous); a code imported before is skipped. Afterwards an imported code is never accepted as a barcode or a generated location code. New tags are still printed as `TG…`. | — |
| Z73 | Where documents live is separate from who owns the master data. `erp_system.doc_source = 'wms'` (default `erp`) means documents are created and confirmed in Stowmesh exactly as for the adapter `none` (no outbox message, receipt parts confirmed at the scan, receipt without a document allowed), while items keep coming from the adapter as item messages and cannot be edited with `save_item` (only the adapter `none` owns its master data). Use: a read-only master source such as an attendance system (items and prices), with nothing written back until a separate, approved export. An item mapped in two such systems must name the system for a receipt without a document. | — |
| Z74 | Goods can be issued to a project. `project` (code, name, active, external reference) is kept by the office or sent by another system (`upsert_project`); an issue reason may require a project (`project_required`); an inactive project takes no new issues. Every issue movement stores the item's purchase price and currency valid at that moment (`item.purchase_price` from `save_item` or the ERP item message), so the cost of a project never changes with later prices; an item without a price gives a movement without a price. `stock.issued` carries the project code. | — |
| Z75 | Barcodes are learned from scans: when a scan finds no item, the receiver, office or supervisor may assign the code to an item (`learn_barcode`; the row keeps `learned_by` and `learned_at`). Only for an item of a system whose documents live in Stowmesh (adapter `none` or `doc_source = 'wms'`, Z73) — an ERP sends its barcodes itself. Refused when a scan would become ambiguous: the code (in any GTIN form) belongs to another item, equals an SKU, a location code or an imported tag code (Z72), or has the tag shape. A GS1 code with AI 01 is stored as its GTIN-14; a code the item already has changes nothing. Invariant 22. | — |
| Z76 | Labels are printed as a PDF on an ordinary printer (`POST /v1/labels`): tags (printed `TG…` or imported codes — a used tag also shows SKU, name and the first receipt date), items (QR = SKU) and locations (QR = location code). The caller sets the sheet (columns × rows on A4, margins, gaps) to fit any label sheet; for a label printer with a roll the page is one label (`page_mm`, e.g. 62 × 40 mm, one label per page, the printer cuts after each page). Always a full QR code, never Micro QR (phone cameras often do not read it), drawn as vectors; the PDF is written without a PDF library, with the standard Helvetica fonts and their glyphs for Central European letters. Printing reads only: new tag numbers still come from `print_tags`; a code the system does not know is refused. | — |
| Z77 | Office reports read the live tables (`/v1/reports/…`): stock per item (on hand, available, held, minimum, value = on hand × current purchase price), below minimum (available under `min_qty`, also items with no stock; `to_order` = the gap), issues of a period grouped by project, category, reason or item with costs from the price stored in each issue movement (Z74), and the history of one tag. Amounts are summed per currency, never converted; movements without a price are only counted. | — |
| Z78 | Issues without a document are readable one movement at a time (`GET /v1/issue-lines`, paged by `movement_id`) so another system can follow them — e.g. to show project costs in the system that owns the projects. Each row carries the issue, reason, project with its `external_ref`, the item and its code in the issue's ERP system, the location or tag the goods left (`tag_source` = the tag was an imported code, Z72), quantity and the price stored at the issue (Z74). An ERP adapter token sees only issues of its own system (K12). Reading never changes anything; what the other system does with a row is the adapter's business. | — |
| Z79 | A barcode list in an `item` message replaces only the master's own codes: a code learned from a scan (Z75, `learned_by`) stays, even when the master sends an empty or different list — a master without EANs (e.g. a product list read from another system) repeats the item at every price change. The office editing an item kept in Stowmesh (`save_item`) manages all its codes and may remove a wrongly learned one. | — |
| Z80 | The warehouse is set up from the app as well. A location is created by the role `locations` (or `admin`) with `create_location` (code, zone code, kind storage/pick/receiving/shipping/quarantine; the warehouse may be left out when there is only one); a zone that does not exist yet is created with the code as its name. Many at once with `create_locations`: a list of codes or a rack layout (`template` = racks × sections × shelves, pattern with `{rack}`, `{section}`, `{shelf}`, default `A-01-3`); all or nothing - one ambiguous code and none is created, `data.conflicts` lists them; `preview` returns the codes and conflicts without creating anything. Shelf labels are printed by `POST /v1/labels` (`kind` = `locations`, Z76). Refused when a scan would be ambiguous: the code exists, has the tag shape `TG…`, is an imported tag code (Z72) or an item barcode. People and their roles are kept by `admin`: `save_user` creates or changes a user by login (name, the full list of roles, active), `GET /v1/users` lists them, `POST /v1/users/{login}/pin` sets a digits-only PIN and logs the person out everywhere — the PIN never goes through a command, whose arguments are fingerprinted and stored. An admin cannot take away their own `admin` role or switch themselves off; service accounts (`integration`) are kept only from the command line. A switched-off user cannot log in and their sessions end. Existing databases: `ALTER TABLE stowmesh.user_role DROP CONSTRAINT user_role_role_check`, then add it again with `'locations'` in the list (both databases). | — |
| Z81 | Counting with a check (warehouse setting `count_check`, default on). A second entry of an item already entered is never added silently: the scanner asks "add" or "correct to" and Enter does nothing. `finish_location` then goes in two steps, refused until each is done (`count_open`, `count_check`, `data.items` = item, SKU, tag — never quantities): (1) every recorded item or tag nobody entered is either looked for again and reported not found (`count_scan` `mode=not_found`, quantity 0, which also counts as its check) or skipped for now (`partial=true`: stock unchanged, `count_entry.outcome = skipped`, no signal and no new round — except in a recount round, which must not lose the item); a counter does not have to count the whole place, but always all pieces of an item they count. (2) every total that differs from the stock is counted once more, blind (`mode=check`, stored in `check_qty`/`check_by`, the total does not change; a movement since the entry = count the item again, Z20; a new entry clears the check). Check equal to the first total confirms it; check equal to the stock = the first total was a mistake, nothing changes; three different numbers = uncertain: the stock is not changed (it would otherwise change twice), the entry keeps all three numbers (`outcome = uncertain`) and a recount of that one item is planned (`recount_location_id`) for someone else — the person who counted it twice does not see it in `/v1/work/count` and is refused (`other_counter`); a supervisor may recount it. Setting `count_check = 0` keeps one count. Existing databases: `python -m stowmesh.api upgrade-count` adds the columns and widens the checks. | — |
| Z82 | A tag that left the warehouse can come back. When goods with a tag that was issued are found again on a shelf, any floor worker stores them back on the place where they stand (`tag_return`: tag code, place, quantity — at most the issued quantity). Issued means: issued in Stowmesh (the last movement out of the tag, now empty, was an issue) or issued in the previous system before the switch — a register `tag_issued` filled by `import_issued_tags` (role integration, office or admin: code, item code, issued quantity, date, to whom; the code is taken over like Z72, a registered code or a tag Stowmesh already has is skipped). The return writes a `tag_return` movement (no source) on a new lot and a `tag_return` row with the original issue, who and when; the tag is created or moved to the place. `GET /v1/locations` returns `issued` (what, how many, when and to whom) for such a code, so the scanner offers the return; with `typed=true` (a code typed by hand) a code without an exact match finds the only existing code that differs by O/0 or I/1 (`corrected_from`). A supervisor or the office may cancel a return (`cancel_tag_return`) while the whole returned quantity is still free on the tag; a `tag_return` movement takes it away and the tag counts as issued again. Nothing goes to the ERP automatically (Z69). Existing databases: `python -m stowmesh.api upgrade-tag-return`. | — |
| Z84 | Stowmesh can take over the master data of a system that so far only sent it (Z73): set its adapter to `none`. Items, codes, stock and documents stay as they are; from then on the office creates and edits the items in Stowmesh (`save_item`, Z70), and an `item` message for that system is rejected (`erp_owner`), so the former source can never overwrite an office edit. Other messages and commands of the source (e.g. `upsert_project`, `import_issued_tags`) keep working; the source's adapter should stop sending items. Another system that needs the items reads them from Stowmesh. | — |
| Z85 | The warehouse keeps no prices (withdraws the prices of Z74, Z77, Z78). `save_item`, the web item form and the `item` message have no purchase price; an issue stores no price; reports give quantities and counts only (`/v1/reports/stock` without value, `/v1/reports/issues` with issues and movements, the quantity only when grouped by item — units are never summed); `/v1/issue-lines` has no price. The columns `item.purchase_price`, `item.currency`, `stock_movement.unit_price` and `currency` stay in the schema, unused and empty for new rows, so the decision can be reversed without a migration. Project costs belong to the system that owns the prices and reads the issues (Z78). | — |
| Z86 | New goods queue (18.12.2026): goods arrive that the warehouse does not know. A receiver, supervisor or the office captures them on the reader (`capture_new_goods`): 1–5 photos, the maker's barcode and/or our tag (a printed `TG…` or imported code; a tag scanned into the barcode field is taken as the tag), quantity and optionally the place where the goods were put. Capturing changes no stock — the row waits (`new_goods`, photos in `new_goods_photo`). A photo is required unless a row with the same barcode is already waiting. A code the warehouse knows (SKU or barcode in any GTIN form) is refused (`known_item`, with the item) — such goods go through the receipt without a document; a used or waiting tag is refused (`tag_used`). The office resolves a row (`resolve_new_goods`, a human always decides — also when working through MCP): an existing item, or a new item of the own master (`save_item`). The barcode is learned for the item (`learn_barcode`, Z75), the photos become item photos (`item_image`, shown on the reader, V-K6), and a row with a place is received at once (`receive_free`, Z71: with our tag the whole quantity onto that tag; a tag-tracked item without a tag gets a new tag per piece, codes returned for printing). A row without a place gets no stock; it is received later by the normal receipt without a document. Other waiting rows with the same barcode are resolved together. `reject_new_goods` closes a row with a reason. Reads: `GET /v1/new-goods` (queue with photos and the count of other rows with the same barcode), `/v1/new-goods/{id}`, `/v1/new-goods/{id}/photos/{seq}`, `/v1/new-goods/similar?q=` (items whose SKU or name contain all words, or whose barcode, SKU or other code equals a word). The office works the queue on the web (`/web/new-goods`: photos, assign by SKU or barcode or from similar items, new item, reject) or through an AI assistant over MCP (`POST /mcp`, the user's own token and roles; processing has a preview that writes nothing). Existing databases: `python -m stowmesh.api upgrade-new-goods`. | — |
| Z87 | An order lacking goods is released shortened (19.12.2026, found by replaying a day of the previous WMS: it released such orders shortened, Stowmesh left them waiting with no limit — nothing guarantees the goods ever come). Warehouse setting `short_release`: `now` (default) — a short order may be released (`release`, waves, the pool and the web pool like an allocated one); at release the uncovered rest of every line becomes undelivered at once (Z36, `qty_short`), the result lists it (`shortened`), the picker picks what is allocated and `pick.confirmed` reports the rest as short; later goods do not go to it; an order with nothing allocated goes straight to `picked` with everything short. `N` (1–720 hours) — the automatic pool takes a short order only N hours after it last became short (status history); a manual release is allowed at once. `wait` — the previous behaviour (docs/behaviour.md 3.3). Existing databases: `python -m stowmesh.api upgrade-short-release` (setting name and the transition `short -> released`). | — |
| Z88 | Labels from templates of blocks, printed by the server (19.12.2026). A label is a JSON template of blocks (`stowmesh/label_layout.py`: text with fields and filters, Code 128 / GS1-128, QR, Data Matrix incl. GS1, lines, boxes, groups, defs, `if`/`unless`) laid out once and turned into ZPL for a thermal printer and into a PDF preview; built-in templates `parcel`, `item`, `location`, `tag` in `stowmesh/label_templates/`, a warehouse may replace one with its own (`set_label_template`, table `label_template`; checked with sample data when saved; an unknown field is refused - only `ship_to.*` and `order.attrs.*` from the ERP are free). Printers of a warehouse (`upsert_printer`, table `printer`: address host[:port], 9100 by default, dpi). A print job (`print_job`) is made as ZPL in the step's transaction and sent over raw TCP only after the commit (`domain._follow_up`) — a printer that is off does not roll back the step; a failed job keeps the error, the scheduler sends it again (at most 5 attempts) and the office reprints it (`reprint_job`: the same codes, optionally another printer with the same dpi). Parcel labels: new codes SSCC = `sscc_prefix` (extension digit + GS1 company prefix) + serial number from `sscc_seq` + check digit (a code already used by a parcel is skipped); `parcel_label` binds a printed code to its order and `open_parcel` refuses the label of another order (`label_other_order`) — the customer's address is on it. Setting `release_labels`: `0` (default) nothing, `N` per order, `auto` estimated from the volume and weight of the allocated goods and the largest parcel type (filled to 80 %); printer `label_printer`, otherwise the only active one; without a printer the release goes on and the job waits as failed. More labels: `print_parcel_labels`; item, location and tag labels: `print_labels`. Reads: `GET/POST /v1/labels/preview`, `GET /v1/print-jobs`, `GET /v1/print-jobs/{id}/pdf`. Web `/web/printers`: printers, the settings of parcel labels, the template editor with a PDF preview (nothing saved before Save) and back to the built-in template, the last print jobs with a PDF of a parcel job and a reprint. Carrier labels (DPD, GLS, …) are not our templates — they come from the carrier's API through a carrier adapter (planned). Existing databases: `python -m stowmesh.api upgrade-labels`. | — |

## 2. Basic rules (`B`, `D`)

| Code | Rule |
|---|---|
| B1 | A physical action is one short transaction that changes everything belonging to it, or nothing. |
| B2 | Every writing command and every ERP message carries an id; a repeat returns the original result. |
| B3 | A transaction never waits for a person; nothing is open between scans. |
| B8 | Derived values are not stored, or are kept in one place in the same transaction. |
| B9 | Outbox: a message for the ERP is written in the same transaction as the change and sent by a separate process. |
| B10 | One lock order: order → line → task → allocation → stock (by id) → parcel; a location is never locked. |
| B15 | Nothing disappears without a trace: a cancellation is a state with a reason. |
| D3 | Rows of one table are locked in id order. |

## 3. Picking (`W`, `G`, `P`)

| Code | Meaning |
|---|---|
| W1 | Wave = a group of orders released together (continuous release also creates waves). |
| W2 | Pick rules (`pick_rule`): conditions on the order and an action (method, parameters); a change is a new rule set. |
| W3 | Run (`pick_run`) = the work of one picker, tasks in route order. |
| W4 | Task in a run: stop sequence and cart slot. |
| W5 | Cart type: slots, volume and weight limits, travel mode. |
| W6 | Shipment = orders with the same `pick_group_key` that leave together; shared parcels. |
| W7 | Order header fields from the ERP: channel, carrier, due time, `attrs`. |
| G2 | Batch collection: a stop is location × item summed over the run's orders. |
| G3 | Sorting from the cart into the orders' parcels. |
| G4 | Parts picked in parallel and merged at a merge point. |
| G5 | Shipments formed at release. |
| G6 | A shipment is shipped as a whole. |
| G7 | A shared parcel of a shipment. |
| G8 | Invariant checks for carts and runs. |
| P1 | FEFO: best-before date of a lot, expired lots are not issued, minimum remaining shelf life. |
| P2 | Pack sizes of an item (not implemented). |
| P4 | Refill: orders short of stock are allocated again when new usable stock appears. |
| P6 | Order of run parts by area (`last_parts`, e.g. frozen goods last). |

## 4. ERP protocol (`O`)

| Code | Meaning |
|---|---|
| O2 | A message rejected by the ERP blocks later messages of the same document until it is resent or resolved by hand (Z62). |

## 5. Findings

Findings are listed with the decision that resolved them in [section 1](#1-design-decisions-z). Findings without a
decision:

| Code | Finding |
|---|---|
| R2 | A cancellation or change is a new version of the same document; reads for the ERP come from one snapshot. |
| R3 | `order.ack` carries the result per line. |
| R4 | A count surplus got the newest lot of the item, even one not yet confirmed by the ERP. |
| R5 | Allocating with replanning locks the candidates together with its own stock in one statement. |
| R6 | ERP code → item mapping (`erp_item_ref`); an unknown or ambiguous code stops only the line. |
| R7 | An error in one document does not stop the others in the outbox. |
| R9 | Cancelling an order releases its allocations at once. |
| R11 | Random choices are derived from the step id, so a repeated step decides the same way. |
| R18 | Count coverage = a whole storage location finished. |
| N21 | Receiving does not put stock on hold unless the receipt asks for it. |
| M1–M24 | Code review of the published code: replan requests processed after the step and by the scheduler (M1), pending write-offs not movable (M2), one rule for where goods may go (M3, M4), ERP side effects (M5–M8, M17, M18), waves and runs (M9–M11, M19, M20, M23), API and app hardening (M12–M16, M21, M22), invariant checks (M24). |
| U1–U17 | Second code review of the published code: refilling of short orders one order per transaction, retried by the scheduler and watched by an invariant (U1), goods of an order cancelled during batch collection may wait on the cart after the run is done (U2), a lone UTF-16 surrogate in a request or ERP message is 422, not 500 (U3), any failure of one scheduler part stops only that part (U4), orders locked before stock when refilling (U8), the scheduler clock cannot be sent over HTTP (U13), the scheduler starts from `STOWMESH_TICK_SECONDS` under any ASGI server and warns when off (U14). Also: a swap merges with the place over two lots (U5), a tag of another warehouse is refused (U6), the ERP system row is locked before orders and items (U7), the tombstone of a cancelled order answers the ERP with `order.cancel.result` (U9), a bad barcode is skipped and returned in `skipped_barcodes`, the item and its documents do not wait (U10), the outbox fetch hands out only rows leased with its own token (U11), `tick_abandoned` checks the time again after the lock (U12), receipt and opening onto an existing tag check the place (U15), `test_profile_tiny` uses hourly release with order times from the scenario, the same on both databases (U16), and small API/app fixes: same 404 for a foreign and a missing order, PIN counter per user found by the database, idle limit sent by the server, small body limit before the token check, deep JSON is 400/422, `in_list` over 2 100 values, a connect code with plain `http://` only fills the fields and a blocked cleartext call has its own error text (U17). |
| Y1–Y14 | Third code review of the published code: an order line that became `open` when its item arrived from the ERP is refilled like a `short` line and watched by the same invariant (Y1), parcel tracking numbers can be sent over HTTP as `{parcel_id: number}` (Y2), a failure while refilling stops neither the scheduler tick nor a confirmed step (Y3), the scheduler processes replan requests before refilling (Y4), barcode rules in code equal the database check and a list of only bad barcodes leaves the item's barcodes untouched (Y5), JSON nested deeper than 64 levels is 422 (Y6), the body check runs off the event loop (Y7), a full connection pool during the token check is 503 with `Retry-After` (Y8), the app treats `HTTP://` like `http://` (Y9), a session stays valid at least the idle limit after each request and `create_app` reads the session and scheduler variables itself (Y10), a manual scan split over two batches writes one signal (Y11), docs of a version of a cancelled order (Y12), the same error code for an escaped and a raw lone surrogate (Y13), small fixes (Y14). |
| Q1–Q8 | Fourth code review of the published code: an item with an open replan request is not refilled until the request is processed, so a released order that lost its allocation gets the goods first (Q1); the line-state invariant skips orders in `cancel_pending` (Q2); cancelling an order refills short orders by priority right after the step (Q3); a tracking key is a plain positive whole number, two keys of one parcel and non-printable characters are 422 (Q4); a blank barcode is a bad barcode, not "no barcodes" (Q5); the same bad body gets the same answer with and without escapes, an unreadable body is 422 (Q6); lower bounds for the session length and the scheduler interval, `serve` leaves the variable to `create_app` (Q7); a body over 64 KB needs a signed-in user or an ERP token, the body check has its own thread limit (Q8). |
| S1–S6 | Fifth code review of the published code: only a replan request that competes for free goods (its allocation still open, not a swap) holds back refilling, and refilling processes such requests of items with free stock first whatever their age; the invariant excuses them only during the first 30 min of the order's `short` state (S1); the body check thread limit is per event loop (S2); releasing allocations (cancel, new version) cancels their open replan requests, which are locked after the allocations (S3); the same deep or unreadable body gets the same code with and without escapes and before the token check, a raw NUL in the body is an unreadable body, tracking numbers have one length code (S4); a new order version refills short orders by priority like a cancel (S5); the body scan uses two fast searches (S6). Also: a `None` barcode is a bad barcode, `cancel_pending` lines are checked for no allocation, environment variable errors name their source and are in Slovak. |
| T1–T6 | Sixth code review of the published code: the body depth is measured in C (strings dropped, one possessive regular expression) and `json.loads` with the Python walk runs only for a suspicious text or a body that is really too deep; a body over 1 MB is measured off the event loop, a duplicate key does not hide a deep value (T1); a new version of a released order plans with the stock it is releasing, so a replaced or moved line gets its own goods back (T2); refilling allocates only the lines of the refilled items (T3); a new order version cancels the replan requests of all released allocations in one batch by id (T4); numbers in environment variables are plain ASCII digits with an optional decimal part, `STOWMESH_POOL_SIZE` too (T5); only a JSON `Content-Type` (or none) is checked by the body guard, the error table in `http-api.md` is whole again, a failed replan is reported once per scheduler tick (T6). Accepted: after a swap partner is cancelled, the repeated step may need one more `pending_replan` round (within `maxReplans`). |
| H1–H5 | Seventh code review of the published code: only a released order (`released`, `picking`) plans its new version with the stock it is releasing; a new version of an order that is not released yet leaves that stock to a competing replan request (Q1) or a short order of higher priority (S5) (H1). Decided: a new version of a released order keeps its own goods even before a competing replan request of another released order — either way one released order ends short, and the order already being picked is not disturbed. A valid but too deep body is not parsed by the body check (H2). The body check reads `Content-Type` like FastAPI (`email.message`), so `application/json` with a Unicode space is checked too (H3). A number in an environment variable or parameter that becomes 0 only by float underflow is an error, and `serve --tick-seconds` is checked by the same rule as the variable (H4). Short CLI commands (`device`, `revoke` …) do not read `STOWMESH_POOL_SIZE`; allocation by distance does not use allocations that a new version is releasing as stops; `behaviour.md` says that other lines wait for the next scheduler tick (H5). Accepted: an escaped emoji still takes the slow text check (unchanged since before T1). |
| J1–J3 | Eighth code review of the published code: after H1 a new version of an order that is not released yet confirmed the order as `short` with its own goods free and took them back only in the refill after the step — in that gap a manual allocation of a lower priority order could take them, or a wave release dropped the order from the wave (J1); the order status went `allocated → short → allocated` and the stored inbox result said `short` (J2). Decided: such a version keeps the goods it is releasing in the same transaction for every item without a rival; a rival is an open replan request competing for the item (`CONTESTING_REPLAN`) on an allocation of another order, or another short order with an open or short line of the item that refilling would serve first (priority, due time, id — with the header of the new version). Goods of a contested item still go to the rival (H1). Allocation by distance again uses every open allocation of the order as a stop unless the caller is releasing it; a replan of one allocation looks for a replacement near the stops of its order (J3); an error about a very long number in an environment variable shows it shortened. |
| X1–X3 | Ninth code review of the published code: for a contested item the plan of the new version left out the goods being released, but allocation read the free quantity after the release — a stock row that already had some free goods was a candidate, so the order took all of its goods back and the rival stayed short for good (X1); a rival missing 1 piece got all 10 released pieces, and until the refill after the step anyone could take the other 9 (X2); every competing replan request was a rival, even one of an order ranked below (X3). Decided: for an item with rivals the new version of an order that is not released yet may take at most the free goods of the item (including the goods it releases, after pending count write-offs) minus what the rivals still need, and this limit applies to the allocation itself, not only to the plan. A rival is an order ranked before it (priority, due time, id — with the header of the new version): a released order with an allocation of the item waiting for a competing replan (its open rest is the need), or a short order with an open or short line of the item (its missing quantity is the need). The goods set aside for rivals stay free until the refill or replan after the step; serving the rivals inside the version transaction was not done (it would mix lock orders of several orders). |
| A1–A2 | Tenth code review of the published code: after X3 a competing replan request was a rival only for an order ranked before the new version, but refilling serves every competing request first whatever the rank (Q1) — a not yet released order of priority 90 took the goods a released order of priority 50 needed, which then stayed short for good (A1); a count write-off request has no allocation, so it was never a rival — the version kept its goods and the write-off then cancelled the allocation of a released order (A2). Decided: rivals follow the refilling order exactly — every competing replan request of the item on an allocation of another order (its open rest is the need) or a count write-off (its quantity minus the free goods on its location, including the goods the version releases there), then short orders ranked before the version. X3 is reverted. |

## 6. Picking on the reader (`V-…`, `P…`.`…`)

The picking screens of the app cite behaviour IDs `V-<area><n>`; the server tests (`tests/test_spec_pick.py`) and
the app tests (`app/test/spec_pick_test.dart`, `app/test/info_test.dart`) carry the same IDs. Dotted numbers
(`P1.2` …) are requirement numbers of the warehouse office; they are not the profile features `P1`–`P9` of
section 3.

| ID | Behaviour |
|---|---|
| V-L3 | The order I left unfinished is on top of the list, marked with the last digits of its open parcel. |
| V-L4 | A priority order says PRIORITA in words and with an icon, readable without colour. |
| V-K6 | A tap on the item name shows its photos, name in another language, EANs, codes; looking changes nothing. |
| V-M2 | Minus goes down to 0; at 0 the confirm button turns into "nothing here" = not found. |
| V-M3 | Not found writes nothing off: the place is released, the line is planned elsewhere, a recount is asked. |
| V-M5 | On a small screen "not found" and "later" are reachable in the quantity step too. |
| V-B1 | "Finish later" (and the hardware Back) leaves the parcel open and the order mine; nothing is closed. |
| V-B2 | Coming back, the reader asks for the label of the open parcel before going on. |
| V-B3 | An order has at most one open parcel; a new label first asks to close the open one. |
| V-B4 | "Close" in the middle of an order asks whether the parcel is full and points to "finish later". |
| V-B5 | Closing an empty parcel cancels it; its label can be used again. |
| V-B6 | A parcel closed by mistake opens again on its scan, until the order is packed or confirmed to the ERP. |
| V-B7 | Exact messages for a parcel label: closed, of another order (with the customer), already shipped. |
| V-B8 | The last line asks to close the parcel; then the order is picked. |
| V-O1 | A tap on the order header lists its parcels (open, closed) with pieces and lines. |
| V-O2 | A tap on a parcel shows its content; a closed one can be opened again from there (V-B6). |
| V-O3 | The order progress: lines done of all, what is still missing and where. |
| V-P1 | An item can have a pack size; the quantity step shows the pieces in packs. |
| V-P2 | A critical item asks once more "pieces, not packs?" before the quantity is confirmed; Enter does not answer. |
| V-P3 | Pack size and the critical flag are set by the supervisor on the web (also for ERP items). |
| V-D1 | A zone can belong to a picking area (`zone.pick_area`, e.g. another building); zones without one form the main area. A warehouse without areas works as before. |
| V-D2 | An order with places in more areas is picked in parts at the same time: one list row per part, each part taken by its own picker (`order_part`); a part locks only its places, the order gets no single picker. |
| V-D3 | Each part has its own parcels (`parcel.order_part_id`); one open parcel applies within the part; goods of another part are refused for the parcel. The label of another part is refused already on the scan (`GET /v1/parcels/{sscc}` gives `order_part_id`, `pick_area`, `part_picker_id`), and a picker with his own part cannot reopen a closed parcel of another part. |
| V-D4 | The order is picked only when all parts are done; the reader shows what is left per area and who picks it; packing needs the parcels of all parts closed. |
| V-D5 | A started order with at least `pick_help_places` open places (default 15, 0 = off) is offered to another picker as help; both get a part in the same area, the helper walks from the end of the route with his own parcels. |
| V-C1 | A picker checks his own parcel blind on the reader (18.12.2026): only items (each kind scanned once) or with pieces; packer, supervisor and office may check any parcel. The result (missing, extra, wrong count, unknown codes) is only a warning: stock, parcel and ERP do not change (`parcel_check`, `event_log` `parcel_check`). |
| V-C2 | Office or supervisor give a parcel to check on the web order detail (mode, a person or anyone, why); the reader lists the checks given to me first, then those for anyone; the web shows each check with its result and who did it. |
| V-C3 | `parcel_check_block` (default 0, web page Picking areas): a parcel with an unresolved difference is neither packed nor shipped. A later check without a difference, or the office's "Resolved" with a note, clears it. |
| V-Z1 | A refused scan sounds an error and vibrates; the error sound cannot be switched off. |
| V-Z3 | A finished order has its own sound. |
| V-Z4 | The picker chooses the sounds and vibration in Settings; each can be played. |
| V-Z5 | Sound settings belong to the user account, kept on the server. |
| P1.2 | The note of an order from the ERP is shown when the order opens and in its overview. |
| P1.4 | The note of an order line from the ERP is shown under the item of that line. |
| P3.2 | Info: scan goods or a place — where the goods lie and how many, what is on the place, last movements. |
| P3.3 | An item has other codes with a kind (OE, TecDoc, PLU, customer …); Info and the web find it by any of them; a scan in a work step stays an exact SKU or barcode match. |
| P4.2 | The way of a shortage (not found, nothing at the place) is always written; the picker may add a reason from the warehouse list kept by the supervisor on the web (damaged, wrong goods ...). The reason is on the order line and in the signal of the place; an inactive reason is not offered. |
| P9.1 | Office or supervisor change an order priority on the web (low / normal / high; normal) while it is still being picked; who and when is written and shown. A priority set by a person wins over the priority of a later ERP version. The ERP priority is kept separately (`erp_priority`); "Cancel manual priority" puts it back, and later ERP versions apply again. Every change and cancel goes to `event_log` (`order_priority`) with who did it. |
| K-1 | Web board of picking (/web/picking): orders by stage (waiting, picking, picked, packed, done that day) with customer, PRIORITA, due date (red when late), picker, progress of lines and pieces, parcels and time since start; today's board refreshes itself every minute. |
| K-3, P8.3-P8.6 | One red Problems box on the board: shortages on lines (with the reason), Not found of the day, orders picking longer than N hours (1-48 h, default 4), messages to the ERP rejected or given up, documents from the ERP not processed (last 7 days) and order lines in error; each links to the order, place or item. |
| K-2, K-4 | The board also shows the pickers of the day (what each works on now, last scan, lines and pieces picked, lines per hour from the first to the last pick) and the day by hours (lines, pieces, orders finished) with what is left until the due dates (late, by hour, later). Counted from the pick movements of the day. |
| K-5 | The web order detail shows under each line where it was picked from, by whom and when; the parcels with their content (picked in minus returned, so it stays after shipping) and a timeline of the order, its lines and parcels, picks and returns, and Not found on the places of its reservations (red). |
| P6, P7 | Web lists filter by period (orders: arrived from–to and picker) and show up to 2 000 rows; every export (orders, stock, to order, issues, movements) gives all rows of the filter as Excel (.xlsx, numbers as numbers, header frozen with a filter) or CSV. Who sent the order from the ERP needs an adapter reading the ERP directly. |
