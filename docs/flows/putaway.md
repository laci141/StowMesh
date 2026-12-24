# Move (putaway)

Putaway and move are one screen (Z92). What came in lies on the ramp. The storeman scans an item from the ramp (or
picks it from the list), a tag, or a place or a cart to move goods from; then the target place (a cart too, or a tag
of the same item, or a new tag after a place) and confirms the count. A whole tag can be moved in one step.

Every row shows where it should go (Z91): where the item already lies — of its places the one nearest to where this
row lies (the same building, then the way; one item on two ramps keeps a place for each), then the most of it; when
all its places are full, an empty place near them — with a space model in the item's own area first and the nearest
to the source by the way, otherwise the nearest by the location code; never the place it is moved from. With more
buildings the place is shown with its building ("H1 · A-12-03"). The
rows are in the route order of their suggestions. The list only reads; taking a row (a scan or a tap) asks the server
again (`POST /v1/work/putaway/hold`), which holds a suggested empty place for the item, so the place shown may differ
from the list when another worker took it meanwhile. **FULL** marks the suggested place full for the item (not
suggested again until goods of the item leave it; on an empty place it means "does not fit" and ends when goods of the
item are put there anyway) and the next suggestion comes. With putaway zones (web Putaway zones) an item without a
free place of its own gets an empty place of the zone or the area of the space model (e.g. one aisle or a building
with its aisles) of its first fitting rule — a new item the one nearest to the ramp; an area with no free place = as
without the rule. An item lying nowhere without a fitting rule has no suggestion and goes to any scanned place (or to the nearest
empty place, setting `putaway_new_item`).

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
    state "Back with the source and the target not sent: discard? (put.leave_q)" as ask_leave
    qty --> ask_leave : Back (also in the bulk move with a place and pieces not sent)
    ask_leave --> qty : No, stays
    ask_leave --> [*] : Yes, leaves, nothing written
```
