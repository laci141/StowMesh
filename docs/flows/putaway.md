# Move (putaway)

Putaway and move are one screen (Z92). What came in lies on the ramp. The storeman scans an item from the ramp (or
picks it from the list), a tag, or a place or a cart to move goods from; then the target place (a cart too, or a tag
of the same item, or a new tag after a place) and confirms the count. A whole tag can be moved in one step.

Every row shows where it should go (Z91): where the item already lies (most of it); when all its places are full, the
empty place nearest to them by the location code; never the place it is moved from. The rows are in the route order
of their suggestions. **FULL** marks the suggested place full for the item (not suggested again until goods of the
item leave it) and the next suggestion comes. An item without a suggestion goes to any scanned place.

A cart is an ordinary place of a move: goods from the ramp may go onto a cart and from it to their places later; carts
carrying goods (without a picking run) are listed as sources. A cart of a live picking run takes no goods.

Code: [`app/lib/screens/putaway.dart`](../../app/lib/screens/putaway.dart) — `_scanSource`, `_fromPlace`,
`_scanItem`, `_scanTag`, `_scanTarget`, `_full`, `_confirm`, `_moveTag`, `_after`, `_cancel`; server
[`stowmesh/putaway.py`](../../stowmesh/putaway.py).

<!-- code: app/lib/screens/putaway.dart PutStage -->
```mermaid
stateDiagram-v2
    [*] --> source
    source --> target : scan an item on the ramp or a tag, or tap a row (put.row.#42;)
    source --> item : scan a place or a cart to move from, or tap a cart (put.cart.#42;)
    item --> target : scan an item or a tag lying there, or tap a row
    item --> source : close the place (put.back)
    source --> [*] : bulk move (put.batch) — the place once, then each piece: its tag, or its item code (one ramp row per scan)
    target --> target : FULL (put.full), the next suggestion
    target --> qty : scan the target place, a cart or a tag of the same item
    qty --> qty : scan a new tag after the place
    qty --> item : CONFIRM N (put.confirm), more lies on the place moved from
    qty --> source : CONFIRM N, from the ramp or the place is empty
    qty --> source : the whole tag to the place (put.whole_tag)
    target --> source : Cancel (put.cancel), from the ramp
    target --> item : Cancel, from a place
    qty --> source : Cancel, from the ramp
    qty --> item : Cancel, from a place
```
