# Cart run and merging parcels

A **batch run** collects the goods of several orders onto one cart: the picker scans the cart, then each stop (a place
× an item, the sum of all orders) is scanned — place, item — and taken whole. After the last stop the cart is either
sorted at once into the parcel of each order (the item, then the parcel; a new label opens a parcel for the only order
still without one), or, when the orders are merged elsewhere, left at the merge place.

Code: [`app/lib/screens/cart_run.dart`](../../app/lib/screens/cart_run.dart) — `_load`, `_scanStop`,
`_scanStopItem`, `_collectNow`, `_scanDrop`, `_scanSortItem`, `_scanParcel`, `_after`.

<!-- code: app/lib/screens/cart_run.dart CartStage -->
```mermaid
stateDiagram-v2
    [*] --> cart : the run is loaded (lost: a scan is refused, Retry loads it)
    cart --> collect : scan the cart
    collect --> collect : scan the stop place, scan the item
    collect --> collect : TAKE N (cart.collect), more stops
    collect --> sort : TAKE N, the last stop, sorted here
    collect --> drop : TAKE N, the last stop, merged elsewhere
    sort --> sort : scan the item, scan the parcel of an order (or a new label)
    sort --> done : the cart is empty
    drop --> done : scan the merge place
    done --> [*] : back on My run
```

At the **merge place** the parts of an order meet: the storekeeper scans the place, then an order (its number or the
cart of one of its parts), then the parcel it goes into (a new label opens one). An order with a part still on the way
is shown with its parts and is refused by the server until the last cart arrives. Another place scanned instead of an
order switches the place; a place is taken only with its list of orders loaded.

Code: [`app/lib/screens/merge.dart`](../../app/lib/screens/merge.dart) — `_scanPlace`, `_takePlace`, `_scanOrder`,
`_choose`, `_scanParcel`, `_send`.

<!-- code: app/lib/screens/merge.dart MergeStage -->
```mermaid
stateDiagram-v2
    [*] --> place
    place --> order : scan the place, orders loaded
    order --> order : scan another place
    order --> parcel : scan the order or its cart, or tap it (merge.order.#42;)
    parcel --> order : Other order (merge.other)
    parcel --> order : scan the parcel or a new label, merged
    parcel --> parcel : a part is not here yet (refused, the parts shown again)
```
