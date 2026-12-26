import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/widgets/scan_bar.dart';
import 'package:stowmesh_scanner/screens/returns.dart';

import 'fake_server.dart';
import 'review_helpers.dart' show typeOnKeypad;
import 'zebra_screen.dart' show useZebraScreen;

Future<(FakeServer, ScanHub)> openReturns(WidgetTester tester) async {
  forgetReturnPlaces();
  final server = FakeServer()
    ..userCommands = ['receive_return', 'create_return', 'cancel_return', 'close_receipt', 'correct_receipt'];
  final session = newSession(server);
  final scanner = ScanHub();
  scanner.startKeyboard();
  addTearDown(scanner.dispose);
  await session.start();
  await session.connect('http://10.0.0.5:8080', deviceToken);
  await session.login('jano', '1234');
  await tester.pumpWidget(StowmeshApp(session: session, scanner: scanner));
  await tester.pumpAndSettle();
  await tap(tester, 'menu.returns');
  return (server, scanner);
}

Future<void> scan(WidgetTester tester, ScanHub hub, String code) async {
  hub.add(Scan(code, ScanSource.device));
  await tester.pumpAndSettle();
}

Future<void> tap(WidgetTester tester, String key) async {
  await tester.ensureVisible(find.byKey(Key(key)));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(Key(key)));
  await tester.pumpAndSettle();
}

String prompt(WidgetTester tester) => tester.widget<ScanBar>(find.byType(ScanBar)).prompt;

String message(WidgetTester tester) => tester.widget<Text>(find.byKey(const Key('work.message'))).data!;

Future<void> details(WidgetTester tester, String qty, String condition, String reason) async {
  await typeOnKeypad(tester, qty); // the keypad of the reader, no tap into the field
  await tap(tester, 'ret.cond.$condition');
  await tap(tester, 'ret.reason.$reason');
  await tap(tester, 'ret.confirm');
}

void main() {
  testWidgets('#2 A11: the expiry date of a returned GS1 package is read from its code', (tester) async {
    final (server, hub) = await openReturns(tester);
    await tap(tester, 'ret.new');
    await tester.enterText(find.byKey(const Key('ret.orig')), 'FA-2026-15');
    await tap(tester, 'ret.create');
    await scan(tester, hub, ']C1010858000000000110LOT9\x1d17311130');   // tests/scan_matrix.json
    expect(find.text('Spotrebujte do 2031-11-30'), findsOneWidget);
    await details(tester, '1', 'sellable', 'WRONG_PART');
    await scan(tester, hub, 'RAMPA');
    final r = server.sent('receive_return').single;
    expect((r['item_id'], r['best_before']), (40, '2031-11-30'));
  });

  testWidgets('new return without a document: reason and condition, damaged goods only to quarantine', (tester) async {
    final (server, hub) = await openReturns(tester);
    expect(server.lastInboundQuery['kind'], 'customer_return');
    expect(find.text('DV-5'), findsOneWidget);

    await tap(tester, 'ret.new');
    await tester.enterText(find.byKey(const Key('ret.orig')), 'FA-2026-15');
    await tap(tester, 'ret.create');
    expect(server.sent('create_return').single['orig_doc_no'], 'FA-2026-15');
    expect(find.text('VR70'), findsOneWidget);
    expect(prompt(tester), 'Naskenuj vrátený artikel');
    expect(find.byKey(const Key('ret.close')), findsNothing);              // nothing received: cancel, not close
    expect(find.byKey(const Key('ret.cancel')), findsOneWidget);

    await scan(tester, hub, '8580000000001');
    expect(find.byKey(const Key('ret.sku')), findsOneWidget);
    await typeOnKeypad(tester, '2'); // the keypad of the reader, no tap into the field
    await tap(tester, 'ret.confirm');
    expect(message(tester), 'Vyber stav tovaru');                         // the condition is required, no default
    await tap(tester, 'ret.cond.sellable');
    await tap(tester, 'ret.confirm');
    expect(message(tester), 'Vyber dôvod vrátenia');                      // the reason is required
    await tap(tester, 'ret.reason.WRONG_PART');
    await tap(tester, 'ret.confirm');
    expect(prompt(tester), 'Naskenuj miesto pre predajný tovar');
    await scan(tester, hub, 'RAMPA');
    final first = server.sent('receive_return').single;
    expect((first['order_id'], first['item_id'], first['qty'], first['location_id'], first['reason'], first['condition']),
        (70, 40, '2', 103, 'WRONG_PART', 'sellable'));
    expect(message(tester), 'Prijaté 2 ks BRZ-100 — Predajný, Nesprávny diel, na RAMPA');
    expect(find.byKey(const Key('ret.cancel')), findsNothing);

    await scan(tester, hub, '8580000000099');
    await details(tester, '1', 'damaged', 'TRANSPORT');
    expect(prompt(tester), 'Naskenuj miesto karantény');
    await scan(tester, hub, 'RAMPA');
    expect(message(tester), 'Poškodený tovar patrí iba do karantény — RAMPA nie je karanténa');
    expect(server.sent('receive_return'), hasLength(1));
    await scan(tester, hub, 'KARANTENA');
    expect(server.sent('receive_return').last, containsPair('location_id', 106));
    expect(find.text('Poškodený · Poškodené pri preprave'), findsOneWidget);

    await scan(tester, hub, '8580000000001');                              // next item: nothing carried over
    await typeOnKeypad(tester, '1'); // the keypad of the reader, no tap into the field
    await tap(tester, 'ret.confirm');
    expect(message(tester), 'Vyber stav tovaru');
    await tap(tester, 'ret.cond.sellable');
    await tap(tester, 'ret.confirm');
    expect(message(tester), 'Vyber dôvod vrátenia');
    expect(server.sent('receive_return'), hasLength(2));

    expect(first.containsKey('best_before'), isFalse);
    await scan(tester, hub, '8580000000001');                              // places are remembered
    await tap(tester, 'ret.best_before');                                  // expiry date from the package
    await tester.tap(find.text('15').last);
    await tester.tap(find.text('OK'));
    await tester.pumpAndSettle();
    final now = DateTime.now();
    final bb = '${now.year}-${now.month.toString().padLeft(2, '0')}-15';
    await details(tester, '1', 'sellable', 'WRONG_PART');
    expect(server.sent('receive_return').last, containsPair('location_id', 103));
    expect(server.sent('receive_return').last, containsPair('best_before', bb));
    expect(server.sent('receive_return'), hasLength(3));

    await tap(tester, 'ret.close');
    expect(server.sent('close_receipt').single['order_id'], 70);
    expect(message(tester), 'Vratka VR70 je uzavretá');
  });

  testWidgets('new return opened by mistake is cancelled and leaves the list', (tester) async {
    final (server, _) = await openReturns(tester);
    await tap(tester, 'ret.new');
    await tap(tester, 'ret.create');
    await tap(tester, 'ret.cancel');
    await tap(tester, 'ask.yes');
    expect(server.sent('cancel_return').single['order_id'], 70);
    expect(message(tester), 'Vratka VR70 je zrušená');
    expect(find.text('VR70'), findsNothing);
    expect(find.text('DV-5'), findsOneWidget);
  });

  // 26.12.2026, as putaway monkey seed 777884
  testWidgets('goods left without an answer and sent again from "Not through" are in the total of the return', (tester) async {
    for (final lost in [false, true]) {
      final (server, hub) = await openReturns(tester);
      final session = tester.widget<StowmeshApp>(find.byType(StowmeshApp)).session;
      await tap(tester, 'ret.order.5');
      await scan(tester, hub, '8580000000001');
      await details(tester, '2', 'sellable', 'WRONG_PART');
      server.loseNextRequest = true;
      await scan(tester, hub, 'RAMPA');
      expect(find.byKey(const Key('work.retry')), findsOneWidget);
      while (find.byKey(const Key('menu.returns')).evaluate().isEmpty) {
        await tester.binding.handlePopRoute();
        await tester.pumpAndSettle();
      }
      expect(await session.setUnsentAside(), isTrue);           // its notice closed
      await tester.pumpAndSettle();
      await tap(tester, 'menu.returns');
      await tap(tester, 'ret.order.5');
      expect(find.text('0 / 2 ks'), findsOneWidget);
      await tap(tester, 'queue.badge');
      if (lost) server.loseNextGet = '/v1/inbound-orders/5';
      await tap(tester, 'queue.again');
      await tester.binding.handlePopRoute();
      await tester.pumpAndSettle();
      expect(server.sent('receive_return'), hasLength(1));
      expect(server.loseNextGet, isNull);                       // a reading that got no answer is followed by the next one
      expect(find.byKey(const Key('work.error')), findsNothing);
      expect(find.text('2 / 2 ks'), findsOneWidget);            // not to be received a second time
      expect(find.byKey(const Key('work.retry')), findsNothing);
      await tester.pumpWidget(const SizedBox());
    }
  });

  // returns simulator, 26.12.2026: the goods looked as if nothing was received and were received a second time
  testWidgets('received or taken back goods are told and counted though the reading after them is lost', (tester) async {
    final (server, hub) = await openReturns(tester);
    await tap(tester, 'ret.order.5');
    await scan(tester, hub, '8580000000001');
    await details(tester, '2', 'sellable', 'WRONG_PART');
    server.loseNextGet = '/v1/inbound-orders/5';
    await scan(tester, hub, 'RAMPA');
    expect(message(tester), startsWith('Prijaté 2 ks BRZ-100'));
    expect(find.text('2 / 2 ks'), findsOneWidget);
    await scan(tester, hub, '8580000000099');                              // a line the return did not have
    server.loseNextGet = '/v1/inbound-orders/5';
    await details(tester, '1', 'sellable', 'WRONG_PART');
    expect(message(tester), startsWith('Prijaté 1 ks FIL-200'));
    expect(server.loseNextGet, isNull);
    await tap(tester, 'ret.close');                                        // the difference names it all the same
    expect(tester.widget<Text>(find.byKey(const Key('ask.detail'))).data, contains('FIL-200'));
    await tap(tester, 'ask.no');
    await tap(tester, 'ret.undo');
    server.loseNextGet = '/v1/inbound-orders/5';
    await tap(tester, 'ask.yes');
    expect(message(tester), 'Posledný sken je vrátený');
    expect(num.parse('${server.returnLines[5]!.last['qty_received']}'), 0);
    final taken = server.sent('receive_return').last;
    expect(taken['item_id'], isNotNull);
    expect(server.sent('correct_receipt').single['step_item_id'], taken['item_id']);   // review v22 A5
    expect(find.text('1'), findsNothing);
  });

  testWidgets('the form of the next item is in sight on the small reader', (tester) async {
    useZebraScreen(tester, fontScale: 1.15);
    final (_, hub) = await openReturns(tester);
    await tap(tester, 'ret.order.5');
    for (final code in ['8580000000001', '8580000000099']) {
      await scan(tester, hub, code);
      expect(find.byKey(const Key('ret.sku')).hitTestable(), findsOneWidget, reason: code);
      await details(tester, '1', 'sellable', 'WRONG_PART');              // the reason is under the fold
      if (code == '8580000000001') await scan(tester, hub, 'RAMPA');
    }
  });

  testWidgets('a return closed meanwhile goes back to the list, which says so', (tester) async {
    final (server, hub) = await openReturns(tester);
    await tap(tester, 'ret.order.5');
    await scan(tester, hub, '8580000000001');
    await details(tester, '2', 'sellable', 'WRONG_PART');
    server.closedReturns.add({...server.returnOrders.removeAt(0), 'status': 'closed'}); // a colleague
    await scan(tester, hub, 'RAMPA');
    expect(find.byType(ReturnOrderScreen), findsNothing);
    expect(message(tester), 'Vratka DV-5 je už uzavretá — ďalší tovar na ňu neprijmeš');
    expect(find.text('DV-5'), findsNothing);
  });

  testWidgets('the list of returns that did not come has "Retry"', (tester) async {
    final (server, _) = await openReturns(tester);
    await tester.binding.handlePopRoute();
    await tester.pumpAndSettle();
    server.loseNextGet = '/v1/inbound-orders';
    await tap(tester, 'menu.returns');
    expect(find.text('DV-5'), findsNothing);
    await tap(tester, 'work.retry');
    expect(find.text('DV-5'), findsOneWidget);
    expect(find.byKey(const Key('work.error')), findsNothing);
  });

  testWidgets('announced return: the scanned item fills the line from the ERP', (tester) async {
    final (server, hub) = await openReturns(tester);
    await tap(tester, 'ret.order.5');
    await scan(tester, hub, 'BRZ-100');
    await details(tester, '2', 'sellable', 'WRONG_PART');
    await scan(tester, hub, 'RAMPA');
    expect(server.sent('receive_return').single['order_id'], 5);
    expect(find.text('2 / 2 ks'), findsOneWidget);
    expect(find.byKey(const Key('ret.places')), findsOneWidget);
  });
}
