# Receiving

The receiver picks a receipt from the list, scans the receiving place (the ramp, kept for the next receipt), then
each item that came and its count. A damaged piece goes to a quarantine place. The receipt is closed at the end;
differences against the paper are asked about first. Every receipt can be taken back while nothing else was
received after it.

Code: [`app/lib/screens/receive.dart`](../../app/lib/screens/receive.dart) — `ReceiveListScreen._open`,
`_scanPlace`, `_scanItem`, `_confirm`, `_scanQuarantine`, `_undo`, `_close`, `_send`, `_reloadThen`.

<!-- code: app/lib/screens/receive.dart -->
```mermaid
stateDiagram-v2
    [*] --> scr_list : Receiving
    scr_list --> scr_receipt : a receipt (recv.order.#42;)
    scr_receipt --> scr_list : closed, or closed meanwhile by someone else
    scr_receipt --> scr_receipt : How receiving works (recv.help), the goods stay on the ramp until put away
```

<!-- code: app/lib/screens/receive.dart RecvStage -->
```mermaid
stateDiagram-v2
    [*] --> place : no receiving place yet
    [*] --> item : the receiving place is known
    place --> item : scan the receiving place
    item --> place : change the place
    item --> item : Refresh (recv.refresh), what colleagues received meanwhile
    item --> qty : scan an item of the receipt
    qty --> qty : scan a new tag for the pieces, or another item
    qty --> qty : damaged on or off (recv.damaged), dates (recv.fifo, recv.best_before)
    qty --> item : CONFIRM N (recv.confirm), the line shows the new total
    qty --> quarantine : CONFIRM N damaged with no quarantine place yet
    qty --> quarantine : the quarantine place (recv.quarantine)
    quarantine --> qty : scan the quarantine place, received at once when confirmed before
    quarantine --> qty : Cancel (recv.cancel), still damaged
    qty --> item : Cancel

    state "Receive it not on a receipt? (recv.unexpected_q)" as ask_unexpected
    item --> ask_unexpected : scan a known item the receipt does not have
    qty --> ask_unexpected : scan a known item the receipt does not have
    ask_unexpected --> qty : yes, goods not on a receipt
    ask_unexpected --> item : no
    qty --> item : CONFIRM N not on a receipt, blocked on the ramp until the office pairs it

    state "New goods? Take photos (recv.new_goods_q)" as ask_new_goods
    item --> ask_new_goods : scan a code no item, place or tag has
    ask_new_goods --> item : yes, photos in New goods, the goods lie on the ramp
    ask_new_goods --> item : no

    state "Take back N of the last receipt? (recv.undo_q)" as ask_undo
    item --> ask_undo : Take back (recv.undo)
    ask_undo --> item : yes, the last receipt is taken back
    ask_undo --> item : no

    state "Close with these differences? (recv.diff_q)" as ask_differences
    item --> scr_list : Close the receipt (recv.close), nothing differs
    item --> ask_differences : Close, the server lists the differences
    place --> ask_differences : Close
    quarantine --> ask_differences : Close
    ask_differences --> scr_list : yes, closed with the differences
    ask_differences --> item : no
```

Notes

- A receipt written while the reload after it was lost still shows its new total and says the list did not load
  (simulator S03), so the same receipt is not given twice.
- A receipt without lines (lost answer when it opened) keeps *Retry*, which loads them (S02).

## Goods not on a receipt

A known item came that the receipt does not have (Z90). In *Receiving* the receiver scans it, answers yes to
*Receive it not on a receipt?* and types the count (a tag may be scanned; no damaged, FIFO or expiry — the goods
wait anyway). In *New goods* a code the warehouse knows asks the same; the screen then wants the place where the goods
lie, the count and optionally our tag — no photo. `receive_unexpected` writes it: with an ERP a row of the new goods
queue, the goods lie blocked at the place, the stock and the ERP do not change until the office pairs the row with a
line of a receipt from the ERP on the web (*Pair and receive*) or rejects it; without an ERP they are received at once.
Without the right `receive_unexpected` the scan only says the item is not on the receipt, as before.

Code: [`app/lib/screens/receive.dart`](../../app/lib/screens/receive.dart) — `_scanItem`, `_askUnexpected`, `_confirm`;
[`app/lib/screens/new_goods.dart`](../../app/lib/screens/new_goods.dart) — `_known`, `_save`, `_send`.

## Receipt without a document

Goods that came without a receipt from the ERP: the receiver scans the place, each item and its count (a tag may be
scanned to put the count on it; items tracked by piece get a new tag per piece), adds the line and goes on — the next
item usually goes to the same place. The lines stay on the reader until *Receive*, which writes them all in one step
with the supplier and the delivery note. Leaving with lines asks first, so they are not dropped without a word.

Code: [`app/lib/screens/receive_free.dart`](../../app/lib/screens/receive_free.dart) — `_scanPlace`, `_scanItem`,
`_add`, `_receive`, `_send`, `_leave`.

<!-- code: app/lib/screens/receive_free.dart FreeStage -->
```mermaid
stateDiagram-v2
    [*] --> place
    place --> item : scan the place
    item --> qty : scan the item
    qty --> qty : another item, a tag for the count
    qty --> item : the count, ADD (rcf.add) or Enter
    item --> place : Other place (rcf.other_place)
    qty --> place : Other place
    item --> item : remove a line (rcf.remove.#42;)

    state "Receive N lines? (rcf.send_q)" as ask_send
    item --> ask_send : RECEIVE (rcf.send)
    ask_send --> place : yes, received
    ask_send --> item : no

    state "One step takes at most 100 lines (lines.full_q)" as ask_full
    qty --> ask_full : ADD with 100 lines already
    ask_full --> item : send these now, received; the line in progress starts the next list
    ask_full --> qty : wait, the line is not added

    state "SKU: N typed, not added. Add it? (lines.unfinished_q)" as ask_unfinished
    qty --> ask_unfinished : scan another item with a count typed
    ask_unfinished --> qty : add N, the next item is set
    ask_unfinished --> qty : drop it, the next item is set
    ask_unfinished --> qty : ESC, the started line stays

    state "Drop N lines? (iss.leave_q)" as ask_leave
    item --> ask_leave : Back or system Back with lines
    ask_leave --> [*] : drop them
    ask_leave --> item : keep them
```
