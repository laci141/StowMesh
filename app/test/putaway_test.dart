import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/widgets/scan_bar.dart';

import 'fake_server.dart';
import 'review_helpers.dart' show typeOnKeypad;

/// Logged-in app on the put away screen.
Future<(FakeServer, ScanHub)> openPutaway(WidgetTester tester, {int? moveLimit, List<String> tagPatterns = const []}) async {
  final server = FakeServer()
    ..moveLimit = moveLimit
    ..tagPatterns = tagPatterns;
  final session = newSession(server);
  final scanner = ScanHub();
  scanner.startKeyboard();
  addTearDown(scanner.dispose);
  await session.start();
  await session.connect('http://10.0.0.5:8080', deviceToken);
  await session.login('jano', '1234');
  await tester.pumpWidget(StowmeshApp(session: session, scanner: scanner));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(const Key('menu.putaway')));
  await tester.pumpAndSettle();
  return (server, scanner);
}

Future<void> scan(WidgetTester tester, ScanHub hub, String code, [ScanSource source = ScanSource.device]) async {
  hub.add(Scan(code, source));
  await tester.pumpAndSettle();
}

String prompt(WidgetTester tester) => tester.widget<ScanBar>(find.byType(ScanBar)).prompt;

String message(WidgetTester tester) => tester.widget<Text>(find.byKey(const Key('work.message'))).data!;

void main() {
  testWidgets('ramp: item, suggested place, new tag after the place, quantity', (tester) async {
    final (server, hub) = await openPutaway(tester);
    expect(prompt(tester), 'Naskenuj artikel z rampy alebo miesto, odkiaľ presúvaš');
    expect(find.byKey(const Key('put.row.201')), findsOneWidget);
    expect(find.byKey(const Key('put.row.202')), findsOneWidget);
    expect(find.byKey(const Key('put.row.203')), findsNothing);             // not on the ramp

    await scan(tester, hub, '8580000000001');
    expect(find.byKey(const Key('put.sku')), findsOneWidget);
    expect(find.text('Choď na A-01-02'), findsOneWidget);                  // where the item already lies
    expect(find.text('Leží aj na: B-05-01 (3 ks)'), findsOneWidget);
    expect(prompt(tester), 'Naskenuj, kam to ide');

    await scan(tester, hub, 'TG0000000091');
    expect(message(tester), 'Nová nálepka TG0000000091: najprv naskenuj miesto, potom nálepku');
    await scan(tester, hub, 'a-01-02');
    expect(tester.widget<TextField>(find.byKey(const Key('put.qty'))).controller!.text, '10');
    await typeOnKeypad(tester, '4'); // the keypad of the reader, no tap into the field
    await scan(tester, hub, 'TG0000000091');
    expect(find.text('Do novej nálepky TG0000000091'), findsOneWidget);
    expect(find.byKey(const Key('put.whole_tag')), findsNothing);          // item was not picked up by its tag

    await tester.tap(find.byKey(const Key('put.confirm')));
    await tester.pumpAndSettle();
    final step = server.sent('putaway').single;
    expect(step, containsPair('stock_id', 201));
    expect(step, containsPair('qty', '4'));
    expect(step, containsPair('to_location_id', 101));
    expect(step, containsPair('tag_code', 'TG0000000091'));
    expect(step, containsPair('entry_method', 'scan'));
    expect(step['step_id'], isNotNull);
    expect(message(tester), 'Presunuté 4 ks na TG0000000091');
    expect(prompt(tester), 'Naskenuj artikel z rampy alebo miesto, odkiaľ presúvaš');
    expect(find.text('6 ks'), findsOneWidget);                              // what is left on the ramp
  });

  testWidgets('#2 A28 (C20): Back after the source and the target asks "discard?" — No stays, Yes leaves, nothing written',
      (tester) async {
    final (server, hub) = await openPutaway(tester);
    await tester.binding.handlePopRoute();                                  // nothing scanned: Back just leaves
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('put.sku')), findsNothing);
    expect(find.byKey(const Key('ask.yes')), findsNothing);
    await tester.tap(find.byKey(const Key('menu.putaway')));
    await tester.pumpAndSettle();

    await scan(tester, hub, '8580000000001');
    await scan(tester, hub, 'A-01-02');
    await typeOnKeypad(tester, '4');
    await tester.binding.handlePopRoute();
    await tester.pumpAndSettle();
    expect(find.text('Zahodiť rozpracovaný presun BRZ-100?'), findsOneWidget);
    await tester.pump(PadAnswer.armAfter);
    await tester.tap(find.byKey(const Key('ask.no')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('put.sku')), findsOneWidget);               // still there, with the count
    expect(tester.widget<TextField>(find.byKey(const Key('put.qty'))).controller!.text, '4');

    await tester.binding.handlePopRoute();
    await tester.pumpAndSettle();
    await tester.pump(PadAnswer.armAfter);
    await tester.tap(find.byKey(const Key('ask.yes')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('put.sku')), findsNothing);
    expect(find.byKey(const Key('menu.putaway')), findsOneWidget);          // back on the home screen
    expect(server.sent('putaway'), isEmpty);
  });

  testWidgets('#2 A28: Hromadný presun asks before it drops a ramp row waiting for its count', (tester) async {
    final (server, hub) = await openPutaway(tester);
    await tester.tap(find.byKey(const Key('put.batch')));
    await tester.pumpAndSettle();
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    expect(find.byKey(const Key('ts.row')), findsOneWidget);
    await tester.binding.handlePopRoute();
    await tester.pumpAndSettle();
    expect(find.text('Zahodiť rozpracovaný presun BRZ-100?'), findsOneWidget);
    await tester.pump(PadAnswer.armAfter);
    await tester.tap(find.byKey(const Key('ask.no')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('ts.row')), findsOneWidget);
    expect(server.sent('putaway'), isEmpty);
  });

  testWidgets('review v19 V5: the list holds nothing, taking a row holds its place and shows the held one',
      (tester) async {
    final (server, hub) = await openPutaway(tester);
    expect(server.holds, isEmpty);                                         // opening the list wrote nothing
    server.holdAnswer = {'location_id': 102, 'location_code': 'B-05-01', 'rule': 'empty_near', 'others': []};
    await scan(tester, hub, '8580000000001');
    expect(server.holds, [201]);
    expect(find.text('Choď na B-05-01'), findsOneWidget);                  // the place secured now, not the list's
    await tester.tap(find.byKey(const Key('put.cancel')));
    await tester.pumpAndSettle();
    server.holdAnswer = null;
    await tester.tap(find.byKey(const Key('put.row.202')));                // a tap takes the row too
    await tester.pumpAndSettle();
    expect(server.holds, [201, 202]);
  });

  testWidgets('a label printed outside Stowmesh (the old workshop code) is a new tag only after a yes (21.12., A3)',
      (tester) async {
    const kod = r'[0-9A-V][1-9A-C](0[1-9]|[12][0-9]|3[01])[0-9A-Q][0-9A-V]{3}';
    final (server, hub) = await openPutaway(tester, tagPatterns: [kod]);
    await scan(tester, hub, '8580000000001');
    await scan(tester, hub, '6C21K8A3');
    expect(message(tester), 'Nová nálepka 6C21K8A3: najprv naskenuj miesto, potom nálepku');
    await scan(tester, hub, 'a-01-02');
    await scan(tester, hub, '6c21k8a3');
    expect(find.text('Je 6C21K8A3 nová nálepka, ktorú teraz lepíš?'), findsOneWidget);
    await tester.tap(find.byKey(const Key('ask.no')));                  // a maker's code, not a label
    await tester.pumpAndSettle();
    expect(find.text('Do novej nálepky 6C21K8A3'), findsNothing);

    await scan(tester, hub, '6C21K8A3');
    await tester.pump(const Duration(seconds: 1));                      // a careful question: too early is not taken
    await tester.tap(find.byKey(const Key('ask.yes')));
    await tester.pumpAndSettle();
    expect(find.text('Do novej nálepky 6C21K8A3'), findsOneWidget);
    await tester.tap(find.byKey(const Key('put.confirm')));
    await tester.pumpAndSettle();
    expect(server.sent('putaway').single, allOf(containsPair('tag_code', '6C21K8A3'), containsPair('adopt', true)));
  });

  testWidgets('without the setting the old code is no tag — an unknown place', (tester) async {
    final (_, hub) = await openPutaway(tester);
    await scan(tester, hub, '8580000000001');
    await scan(tester, hub, 'a-01-02');
    await scan(tester, hub, '6C21K8A3');
    expect(message(tester), contains('6C21K8A3'));
    expect(find.text('Do novej nálepky 6C21K8A3'), findsNothing);
  });

  testWidgets('the second bucket with the same code: no error, the count already holds all of it (Dielňa 21.12.)',
      (tester) async {
    final (server, hub) = await openPutaway(tester);
    await scan(tester, hub, '8580000000001');
    await scan(tester, hub, '8580000000001');
    expect(message(tester), 'Ten istý artikel — počet 10 ks už je nastavený, naskenuj miesto');
    expect(prompt(tester), 'Naskenuj, kam to ide');
    await scan(tester, hub, 'A-01-02');
    await tester.tap(find.byKey(const Key('put.confirm')));
    await tester.pumpAndSettle();
    expect(server.sent('putaway').single, containsPair('qty', '10'));
  });

  testWidgets('an item beyond the loaded ramp list is still found (the receipt location holds old goods)',
      (tester) async {
    final (server, hub) = await openPutaway(tester, moveLimit: 0);
    expect(find.byKey(const Key('put.row.201')), findsNothing);
    await scan(tester, hub, '8580000000001');
    expect(find.text('Choď na A-01-02'), findsOneWidget);
    await scan(tester, hub, 'A-01-02');
    await tester.tap(find.byKey(const Key('put.confirm')));
    await tester.pumpAndSettle();
    expect(server.sent('putaway').single, containsPair('stock_id', 201));
  });

  testWidgets('the Move tile shows all rows waiting, not only the loaded list (21.12.)', (tester) async {
    final server = FakeServer()..moveLimit = 1;
    final session = newSession(server);
    await session.start();
    await session.connect('http://10.0.0.5:8080', deviceToken);
    await session.login('jano', '1234');
    await tester.pumpWidget(StowmeshApp(session: session, scanner: ScanHub()));
    await tester.pumpAndSettle();
    final badge = (tester.widget<Badge>(find.byKey(const Key('menu.putaway.badge'))).label as Text).data;
    expect(badge, '2');                                                     // the list gives 1
    expect(find.text('2 položky na zaradenie'), findsOneWidget);
  });

  testWidgets('lost answer: retry sends the same step, stock moves once', (tester) async {
    final (server, hub) = await openPutaway(tester);
    await scan(tester, hub, '8580000000001');
    await scan(tester, hub, 'A-01-02');
    server.loseNextAnswer = true;
    await tester.tap(find.byKey(const Key('put.confirm')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('work.retry')), findsOneWidget);
    await scan(tester, hub, 'B-05-01');                                     // scans wait for the answer
    expect(find.text('Na miesto A-01-02'), findsOneWidget);

    await tester.tap(find.byKey(const Key('work.retry')));
    await tester.pumpAndSettle();
    final steps = server.sent('putaway').toList();
    expect(steps, hasLength(2));
    expect(steps[0]['step_id'], steps[1]['step_id']);
    expect(num.parse('${server.stock.first['qty']}'), 0);                   // 10 - 10, written once
    expect(message(tester), 'Presunuté 10 ks na A-01-02');
    expect(find.text('Na rampe nič nie je'), findsNothing);                 // the tag with filters is still there
  });

  testWidgets('M16: proxy 504 after the step is written: retry sends the same step', (tester) async {
    final (server, hub) = await openPutaway(tester);
    await scan(tester, hub, '8580000000001');
    await scan(tester, hub, 'A-01-02');
    server.proxyNextAnswer = 504;
    await tester.tap(find.byKey(const Key('put.confirm')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('work.retry')), findsOneWidget);
    await tester.tap(find.byKey(const Key('work.retry')));
    await tester.pumpAndSettle();
    final steps = server.sent('putaway').toList();
    expect(steps, hasLength(2));
    expect(steps[0]['step_id'], steps[1]['step_id']);
    expect(num.parse('${server.stock.first['qty']}'), 0);                   // written once
  });

  testWidgets('move from a place: wrong item, typed item, same place, tag of the item as target', (tester) async {
    final (server, hub) = await openPutaway(tester);
    await scan(tester, hub, 'B-05-01');
    expect(prompt(tester), 'Naskenuj artikel na mieste B-05-01');
    expect(find.text('2 ks'), findsOneWidget);                              // 3 on hand, 1 reserved

    await scan(tester, hub, '8580000000099');
    expect(message(tester), '8580000000099 nie je na mieste B-05-01');
    await tester.tap(find.byKey(const Key('scan.manual')));
    await tester.pumpAndSettle();
    await tester.enterText(find.byKey(const Key('scan.manual.field')), 'BRZ-100');
    await tester.tap(find.byKey(const Key('scan.manual.ok')));
    await tester.pumpAndSettle();
    expect(prompt(tester), 'Naskenuj, kam to ide');

    await scan(tester, hub, 'B-05-01');
    expect(message(tester), 'Na tomto mieste to leží teraz');
    await scan(tester, hub, 'TG0000000026');
    await tester.tap(find.byKey(const Key('put.confirm')));
    await tester.pumpAndSettle();
    final step = server.sent('putaway').single;
    expect(step, containsPair('stock_id', 203));
    expect(step, containsPair('qty', '2'));
    expect(step, containsPair('to_location_id', 104));
    expect(step.containsKey('tag_code'), isFalse);
    expect(step, containsPair('entry_method', 'manual'));
    expect(prompt(tester), 'Naskenuj artikel z rampy alebo miesto, odkiaľ presúvaš');   // nothing free left there
  });

  testWidgets('tag on the ramp: tag of another item refused, whole tag moved', (tester) async {
    final (server, hub) = await openPutaway(tester);
    await scan(tester, hub, 'TG0000000034');
    expect(find.text('FIL-200'), findsOneWidget);
    expect(find.text('Z miesta TG0000000034'), findsOneWidget);

    await scan(tester, hub, 'TG0000000026');
    expect(message(tester), 'Nálepka TG0000000026 patrí inému artiklu');
    await scan(tester, hub, 'A-01-02');
    await tester.tap(find.byKey(const Key('put.whole_tag')));
    await tester.pumpAndSettle();
    final step = server.sent('tag_move').single;
    expect(step, containsPair('tag_code', 'TG0000000034'));
    expect(step, containsPair('to_location_id', 101));
    expect(step['step_item_id'], 41);                                      // review v22 A5
    expect(server.sent('putaway'), isEmpty);
    expect(message(tester), 'Nálepka TG0000000034 presunutá na A-01-02');
    expect(find.byKey(const Key('put.row.202')), findsNothing);             // left the ramp
  });

  testWidgets('"it is full": the place is marked, the next suggestion comes', (tester) async {
    final (server, hub) = await openPutaway(tester);
    expect(find.byKey(const Key('put.row_to.201')), findsOneWidget);       // the ramp shows where each row goes
    expect(find.byKey(const Key('put.row_to.202')), findsNothing);          // filters lie nowhere yet
    await scan(tester, hub, '8580000000001');
    await tester.tap(find.byKey(const Key('put.full')));
    await tester.pumpAndSettle();
    expect(server.sent('mark_full').single, allOf(containsPair('location_id', 101), containsPair('item_id', 40)));
    expect(message(tester), 'A-01-02 je plné — ďalší návrh');
    expect(find.text('Choď na B-05-01'), findsOneWidget);
    expect(find.byKey(const Key('put.full')), findsOneWidget);
    await scan(tester, hub, 'B-05-01');
    expect(find.byKey(const Key('put.full')), findsNothing);                // the target is chosen
    await tester.tap(find.byKey(const Key('put.confirm')));
    await tester.pumpAndSettle();
    expect(server.sent('putaway').single, containsPair('to_location_id', 102));
  });

  testWidgets('a cart is an ordinary place: ramp onto the cart, then from the cart to the suggested place', (tester) async {
    final (server, hub) = await openPutaway(tester);
    await scan(tester, hub, '8580000000001');
    await scan(tester, hub, 'VOZ-01');                                      // the target may be a cart
    await tester.tap(find.byKey(const Key('put.confirm')));
    await tester.pumpAndSettle();
    expect(server.sent('putaway').single, containsPair('to_location_id', 112));
    expect(find.byKey(const Key('put.cart.112')), findsOneWidget);          // goods on the cart are a source

    await tester.tap(find.byKey(const Key('put.cart.112')));
    await tester.pumpAndSettle();
    expect(prompt(tester), 'Naskenuj artikel na mieste VOZ-01');
    await scan(tester, hub, '8580000000001');
    expect(find.text('Choď na A-01-02'), findsOneWidget);
    await scan(tester, hub, 'A-01-02');
    await tester.tap(find.byKey(const Key('put.confirm')));
    await tester.pumpAndSettle();
    final step = server.sent('putaway').last;
    expect(step, containsPair('to_location_id', 101));
    expect(step, containsPair('qty', '10'));
    expect(prompt(tester), 'Naskenuj artikel z rampy alebo miesto, odkiaľ presúvaš');   // the cart is empty
    expect(find.byKey(const Key('put.cart.112')), findsNothing);
  });

  group('a colleague takes goods from the ramp meanwhile (review v20):', () {
    testWidgets('the refusal is said and the row shows what is left', (tester) async {
      final (server, hub) = await openPutaway(tester);
      await scan(tester, hub, '8580000000001');
      await scan(tester, hub, 'A-01-02');
      server.colleagueTakes(201, 7, 'NEZARADENE');
      for (var i = 0; i < 6; i++) {      // pressed on: all the presses meant the 10 (review run 394)
        await tester.tap(find.byKey(const Key('put.confirm')), warnIfMissed: false);
        await tester.pump();
        await tester.pump(const Duration(milliseconds: 500));
      }
      expect(server.acceptedSteps, isEmpty);
      expect(find.byKey(const Key('work.error')), findsOneWidget);
      expect(tester.widget<TextField>(find.byKey(const Key('put.qty'))).controller!.text, '3');
      await tester.pump(const Duration(milliseconds: 1100));
      await tester.tap(find.byKey(const Key('put.confirm')));
      await tester.pumpAndSettle();
      expect(message(tester), 'Presunuté 3 ks na A-01-02');
    });

    testWidgets('a row he emptied leaves the list, whether it was chosen already or not', (tester) async {
      final (server, hub) = await openPutaway(tester);
      await scan(tester, hub, '8580000000001');
      await scan(tester, hub, 'A-01-02');
      server.colleagueTakes(201, 10, 'NEZARADENE');
      await tester.tap(find.byKey(const Key('put.confirm')));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('work.error')), findsOneWidget);
      expect(find.byKey(const Key('put.row.201')), findsNothing);
      expect(find.byKey(const Key('put.row.202')), findsOneWidget);
      expect(server.acceptedSteps, isEmpty);

      server.stock.add(FakeServer.stockRow(206, 40, 'RAMPA', 'RAMPA', '6.000'));
      await tester.binding.handlePopRoute();
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const Key('menu.putaway')));
      await tester.pumpAndSettle();
      server.colleagueTakes(206, 6, 'NEZARADENE');
      await tester.tap(find.byKey(const Key('put.row.206')));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('work.error')), findsOneWidget);
      expect(find.byKey(const Key('put.row.206')), findsNothing);
    });
  });
}
