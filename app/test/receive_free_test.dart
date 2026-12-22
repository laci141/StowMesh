import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';

import 'fake_server.dart';
import 'loans_test.dart' show open, scan, tap, message;
import 'review_helpers.dart' show typeOnKeypad;

void main() {
  testWidgets('receipt without a document: lines to places, supplier and delivery note, one step for all', (tester) async {
    final (server, hub) = await open(tester, ['receive_free'], 'menu.receive_free');
    await scan(tester, hub, 'B-05-01');
    await scan(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '5'); // the keypad of the reader, no tap into the field
    await scan(tester, hub, 'tg0000000026');                               // the whole line into one printed tag
    expect(tester.widget<Text>(find.byKey(const Key('rcf.how'))).data, 'Nálepka: TG0000000026');
    await tap(tester, 'rcf.add');
    await scan(tester, hub, '8580000000099');                              // same place, an item kept on tags
    expect(tester.widget<Text>(find.byKey(const Key('rcf.how'))).data, 'Po kusoch: každý kus dostane novú nálepku na tlač');
    await scan(tester, hub, 'TG0000000034');                               // a tag is not taken by piece
    expect(message(tester), 'Tento artikel sa prijíma po kusoch — každý kus dostane novú nálepku');
    await tester.enterText(find.byKey(const Key('rcf.qty')), '2.5');
    await tap(tester, 'rcf.add');
    expect(message(tester), 'Po kusoch sa prijíma celý počet kusov');
    await tester.enterText(find.byKey(const Key('rcf.qty')), '3');
    await tap(tester, 'rcf.add');
    expect(find.text('2 riadky'), findsOneWidget);

    await tester.enterText(find.byKey(const Key('rcf.supplier')), 'Würth');
    await tester.enterText(find.byKey(const Key('rcf.delivery_note')), 'DL-778');
    await tap(tester, 'rcf.send');
    await tap(tester, 'ask.yes');
    final sent = server.sent('receive_free').single;
    expect((sent['warehouse_id'], sent['supplier'], sent['delivery_note']), (1, 'Würth', 'DL-778'));
    expect(sent['receipt_lines'], [
      {'item_id': 40, 'qty': '5', 'location_id': 102, 'tag_code': 'TG0000000026'},
      {'item_id': 41, 'qty': '3', 'location_id': 102},
    ]);
    expect(message(tester), 'Prijaté — PR60');
    expect(tester.widget<SelectableText>(find.byKey(const Key('rcf.tags'))).data,
        'TG0000000500  TG0000000501  TG0000000502');                       // the new tags to print
    expect(find.byKey(const Key('rcf.line.0')), findsNothing);
    await scan(tester, hub, 'A-01-02');                                    // the next receipt starts
    expect(find.byKey(const Key('rcf.tags')), findsNothing);
  });

  testWidgets('AI review v19 #2 A3: a code of the label shape is the tag of the line only after a yes', (tester) async {
    final (server, hub) = await open(tester, ['receive_free'], 'menu.receive_free');
    server.tagPatterns = const [r'[0-9A-V][1-9A-C](0[1-9]|[12][0-9]|3[01])[0-9A-Q][0-9A-V]{3}'];
    await scan(tester, hub, 'B-05-01');
    await scan(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '5');
    await scan(tester, hub, '6C21K9B1');
    expect(find.text('Je 6C21K9B1 nová nálepka, ktorú teraz lepíš?'), findsOneWidget);
    await tap(tester, 'ask.no');
    expect(tester.widget<Text>(find.byKey(const Key('rcf.how'))).data, isNot(contains('6C21K9B1')));
    await scan(tester, hub, '6C21K9B1');
    await tester.pump(const Duration(seconds: 1));                         // a careful question: too early is not taken
    await tap(tester, 'ask.yes');
    expect(tester.widget<Text>(find.byKey(const Key('rcf.how'))).data, 'Nálepka: 6C21K9B1');
    await tap(tester, 'rcf.add');
    await tap(tester, 'rcf.send');
    await tap(tester, 'ask.yes');
    expect(server.sent('receive_free').single['receipt_lines'], [
      {'item_id': 40, 'qty': '5', 'location_id': 102, 'tag_code': '6C21K9B1', 'adopt': true},
    ]);
  });

  testWidgets('a place is needed first, a tag before the item is refused, a refusal keeps the lines', (tester) async {
    final (server, hub) = await open(tester, ['receive_free'], 'menu.receive_free');
    await scan(tester, hub, 'TG0000000026');                               // a tag is not a place to receive to
    expect(message(tester), contains('TG0000000026'));
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, 'TG0000000034');
    expect(message(tester), 'Najprv naskenuj artikel, potom nálepku');
    await scan(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '1');
    await scan(tester, hub, 'TG0000000034');                               // the tag of filters, not brake pads
    await tap(tester, 'rcf.add');
    await tap(tester, 'rcf.send');
    await tap(tester, 'ask.yes');
    expect(server.sent('receive_free'), hasLength(1));
    expect(find.byKey(const Key('work.error')), findsOneWidget);
    expect(find.byKey(const Key('rcf.line.0')), findsOneWidget);            // nothing received, fix and send again
    await tap(tester, 'rcf.remove.0');
    expect(find.byKey(const Key('rcf.send')), findsNothing);
  });

  // found by the free receipt simulator (seed 9007, Zebra): after the supplier was typed, the keypad count of the
  // next item went into the supplier field
  testWidgets('a scan after typing the supplier: the keypad types the count, not the supplier', (tester) async {
    final (server, hub) = await open(tester, ['receive_free'], 'menu.receive_free');
    await scan(tester, hub, 'B-05-01');
    await scan(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '1');
    await tap(tester, 'rcf.add');
    await tap(tester, 'rcf.supplier');
    await tester.enterText(find.byKey(const Key('rcf.supplier')), 'Würth');
    await tester.pumpAndSettle();
    await scan(tester, hub, '8580000000099');
    await typeOnKeypad(tester, '3');
    await tap(tester, 'rcf.add');
    expect(find.byKey(const Key('rcf.line.1')), findsOneWidget);
    await tap(tester, 'rcf.send');
    await tap(tester, 'ask.yes');
    final sent = server.sent('receive_free').single;
    expect(sent['supplier'], 'Würth');
    expect((sent['receipt_lines'] as List).last['qty'], '3');
  });

  testWidgets('the same on the issue: a scan after typing for whom, the keypad types the count', (tester) async {
    final (server, hub) = await open(tester, ['issue_stock'], 'menu.issue');
    await scan(tester, hub, 'B-05-01');
    await scan(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '1');
    await tap(tester, 'iss.add');
    await tap(tester, 'iss.recipient');
    await tester.enterText(find.byKey(const Key('iss.recipient')), 'Jano');
    await tester.pumpAndSettle();
    await scan(tester, hub, '8580000000099');
    await typeOnKeypad(tester, '3');
    await tap(tester, 'iss.add');
    expect(find.byKey(const Key('iss.line.1')), findsOneWidget);
    expect(tester.widget<TextField>(find.byKey(const Key('iss.recipient'))).controller!.text, 'Jano');
    expect(server.sent('issue_stock'), isEmpty);
  });

  testWidgets('without the command there is no tile', (tester) async {
    await open(tester, ['issue_stock'], 'menu.issue');
    expect(find.byKey(const Key('menu.receive_free'), skipOffstage: false), findsNothing);
  });

  testWidgets('Z92: the warehouse receives onto its receipt location without a scanned place; another place can be scanned',
      (tester) async {
    final server = FakeServer()
      ..userCommands = ['receive_free']
      ..receiptLocations = [{'warehouse_id': 1, 'location_id': 150, 'code': 'NEZARADENE'}];
    final session = newSession(server);
    final hub = ScanHub()..startKeyboard();
    addTearDown(hub.dispose);
    await session.start();
    await session.connect('http://10.0.0.5:8080', deviceToken);
    await session.login('jano', '1234');
    await tester.pumpWidget(StowmeshApp(session: session, scanner: hub));
    await tester.pumpAndSettle();
    await tap(tester, 'menu.receive_free');

    expect(tester.widget<Text>(find.byKey(const Key('rcf.place'))).data, 'NEZARADENE');
    await scan(tester, hub, '8580000000001');                              // straight to the item
    await typeOnKeypad(tester, '2');
    await tap(tester, 'rcf.add');
    await tap(tester, 'rcf.other_place');
    await scan(tester, hub, 'B-05-01');
    await scan(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '1');
    await tap(tester, 'rcf.add');
    await tap(tester, 'rcf.send');
    await tap(tester, 'ask.yes');
    expect(server.sent('receive_free').single['receipt_lines'], [
      {'item_id': 40, 'qty': '2', 'location_id': 150},
      {'item_id': 40, 'qty': '1', 'location_id': 102},
    ]);
    expect(tester.widget<Text>(find.byKey(const Key('rcf.place'))).data, 'NEZARADENE');   // the next receipt too
  });
}
