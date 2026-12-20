# Flows of the scanner app

One page per warehouse activity: what the person at the reader goes through, step by step, as a state diagram
(Mermaid, rendered by GitHub). The graphs are checked against the code by `tests/test_flows.py`, so a stage, a
button or a question added to a screen and not drawn here fails the tests, and so does one drawn here that is no
longer in the code.

| Flow | Page | Screens |
|---|---|---|
| Receiving, receipt without a document | [receiving.md](receiving.md) | `receive.dart`, `receive_free.dart` |
| Putaway, putaway with a cart | [putaway.md](putaway.md) | `putaway.dart`, `cart_putaway.dart` |
| Picking with parcels | [picking.md](picking.md) | `pick_order.dart` |
| Counting | [counting.md](counting.md) | `count.dart` |
| Issue and loans | [issue-loans.md](issue-loans.md) | `issue.dart`, `loans.dart` |
| Customer returns | [returns.md](returns.md) | `returns.dart` |
| Cart run and merging parcels | [cart-merge.md](cart-merge.md) | `cart_run.dart`, `merge.dart` |

Every work screen with stages is drawn (`NOT_DRAWN` of the test is empty).

## How a graph is written

Every graph is preceded by a comment naming the screen file and, when the graph is the screen's stages, the enum:

````
<!-- code: app/lib/screens/issue.dart IssueStage -->
```mermaid
stateDiagram-v2
    [*] --> place
    place --> item : scan the place
    state "Issue 2 lines? (iss.send_q)" as ask_send
    item --> ask_send : ISSUE (iss.send)
```
````

- **States** named like the enum values are the stages of the screen; together they must be exactly the enum.
  `ask_*` states are questions (`askYesNo`), `scr_*` states are other screens, lists and panels.
- **Buttons**: the widget key in brackets on the transition it makes, e.g. `(pick.confirm)`; more keys separated by
  commas; a key with a number or code in it is written with `#42;`, which Mermaid shows as `*`
  (`count.row.#42;`; two bare `*` in one label would turn into italics). Every key of a widget with
  `onPressed` / `onTap` / `onSelected` / `onChanged` in the file must be on some transition of the file's graphs.
- **Questions**: the text key in brackets in the label of the `ask_*` state, e.g. `(iss.leave_q)`. Every
  `askYesNo(t('…'))` of the file must be drawn. Questions whose text comes from elsewhere (the server's question
  after a pick) are drawn without a key.
- Scans, ESC and system Back are drawn in words; they have no key. A screen file with more screens (lists, a return
  form) may have more graphs; their keys and questions are checked together.

Buttons without a key (refresh, the cancel of a small dialog) are not seen by the check. What every screen shares —
the red refusal with *Retry*, a lost answer, a step sent again — is described in
[behaviour.md](../behaviour.md) and tested by the simulators and the flow matrices (`app/test/README_sim.md`).
