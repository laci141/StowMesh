import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:stowmesh_scanner/widgets/scan_bar.dart' show PadAnswer;

import 'fake_server.dart';
import 'review_helpers.dart';
import 'zebra_screen.dart';

/// Picking on the reader by the specification (docs/decisions.md, section 6) — layer A (app).
/// Every test names the IDs of the behaviour it checks; the server side of the same IDs is tests/test_spec_pick.py.
void main() {
  setUpAll(loadRealFonts);

  const label = '000000000000000123';

  Future<void> answer(WidgetTester tester, String which) async {
    await tester.pump(PadAnswer.armAfter); // the person reads the question
    await tester.tap(find.byKey(Key('ask.$which')));
    await tester.pumpAndSettle();
  }

  /// Parcel …0123 opened and the brake pads (2) picked into it: the filters at B-05-01 are left.
  Future<void> firstRowPicked(WidgetTester tester, dynamic hub) async {
    await scan(tester, hub, label);
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    await key(tester, LogicalKeyboardKey.enter);
    expect(prompt(tester), 'Naskenuj miesto B-05-01');
  }

  Future<void> finishLaterAndBack(WidgetTester tester) async {
    await tester.tap(find.byKey(const Key('pick.finish_later')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('pick.order.3')));
    await tester.pumpAndSettle();
  }

  testWidgets('V-B1 V-L3 V-B2 finish later keeps the parcel open; back on the document its label is scanned again',
      (tester) async {
    final (server, hub, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
    await firstRowPicked(tester, hub);
    await tester.tap(find.byKey(const Key('pick.finish_later')));
    await tester.pumpAndSettle();
    expect(server.sent('close_parcel'), isEmpty, reason: 'interrupting closed the parcel');
    expect(server.parcels[label]!['status'], 'open');
    // V-L3: the list says the order is started and in which box it goes on
    expect(find.textContaining('rozrobená · balík …0123'), findsOneWidget);

    await tester.tap(find.byKey(const Key('pick.order.3')));
    await tester.pumpAndSettle();
    expect(prompt(tester), 'Pokračuj do balíka …0123 — naskenuj jeho štítok');
    await scan(tester, hub, 'B-05-01'); // the place first: not taken, the label is wanted
    expect(prompt(tester), 'Pokračuj do balíka …0123 — naskenuj jeho štítok');
    await scan(tester, hub, label);
    expect(prompt(tester), 'Naskenuj miesto B-05-01');
    expect(server.sent('open_parcel'), hasLength(1), reason: 'the same parcel goes on, no new one');
  });

  testWidgets('V-B1 finish later with a scanned, unconfirmed item asks: Potvrdiť picks it, Neukladať drops it on purpose',
      (tester) async {
    final (server, hub, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
    await scan(tester, hub, label);
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001'); // the count waits for Potvrdiť (pilot 18.12., Q1)
    await tester.tap(find.byKey(const Key('pick.finish_later')));
    await tester.pumpAndSettle();
    expect(find.text('Potvrdiť 2 ks pred prerušením?'), findsOneWidget);
    await answer(tester, 'no');
    expect(server.sent('pick'), isEmpty, reason: 'Neukladať wrote a pick');
    expect(find.textContaining('rozrobená · balík …0123'), findsOneWidget, reason: 'Neukladať did not leave');

    await tester.tap(find.byKey(const Key('pick.order.3')));
    await tester.pumpAndSettle();
    await scan(tester, hub, label);
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    await tester.tap(find.byKey(const Key('pick.finish_later')));
    await tester.pumpAndSettle();
    await answer(tester, 'yes');
    expect(server.sent('pick').single, containsPair('qty', '2'));
    expect(find.textContaining('rozrobená · balík …0123'), findsOneWidget, reason: 'Potvrdiť did not leave after the pick');
  });

  testWidgets('V-B1 system Back with an unconfirmed item asks the same; Back on the question stays', (tester) async {
    final (server, hub, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
    await scan(tester, hub, label);
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    await tester.binding.handlePopRoute();
    await tester.pumpAndSettle();
    expect(find.text('Potvrdiť 2 ks pred prerušením?'), findsOneWidget);
    await tester.binding.handlePopRoute();
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('pick.confirm')), findsOneWidget, reason: 'Back on the question left the order');
    expect(server.sent('pick'), isEmpty);
  });

  testWidgets('test #70 R2: Back on the last item, Potvrdiť finishes the order — it stays on "close the parcel"; '
      'leaving keeps it on the list until the parcel is closed', (tester) async {
    final (server, hub, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
    await firstRowPicked(tester, hub);
    await scan(tester, hub, 'B-05-01');
    await scan(tester, hub, '8580000000099'); // the last item, the count waits for Potvrdiť
    await tester.binding.handlePopRoute(); // the picker: Back, "Neukladať" slipped, the next tap hit Potvrdiť
    await tester.pumpAndSettle();
    await answer(tester, 'yes');
    expect(server.sent('pick'), hasLength(2));
    expect(find.byKey(const Key('pick.close_parcel')), findsOneWidget, reason: 'the order left with its parcel open');
    expect(find.text('Uzavri balík …0123'), findsOneWidget);

    // Back on the done order asks; Back on the question stays
    await tester.binding.handlePopRoute();
    await tester.pumpAndSettle();
    expect(find.text('Výdajka je hotová. Uzavrieť balík …0123?'), findsOneWidget);
    await tester.binding.handlePopRoute();
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('pick.close_parcel')), findsOneWidget);

    // "Later" leaves on purpose: the list keeps the order with its open parcel, the tap leads back to closing it
    await tester.binding.handlePopRoute();
    await tester.pumpAndSettle();
    await answer(tester, 'no');
    expect(server.sent('close_parcel'), isEmpty);
    expect(find.textContaining('hotová · uzavri balík …0123'), findsOneWidget);
    await tester.tap(find.byKey(const Key('pick.order.3')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('pick.close_parcel')));
    await tester.pumpAndSettle();
    expect(server.sent('close_parcel'), hasLength(1));
    expect(server.parcels[label]!['status'], 'closed');
    expect(find.byKey(const Key('pick.order.3')), findsNothing, reason: 'the closed parcel still listed the order');
  });

  testWidgets('V-B3 a new label with the parcel still open asks; No goes back to it, Yes closes it and opens the new',
      (tester) async {
    final (server, hub, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
    await firstRowPicked(tester, hub);
    await finishLaterAndBack(tester);
    await scan(tester, hub, '000000000000000456');
    expect(find.text('Balík …0123 je ešte otvorený. Uzavrieť ho a pokračovať do nového?'), findsOneWidget);
    await answer(tester, 'no');
    expect(server.sent('open_parcel'), hasLength(1));
    expect(prompt(tester), 'Pokračuj do balíka …0123 — naskenuj jeho štítok');

    await scan(tester, hub, '000000000000000456');
    await answer(tester, 'yes');
    expect(server.sent('open_parcel').last['close_open'], isTrue);
    expect(server.parcels[label]!['status'], 'closed');
    expect(server.parcels['000000000000000456']!['status'], 'open');
    expect(prompt(tester), 'Naskenuj miesto B-05-01');
  });

  testWidgets('V-B3 an open parcel the reader did not know: the server refuses, the reader then asks', (tester) async {
    final server = twoRows()..askAfterPick = null;
    server.parcels['000000000000000777'] = {
      'parcel_id': 90, 'sscc': '000000000000000777', 'outbound_order_id': 3, 'status': 'open', 'units': 1,
    };
    final (_, hub, _, _) = await openPick(tester, server);
    // the reader took the open parcel from the server when the document opened: it asks for its label
    expect(prompt(tester), 'Pokračuj do balíka …0777 — naskenuj jeho štítok');
    await scan(tester, hub, label);
    await answer(tester, 'yes');
    expect(server.parcels['000000000000000777']!['status'], 'closed');
    expect(prompt(tester), 'Naskenuj miesto A-01-02');
  });

  testWidgets('V-B4 "Close" in the middle asks whether the parcel is full and points to "Finish later"',
      (tester) async {
    final (server, hub, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
    await firstRowPicked(tester, hub);
    await tester.tap(find.byKey(const Key('pick.close_parcel_now')));
    await tester.pumpAndSettle();
    expect(find.text('Je balík …0123 plný?'), findsOneWidget);
    expect(find.textContaining('Ak chceš len prerušiť, daj Dokončiť neskôr'), findsOneWidget);
    await answer(tester, 'no');
    expect(server.sent('close_parcel'), isEmpty);
    expect(prompt(tester), 'Naskenuj miesto B-05-01');
  });

  testWidgets('V-B5 V-B6 a closed parcel of the document opens again; an empty one cancelled frees its label',
      (tester) async {
    final (server, hub, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
    await firstRowPicked(tester, hub);
    await tester.tap(find.byKey(const Key('pick.close_parcel_now')));
    await tester.pumpAndSettle();
    await answer(tester, 'yes');
    expect(server.parcels[label]!['status'], 'closed');
    expect(prompt(tester), 'Naskenuj štítok balíka');

    await scan(tester, hub, label); // V-B6
    expect(find.text('Balík …0123 je uzavretý. Otvoriť ho znova a pokračovať doň?'), findsOneWidget);
    await answer(tester, 'yes');
    expect(server.sent('reopen_parcel'), hasLength(1));
    expect(server.parcels[label]!['status'], 'open');
    expect(prompt(tester), 'Naskenuj miesto B-05-01');

    // V-B5: a new parcel closed empty is cancelled; its label can be used again
    await tester.tap(find.byKey(const Key('pick.close_parcel_now')));
    await tester.pumpAndSettle();
    await answer(tester, 'yes');
    await scan(tester, hub, '000000000000000456');
    await tester.tap(find.byKey(const Key('pick.close_parcel_now')));
    await tester.pumpAndSettle();
    await answer(tester, 'yes');
    expect(server.parcels['000000000000000456']!['status'], 'cancelled');
    await scan(tester, hub, '000000000000000456');
    expect(server.parcels['000000000000000456']!['status'], 'open');
    expect(prompt(tester), 'Naskenuj miesto B-05-01');
  });

  testWidgets('V-B7 exact words: a parcel of another order names the customer, a shipped one says shipped',
      (tester) async {
    final server = twoRows()..askAfterPick = null;
    server.parcels['000000000000000999'] = {
      'parcel_id': 91, 'sscc': '000000000000000999', 'outbound_order_id': 4, 'erp_doc_no': 'VY-002',
      'customer': 'Auto Novák', 'status': 'open',
    };
    server.parcels['000000000000000888'] = {
      'parcel_id': 92, 'sscc': '000000000000000888', 'outbound_order_id': 3, 'status': 'shipped',
    };
    final (_, hub, _, _) = await openPick(tester, server);
    await scan(tester, hub, '000000000000000999');
    expect(message(tester), 'Balík …0999 patrí výdajke Auto Novák');
    await scan(tester, hub, '000000000000000888');
    expect(message(tester), 'Balík …0888 je už odoslaný');
    expect(prompt(tester), 'Naskenuj štítok balíka');
  });

  testWidgets('V-M2 "−" goes down to 0 and the button turns to NOTHING HERE = not found, without a question',
      (tester) async {
    final (server, hub, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
    await scan(tester, hub, label);
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    for (var i = 0; i < 3; i++) {
      await tester.tap(find.byIcon(Icons.remove));
      await tester.pumpAndSettle();
    }
    expect(field(tester, 'pick.qty'), '0');
    expect(find.byKey(const Key('pick.confirm')), findsNothing);
    expect(find.text('NIČ TU NIE JE'), findsOneWidget);
    await tester.tap(find.byKey(const Key('pick.nothing_here')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('ask.yes')), findsNothing);
    expect(server.sent('pick_short'), [
      containsPair('reason', 'not_found'),
    ]);
    expect(server.sent('pick'), isEmpty);
    expect(prompt(tester), 'Naskenuj miesto B-05-01');
  });

  testWidgets('V-L4 a priority order says PRIORITA in words and with an icon, not only in colour', (tester) async {
    final server = twoRows()
      ..pickRows.add({
        'task_id': 9, 'order_id': 4, 'erp_doc_no': 'VY-002', 'item_id': 41, 'sku': 'FIL-200', 'priority': 90,
        'item_name': 'Olejový filter', 'uom': 'ks', 'location_id': 102, 'place_code': 'B-05-01',
        'location_code': 'B-05-01', 'qty_to_pick': '1.000', 'later_at': null,
      });
    await openTile(tester, server, 'menu.pick');
    expect(find.byKey(const Key('pick.urgent.4')), findsOneWidget);
    expect(find.descendant(of: find.byKey(const Key('pick.urgent.4')), matching: find.text('PRIORITA')), findsOneWidget);
    expect(find.descendant(of: find.byKey(const Key('pick.urgent.4')), matching: find.byIcon(Icons.priority_high)),
        findsOneWidget);
    expect(find.byKey(const Key('pick.urgent.3')), findsNothing);
  });

  testWidgets('V-O1 V-O2 V-O3 a tap on the order: lines done of all, what is missing where, parcels with content',
      (tester) async {
    final (_, hub, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
    await firstRowPicked(tester, hub);
    await tester.tap(find.byKey(const Key('work.doc')));
    await tester.pumpAndSettle();
    expect(find.text('Hotové: 1 z 2 riadkov'), findsOneWidget);
    expect(find.text('Ešte chýba'), findsOneWidget);
    final missing = find.byKey(const Key('ov.line.8'));
    expect(find.descendant(of: missing, matching: find.text('Olejový filter')), findsOneWidget);
    expect(find.descendant(of: missing, matching: find.text('B-05-01')), findsOneWidget);
    expect(find.descendant(of: missing, matching: find.text('1 ks')), findsOneWidget);
    expect(find.byKey(const Key('ov.line.7')), findsNothing, reason: 'a picked line is not missing');
    final parcel = find.byKey(const Key('ov.parcel.$label'));
    expect(find.descendant(of: parcel, matching: find.text('otvorený — sem kladieš')), findsOneWidget);
    expect(find.descendant(of: parcel, matching: find.text('Kusy: 2 · položky: 1')), findsOneWidget);

    await tester.tap(parcel); // V-O2
    await tester.pumpAndSettle();
    expect(find.text('Brzdové platničky'), findsOneWidget);
    expect(find.text('2 ks'), findsOneWidget);
    expect(find.byKey(const Key('ov.reopen')), findsNothing, reason: 'an open parcel is not opened again');
    await tester.binding.handlePopRoute(); // the hardware Back
    await tester.pumpAndSettle();
    await tester.binding.handlePopRoute(); // the hardware Back
    await tester.pumpAndSettle();
    expect(prompt(tester), 'Naskenuj miesto B-05-01', reason: 'the overview changes nothing');
  });

  testWidgets('V-O1 V-L4 on a Zebra with the largest font: the overview and the header fit', (tester) async {
    final (_, hub, _, _) = await openPick(tester, twoRows()..askAfterPick = null, zebra: true, fontScale: 1.3);
    await firstRowPicked(tester, hub);
    await tester.tap(find.byKey(const Key('work.doc')));
    await tester.pumpAndSettle();
    expect(tester.takeException(), isNull);
    expect(find.text('Hotové: 1 z 2 riadkov'), findsOneWidget);
    await tester.tap(find.byKey(const Key('ov.parcel.$label')));
    await tester.pumpAndSettle();
    expect(tester.takeException(), isNull);
  });

  testWidgets('V-O2 V-B6 a closed parcel opens again from the overview, with the same question as on its scan',
      (tester) async {
    final (server, hub, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
    await firstRowPicked(tester, hub);
    await tester.tap(find.byKey(const Key('pick.close_parcel_now')));
    await tester.pumpAndSettle();
    await answer(tester, 'yes');
    expect(server.parcels[label]!['status'], 'closed');

    await tester.tap(find.byKey(const Key('work.doc')));
    await tester.pumpAndSettle();
    expect(find.descendant(of: find.byKey(const Key('ov.parcel.$label')), matching: find.text('uzavretý')),
        findsOneWidget);
    await tester.tap(find.byKey(const Key('ov.parcel.$label')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('ov.reopen')));
    await tester.pumpAndSettle();
    expect(find.text('Balík …0123 je uzavretý. Otvoriť ho znova a pokračovať doň?'), findsOneWidget);
    await answer(tester, 'yes');
    expect(server.sent('reopen_parcel'), hasLength(1));
    expect(server.parcels[label]!['status'], 'open');
    expect(prompt(tester), 'Naskenuj miesto B-05-01');
  });

  testWidgets('V-M5 Zebra: "Not found" and "Later" are there also in the quantity step', (tester) async {
    final (_, hub, _, _) = await openPick(tester, twoRows()..askAfterPick = null, zebra: true);
    await scan(tester, hub, label);
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    expect(prompt(tester), contains('Skontroluj počet'));
    expect(find.byKey(const Key('pick.short')), findsOneWidget);
    expect(find.byKey(const Key('pick.later')), findsOneWidget);
    expect(find.byKey(const Key('pick.confirm')), findsOneWidget);
  });

  /// The brake pads come in packs of 2; [critical] = they also ask "pieces, not packs?" (V-P2).
  FakeServer packed({bool critical = false}) {
    final server = twoRows()..askAfterPick = null;
    server.pickRows[0] = {...server.pickRows[0], 'pack_qty': '2.000', 'critical': critical};
    return server;
  }

  Future<void> toQty(WidgetTester tester, dynamic hub) async {
    await scan(tester, hub, label);
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    expect(prompt(tester), contains('Skontroluj počet'));
  }

  testWidgets('V-P1 the count step shows what the pieces are in packs, and follows "−"', (tester) async {
    final (server, hub, _, _) = await openPick(tester, packed());
    await toQty(tester, hub);
    expect(find.text('2 ks = 1 × balenie po 2 ks'), findsOneWidget);
    await tester.tap(find.byIcon(Icons.remove));
    await tester.pumpAndSettle();
    expect(find.text('1 ks je menej ako 1 balenie (2 ks)'), findsOneWidget);
    await key(tester, LogicalKeyboardKey.enter);
    expect(find.byKey(const Key('ask.yes')), findsNothing, reason: 'not critical: no second question');
    expect(server.sent('pick'), [containsPair('qty', '1')]);
  });

  testWidgets('V-P1 an item without a pack size shows no conversion', (tester) async {
    final (_, hub, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
    await toQty(tester, hub);
    expect(find.byKey(const Key('pick.pack')), findsNothing);
  });

  testWidgets('V-P2 a critical item asks "pieces, not packs?"; Enter does not answer it, "Correct" sends nothing',
      (tester) async {
    final (server, hub, _, _) = await openPick(tester, packed(critical: true));
    await toQty(tester, hub);
    await key(tester, LogicalKeyboardKey.enter);
    expect(find.text('Vyskladnil si 2 ks po kusoch, NIE 2 balení?'), findsOneWidget);
    expect(find.text('Áno, 2 ks'), findsOneWidget);
    expect(tester.widget<Text>(find.byKey(const Key('ask.detail'))).data, '2 ks = 1 × balenie po 2 ks');
    await tester.pump(PadAnswer.armAfter);
    await key(tester, LogicalKeyboardKey.enter); // the same key that confirmed the count does not answer
    expect(find.text('Vyskladnil si 2 ks po kusoch, NIE 2 balení?'), findsOneWidget);
    expect(server.sent('pick'), isEmpty);
    await tester.tap(find.byKey(const Key('ask.no')));
    await tester.pumpAndSettle();
    expect(server.sent('pick'), isEmpty);
    expect(prompt(tester), contains('Skontroluj počet'), reason: '"Correct" goes back to the count');

    await tester.tap(find.byKey(const Key('pick.confirm')));
    await tester.pumpAndSettle();
    await answer(tester, 'yes');
    expect(server.sent('pick'), [containsPair('qty', '2')]);
    expect(prompt(tester), 'Naskenuj miesto B-05-01');
  });

  testWidgets('V-P1 V-P2 Zebra with the largest font: the conversion and the question fit', (tester) async {
    final (_, hub, _, _) = await openPick(tester, packed(critical: true), zebra: true, fontScale: 1.3);
    await toQty(tester, hub);
    expect(tester.takeException(), isNull);
    expect(find.byKey(const Key('pick.pack')), findsOneWidget);
    expect(find.byKey(const Key('pick.confirm')).hitTestable(), findsOneWidget);
    await key(tester, LogicalKeyboardKey.enter);
    expect(tester.takeException(), isNull);
    expect(find.byKey(const Key('ask.yes')).hitTestable(), findsOneWidget);
    expect(find.byKey(const Key('ask.no')).hitTestable(), findsOneWidget);
  });

  testWidgets('V-K6 a tap on the item name: photos to swipe, English name, code, EANs; Back changes nothing',
      (tester) async {
    final (server, hub, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
    await scan(tester, hub, label);
    final before = prompt(tester);
    await tester.tap(find.byKey(const Key('pick.item_name')).first);
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('item.photos')), findsOneWidget);
    expect(find.byKey(const Key('item.photo.1')), findsOneWidget);
    expect(find.text('1 / 2'), findsOneWidget);
    await tester.drag(find.byKey(const Key('item.photos')), const Offset(-500, 0));
    await tester.pumpAndSettle();
    expect(find.text('2 / 2'), findsOneWidget);
    expect(find.descendant(of: find.byKey(const Key('item.name.en')), matching: find.textContaining('Brake pads')),
        findsOneWidget);
    expect(find.text('BRZ-100'), findsOneWidget);
    expect(find.byKey(const Key('item.ean.8580000000001')), findsOneWidget);
    expect(find.byKey(const Key('item.ean.4006633000017')), findsOneWidget);
    // P3.3: the other codes with their kind
    await tester.scrollUntilVisible(find.byKey(const Key('item.code.tecdoc.TD4711')), 100,
        scrollable: find.byWidgetPredicate((w) => w is Scrollable && w.axisDirection == AxisDirection.down).last);
    expect(find.text('Ďalšie kódy'), findsOneWidget);
    expect(find.byKey(const Key('item.code.oe.1K0698151')), findsOneWidget);
    await tester.binding.handlePopRoute(); // the hardware Back
    await tester.pumpAndSettle();
    expect(prompt(tester), before, reason: 'looking at the item changes nothing');
    expect(server.sent('pick_confirm'), isEmpty);
  });

  testWidgets('V-K6 an item without photos and without an English name says so, no empty frame', (tester) async {
    final (_, hub, _, _) = await openPick(tester, twoRows()..askAfterPick = null, zebra: true, fontScale: 1.3);
    await firstRowPicked(tester, hub); // the oil filter is next
    expect(prompt(tester), 'Naskenuj miesto B-05-01');
    await tester.tap(find.byKey(const Key('pick.item_name')).first);
    await tester.pumpAndSettle();
    expect(tester.takeException(), isNull);
    expect(find.byKey(const Key('item.no_photo')), findsOneWidget);
    expect(find.byKey(const Key('item.photos')), findsNothing);
    expect(find.byKey(const Key('item.name.en')), findsNothing);
    expect(find.text('FIL-200'), findsOneWidget);
  });

  const note = 'Zákazník: zvolen denná.\nVolať pred príchodom, brána sa otvára iba ráno.';

  testWidgets('P1.2 the order note shows when the order opens; a scan does not go past it; it is in the overview',
      (tester) async {
    final server = twoRows()..askAfterPick = null;
    server.orderNotes[3] = note;
    final (_, hub, _, _) = await openPick(tester, server);
    expect(find.text('Poznámka k výdajke'), findsOneWidget);
    expect(find.byKey(const Key('pick.note')), findsOneWidget);
    expect(tester.widget<Text>(find.byKey(const Key('pick.note'))).data, note);
    await scan(tester, hub, label); // the panel is on top: the label waits
    expect(server.sent('open_parcel'), isEmpty);
    await tester.tap(find.byKey(const Key('pick.note_ok')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('pick.note')), findsNothing);
    await firstRowPicked(tester, hub);
    expect(find.byKey(const Key('pick.note')), findsNothing, reason: 'shown once, not after every step');

    await tester.tap(find.byKey(const Key('work.doc')));
    await tester.pumpAndSettle();
    expect(tester.widget<Text>(find.byKey(const Key('ov.note'))).data, note);
  });

  testWidgets('P1.2 Enter takes the note panel, then the label goes on', (tester) async {
    final server = twoRows()..askAfterPick = null;
    server.orderNotes[3] = note;
    final (_, hub, _, _) = await openPick(tester, server);
    await key(tester, LogicalKeyboardKey.enter);
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('pick.note')), findsNothing);
    await scan(tester, hub, label);
    expect(prompt(tester), 'Naskenuj miesto A-01-02');
  });

  testWidgets('P1.2 an order without a note opens straight to the label', (tester) async {
    await openPick(tester, twoRows()..askAfterPick = null);
    expect(find.byKey(const Key('pick.note')), findsNothing);
  });

  testWidgets('P1.4 the line note is under the item of its line only', (tester) async {
    final server = twoRows()..askAfterPick = null;
    server.pickRows[1]['line_note'] = 'iba originál balenie';
    final (_, hub, _, _) = await openPick(tester, server);
    await scan(tester, hub, label);
    expect(find.byKey(const Key('pick.line_note')), findsNothing, reason: 'the brake pads have no note');
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    await key(tester, LogicalKeyboardKey.enter);
    expect(prompt(tester), 'Naskenuj miesto B-05-01');
    expect(find.text('iba originál balenie'), findsOneWidget);
    await scan(tester, hub, 'B-05-01');
    expect(find.text('iba originál balenie'), findsOneWidget, reason: 'also when the item is to be scanned');
  });

  testWidgets('P1.2 P1.4 Zebra with the largest font: a long note scrolls and its button stays on screen',
      (tester) async {
    final server = twoRows()..askAfterPick = null;
    server.orderNotes[3] = List.filled(60, note).join(' ');
    server.pickRows[0]['line_note'] = 'Zabaliť zvlášť do bubliny, zákazník reklamoval poškodenie pri minulej dodávke';
    final (_, hub, _, _) = await openPick(tester, server, zebra: true, fontScale: 1.3);
    expect(tester.takeException(), isNull);
    final ok = tester.getRect(find.byKey(const Key('pick.note_ok')));
    expect(ok.bottom, lessThanOrEqualTo(tester.view.physicalSize.height / tester.view.devicePixelRatio));
    await tester.tap(find.byKey(const Key('pick.note_ok')));
    await tester.pumpAndSettle();
    await scan(tester, hub, label);
    expect(find.byKey(const Key('pick.line_note')), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  /// The warehouse keeps a list of reasons of a shortage (P4.2); the panel offers them after a confirmed one.
  FakeServer withReasons() => twoRows()
    ..askAfterPick = null
    ..shortReasons = [
      {'code': 'DAMAGED', 'name': 'Poškodené'},
      {'code': 'WRONG', 'name': 'Zlý tovar na mieste'},
    ];

  Future<void> notFound(WidgetTester tester) async {
    await tester.tap(find.byKey(const Key('pick.short')));
    await tester.pumpAndSettle();
    await answer(tester, 'yes');
  }

  testWidgets('P4.2 "Not found", then a reason from the list: it goes with the shortage; the list is read once',
      (tester) async {
    final (server, hub, _, _) = await openPick(tester, withReasons(), zebra: true);
    await toQty(tester, hub);
    await notFound(tester);
    expect(find.text('Prečo chýba? (nepovinné)'), findsOneWidget);
    expect(find.text('Poškodené'), findsOneWidget);
    await tester.tap(find.byKey(const Key('pick.short_reason.DAMAGED')));
    await tester.pumpAndSettle();
    expect(server.sent('pick_short'), [
      allOf(containsPair('reason', 'not_found'), containsPair('short_reason', 'DAMAGED')),
    ]);
    expect(prompt(tester), 'Naskenuj miesto B-05-01');

    await scan(tester, hub, 'B-05-01');
    await scan(tester, hub, '8580000000099');
    await notFound(tester);
    await key(tester, LogicalKeyboardKey.enter); // Enter = without a reason
    expect(server.sent('pick_short').last.containsKey('short_reason'), isFalse);
    expect(server.shortReasonReads, 1);
  });

  testWidgets('P4.2 Back in the reason panel sends nothing; "0" (nothing here) asks the reason too', (tester) async {
    final (server, hub, _, _) = await openPick(tester, withReasons(), zebra: true);
    await toQty(tester, hub);
    await notFound(tester);
    await key(tester, LogicalKeyboardKey.escape);
    expect(server.sent('pick_short'), isEmpty);
    expect(prompt(tester), contains('Skontroluj počet'), reason: 'back in the count step, nothing written');
    for (var i = 0; i < 3; i++) {
      await tester.tap(find.byIcon(Icons.remove));
      await tester.pumpAndSettle();
    }
    await tester.tap(find.byKey(const Key('pick.nothing_here')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('pick.short_reason.WRONG')));
    await tester.pumpAndSettle();
    expect(server.sent('pick_short'), [containsPair('short_reason', 'WRONG')]);
  });

  testWidgets('P4.2 an empty list asks nothing: the shortage goes as before',
      (tester) async {
    final (server, hub, _, _) = await openPick(tester, twoRows()..askAfterPick = null, zebra: true);
    await toQty(tester, hub);
    await notFound(tester);
    expect(find.byKey(const Key('pick.short_reason.none')), findsNothing);
    expect(server.sent('pick_short'), [isNot(contains('short_reason'))]);
  });

  testWidgets('P4.2 Zebra with the largest font and a long list: the panel scrolls, "Without a reason" is on screen',
      (tester) async {
    final server = withReasons()
      ..shortReasons = [for (var i = 1; i <= 9; i++) {'code': 'R$i', 'name': 'Dôvod číslo $i s dlhším názvom'}];
    final (_, hub, _, _) = await openPick(tester, server, zebra: true, fontScale: 1.3);
    await toQty(tester, hub);
    await notFound(tester);
    expect(tester.takeException(), isNull);
    final none = tester.getRect(find.byKey(const Key('pick.short_reason.none')));
    expect(none.bottom, lessThanOrEqualTo(tester.view.physicalSize.height / tester.view.devicePixelRatio));
    await tester.scrollUntilVisible(find.byKey(const Key('pick.short_reason.R9')), 200,
        scrollable: find.descendant(of: find.byType(BottomSheet), matching: find.byType(Scrollable)).first);
    await tester.tap(find.byKey(const Key('pick.short_reason.R9')));
    await tester.pumpAndSettle();
    expect(tester.takeException(), isNull);
  });

  Map<String, Object?> orderRow(int id,
          {String? area, bool split = false, bool help = false, List<String> pickers = const [], String first = 'A-01-02'}) =>
      {
        'order_id': id, 'erp_doc_no': 'VY-00$id', 'first_place': first, 'places': 1, 'later': 0, 'mine': false,
        'units': [{'uom': 'ks', 'qty': '1'}], 'split': split, 'pick_area': area, 'help': help, 'pickers': pickers,
      };

  FakeServer partsAndHelp() => twoRows()
    ..orderRows = [
      orderRow(3, split: true),
      orderRow(3, split: true, area: 'B', first: 'B-05-01'),
      orderRow(4, help: true, pickers: ['Fero']),
    ];

  Finder on(String card, String text) =>
      find.descendant(of: find.byKey(Key('pick.order.$card')), matching: find.textContaining(text));

  testWidgets('V-D2 V-D3 each part of an order is a card with its area; its places and its parcel go with the area',
      (tester) async {
    final (server, hub) = await openTile(tester, partsAndHelp(), 'menu.pick');
    expect(on('3.', 'Hlavný celok'), findsOneWidget);
    expect(on('3.B', 'Celok B'), findsOneWidget);
    await tester.tap(find.byKey(const Key('pick.order.3.B')));
    await tester.pumpAndSettle();
    expect(server.lastPickQuery, containsPair('pick_area', 'B'));
    await scan(tester, hub, label);
    expect(server.sent('open_parcel'), [containsPair('pick_area', 'B')]);
  });

  testWidgets('V-D3 a label of another part of the same order is refused on the scan, also my own part in another area',
      (tester) async {
    final server = partsAndHelp();
    Map<String, Object?> parcel(String sscc, String? area, int picker) => {
          'parcel_id': 70, 'sscc': sscc, 'outbound_order_id': 3, 'erp_doc_no': 'VY-003', 'status': 'open',
          'order_part_id': 8, 'pick_area': area, 'part_picker_id': picker,
        };
    server.parcels['000000000000000701'] = parcel('000000000000000701', null, 5); // mine, main area
    server.parcels['000000000000000702'] = parcel('000000000000000702', 'B', 6); // Fero's, area B
    final (_, hub) = await openTile(tester, server, 'menu.pick');
    await tester.tap(find.byKey(const Key('pick.order.3.B')));
    await tester.pumpAndSettle();
    for (final code in ['000000000000000701', '000000000000000702']) {
      await scan(tester, hub, code);
      expect(message(tester), 'Tento balík patrí inej časti výdajky — použi štítok svojej časti');
    }
    expect(server.sent('open_parcel'), isEmpty);
    expect(server.sent('reopen_parcel'), isEmpty);
  });

  testWidgets('V-D5 another picker\'s big order says "help" and who picks it; the helper works in the main area',
      (tester) async {
    final (server, hub) = await openTile(tester, partsAndHelp(), 'menu.pick');
    expect(on('4', 'Pomôcť — robí ju Fero'), findsOneWidget);
    expect(on('3.', 'Pomôcť'), findsNothing);
    await tester.tap(find.byKey(const Key('pick.order.4')));
    await tester.pumpAndSettle();
    expect(server.lastPickQuery, containsPair('pick_area', ''));
    await scan(tester, hub, label);
    expect(server.sent('open_parcel'), [containsPair('pick_area', '')]);
  });

  testWidgets('V-D4 my part is picked, the order is not: what is left in the other parts and who picks it',
      (tester) async {
    final server = twoRows()
      ..askAfterPick = null
      ..partsLeft = [
        {'pick_area': null, 'pickers': ['Jano'], 'places_left': 2},
        {'pick_area': 'C', 'pickers': <String>[], 'places_left': 1},
      ];
    server.pickRows.removeLast();
    final (_, hub, _, _) = await openPick(tester, server);
    await scan(tester, hub, label);
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    await key(tester, LogicalKeyboardKey.enter);
    expect(find.text('Tvoja časť výdajky VY-001 je vychystaná'), findsOneWidget);
    expect(find.text('Hlavný celok — Jano · miest: 2'), findsOneWidget);
    expect(find.text('Celok C — zatiaľ nikto · miest: 1'), findsOneWidget);
  });
}
