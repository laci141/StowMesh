# Putaway

What came in lies on the ramp. The storeman scans an item from the ramp (or picks it from the list), a tag, or a
place to move goods from; then the target place (or a tag of the same item, or a new tag after a place) and
confirms the count. A whole tag can be moved in one step.

Code: [`app/lib/screens/putaway.dart`](../../app/lib/screens/putaway.dart) — `_scanSource`, `_scanItem`,
`_scanTag`, `_scanTarget`, `_confirm`, `_moveTag`, `_after`, `_cancel`.

<!-- code: app/lib/screens/putaway.dart PutStage -->
```mermaid
stateDiagram-v2
    [*] --> source
    source --> target : scan an item on the ramp or a tag, or tap a row (put.row.#42;)
    source --> item : scan a place to move from
    item --> target : scan an item or a tag lying there, or tap a row
    item --> source : close the place (put.back)
    target --> qty : scan the target place or a tag of the same item
    qty --> qty : scan a new tag after the place
    qty --> item : CONFIRM N (put.confirm), more lies on the place moved from
    qty --> source : CONFIRM N, from the ramp or the place is empty
    qty --> source : the whole tag to the place (put.whole_tag)
    target --> source : Cancel (put.cancel), from the ramp
    target --> item : Cancel, from a place
    qty --> source : Cancel, from the ramp
    qty --> item : Cancel, from a place
```
