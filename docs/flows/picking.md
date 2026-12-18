# Picking with parcels

The picker opens a document from the list (*Picking*, *My run*), scans a parcel label, then for each row the place,
the item and the count. Picks go into the open parcel; the parcel is closed when it is full or at the end. Nothing
started is lost: a scanned item whose count is not confirmed is confirmed or dropped on purpose, and a done document
with its parcel still open is closed or left on purpose (the list keeps it).

Code: [`app/lib/screens/pick_order.dart`](../../app/lib/screens/pick_order.dart) — `_scanParcel`, `_scanPlace` /
`_atPlace`, `_scanItem`, `_confirm`, `_short`, `_later`, `_leave`, `_closeParcel`, `_after`, `onKey`.

<!-- code: app/lib/screens/pick_order.dart PickStage -->
```mermaid
stateDiagram-v2
    [*] --> parcel : open the document
    [*] --> done : nothing left to pick
    [*] --> scr_note : the document has a note
    scr_note --> parcel : OK (pick.note_ok)

    state "Close the open parcel and start a new one? (pick.still_open_q)" as ask_still_open
    state "Open the closed parcel again? (pick.reopen_q)" as ask_reopen
    parcel --> place : scan a new label or the label of the open parcel
    parcel --> ask_still_open : a new label while the open parcel waits
    ask_still_open --> place : yes, close it and open the new one
    ask_still_open --> parcel : no
    parcel --> ask_reopen : the label of a closed parcel of this document
    scr_overview --> ask_reopen : open a closed parcel again
    ask_reopen --> place : yes
    ask_reopen --> parcel : no

    place --> item : scan the place or a tag of the row
    place --> item : scan the place of another row, that row goes first
    item --> place : scanned another place, back to the place of the task (pick.back_to)
    item --> qty : scan the item
    item --> place : ESC
    qty --> item : ESC
    qty --> qty : scan another item or place, the step is corrected

    state "8 pieces, not packs? (pick.critical_q)" as ask_critical
    state "Server asks: is the place empty / are N left?" as ask_server
    qty --> place : CONFIRM N (pick.confirm), the next row
    qty --> done : CONFIRM N, the last row
    qty --> ask_critical : CONFIRM N on a critical row
    ask_critical --> place : yes, pieces
    ask_critical --> qty : fix the count
    qty --> ask_server : the pick is written and the server asks
    ask_server --> place : answered

    state "Not found here? (pick.short_q)" as ask_short
    place --> ask_short : Not found (pick.short)
    item --> ask_short : Not found
    qty --> ask_short : Not found, or 0 and Enter
    ask_short --> scr_short_reason : yes
    ask_short --> item : no, I look again
    qty --> scr_short_reason : NOTHING HERE after minus (pick.nothing_here)
    scr_short_reason --> place : without a reason or a reason of the warehouse (pick.short_reason.none, pick.short_reason.#42;)

    item --> place : Later (pick.later), the row goes last

    state "Close the parcel, it is full? (pick.close_parcel_q)" as ask_close_parcel
    place --> ask_close_parcel : Close (pick.close_parcel_now)
    ask_close_parcel --> parcel : yes, the next parcel
    ask_close_parcel --> place : no

    state "Confirm N before leaving? (pick.leave_q)" as ask_leave
    place --> scr_list : Finish later (pick.finish_later) or Back, the parcel stays open
    qty --> ask_leave : Finish later or Back with a count not confirmed
    ask_leave --> place : confirm N, the next row
    ask_leave --> done : confirm N, it was the last
    ask_leave --> scr_list : do not save

    state "The document is done, close the parcel? (pick.done_leave_q)" as ask_done_leave
    done --> scr_list : CLOSE THE PARCEL (pick.close_parcel)
    done --> scr_list : TO THE LIST (pick.to_list), no parcel open
    done --> ask_done_leave : Finish later or Back with the parcel open
    ask_done_leave --> scr_list : close it
    ask_done_leave --> scr_list : leave it open, the list keeps the document
    parcel --> scr_overview : tap the document
    place --> scr_overview : tap the document
```

Notes

- *Not found* and *Later* are also offered in the item and quantity steps (test #67); the graph draws them from
  the step where they are used most.
- *Later* goes round the rest once; when every row left was put off already, it says so instead of another round.
- A refusal of the server keeps the person in the step with the reason in red; *Retry* sends the same step again
  (step id), never a second one.
