# Counting

The counter picks a place from the count list (or scans it), then counts it blind: each item or tag and the count,
never prefilled. A thing entered before is added to or corrected on purpose. *Finish* closes the place; with a check
(count_check) the server first asks about the things nobody entered (not found / skip) and then about the ones that
differ (counted once more, blind).

Code: [`app/lib/screens/count.dart`](../../app/lib/screens/count.dart) — `CountListScreen._open`,
`CountPlaceScreen.onScan`, `_scanItem`, `_select`, `_enter`, `_notFound`, `_skip`, `_finish`, `_continue`,
`onRejected`, `_finished`.

<!-- code: app/lib/screens/count.dart -->
```mermaid
stateDiagram-v2
    [*] --> scr_list : Counting
    scr_list --> scr_place : scan the place or tap it (count.row.#42;)
    scr_place --> scr_list : the place finished, what changed in the stock is shown
    scr_place --> scr_list : the round was closed meanwhile
```

<!-- code: app/lib/screens/count.dart CountStage -->
```mermaid
stateDiagram-v2
    [*] --> place : the place tapped in the list
    [*] --> item : the place scanned in the list
    place --> item : scan this place
    item --> qty : scan an item or a tag, or tap it (count.todo.#42;, count.done.#42;, count.check.#42;)
    qty --> qty : scan another item
    qty --> item : CONFIRM N (count.confirm)
    qty --> item : entered before, add N (count.add) or N is right (count.set)
    qty --> item : counted once more (count.recount_btn, count.check_btn)
    qty --> item : Cancel (count.cancel)
    qty --> item : not sent, an older step did it or the total changed meanwhile

    state "Some things were not counted, finish anyway? (count.finish_incomplete_q)" as ask_incomplete
    item --> scr_list : Finish (count.finish), all counted
    item --> ask_incomplete : Finish with things left, no check
    ask_incomplete --> scr_list : yes
    ask_incomplete --> item : no
    item --> scr_missing : Finish with a check, things nobody entered
    scr_missing --> item : not there (count.not_found.#42;) or not counted now (count.skip.#42;)
    scr_missing --> scr_list : all decided, finished again
    item --> scr_recount : the server lists what differs
    scr_recount --> qty : count it once more
    scr_recount --> scr_list : all counted once more, finished again
```
