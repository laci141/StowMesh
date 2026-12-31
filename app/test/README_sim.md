# Simulators of a careless operator

Every simulator runs a random series of mistakes on one work screen (the careless operator), then a careful operator
finishes the work. After every move and at the end it checks what a person at the reader cannot see: what the server
wrote.

| Simulator | Screen | The careful operator | Checked at the end |
|---|---|---|---|
| `operator_monkey_test.dart` | picking (VY-001) | picks every row from its place | every pick from where the goods lie, into a parcel of the order; each question answered once |
| `count_monkey_test.dart` | counting A-01-02 | enters each thing as it is, finishes the place | the entries are the place as it is; each round finished once |
| `receive_monkey_test.dart` | receiving PR-7 | receives what came, closes with the difference | the lines have what came; each take back took back the last receipt; closed once |
| `receive_free_monkey_test.dart` | receipt without a document (no ERP) | removes the careless lines, receives 4 brake pads into one tag and 2 filters by piece on B-05-01 | one receipt per action, a written receipt is told and its lines are gone; the last receipt is the careful one, its new tags shown for printing |
| `returns_monkey_test.dart` | customer returns (DV-5 and own ones) | receives 2 sellable brake pads and a damaged filter the ERP did not announce, closes with the difference | DV-5 has what came; each take back took back the last receipt; closed once; the lines shown are those of the server plus what waits in the queue |
| `tag_store_monkey_test.dart` | storing tags on a place (taken-over KOD codes, Dielna) | retries, scans B-05-01 and all three tags | every tag the screen lists on its place lies there on the server; at the end all three on B-05-01 |
| `review_v24_away_monkey_test.dart` | receiving PR-7, return DV-5, putaway of stock 201; leaves the document right after Confirm, loses the reading, switches the reader off | settles "Not through" as the cards say, enters what the screen does not count | the system has what lies on the floor |

After every move of counting, receiving and returns: no exception, a refusal of the server says so in red, one action writes
one step at most, a scan in a modal window is not lost without a sign, and a step the server wrote is told to the
person (the green message with the new total) or waits for Retry — never written silently.

Warehouse rules checked after every move of every simulator and flow (#241):

- **Nothing is written into a closed document.** The fake server remembers what a closed or cancelled parcel and a
  closed receipt held, after every request, independently of its command handlers; any later change (or a cancelled
  parcel opened again) is a violation (`FakeServer.worldViolations`, `fake_world_test.dart`). Picking also never
  gets a `task_closed` or `bad_parcel` refusal: every retry repeats its step, so such a refusal means the screen
  offered again what was already written (in the runs "and a colleague" only a task he picked may be closed).
- **The list shows everything unfinished.** Whenever the picker is on the loaded list of documents, an order with
  tasks left or a parcel open is on it.
- At the end (see the table): every piece picked or reported missing, no parcel left open (the open parcel is
  always reachable — the careful picker gets to it), the counted and received quantities are those on the server.

The moves are weighted by what the screen shows, and the run starts in a random state, so every state gets its
share; with 100+ runs a required state under 5 % fails the run (picking: 3 %).

```
flutter test test/count_monkey_test.dart                                   # 60 runs
MONKEY_SEEDS=1000 MONKEY_STATS=1 flutter test test/receive_monkey_test.dart  # 1000 runs and the table of states
MONKEY_SCREEN=zebra flutter test test/count_monkey_test.dart               # Zebra MC3300x, 320 × 533 dp, font ×1.15
MONKEY_SEED_BASE=4711 flutter test test/count_monkey_test.dart             # other seeds (the gate takes the commit)
```

A failure prints the seed and every action; `--plain-name 'seed 123'` runs it again. A seed that found a fault goes
into the regression seeds of its simulator.

`sim_operator.dart` holds what counting and receiving share: the environment, the actions of a person, the network
moves (a lost answer, a lost reload, a step lost on the way, a 500 page, slow Wi-Fi), impatient and overlapping
presses, the weighted choice and the table of states. The fake server (`fake_server.dart`) refuses in counting and
receiving what the real one refuses (`stowmesh/counting.py`, `stowmesh/receipt.py`, `stowmesh/returns.py`).

## Systematic flows (every action in every state)

Random moves can miss a combination, so `flowMatrix` (`sim_operator.dart`) also runs each action of a screen once in
each of its states: reach the state the careful way, do the action, check, let the careful operator finish, check
what the server wrote. The common actions are Back, system Back, ESC, Enter, a lost answer, a step lost on the way, a
500 page and Back with a lost reload; each screen adds its own (Finish later, Not found, Later, answer yes / no, a scan
while asked …). The invariant everywhere: nothing started is lost — a started piece, an open parcel, collected lines
are kept, finished, or dropped only after a question, and every step is written once.

| Flow | Where | States |
|---|---|---|
| picking | `operator_monkey_test.dart` (`flow: …`) | parcel, place, item, quantity, question, last item, done |
| counting | `count_monkey_test.dart` | place, item, quantity, question |
| receiving | `receive_monkey_test.dart` | place, item, quantity, close question |
| issue without a document | `issue_flow_test.dart` | place, item, quantity, lines, question |
| parcel check | `parcel_check_flow_test.dart` | label, parcel, items, question, result |
| shelf check | `shelf_check_flow_test.dart` | place, codes, result |
| putaway | `putaway_flow_test.dart` | source, target, quantity, place, tag |
| storing tags (Move) | `tag_store_flow_test.dart` | place, tags, issued |
| customer return | `returns_flow_test.dart` | item, details, chosen, place |
| lending | `loans_flow_test.dart` | borrower, name, place, item, quantity |
| new goods | `new_goods_flow_test.dart` | empty, photo, barcode, filled, question |
| receiving without a document | `receive_free_flow_test.dart` | place, item, quantity, lines, question |
| cart run (batch) | `cart_run_flow_test.dart` | cart, stop, item, take, sort item, parcel |
| merge place | `merge_flow_test.dart` | place, order, parcel |

The matrix of picking found R2 of test #70 on the old code at once (5 combinations); the issue matrix found that
system Back dropped the collected lines without a word, and that a lost list of reasons left no Retry (both fixed).
The matrices of 19.12.2026 found the same on more screens (all fixed): Back dropped scanned goods of a parcel check,
the photo and code of new goods and the lines of a receipt without a document without asking; a lost load left a
return and a putaway with no Retry; a cart run whose load was lost took the next scan (the stop) as the cart; the
merge place kept a place whose orders did not load, and refused the right place scanned after a wrong one.
`MONKEY_SEEDS=0` runs only the matrices; the gate runs them on the phone and the Zebra screen.

## Last measured

1000 seeds from base 555101 (commit 823aa5d) plus the regression seeds, Flutter 3.38.6: all runs passed.

| State | count, phone | count, Zebra | receive, phone | receive, Zebra |
|---|---:|---:|---:|---:|
| place | 8.9 % | 8.8 % | 5.7 % | 5.8 % |
| item | 36.1 % | 37.5 % | 39.5 % | 41.0 % |
| quantity | 47.8 % | 46.6 % | 39.2 % | 41.2 % |
| question | 8.2 % | 8.6 % | 6.6 % | 7.0 % |
| Retry | 16.9 % | 17.0 % | 15.1 % | 15.9 % |
| list (not required) | 7.1 % | 7.1 % | 11.4 % | 12.0 % |
| date picker (not required) | — | — | 4.2 % | 0 |

On the Zebra screen the date buttons of receiving sit below the fold of the quantity step, so the careless receiver
never opens the date picker there (S01 was met on the phone only).

## Findings

A fault the simulator finds becomes a test in `found_by_sim_test.dart`, red until the fix, skipped with
`finding Sxx — fix in main` so that `flutter test` passes; the release gate refuses a skipped test, so a finding
cannot be shipped unnoticed. Until the fix the simulator logs it as a "known finding" and goes on; the fix removes
both.

| | Found by | What the person at the reader met | Fixed (13.12.2026) |
|---|---|---|---|
| S01 | receive simulator | A scan while the "best before" date picker is open vanished: no buzz, no word, nothing in the record. | Every date picker of the work screens (`pickDate`) says in red on top that the scan was not taken, with a buzz and a record. |
| S02 | receive simulator | A receipt opened while the answer with its lines was lost showed no lines and no Retry; every scanned item was "not on this receipt". | The receipt without lines keeps Retry, which loads them; an item scan says the network error, not "not on this receipt". |
| S03 | receive simulator | A receipt (or a take back) written while the reload after it was lost showed only the red network error, as if nothing was received; the next try received it twice. | The line takes the new total from the answer at once; the screen says "Prijaté …". Since the big-receipt change the receipt is not loaded again after a scan at all ("Refresh" loads it). |
| S04 | count simulator | A place finished while the answer was lost, left with Back, opened again from a list that did not reload: every entry was refused with "Lokácia 101 nemá v inventúre 9 otvorené kolo". | A round that is no longer open (on opening, or after such a refusal) goes back to the list, which says so in orange and has the new round. |
| S05 | receive simulator | The same in receiving: every receipt into a receipt closed meanwhile was refused with "Príjemka PR-7 je closed". | A receipt that is no longer open (on opening, or after such a refusal) goes back to the list, which says so in orange. |
| S06 | free receipt simulator (Zebra, 15.12.2026) | After typing the supplier, the keypad count of the next scanned item went into the supplier field; a keyboard scanner would have typed the code there too. The issue screen had the same trap with "for whom". | A scan takes the focus from a typed field; the supplier, delivery note and "for whom" fields let a scanner through to the screen (`receive_free_test.dart`). |
| S07 | picking simulator, rule "nothing into a closed task" (seed 7117, 19.12.2026) | The answer to the question after a pick got lost, then the reload after Retry too: the screen offered the picked task again, the picker took the item a second time and the server refused "Úloha je už uzavretá". | The pick is applied on the screen as soon as the server wrote it, whatever becomes of the answer to its question. |
| S08 | returns simulator (13 of the first 60 runs, 26.12.2026) | S03 in customer returns: goods received (or taken back) while the reading after them was lost showed only the red network error and the old count, and were received a second time. A return closed meanwhile stayed open and refused everything (S05). | The line takes the new total from the answer and the screen says "Prijaté …"; a return that is no longer open goes back to the list, which says so in orange (`returns_test.dart`). |
| S09 | returns simulator (Zebra, seed 5011) | The list of the return stayed scrolled down after the reason was tapped, so the next scanned item opened with its form out of sight. A list of returns that did not load had no Retry; a count of four digits ran over the edge at the place. | The form is scrolled into sight after a scan and when the count or the condition is missing; the list has Retry; the count shrinks to fit. |
