import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/widgets/scan_bar.dart';
import 'package:stowmesh_scanner/widgets/stow_ui.dart' show FieldLabel;
import 'package:stowmesh_scanner/screens/receive.dart';
import 'package:stowmesh_scanner/widgets/work_steps.dart' show receiptDiffText;
import 'package:stowmesh_scanner/strings.dart' show T;

import 'fake_server.dart';
import 'review_helpers.dart' show key, typeOnKeypad;

/// Logged-in receiver on the list of receipts.
Future<(FakeServer, ScanHub)> openReceiving(WidgetTester tester, {List<String> extra = const []}) async {
  forgetReceivingPlace();
  final server = FakeServer()..userCommands = ['receive', 'correct_receipt', 'close_receipt', 'putaway', ...extra];
  final session = newSession(server);
  final scanner = ScanHub();
  scanner.startKeyboard();
  addTearDown(scanner.dispose);
  await session.start();
  await session.connect('http://10.0.0.5:8080', deviceToken);
  await session.login('jano', '1234');
  await tester.pumpWidget(StowmeshApp(session: session, scanner: scanner));
  await tester.pumpAndSettle();
  await tap(tester, 'menu.receive');
  return (server, scanner);
}

Future<void> scan(WidgetTester tester, ScanHub hub, String code) async {
  hub.add(Scan(code, ScanSource.device));
  await tester.pumpAndSettle();
}

Future<void> tap(WidgetTester tester, String key) async {
  await tester.tap(find.byKey(Key(key)));
  await tester.pumpAndSettle();
}

String prompt(WidgetTester tester) => tester.widget<ScanBar>(find.byType(ScanBar)).prompt;

String message(WidgetTester tester) => tester.widget<Text>(find.byKey(const Key('work.message'))).data!;

void main() {
  testWidgets('receive into a tag, more than expected, take back, close with confirmed differences', (tester) async {
    final (server, hub) = await openReceiving(tester);
    expect(server.lastInboundQuery['status'], 'expected,receiving');
    expect(server.lastInboundQuery['kind'], 'purchase,transfer_in');      // returns have their own screen
    await tap(tester, 'recv.order.7');
    expect(prompt(tester), 'Naskenuj miesto príjmu (rampu) (napr. RAMPA)');    // the ramps of the warehouse named
    expect(find.byKey(const Key('recv.place_hint')), findsOneWidget);       // what a ramp is
    expect(find.text('Neznámy artikel'), findsOneWidget);                   // line with an error, not receivable

    await scan(tester, hub, '8580000000099');                              // the item before the place (pilot test 20.12.)
    expect(message(tester), 'To je tovar, nie miesto. Najprv naskenuj rampu, kam prijatý tovar kladieš (napr. RAMPA)');
    await scan(tester, hub, 'KARANTENA');                                  // only damaged goods go there
    expect(message(tester), 'To je karanténa — tam ide iba poškodený tovar. Naskenuj rampu (napr. RAMPA)');

    await scan(tester, hub, 'TG0000000026');
    expect(message(tester), 'Miesto TG0000000026 nie je v systéme');      // a tag is not a receiving place
    await scan(tester, hub, 'rampa');
    expect(find.text('Príjem na RAMPA'), findsOneWidget);

    await scan(tester, hub, '8580000000099');
    expect(find.byKey(const Key('recv.sku')), findsOneWidget);
    expect(tester.widget<TextField>(find.byKey(const Key('recv.qty'))).controller!.text, '');   // count, not copy
    await typeOnKeypad(tester, '6'); // the keypad of the reader, no tap into the field
    await scan(tester, hub, 'TG0000000075');
    expect(find.text('Do novej nálepky TG0000000075'), findsOneWidget);
    await tap(tester, 'recv.confirm');
    final rcv = server.sent('receive').single;
    expect((rcv['inbound_line_id'], rcv['qty'], rcv['location_id'], rcv['tag_code']), (62, '6', 103, 'TG0000000075'));
    expect(rcv.containsKey('fifo_date'), isFalse);
    expect(rcv.containsKey('best_before'), isFalse);                         // no date: goods without a shelf life
    expect(message(tester), 'Prijaté 6 ks FIL-200 — spolu 6 z 5 (1 navyše)');

    await tap(tester, 'recv.undo');
    await tap(tester, 'ask.yes');
    final undo = server.sent('correct_receipt').single;
    expect((undo['stock_id'], undo['qty'], undo['reason']), (900, '6', 'scan_error'));
    expect(rcv['step_item_id'], isNotNull);
    expect(undo['step_item_id'], rcv['step_item_id']);                      // review v22 A5: the row may be of other goods
    expect(message(tester), 'Posledný sken je vrátený');
    expect(find.byKey(const Key('recv.undo')), findsNothing);

    await scan(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '7'); // the keypad of the reader, no tap into the field
    await tap(tester, 'recv.best_before');                                  // expiry date from the package
    await tester.tap(find.text('15').last);
    await tester.tap(find.text('OK'));
    await tester.pumpAndSettle();
    final now = DateTime.now();
    final bb = '${now.year}-${now.month.toString().padLeft(2, '0')}-15';
    expect(find.text('Spotrebujte do $bb'), findsOneWidget);
    await tap(tester, 'recv.confirm');
    expect(server.sent('receive').last, containsPair('inbound_line_id', 61));
    expect(server.sent('receive').last, containsPair('best_before', bb));
    expect(find.text('chýba 3'), findsOneWidget);                           // 7 of 10: the shortage shown like "+1 navyše"
    expect(find.byKey(const Key('recv.short.62')), findsNothing);           // 0 of 5 is "still to do", not a shortage

    await tap(tester, 'recv.close');                                        // filters missing: confirm differences
    expect(find.textContaining('FIL-200: prijaté 0, očakávané 5'), findsOneWidget);
    await tap(tester, 'ask.yes');
    final closes = server.sent('close_receipt').toList();
    expect(closes, hasLength(2));
    expect(closes[0].containsKey('confirm_discrepancies'), isFalse);
    expect(closes[1], containsPair('confirm_discrepancies', true));
    expect(message(tester),
        'Príjemka PR-7 je uzavretá. Tovar čaká na rampe — na police ho dáš v Presune.');  // what comes next
    expect(find.text('Nie sú očakávané príjemky'), findsOneWidget);
  });

  testWidgets('a big receipt: lines still to receive on top, no reload after a scan, refresh on demand (pilot test 20.12.)',
      (tester) async {
    final (server, hub) = await openReceiving(tester);
    await tap(tester, 'recv.order.7');
    String left() => tester.widget<FieldLabel>(find.byKey(const Key('recv.lines_left'))).text;
    expect(left(), 'Riadky príjemky — zostáva 2 z 3');
    double top(int id) => tester.getTopLeft(find.byKey(Key('recv.line.$id'))).dy;
    expect(top(61) < top(62), isTrue);                                       // line order while both are to do
    await scan(tester, hub, 'RAMPA');
    await scan(tester, hub, '8580000000001');                                // BRZ-100, line 61: 10 expected
    await typeOnKeypad(tester, '10');
    server.loseNextGet = '/v1/inbound-orders/';                              // a reload would hit it
    await tap(tester, 'recv.confirm');
    expect(server.loseNextGet, isNotNull, reason: 'the receipt is not loaded again after a scan');
    expect(left(), 'Riadky príjemky — zostáva 1 z 3');
    expect(top(62) < top(61), isTrue, reason: 'the received line goes below the one still to do');
    expect(top(61) < top(63), isTrue, reason: 'a line that cannot be received stays last');
    server.loseNextGet = null;
    server.inboundLines[1]['qty_received'] = '5.000';                        // a colleague received FIL-200
    await tap(tester, 'recv.refresh');
    expect(left(), 'Riadky príjemky — zostáva 0 z 3');
  });

  testWidgets('B2: the codes of the receipt are read without a call — Wi-Fi gone at the scan, the receipt goes on',
      (tester) async {
    final (server, hub) = await openReceiving(tester);
    server.inboundCodes = ['RAMPA', 'BRZ-100', '8580000000001', 'FIL-200', '8580000000099'];
    await tap(tester, 'recv.order.7');
    server.unreachable.add('/v1/scan');                                      // no scan reaches the server now
    await scan(tester, hub, 'RAMPA');
    expect(find.text('Príjem na RAMPA'), findsOneWidget);
    await scan(tester, hub, '8580000000001');                                // BRZ-100, line 61
    await typeOnKeypad(tester, '4');
    await tap(tester, 'recv.confirm');
    expect(server.sent('receive').single, containsPair('inbound_line_id', 61));
    expect(message(tester), startsWith('Prijaté 4 ks BRZ-100'));
    await scan(tester, hub, '8580000000077');                                // not a code of the receipt: asked
    expect(find.byKey(const Key('work.error')), findsOneWidget);
    expect(server.sent('receive'), hasLength(1));
  });

  test('a hundred differences before closing: five lines and the rest as a count (pilot test 20.12.)', () {
    final diff = [for (var i = 1; i <= 100; i++) {'line_no': i, 'expected': '6.000', 'received': '5.000'}];
    final t = T('sk');
    final lines = receiptDiffText(t, diff, (no) => 'A$no').split('\n');
    expect(lines, hasLength(6));
    expect(lines.first, 'A1: prijaté 5, očakávané 6');
    expect(lines.last, '… a ďalšie rozdiely: 95');
    expect(receiptDiffText(t, diff.take(5).toList(), (no) => 'A$no').split('\n'), hasLength(5));   // five fit whole
  });

  testWidgets('item not on the receipt; the receiving place is remembered', (tester) async {
    final (server, hub) = await openReceiving(tester);
    await tap(tester, 'recv.order.7');
    await scan(tester, hub, 'RAMPA');
    await scan(tester, hub, '8580000000077');
    expect(message(tester), 'Kód 8580000000077 sklad nepozná. Daj tovar bokom a povedz to kancelárii');
    await scan(tester, hub, 'A-01-02');                                     // a shelf instead of the item
    expect(message(tester), 'A-01-02 je miesto, nie tovar. Naskenuj tovar; rampu zmeníš tlačidlom Zmeniť');
    await scan(tester, hub, 'TG0000000075');                                // a tag before the item
    expect(message(tester), 'To je štítok. Najprv naskenuj tovar, štítok patrí k počtu');
    await scan(tester, hub, '8580000000001');
    await tap(tester, 'recv.cancel');
    expect(prompt(tester), 'Naskenuj artikel z príjemky');

    await tester.tap(find.byType(BackButton));   // pageBack() looks for the English tooltip
    await tester.pumpAndSettle();
    await tap(tester, 'recv.order.7');
    expect(prompt(tester), 'Naskenuj artikel z príjemky');                 // no need to scan the ramp again
    expect(server.sent('receive'), isEmpty);
  });

  testWidgets('damaged on arrival: into quarantine on hold, the quarantine is remembered (Z67)', (tester) async {
    final (server, hub) = await openReceiving(tester);
    await tap(tester, 'recv.order.7');
    await scan(tester, hub, 'RAMPA');
    await scan(tester, hub, '8580000000099');
    await typeOnKeypad(tester, '2');
    await tap(tester, 'recv.damaged');
    expect(find.text('Po potvrdení ťa appka pošle s týmto kusom do karantény — nie na RAMPA.'), findsOneWidget);
    await key(tester, LogicalKeyboardKey.enter);                            // confirm asks for the quarantine first
    expect(prompt(tester), 'Odnes poškodený kus do karantény a naskenuj jej štítok (napr. KARANTENA)');
    expect(find.text('Poškodený tovar nepatrí na rampu'), findsOneWidget);  // said in words, not only the prompt
    expect(find.byKey(const Key('recv.quarantine.places')), findsOneWidget);
    expect(find.text('Poškodený → karanténa, nie RAMPA'), findsOneWidget);  // the strip no longer says the ramp
    expect(find.text('Príjem na RAMPA'), findsNothing);
    expect(server.sent('receive'), isEmpty);
    await scan(tester, hub, 'RAMPA');
    expect(message(tester), 'Poškodený tovar patrí iba do karantény — RAMPA nie je karanténa (napr. KARANTENA)');
    expect(server.sent('receive'), isEmpty);
    await scan(tester, hub, 'KARANTENA');                                   // the scan finishes the confirm
    final dmg = server.sent('receive').single;
    expect((dmg['inbound_line_id'], dmg['qty'], dmg['location_id'], dmg['condition']), (62, '2', 106, 'damaged'));
    expect(message(tester),
        'Prijaté 2 ks FIL-200 — spolu 2 z 5 — poškodený, blokovaný v karanténe KARANTENA. Ďalší tovar zas na RAMPA.');
    expect(find.text('Príjem na RAMPA'), findsOneWidget);                   // back on the ramp

    await scan(tester, hub, '8580000000099');                                // the rest is fine: to the ramp
    expect(find.byKey(const Key('recv.quarantine')), findsNothing);         // not damaged by default
    await typeOnKeypad(tester, '3');
    await key(tester, LogicalKeyboardKey.enter);
    final good = server.sent('receive').last;
    expect((good['qty'], good['location_id'], good.containsKey('condition')), ('3', 103, false));

    await scan(tester, hub, '8580000000099');                                // damaged again: no second scan
    await typeOnKeypad(tester, '1');
    await tap(tester, 'recv.damaged');
    expect(find.text('Tento kus ide do karantény KARANTENA (blokovaný), nie na RAMPA. Odnes ho tam.'), findsOneWidget);
    await key(tester, LogicalKeyboardKey.enter);
    final again = server.sent('receive').last;
    expect((again['qty'], again['location_id'], again['condition']), ('1', 106, 'damaged'));
    expect(server.sent('receive'), hasLength(3));
  });

  testWidgets('damaged into a tag lying on the ramp is refused even after scanning the quarantine (Z67)',
      (tester) async {
    final (server, hub) = await openReceiving(tester);
    await tap(tester, 'recv.order.7');
    await scan(tester, hub, 'RAMPA');
    await scan(tester, hub, '8580000000099');
    await typeOnKeypad(tester, '1');
    await scan(tester, hub, 'TG0000000075');                                 // a pallet on the ramp
    await key(tester, LogicalKeyboardKey.enter);
    expect(server.sent('receive').single, containsPair('location_id', 103));

    await scan(tester, hub, '8580000000099');
    await typeOnKeypad(tester, '1');
    await scan(tester, hub, 'TG0000000075');                                 // the same pallet, still on the ramp
    await tap(tester, 'recv.damaged');
    await key(tester, LogicalKeyboardKey.enter);
    await scan(tester, hub, 'KARANTENA');
    final dmg = server.sent('receive').last;
    expect((dmg['location_id'], dmg['tag_code'], dmg['condition']), (106, 'TG0000000075', 'damaged'));
    expect(server.refused, 1);
    expect(message(tester), contains('Poškodený tovar patrí do karantény'));
  });

  testWidgets('damaged switched off again goes to the ramp; cancel in the quarantine step keeps the quantity',
      (tester) async {
    final (server, hub) = await openReceiving(tester);
    await tap(tester, 'recv.order.7');
    await scan(tester, hub, 'RAMPA');
    await scan(tester, hub, '8580000000099');
    await typeOnKeypad(tester, '4');
    await tap(tester, 'recv.damaged');
    await key(tester, LogicalKeyboardKey.enter);
    expect(prompt(tester), 'Odnes poškodený kus do karantény a naskenuj jej štítok (napr. KARANTENA)');
    await tap(tester, 'recv.cancel');                                       // back to the quantity, nothing sent
    expect(prompt(tester), 'Spočítaj a zadaj počet (môžeš naskenovať aj nálepku)');
    expect(tester.widget<TextField>(find.byKey(const Key('recv.qty'))).controller!.text, '4');
    await tap(tester, 'recv.damaged');                                      // not damaged after all
    await key(tester, LogicalKeyboardKey.enter);
    final r = server.sent('receive').single;
    expect((r['qty'], r['location_id'], r.containsKey('condition')), ('4', 103, false));
  });

  testWidgets('an unknown code on a receipt is offered as new goods lying on the ramp (pilot test 20.12.)', (tester) async {
    final (server, hub) = await openReceiving(tester, extra: ['capture_new_goods']);
    await tap(tester, 'recv.order.7');
    await scan(tester, hub, 'RAMPA');
    await scan(tester, hub, '2009121900013');
    expect(find.text('Kód 2009121900013 sklad nepozná. Je to nový tovar?'), findsOneWidget);
    await tap(tester, 'ask.yes');
    expect(find.text('2009121900013'), findsOneWidget);                     // the code is already filled in
    expect(tester.widget<Text>(find.byKey(const Key('ng.place'))).data, 'RAMPA');  // the goods lie on the ramp
    await tap(tester, 'ng.save');
    expect(server.sent('capture_new_goods'), isEmpty);                      // no photo: not saved
    await tester.tap(find.byType(BackButton));
    await tester.pumpAndSettle();
    await tap(tester, 'ask.yes');                                           // drop the unsaved new goods
    expect(prompt(tester), 'Naskenuj artikel z príjemky');                 // back on the receipt
  });

  testWidgets('#2 A11: a GS1 carton gives the item and its expiry date, the date is not typed again', (tester) async {
    final (server, hub) = await openReceiving(tester);
    await tap(tester, 'recv.order.7');
    await scan(tester, hub, 'rampa');
    // as the scanner sends it: the symbology identifier, the lot before the expiry ended by GS (tests/scan_matrix.json)
    await scan(tester, hub, ']C1010858000000000110LOT9\x1d17311130\r');
    expect(server.calls.where((c) => c == 'GET /v1/scan'), isNotEmpty);
    expect(find.text('Spotrebujte do 2031-11-30'), findsOneWidget);          // shown before the confirmation
    await typeOnKeypad(tester, '4'); // counted, not taken from the code
    await tap(tester, 'recv.confirm');
    final rcv = server.sent('receive').last;
    expect((rcv['inbound_line_id'], rcv['qty'], rcv['best_before']), (61, '4', '2031-11-30'));

    await scan(tester, hub, '8580000000001');                              // a plain EAN: no date carried over
    await typeOnKeypad(tester, '1');
    await tap(tester, 'recv.confirm');
    expect(server.sent('receive').last.containsKey('best_before'), isFalse);
  });

  test('#2 A11: a scan keeps GS inside the code, the identifier and the line ends go', () {
    expect(cleanScan(']C10108580000000001\x1d10LOT9\x1d\r\n'), '0108580000000001\x1d10LOT9');
    expect(cleanScan('\x1d]E08580000000001\x04'), '8580000000001');
    expect(cleanScan(']C1\x1d0108580000000001'), '0108580000000001');              // FNC1 right after the identifier
  });

  testWidgets('the help says what receiving is and what putaway is', (tester) async {
    await openReceiving(tester);
    await tap(tester, 'recv.order.7');
    await tap(tester, 'recv.help');
    expect(find.textContaining('Príjem = kontrola dodávky proti príjemke.'), findsOneWidget);
    expect(find.textContaining('v Presune'), findsOneWidget);
    await tester.tap(find.text('OK'));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('recv.help.text')), findsNothing);
  });
}
