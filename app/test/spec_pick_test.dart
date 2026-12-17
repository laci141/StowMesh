import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:stowmesh_scanner/widgets/scan_bar.dart' show PadAnswer;

import 'review_helpers.dart';
import 'zebra_screen.dart';

/// Picking on the reader by the specification (Stowmesh-private design/17, chapter 2) — layer A (app).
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
}
