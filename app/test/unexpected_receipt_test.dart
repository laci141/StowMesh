import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/widgets/scan_bar.dart' show PadAnswer;

import 'loans_test.dart' show open;
import 'receive_test.dart' show openReceiving, scan, tap, message, prompt;
import 'review_helpers.dart' show typeOnKeypad;

/// Goods not on a receipt (Z90, 20.12.2026): a known item the receipt does not have is put on the ramp blocked and
/// waits for the office to pair it with a receipt from the ERP; nothing is received onto a line of this receipt.
void main() {
  testWidgets('receive: an item not on the receipt is offered as goods not on a receipt, No changes nothing',
      (tester) async {
    final (server, hub) = await openReceiving(tester, extra: ['receive_unexpected']);
    server.inboundLines.removeWhere((l) => l['line_id'] == 62);          // the receipt has no filters
    await tap(tester, 'recv.order.7');
    await scan(tester, hub, 'RAMPA');
    await scan(tester, hub, '8580000000099');                              // FIL-200
    expect(find.textContaining('FIL-200 Olejový filter nie je na tejto príjemke. Prijať ho mimo príjemky?'),
        findsOneWidget);
    await tap(tester, 'ask.no');
    expect(prompt(tester), 'Naskenuj artikel z príjemky');                 // nothing chosen, nothing sent
    expect(server.commands, isEmpty);

    await scan(tester, hub, '8580000000099');
    await tap(tester, 'ask.yes');
    expect(find.byKey(const Key('recv.unexpected')), findsOneWidget);
    expect(find.byKey(const Key('recv.damaged')), findsNothing);           // only for a line of the receipt
    expect(find.byKey(const Key('recv.fifo')), findsNothing);
    await typeOnKeypad(tester, '2');
    server.loseNextAnswer = true;                                          // Wi-Fi: written, the answer is lost
    await tap(tester, 'recv.confirm');
    expect(find.byKey(const Key('work.retry')), findsOneWidget);
    await tap(tester, 'work.retry');
    final sent = server.sent('receive_unexpected').toList();
    expect(sent, hasLength(2));
    expect(sent[0]['step_id'], sent[1]['step_id']);
    expect((sent[0]['item_id'], sent[0]['qty'], sent[0]['location_id'], sent[0]['inbound_order_id']), (41, '2', 103, 7));
    expect(server.newGoods, hasLength(1));                                 // recorded once
    expect(server.sent('receive'), isEmpty);                               // no line of this receipt got goods
    expect(message(tester), '2 × FIL-200 zapísané mimo príjemky — blokované na RAMPA, kancelária ho spáruje s príjemkou');
    expect(prompt(tester), 'Naskenuj artikel z príjemky');
  });

  testWidgets('receive: without the right the item is just not on the receipt', (tester) async {
    final (server, hub) = await openReceiving(tester);
    server.inboundLines.removeWhere((l) => l['line_id'] == 62);
    await tap(tester, 'recv.order.7');
    await scan(tester, hub, 'RAMPA');
    await scan(tester, hub, '8580000000099');
    expect(message(tester), 'Artikel 8580000000099 nie je na tejto príjemke');
    expect(find.byKey(const Key('ask.yes')), findsNothing);
    await scan(tester, hub, '8580000000077');                              // an unknown code: no question either
    expect(message(tester), 'Kód 8580000000077 sklad nepozná. Daj tovar bokom a povedz to kancelárii');
    expect(find.byKey(const Key('ask.yes')), findsNothing);
  });

  testWidgets('new goods: a known code becomes goods not on a receipt — place required, no photo', (tester) async {
    final (server, hub) = await open(tester, ['capture_new_goods', 'receive_unexpected'], 'menu.new_goods');
    await scan(tester, hub, '8580000000001');                              // BRZ-100, the warehouse knows it
    expect(find.textContaining('Tento kód sklad pozná: BRZ-100 Brzdové platničky. Prijať ho mimo príjemky?'),
        findsOneWidget);
    await tap(tester, 'ask.yes');
    expect(tester.widget<Text>(find.byKey(const Key('ng.item'))).data, 'BRZ-100');
    expect(find.byKey(const Key('ng.barcode')), findsNothing);
    await tap(tester, 'ng.save');
    expect(message(tester), 'Naskenuj miesto, kam si tovar položil');
    expect(server.commands, isEmpty);
    await scan(tester, hub, 'B-05-01');
    await typeOnKeypad(tester, '3');
    await tap(tester, 'ng.save');
    final sent = server.sent('receive_unexpected').single;
    expect((sent['item_id'], sent['qty'], sent['location_id']), (40, '3', 102));
    expect(sent.containsKey('photos'), isFalse);
    expect(server.sent('capture_new_goods'), isEmpty);
    expect(message(tester), '3 × BRZ-100 zapísané mimo príjemky — blokované na B-05-01, kancelária ho spáruje s príjemkou');
    expect(find.byKey(const Key('ng.item')), findsNothing);               // ready for the next goods
    expect(find.byKey(const Key('ng.barcode')), findsOneWidget);
  });

  testWidgets('new goods: the known item can be dropped again; in a warehouse without an ERP it is received at once',
      (tester) async {
    final (server, hub) = await open(tester, ['capture_new_goods', 'receive_unexpected'], 'menu.new_goods');
    server.ownMasterData = true;
    await scan(tester, hub, '8580000000001');
    await tap(tester, 'ask.yes');
    await tap(tester, 'ng.item.clear');                                     // a mistake: back to new goods
    expect(find.byKey(const Key('ng.item')), findsNothing);
    await scan(tester, hub, '8580000000001');
    await tap(tester, 'ask.yes');
    await scan(tester, hub, 'B-05-01');
    await tap(tester, 'ng.save');
    expect(server.sent('receive_unexpected').single['qty'], '1');
    expect(message(tester), '1 × BRZ-100 prijaté na B-05-01 (PR60)');
  });

  testWidgets('review v19 V13: an unknown code after a known item replaces it only after a yes, never both',
      (tester) async {
    final (server, hub) = await open(tester, ['capture_new_goods', 'receive_unexpected'], 'menu.new_goods');
    await scan(tester, hub, '8580000000001');                              // BRZ-100 off a receipt
    await tap(tester, 'ask.yes');
    await scan(tester, hub, 'B-05-01');
    await scan(tester, hub, '8580000000077');                              // another, unknown code
    expect(find.textContaining('8580000000077'), findsWidgets);
    await tap(tester, 'ask.no');                                           // keeps BRZ-100, the code is not taken
    expect(tester.widget<Text>(find.byKey(const Key('ng.item'))).data, 'BRZ-100');
    expect(find.byKey(const Key('ng.barcode')), findsNothing);

    await scan(tester, hub, '8580000000066');                              // (the same code again = a double read)
    expect(find.byKey(const Key('ask.yes')), findsOneWidget, reason: message(tester));
    await tester.pump(PadAnswer.armAfter);                                 // a careful question: read first
    await tap(tester, 'ask.yes');                                          // now new goods with the new code
    expect(find.byKey(const Key('ng.item')), findsNothing);
    expect(tester.widget<Text>(find.byKey(const Key('ng.barcode'))).data, '8580000000066');
    await tap(tester, 'ng.save');
    expect(server.sent('receive_unexpected'), isEmpty);                    // no stock of BRZ-100 by mistake
    expect(message(tester), 'Odfoť tovar — bez fotky ho kancelária nespozná');
  });

  testWidgets('new goods: without the right a known code is refused as before', (tester) async {
    final (server, hub) = await open(tester, ['capture_new_goods'], 'menu.new_goods');
    await scan(tester, hub, '8580000000001');
    expect(message(tester), 'Tento kód sklad pozná: BRZ-100 Brzdové platničky — prijmi ho v Príjme bez dokladu');
    expect(find.byKey(const Key('ask.yes')), findsNothing);
    expect(server.commands, isEmpty);
  });
}
