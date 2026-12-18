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
```

<!-- code: app/lib/screens/receive.dart RecvStage -->
```mermaid
stateDiagram-v2
    [*] --> place : no receiving place yet
    [*] --> item : the receiving place is known
    place --> item : scan the receiving place
    item --> place : change the place
    item --> qty : scan an item of the receipt
    qty --> qty : scan a new tag for the pieces, or another item
    qty --> qty : damaged on or off (recv.damaged), dates (recv.fifo, recv.best_before)
    qty --> item : CONFIRM N (recv.confirm), the line shows the new total
    qty --> quarantine : CONFIRM N damaged with no quarantine place yet
    qty --> quarantine : the quarantine place (recv.quarantine)
    quarantine --> qty : scan the quarantine place, received at once when confirmed before
    quarantine --> qty : Cancel (recv.cancel), still damaged
    qty --> item : Cancel

    state "Take back N of the last receipt? (recv.undo_q)" as ask_undo
    item --> ask_undo : Take back (recv.undo)
    ask_undo --> item : yes, the last receipt is taken back
    ask_undo --> item : no

    state "Close with these differences?" as ask_differences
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
