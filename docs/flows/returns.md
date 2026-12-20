# Customer returns

A return comes from the ERP or is made on the reader (*New return*, with the original document number). For each
returned item the receiver enters the count, the condition (sellable / damaged) and the reason, then scans the place
it goes to: a sellable place or a quarantine place, each remembered for the next item. The return is closed at the
end (differences asked about first); a return made on the reader and not used can be cancelled.

Code: [`app/lib/screens/returns.dart`](../../app/lib/screens/returns.dart) — `ReturnsListScreen._new`, `_create`,
`_open`, `ReturnOrderScreen._scanItem`, `_confirm`, `_scanPlace`, `_receive`, `_undo`, `_close`, `_cancel`, `_send`.

<!-- code: app/lib/screens/returns.dart -->
```mermaid
stateDiagram-v2
    [*] --> scr_list : Returns
    scr_list --> scr_new : New return (ret.new)
    scr_new --> scr_return : the original document, Create (ret.create)
    scr_new --> scr_list : cancel
    scr_list --> scr_return : a return (ret.order.#42;)
    scr_return --> scr_list : closed or cancelled
```

<!-- code: app/lib/screens/returns.dart RetStage -->
```mermaid
stateDiagram-v2
    [*] --> item
    item --> details : scan the returned item
    details --> details : condition (ret.cond.sellable, ret.cond.damaged), reason (ret.reason.#42;), best before (ret.best_before)
    details --> item : CONFIRM N (ret.confirm), the place for the condition is known
    details --> place : CONFIRM N, no place for the condition yet
    place --> item : scan the place, received
    details --> item : Cancel (ret.cancel)
    place --> item : Cancel
    item --> item : choose the places again (ret.change_places)

    state "Take back N of the last return? (recv.undo_q)" as ask_undo
    item --> ask_undo : Take back (ret.undo)
    ask_undo --> item : yes or no

    state "Close with these differences? (recv.diff_q)" as ask_differences
    item --> scr_list : Close (ret.close), nothing differs
    item --> ask_differences : Close, the server lists the differences
    ask_differences --> scr_list : yes
    ask_differences --> item : no

    state "Cancel the unused return? (ret.cancel_q)" as ask_cancel
    item --> ask_cancel : Cancel the return (ret.cancel), made on the reader and empty
    ask_cancel --> scr_list : yes
    ask_cancel --> item : no
```
