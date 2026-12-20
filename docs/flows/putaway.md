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
    state "Putaway with a cart" as scr_cart
    source --> scr_cart : scan a cart, or tap a cart in progress (put.cart.#42;)
    scr_cart --> source : Back, the ramp is read again
```

## Putaway with a cart (Z91)

Goods from the ramp go onto a cart first (one item after another, a tag whole, or a whole receipt at once), then
the route: one stop at a time in the route order. The suggested place is where the item already lies (most of it);
when all its places are full, the empty place nearest to them by the location code. A place the storeman did not
get suggested asks why: **full** marks the place full for the item (not suggested again until goods of the item
leave it), **other reason** only records it. An item without a suggestion goes to any scanned place.

Code: [`app/lib/screens/cart_putaway.dart`](../../app/lib/screens/cart_putaway.dart), server
[`stowmesh/putaway.py`](../../stowmesh/putaway.py).

<!-- code: app/lib/screens/cart_putaway.dart CartStage -->
```mermaid
stateDiagram-v2
    [*] --> load
    load --> loadQty : scan an item on the ramp, or tap a row (pcart.ramp.#42;)
    load --> load : scan a tag on the ramp, it goes onto the cart whole
    state "Which receipt?" as scr_receipt
    load --> scr_receipt : the whole receipt onto the cart (pcart.whole_receipt)
    scr_receipt --> load : tap a receipt (pcart.receipt.#42;), its goods from the ramp are on the cart
    loadQty --> load : CONFIRM N (pcart.confirm)
    loadQty --> load : Cancel (pcart.cancel)
    load --> stop : On the route (pcart.go)
    stop --> load : load more (pcart.load_more)
    stop --> stop : next stop (pcart.skip), or scan an item on the cart = its stop
    state "Why not the suggested place? (pcart.why_other)" as ask_why
    stop --> ask_why : Other place (pcart.other_place), or scan another place
    ask_why --> stop : FULL from the button, the next suggestion
    ask_why --> stopQty : FULL or OTHER REASON after a scanned place
    ask_why --> stop : OTHER REASON from the button, scan any place
    stop --> stopQty : scan the suggested place (or any place without a suggestion)
    stop --> stop : a whole tag: the scanned place takes it, the next stop
    stopQty --> stop : CONFIRM N (pcart.confirm), more on the cart
    stopQty --> load : CONFIRM N, the cart is empty
    stopQty --> stop : Cancel (pcart.cancel)
```
