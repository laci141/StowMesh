# HTTP API

The API (FastAPI, `stowmesh/api/`) is the only way clients reach Stowmesh: the scanner app, office tools and ERP
adapters. The full, generated description is at `/docs` (OpenAPI) of a running server; it lists the exact fields of
every command. This page explains the parts that the generated description does not.

```
python -m stowmesh.api serve --host 127.0.0.1 --port 8080   # behind a TLS proxy; --docs enables /docs and /openapi.json
```

## 1. Authentication

Every request carries `Authorization: Bearer <token>`. There are three kinds of tokens:

| Token | Created by | May do |
|---|---|---|
| **Device token** | `python -m stowmesh.api device RF-07 --kind scanner` (printed once) | no warehouse command: log a person in (`POST /v1/auth/login`), check the connection before a login (`GET /v1/auth/me` answers the device without a person), ask for and download an app update (`/v1/app/…`), send the record of the app use when it is on |
| **Session token** | `POST /v1/auth/login {"login": "…", "pin": "…"}` or `{"badge": "…", "pin": "…"}` (scanned personal card instead of the login) with a device token | everything the person's roles allow, on that device; expires after `STOWMESH_SESSION_HOURS` (24) |
| **Service token** | `python -m stowmesh.api service ERP-1 erp_adapter --erp ERP1` | an account without a PIN (adapter, office integration); with `--erp` it is bound to one ERP system |

- **Phases of the scanner** (review v17 B4): the connection code (QR) carries the server and the device token once;
  the app keeps the device token. The PIN travels only in `POST /v1/auth/login`; every later request carries the
  session token, never the PIN. A logout, an expired session or a new PIN ends the session token, the device token
  stays; `revoke` ends both and the device must be connected again with a new code.
- Logging in ends any open session on the device. `POST /v1/auth/logout` ends the session; `GET /v1/auth/me` says who
  you are and which commands you may call.
- `GET /v1/health` (no token) answers `{"status": "ok", "commit": "c8e9bd2"}` when the server and the database run;
  503 `unavailable` when the database is not reachable, 503 `{"status": "upgrade_needed", …}` when it is older than the
  code (`python -m stowmesh.api upgrade`);
  `commit` (also `server_commit` in `GET /v1/auth/me`) is the commit of the code the server runs: `STOWMESH_COMMIT`,
  otherwise the one `git archive` wrote into `stowmesh/COMMIT`, otherwise the git checkout it runs from (`…-dirty` when
  tracked files were changed), `null` when nothing says it. `python -m tools.app_gate --verify app.apk --server URL`
  lets an APK go only to a server that runs a clean commit of `main` containing the app's commit.
- `installation` in `GET /v1/auth/me` is the number of the installation: the scanner keeps its queue for it, not for the
  address of the server (Z107).
- `PUT /v1/auth/me/lang {"lang": "de"}` sets the language of the logged-in person (ISO 639 code, 2–3 lowercase
  letters; `null` = the language of the device). The app shows it on every device the person logs in on.
- `PUT /v1/auth/me/prefs {"sound": {"error": "chyba_1", "ok": null, "done": "hotovo_1", "attention": null,
  "vibrate": true}}` saves the app settings of the logged-in person (sound ids of the app's catalogue, `null` = off;
  the error sound cannot be off). `GET /v1/auth/me` returns them as `prefs` (`{}` = nothing chosen, the app's
  defaults). An existing database needs `python -m stowmesh.api upgrade-prefs` once (column `app_user.prefs`).
- **PIN limits:** 5 wrong PINs for one login (also a non-existent one) or 10 on one device within 15 minutes lock
  logins for 15 minutes (429 `pin_locked` / `device_locked`). A PIN has at least 6 characters; the answer and its
  timing do not reveal whether a login exists. A new PIN ends the user's sessions. Wrong PINs with a card count
  against the card owner's login; an unknown card has its own counter.
- **Personal card:** `python -m stowmesh.api badge LOGIN` gives the person a random card code to print as a barcode;
  `--code 004711` uses an existing card (e.g. the attendance card), `--clear` removes it. A new card replaces the old
  one. The card only stands in for the login, the PIN is still needed.
- `python -m stowmesh.api revoke RF-07` invalidates all tokens of a lost device.
- `python -m stowmesh.api device RF-07 --server https://wms.example.com` also prints a **connection code**
  (`stowmesh://connect?server=…&token=…`) to show as a QR code; the app scans it on first start.
- **On the web** (role admin): *Devices* lists every device with who works on it and when it was last seen,
  registers a new one and shows its connection code once as a QR, gives an existing one a new code (the old one
  stops) and disconnects a lost one (tokens and session end). *Users* sets or cancels a personal card (a scanned code
  or a new random one). Service accounts stay on the command line.
- Tokens are stored only as hashes.
- **Record of the app use** (only with `STOWMESH_UI_EVENTS=1`; `GET /v1/auth/me` says `"ui_events": true`): the app
  sends `POST /v1/ui-events {"sent": ms, "events": [{"r": run, "n": seq, "t": ms, "w": session_id, "s": screen,
  "k": kind, "d": {…}}]}` with a device or session token — screens, taps, scans, back, messages shown and every
  server call with its duration, at most 500 per batch. A batch sent again is written once (`device`, `r`, `n`);
  the time is corrected by the device clock offset; the person comes from `w` if that session belongs to the device.
  With the setting off the answer is `{"enabled": false}` and the app deletes what it waited to send. The PIN and
  connection codes are never recorded. `python tools/ui_timeline.py` prints the timeline and where the work stalls.

## 2. Roles

| Role | Typical user |
|---|---|
| `picker`, `receiver`, `packer`, `counter` | warehouse workers by task; `counter` may count (counting changes stock) |
| `lender` | issues and takes back loans |
| `supervisor` | everything on the floor, waves, settings, corrections of process |
| `office` | ERP documents by hand, returns and issue reasons, releasing orders, outbox decisions |
| `locations` | creates locations one by one or by a rack layout (`create_location`, `create_locations`, Z80) and changes them (`update_location`, Z96; the capacity of a place, Z100) |
| `admin` | opening stock, local items, warehouse model, locations, people with their roles and warehouses (`save_user`, `GET /v1/users`, `POST /v1/users/{login}/pin`, Z80, Z95) |
| `integration` | ERP adapters (service tokens) |

The map role → command is in `stowmesh/api/commands.py` (`ROLES`); `GET /v1/auth/me` returns the commands allowed
for the current user. The domain checks some roles itself as well (counting). `receive_free` is listed only when the
database has a system whose documents are made in the warehouse (adapter `none` or `doc_source = 'wms'`) — with an
ERP alone the receipt comes from the ERP, so the app shows no tile for it.

A token bound to an ERP system sees only the message exchange and the documents of its own ERP; warehouse reads
(stock, locations, movements, work) are 403 `erp_adapter` for it.

## 3. Commands

Every writing operation is `POST /v1/commands/<name>` with a JSON body:

```json
{"step_id": "8d0c…-uuid", "client_time": "2026-12-08T10:15:00+01:00", "task_id": 41, "qty": "2", "parcel_id": 7}
```

- **`step_id` is required** (a UUID made by the client for this step). Repeating the request with the same data
  returns the original result with `"replayed": true`; the same `step_id` with other data is 409 `step_conflict`.
  Step ids are scoped to the device — the same id from another device is a different step.
- `step_item_id` (optional) is the item the person had in hand. When a row the step names (`stock_id`, `task_id`,
  `inbound_line_id`, `loan_id`), or the tag when nothing else names the goods (`tag_code` of `tag_move`, `count_scan`,
  `tag_return`), belongs to another item - the database was restored from an older backup and gave the
  number out again - the step is refused with 409 `wrong_item`. A server that knows the field says `"step_item": true` in
  `GET /v1/auth/me`; an older one refuses it as unknown.
- The header `X-Stowmesh-Installation` (optional, on every call) is the number of the installation the client holds data of
  (`installation` in `GET /v1/auth/me`). A server with another database answers 401 `other_installation` and writes nothing.
- An unknown field is an error; nothing is silently ignored.
- **202 `pending_replan`:** the step hit an allocation of another order (picking from a place reserved for someone
  else). The scanner calls `process_replan` and repeats the step with the **same** `step_id`; only a final result
  (done or a permanent error) is stored for good.
- Quantities are decimal strings or numbers with at most 3 decimal places.

Commands by area (the generated description has the fields and roles of each):

| Area | Commands |
|---|---|
| Master data | `upsert_item`, `add_item_barcodes`, `save_item` (warehouse without an ERP, Z70), `learn_barcode` (unknown scanned barcode assigned to an item, Z75), `upsert_local_item`, `set_setting` |
| ERP documents | `create_inbound_order`, `create_outbound_order`, `change_outbound_order`, `cancel_order`, `ack_receipt_part`, `reject_receipt_part`, `resend_receipt_part` |
| Receiving | `receive`, `correct_receipt`, `close_receipt_part`, `close_receipt`, `reopen_receipt` (office: closed by mistake, the ERP has not taken it), `receive_free` (without an ERP, Z71) |
| New goods (Z86) | `capture_new_goods` (worker: photos, maker's barcode and/or our tag, quantity, optional location), `resolve_new_goods` (office: existing item or a new one; barcode and photos go to the item, with a location the goods are received; `inbound_line_id` = received onto that line of a receipt from the ERP), `reject_new_goods`; goods not on a receipt: `receive_unexpected` (worker: known item, quantity, location, optional our tag and the receipt the goods came with — with an ERP a waiting row, without one received at once; `GET /v1/new-goods` gives the row its `receipt_lines` to pair with) |
| Returns | `create_return`, `receive_return`, `cancel_return`, `upsert_return_reason` |
| Stock | `putaway`, `tag_move`, `mark_full`, `clear_full` (office: takes a mark back, Z97), `save_putaway_rule` / `delete_putaway_rule` (putaway zones: `seq`, `zone_code` or `space_code` (an area of the space model), optional `category`, `abc`, `min_`/`max_volume_l`, `min_`/`max_weight_kg`, `is_active`; `rule_id` = change), `print_tags`, `import_tags` (foreign tag codes, Z72), `opening`, `undo_opening` (before go-live: takes back a wrong row of a conversion), `hold_stock`, `release_stock`, `upsert_hold_code`, `settle_refused_step` (office: a step a scanner could not write, Z104), `drop_refused_step` (the scanner: its worker dropped the step; answers `written` when it is written after all, Z108; `told_settled` = the scanner told the worker nothing about the goods but that the office settled the step, so a settled step stays settled; sent only to a server with `"told_settled": true` in `GET /v1/auth/me`) |
| Issues and loans | `issue_stock` (optional `project`, Z74), `upsert_issue_reason`, `upsert_project`, `upsert_borrower`, `lend`, `return_loan`, `change_loan`, `lose_loan` |
| Picking | `allocate`, `release`, `open_parcel`, `pick`, `pick_short`, `pick_later`, `process_replan`, `answer_check`, `move_allocated`, `collect_stop`, `sort_item`, `drop_cart`, `merge_order` |
| Shipping | `close_parcel`, `reopen_parcel`, `cancel_parcel`, `pack_order`, `ship_order`, `ship_shipment`, `unpick` |
| Counting and signals | `create_count`, `count_scan`, `finish_location`, `close_count`, `count_checks`, `recount_list`, `report_signal`, `found_here`, `create_difference_batch`, `set_difference_category`, `confirm_difference_batch`, `cancel_difference_batch` |
| Waves and runs | `set_pick_rules`, `upsert_wave_template`, `set_carrier_departures`, `upsert_cart_type`, `set_work_scope`, `create_wave`, `release_wave`, `unrelease_wave`, `cancel_wave`, `wave_tick`, `take_next_run`, `start_run`, `leave_run`, `assign_run`, `unassign_run` |
| Spatial model | `upsert_travel_mode`, `import_space_model`, `generate_layout`, `derive_walk_seq` |

`ship_order` and `ship_shipment` take optional parcel tracking numbers as `"tracking": {"<parcel_id>": "<number>"}`:
the key is the parcel id written as a positive whole number (no sign, spaces or leading zeros), the number has
1–64 printable characters. A parcel of another order is 409, a bad shape 422 (`invalid_value`). A key repeated in
the JSON object itself (`{"5": "A", "5": "B"}`) is not detected — the JSON parser keeps the last value.

`receive` takes an optional `condition`: `sellable` (default) or `damaged` (Z67). Damaged goods go only to a quarantine
location (otherwise 409 `quarantine_required`); with the `tag_code` of an existing tag it is the place where that tag
lies that must be a quarantine, not the scanned `location_id`. They are put on hold with `receipt_damaged_hold` and the answer has
`condition` and `hold`. Another value is 409 `bad_condition`, as in `receive_return`.

## 4. Reads

All reads are `GET`, need a session (or service) token and never lock anything. Lists are paged with `after_id` /
`before_id` and `limit`.

| Path | What |
|---|---|
| `/v1/items?code=`, `/v1/items/{id}/stock` | item by code or barcode; stock summary per warehouse |
| `/v1/locations?code=` | location or tag by code (after a scan) |
| `/v1/stock` | stock rows (item, location, tag, lot, parcel) |
| `/v1/movements` | history of an item or a location |
| `/v1/signals`, `/v1/signals/scores` | signals and suspicion scores |
| `/v1/inbound-orders`, `/v1/inbound-orders/{id}` | receipts with lines and parts |
| `/v1/outbound-orders`, `/v1/outbound-orders/{id}` | orders with lines, allocations and parcels |
| `/v1/parcels/{id or SSCC}`, `/v1/shipments/{id}` | parcel with contents; shipment |
| `/v1/return-reasons`, `/v1/issue-reasons`, `/v1/issues`, `/v1/borrowers`, `/v1/loans?overdue=true` | code lists, issues, loans; an issue reason carries `project_required` |
| `/v1/projects` | active projects (`code`, `name`) to choose from at an issue (Z74) |
| `/v1/issue-lines?after_id=` | issue movements one by one, oldest first (Z78): issue, reason, `project` + `project_ref`, item with `erp_item_code`, `from_location_code` / `from_location_kind` / `tag_source`, quantity (no price, Z85); filters `erp_system_id`, `warehouse_id`, `project`; an ERP adapter token sees only its own system |
| `/v1/work/pick`, `/v1/work/tasks/{id}` | what to pick (places of open tasks in walk order; with `order_id` also `places: {done, total}` of the whole document, so a progress counter goes on after coming back); one task and its current places |
| `/v1/work/putaway`, `/v1/work/count`, `/v1/work/count/{id}` | what to put away (a page of `limit` rows, default 30, with a suggested place, only reads; `total` = all rows waiting; `suggestion.building` and `others[].building` = the building of the place when the warehouse has more, otherwise null); what to count |
| `/v1/work/putaway/count` | only `{total}` of the rows waiting to be moved (the ramp or `location_id`), one count without suggestions — the home tile (review v19 #2 A4) |
| `POST /v1/work/putaway/hold` `{stock_id}` | the worker takes a row of a move: the suggestion of its item from where it lies; a suggested empty place is held for the item `putaway_reserve_min` minutes, `held` says whether it is (review v19 V5) |
| `/v1/work/run`, `/v1/work/merge`, `/v1/runs`, `/v1/runs/{id}`, `/v1/runs/{id}/sort` | my run, merging, runs, sorting from a cart |
| `/v1/scan?code=`, `/v1/scan/batch?code=…&code=…` | what a scanned code is (one rule for every screen); the batch answers up to 200 codes at once |
| `codes` in `/v1/work/pick` (with `order_id` or `run_id`), `/v1/runs/{id}`, `/v1/work/count/{id}`, `/v1/inbound-orders/{id}`, `/v1/work/putaway` | the codes the document expects (SKUs and barcodes of its items, its places, the places they lie on and their tags; at most 2000): the scanner asks `/v1/scan/batch` for them ahead and reads a scan of a code with one plain kind without a call, also without the network (B2) |
| `/v1/waves`, `/v1/waves/{id}`, `POST /v1/waves/preview` | waves; how the rules would split the pool into runs |
| `/v1/pick-rules`, `/v1/wave-templates`, `/v1/settings` | configuration |
| `/v1/space/model`, `/v1/space/check`, `/v1/space/route` | spatial model, its checks, a route between places |
| `/v1/reports/stock`, `/v1/reports/issues`, `/v1/reports/tag?code=` | reports (Z77, no prices since Z85): stock per item (`below_min=true` = what to reorder, `to_order`), issues of a period (issues, movements; quantity only per item) grouped by `project`, `category`, `reason` or `item`, and a tag with its stock and movements |
| `/v1/new-goods?status=`, `/v1/new-goods/{id}`, `/v1/new-goods/{id}/photos/{seq}`, `/v1/new-goods/similar?q=` | new goods queue (Z86, staff only): waiting rows oldest first with photos and how many more rows wait with the same barcode; a photo; items similar to a text read from a photo (words in SKU or name, equal barcode, SKU or other code) |
| `POST /mcp` | MCP server (Model Context Protocol, JSON-RPC 2.0 over HTTP, no session needed) for an AI assistant of the office, Z86: tools `new_goods_queue`, `new_goods_photo` (image content), `find_items`, `resolve_new_goods` (`mode` = `preview` writes nothing, `apply` processes), `reject_new_goods`; the bearer token is a user's token (`python -m stowmesh.api service MCP-NAME login`) and the tools may only what that user's roles may |
| `POST /v1/commands/upsert_printer`, `set_label_template`, `print_parcel_labels`, `print_labels`, `reprint_job` | printing labels from the server on a thermal printer (ZPL over TCP, Z88): a printer of the warehouse (`code`, `name`, `address` host[:port], `dpi`, `is_active`); a label template of the warehouse under a `code` (`body` = JSON of blocks with its `kind`, see `stowmesh/label_layout.py`; code = kind (the default) replaces the built-in template, another code is a variant chosen by `"match"` in the body; empty body = removed); new parcel labels of an order (`order_id`, `count`, optional `printer_code`, `template_code`); item, location or tag labels (`kind`, `item_ids` or `codes`, optional `template_code`); a job again (`job_id`, optionally another `printer_code`). A job is sent after the commit; a failed one keeps the error and is sent again by the scheduler (at most 5 attempts) or by `reprint_job` |
| `POST /v1/commands/upsert_carrier`, `request_carrier_labels`, `cancel_carrier_shipment`, `set_parcel_tracking`, `close_carrier_day` | carriers (Z89): a carrier of the warehouse (`code`, `name`, `adapter` = `manual` / `test` / ???, `config` object without secrets ??? a secret only as the name of an environment variable in `*_env`, `rules` = list of `match` objects over `order.*` / `ship_to.*`, `priority`, `label_on` = `pack` / `manual`, `printer_code`, `is_active`); the shipment of a packed order at the carrier (`order_id`, optional `carrier_code`); cancelling it (`order_id`); a tracking number scanned by hand (`parcel_id`, `tracking_no`, optional `carrier_code`; checked by the carrier's `tracking_pattern`); the handover list (`warehouse_id`, `carrier_code`). Calls to the carrier run after the commit; `pack_order` returns `carrier_request_id` when it created one |
| `GET /v1/labels/preview?warehouse_id=&kind=[&template_code=]`, `POST /v1/labels/preview`, `GET /v1/print-jobs?warehouse_id=`, `GET /v1/print-jobs/{id}/pdf` | PDF preview of a label template (the warehouse's, or the posted `{"warehouse_id", "kind", "template"}` from an editor) with sample data; the last print jobs of the warehouse with status and error; PDF of the parcel labels of a job (Z88) |
| `POST /v1/labels` | PDF of labels for an ordinary printer (Z76): `kind` = `tags` (codes of printed or imported tags; a used tag adds SKU, name and the first receipt date), `items` (`item_ids`; QR = SKU) or `locations` (`warehouse_id` + `codes`, or all active locations, optionally by `prefix`); sheet layout `cols` × `rows` on A4, `margin_mm`, `gap_mm`, `border`; `page_mm` changes the page size — for a label printer with a roll give the size of one label (e.g. `[62, 40]`) with `cols` = `rows` = 1, each label is one page; at most 1000 labels |

The recount list and counting work are visible only to `counter` and `supervisor`; who did a movement (`user_id`,
`login`, `device_id`) only to roles that see signals.

## 5. ERP exchange

`POST /v1/inbox`, `GET /v1/inbox`, `GET /v1/inbox/{id}`, `POST /v1/inbox/process`, `POST /v1/outbox/fetch`,
`POST /v1/outbox/ack`, `POST /v1/outbox/defer`, `POST /v1/outbox/{id}/nack`, `POST /v1/outbox/{id}/requeue`, `POST /v1/outbox/{id}/resolve`,
`POST /v1/outbox/{id}/settle`, `GET /v1/outbox` — see [erp-protocol.md](erp-protocol.md).

## 6. Errors

Every error answer is `{"error": "<code>", "message": "<text>"}`, sometimes with `data` or `fields`. The code is
for machines (the app shows its own text by code), the message for people. The message is written in the language
of the logged-in person (`PUT /v1/auth/me/lang`), otherwise by `Accept-Language`, otherwise in the server's
default `STOWMESH_LANG` (default `en`), from the catalogs in `stowmesh/locale/`; `lang` in the answer tells which.
A text without a translation is English.

| HTTP | When |
|---|---|
| 401 | missing or invalid token; wrong login or PIN (`bad_login`) |
| 403 | role or token does not allow it (`forbidden`, `login_required`, `erp_adapter` …) |
| 404 | `not_found` |
| 409 | the warehouse state does not allow it: document state, conflict, not enough stock, `step_conflict` … |
| 413 | `too_large` — the body is over 16 MB; a body over 64 KB also needs a signed-in user or an ERP token (otherwise 401/403) |
| 422 | invalid input: `invalid_request` (with `fields`; also a body that is not JSON in UTF-8, e.g. UTF-16), `bad_qty`, `invalid_value` (refused by a database constraint, a NUL or lone surrogate, JSON nested deeper than 64 levels) … |
| 429 | `pin_locked`, `device_locked` |
| 503 | `overloaded` — the connection pool is full; retry after `Retry-After` |
| 500 | `internal` — no details; logged with a stack trace |

The text of a JSON body (NUL, lone surrogates, nesting depth) is checked before the token when the body is at most
64 KB: such a body gets 422 even without a valid token. A larger body is read only after the token is checked, so
without a valid token it gets 401 (or 403 for a device token without a signed-in user). The same input gets the
same code whether its text is escaped (`\u00e9`) or not; a body that is not valid JSON but whose quotes and
brackets pair up and nest deeper than 64 levels may get `invalid_value` instead of `invalid_request`. A body sent
with another `Content-Type` than JSON (`application/json`, `application/*+json` or none; read like FastAPI does,
so surrounding whitespace of any kind and letter case do not matter) is not checked; the endpoint refuses it as
`invalid_request`.

Messages are written in the language chosen above; the codes are stable and language-neutral.
