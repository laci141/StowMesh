# Model sessions from the field tests

Every field test of the reader in the pilot warehouse is kept here as a model session: what the person really did,
step by step as meant (not tap by tap — the screens have changed since), with the behaviour the app must show today.
The random operator simulators (`../README_sim.md`) try many paths; these sessions replay the paths people actually
took, including every mistake that once confused them. A new version reaches the readers only when all of them pass
on the phone screen and on the Zebra screen (`tools/app_gate.py`).

| File | Field test | What it covers |
|---|---|---|
| `pilot35_picker_test.dart` | #35, 11.12.2026 | the first APK, no record of taps (steps from the comment and photos): a wrong place on purpose, the right place at the item step, a scan at the quantity step, the quantity typed on the keypad |
| `paper16_test.dart` | paper test 16.12.2026 | a run taken, then Picking in one tap; three orders: a neighbouring place, "+"/"−" over the task, an item at a place without it (refused only after Confirm then), a place instead of the label, a wrong item, the label of the closed parcel before, a part twice and the rest not found; counting with a check; language and back; logged out and in on the keypad |
| `paper16_dry_test.dart` | its dry run 16.12.2026 22:48 | the session ended: update three times on the login screen, name and PIN on the keypad; three orders by the camera: an item before its place, a place instead of the label twice, left for an update, then a neighbouring place, a foreign item, "−" 3 → 2; menu tiles touched while scrolling |
| `paper18_test.dart` | paper test 18.12.2026 | finish later before anything was confirmed and back with the same label, opened and left three times, a new label while the parcel is open, "Close" in the middle and open again, the overview with its parcels, a place of another line, an item of a line that is not there, an item instead of the place, a critical quantity, "it is otherwise", nothing here with a reason, a label of another order, the parcel check with nothing scanned |
| `paper18_noon_test.dart` | paper test 18.12.2026 noon (third run) | the old QR code refused and the new one connected, update on the login screen and on the menu, the PIN on the keypad, back after a scan with nothing confirmed ("Neukladať"), a place where the item is not, the critical quantity and the check question, an EAN misread as a place, a foreign item, "not found" without a reason, the parcel check and Info (a place, its goods) on the menu, the label of another order's parcel twice |
| `sounds17_test.dart` | sounds and updates 17.12.2026 (10:52, 18:16) | update on the login screen, the PIN mistyped (a digit taken back) and refused, then cleared and right; menu tiles touched while scrolling; every sound of every event played and one chosen, vibration switched; an order opened and left; ⋮ → Check for updates with nothing newer |
| `login18_test.dart` | sign-ins 18.12.2026 (09:25, 15:02) | a session ended overnight: update on the login screen, the PIN on the keypad, the parcel check with nothing waiting, the pick list refreshed; a new connection sheet: the PIN refused, the app asks for the new QR, read by the camera, update on the menu, My history, Move, Loans and Info opened and left |
| `pilot65_picker_test.dart` | #65, 16.12.2026 | first picking with parcels: labels on the menu and the list, wrong item, "+" over the task, an EAN instead of the place, eight labels while the place was wanted, "−" to 0, an empty parcel of an order not found |
| `pilot67_picker_test.dart` | #67, 17.12.2026 | a part picked and the rest not found, Enter on a wrong item, "Close" pressed to interrupt, labels of closed parcels (own and of another order) |
| `pilot70_picker_test.dart` | #70, 18.12.2026 | priority order with a note, "nothing here" with a reason, "Not found" → keep looking, more typed than the place has, Back on the last item (R2: the order must not get lost with its parcel open), finish later and a new label while the old parcel is open |

Each step names the time of the event in the record (`ui_event` of the pilot database, cut into sessions by
`build/pilot/_sessions.py` in the private repository), so a failing step reads like
`skúška #70 12:44 — Späť na poslednom kuse …`.

## Rules every session checks

- **A tap that hits something else fails the step** (`hitTestWarningShouldBeFatal`): a panel or a warning over a
  button made the person's tap do nothing. This found the list warning covering the order cards and "+" on the
  Zebra (#65, #70) and the order note covering "Close the parcel" on a done order.
- **Nothing started is lost** (`FieldSession.nothingLost`): at the end every open parcel is reachable from the pick
  list, and the server refused nothing the session did not expect.
- The fake server answers like the real one where the sessions depend on it (`FakeServer.strictFilters`):
  `/v1/stock` by place, `/v1/work/pick` by order; a parcel names its order.

## Adding a session after a new field test

1. Cut the record: `python build/pilot/_sessions.py` and `_condense.py` (private repository) → `sessions/*.short`.
2. Write the session as steps of `FieldSession` — one step per distinct thing the person did, with what must follow.
   Name the record ids in the header (`record 1218_1502`); `python tools/session_coverage.py <records>` (also in the
   gate) lists every tap and scan with no step near it. A step over a span is `s.step('06:50-06:58', …)`; a minute left
   out on purpose is `// not in the model: HH:MM why`.
   Names of people and real item codes stay out (the public guard refuses them); use the fake server's items.
3. A step that fails on the current app is a finding: fix the app, the step stays as the model.
4. Add the file to the table above.

```
flutter test test/field_sessions                         # phone
MONKEY_SCREEN=zebra flutter test test/field_sessions     # Zebra MC3300x
```
