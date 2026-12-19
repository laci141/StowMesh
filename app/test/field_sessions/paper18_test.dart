import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import '../fake_server.dart';
import 'field_session.dart';

/// The second paper test (18.12.2026 morning, the manager on the phone camera, 06:20–08:16, record 1218_0527): the
/// printed test sheet. Finish later before anything was picked and back with the same label, the order opened and
/// left again and again, a new label while the parcel was open, "Close" in the middle and the label scanned again
/// (open again), the order overview with its parcels, a place of another line and the way back, an item while the
/// place was wanted, a critical quantity, "it is otherwise" on the question, the whole line "nothing here" with a
/// reason, wrong places, "Not found" taken back and then reported with a reason, the label of another order's parcel;
/// 06:44–06:56 an order picked in two parts (the label of the other part refused) and another picker's order helped
/// on — and at the end the parcel check of the closed parcel, first with nothing scanned. (The rules of parts and
/// help one by one: spec_pick_test V-D1…V-D5.)
void main() {
  Map<String, Object?> row(int task, int order, String doc, int item, String qty,
      {int priority = 50, bool critical = false, String? place, String? area, bool part = false}) {
    final at = place ?? (item == 40 ? 'A-01-02' : 'B-05-01');
    return {
      'task_id': task, 'order_id': order, 'erp_doc_no': doc, 'item_id': item,
      'sku': item == 40 ? 'BRZ-100' : 'FIL-200', 'item_name': item == 40 ? 'Brzdové platničky' : 'Olejový filter',
      'uom': 'ks', 'location_id': FakeServer.locations[at]!['location_id'], 'place_code': at, 'location_code': at,
      'qty_to_pick': qty, 'later_at': null, 'priority': priority, 'critical': critical,
      if (part) 'pick_area': area,
    };
  }

  FakeServer sheet() => FakeServer()..strictFilters = true
    ..userCommands = [
      'pick', 'pick_later', 'pick_short', 'open_parcel', 'close_parcel', 'reopen_parcel', 'finish_parcel_check',
    ]
    ..itemPlaces = {40: {101}, 41: {102, 108}}
    ..stock = [
      FakeServer.stockRow(201, 40, 'A-01-02', 'A-01-02', '20.000'),
      FakeServer.stockRow(202, 41, 'B-05-01', 'B-05-01', '20.000'),
      FakeServer.stockRow(203, 41, 'A-01-03', 'A-01-03', '1.000'),
      FakeServer.stockRow(204, 40, 'NEZARADENE', 'NEZARADENE', '2.000'),
    ]
    ..shortReasons = [
      {'code': 'POSKODENE', 'name': 'Poškodené'},
      {'code': 'INY_TOVAR', 'name': 'Iný tovar na mieste'},
    ]
    ..orderNotes[4] = 'Volať pred odoslaním'
    ..pickRows = [
      row(7, 3, 'VY-Q1', 40, '1.000'),
      row(8, 3, 'VY-Q1', 41, '3.000'),
      row(9, 4, 'VY-Q2', 40, '1.000', priority: 90),
      row(10, 4, 'VY-Q2', 41, '8.000', priority: 90, critical: true),
      row(11, 4, 'VY-Q2', 41, '1.000', priority: 90, place: 'A-01-03'),
    ];

  testWidgets('paper test 18.12.: finish later, new label, close in the middle and reopen, overview, critical qty, '
      'parcel check', (tester) async {
    final s = await FieldSession.start(tester, 'papierový test 18.12.', sheet());
    await s.tap('menu.pick');

    await s.step('06:21', 'Q1: label, location, tap on the item name and back, item, Dokončiť neskôr', () async {
      await s.tap('pick.order.3');
      await s.scan('000000000000000033');
      await s.scan('A-01-02');
      await s.tester.tap(find.text('Brzdové platničky').first);
      await tester.pumpAndSettle();
      expect(find.text('BRZ-100'), findsWidgets, reason: 'the item detail did not open');
      await s.back();
      expect(s.prompt, 'Naskenuj artikel', reason: 'the step was lost after the item detail');
      await s.scan('8580000000001');
      await s.tap('pick.finish_later');
      // scanned, not confirmed: asked before leaving (test #70); as in the record nothing was picked
      expect(find.text('Potvrdiť 1 ks pred prerušením?'), findsOneWidget);
      await s.answer('no');
      expect(s.sent('pick'), isEmpty);
      expect(find.byKey(const Key('pick.order.3')), findsOneWidget);
      expect(find.textContaining('…0033'), findsWidgets, reason: 'the list does not say the parcel is open');
    });

    await s.step('06:23', 'priority Q2: note, ROZUMIEM, back', () async {
      await s.tap('pick.order.4');
      await s.tap('pick.note_ok');
      await s.back();
    });

    await s.step('06:24', 'Q1 again: the same label continues the parcel, location, item, Potvrdiť', () async {
      await s.tap('pick.order.3');
      await s.scan('000000000000000033');
      expect(s.sent('open_parcel'), hasLength(1), reason: 'the same label opened a second parcel');
      await s.scan('A-01-02');
      await s.scan('8580000000001');
      await s.tap('pick.confirm');
      await s.answer('yes');
      expect(s.sent('pick').single, containsPair('qty', '1'));
      await s.tap('pick.finish_later');
    });

    await s.step('06:27', 'Q1 opened and back three times', () async {
      for (var i = 0; i < 3; i++) {
        await s.tap('pick.order.3');
        await s.back();
      }
      expect(find.textContaining('rozrobená · balík …0033'), findsOneWidget);
      expect(s.sent('close_parcel'), isEmpty);
    });

    await s.step('06:28', 'Q1: label …0033, location, item, Dokončiť neskôr; back in, a new label while …0033 is open → '
        'Uzavrieť, new parcel; the label once more', () async {
      await s.tap('pick.order.3');
      await s.scan('000000000000000033');
      await s.scan('B-05-01');
      await s.scan('8580000000099');
      await s.tap('pick.finish_later');
      await s.answer('no'); // scanned, not confirmed: asked before leaving (test #70); nothing picked, as in the record
      expect(s.sent('pick'), hasLength(1));
      await s.tap('pick.order.3');
      await s.scan('000000000000000040');
      expect(find.text('Uzavrieť, nový balík'), findsOneWidget);
      await s.answer('yes');
      expect(s.server.parcels['000000000000000033']!['status'], 'closed');
      expect(s.server.parcels['000000000000000040']!['status'], 'open');
      await s.scan('000000000000000040');
      expect(s.message, 'To je štítok balíka. Balík už máš otvorený — teraz naskenuj miesto B-05-01');
    });

    await s.step('06:35', '1 pc of 3, „Uzavrieť“ in the middle → Uzavrieť balík; label …0040 → Otvoriť znova', () async {
      await s.scan('B-05-01');
      await s.scan('8580000000099');
      while (s.qty() != '1') {
        await s.tapIcon(Icons.remove);
      }
      await s.tap('pick.confirm');
      await s.answer('yes');
      await s.tap('pick.close_parcel_now');
      await s.answer('yes');
      expect(s.server.parcels['000000000000000040']!['status'], 'closed');
      expect(s.prompt, 'Naskenuj štítok balíka');
      await s.scan('000000000000000040');
      expect(find.text('Otvoriť znova'), findsOneWidget);
      await s.answer('yes');
      expect(s.sent('reopen_parcel'), hasLength(1));
      expect(s.prompt, 'Naskenuj miesto B-05-01');
    });

    await s.step('06:36', 'issue overview: both parcels, contents, back', () async {
      await s.tap('work.doc');
      expect(find.descendant(of: find.byKey(const Key('ov.parcel.000000000000000033')), matching: find.text('uzavretý')),
          findsOneWidget);
      expect(find.descendant(of: find.byKey(const Key('ov.parcel.000000000000000040')),
          matching: find.text('otvorený — sem kladieš')), findsOneWidget);
      await s.tap('ov.parcel.000000000000000040');
      await s.back();
      await s.back();
      expect(s.prompt, 'Naskenuj miesto B-05-01', reason: 'the step was lost after the overview');
    });

    await s.step('06:38', 'remaining 2 pcs: „−“ to 0 → NIČ TU NIE JE, reason Poškodené, Uzavrieť balík', () async {
      await s.scan('B-05-01');
      await s.scan('8580000000099');
      while (s.qty() != '0') {
        await s.tapIcon(Icons.remove);
      }
      await s.tap('pick.nothing_here');
      await s.tap('pick.short_reason.POSKODENE');
      expect(s.sent('pick_short').single, containsPair('short_reason', 'POSKODENE'));
      await s.tap('pick.close_parcel');
      expect(s.server.parcels['000000000000000040']!['status'], 'closed');
      expect(find.byKey(const Key('pick.order.3')), findsNothing);
    });

    await s.step('06:39', 'Q2: label of the Q1 parcel, then a new label', () async {
      await s.tap('pick.order.4');
      await s.tap('pick.note_ok');
      await s.scan('000000000000000040');
      expect(s.message, 'Balík …0040 patrí výdajke VY-Q1');
      await s.scan('000000000000000064');
      expect(s.prompt, 'Naskenuj miesto A-01-02');
    });

    await s.step('06:39', 'location of another line → that one goes first; item of the third line, which is not there', () async {
      await s.scan('B-05-01');
      expect(s.message, 'Najprv iný riadok dokladu: FIL-200');
      expect(s.prompt, 'Naskenuj artikel');
      // in the record "Another line first" and a way back to a place where the item was not; today said at once
      await s.scan('8580000000001');
      expect(s.message, 'Na B-05-01 BRZ-100 podľa evidencie nie je. Naskenuj A-01-02.');
      expect(s.prompt, 'Naskenuj miesto A-01-02');
    });

    await s.step('06:39', 'another place with the brake pads, „Späť na A-01-02“; item instead of the location, then the '
        'location, Dokončiť neskôr', () async {
      await s.scan('NEZARADENE');
      expect(find.byKey(const Key('pick.back_to')), findsOneWidget, reason: 'no way back from another place');
      await s.tap('pick.back_to');
      expect(s.prompt, 'Naskenuj miesto A-01-02');
      await s.scan('8580000000001');
      expect(s.message, 'To je artikel. Najprv naskenuj miesto A-01-02, potom artikel');
      expect(s.sent('pick'), hasLength(2), reason: 'only the two picks of Q1');
      await s.scan('A-01-02');
      await s.tap('pick.finish_later');
      expect(find.byKey(const Key('pick.order.4')), findsOneWidget);
    });

    await s.step('06:40', 'Q2 again: label, location, item, Potvrdiť 8 pcs → „Áno, 8 ks“, question: Nie, je to inak',
        () async {
      await s.tap('pick.order.4');
      await s.tap('pick.note_ok');
      await s.scan('000000000000000064');
      await s.scan('B-05-01');
      await s.scan('8580000000099');
      await s.tap('pick.confirm');
      expect(find.text('Áno, 8 ks'), findsOneWidget, reason: 'a critical quantity is not asked again');
      await s.answer('yes');
      expect(s.sent('pick').last, containsPair('qty', '8'));
      expect(find.text('Nie, je to inak'), findsOneWidget);
      await s.answer('no');
      expect(s.sent('answer_check').last, isNot(containsPair('answer', true)));
      expect(s.prompt, 'Naskenuj miesto A-01-02');
    });

    await s.step('06:42', 'the brake pads, Potvrdiť', () async {
      await s.scan('A-01-02');
      await s.scan('8580000000001');
      await s.tap('pick.confirm');
      await s.answer('yes');
      expect(s.prompt, 'Naskenuj miesto A-01-03');
    });

    await s.step('06:43-06:44', 'last line: two wrong places, the right one, item; Nenašiel som → Späť, hľadám ďalej; '
        'Nenašiel som → Nahlásiť, reason Iný tovar; Uzavrieť balík', () async {
      for (final wrong in ['A-01-02', 'NEZARADENE']) {
        await s.scan(wrong);
        expect(s.message, 'Na $wrong FIL-200 podľa evidencie nie je. Naskenuj A-01-03.');
        expect(s.prompt, 'Naskenuj miesto A-01-03', reason: 'a wrong place $wrong was taken');
      }
      await s.scan('A-01-03');
      await s.scan('8580000000099');
      await s.tap('pick.short');
      await s.answer('no');
      expect(s.sent('pick_short'), hasLength(1), reason: '„Späť, hľadám ďalej“ reported the shortage');
      await s.tap('pick.short');
      await s.answer('yes');
      await s.tap('pick.short_reason.INY_TOVAR');
      expect(s.sent('pick_short').last, containsPair('short_reason', 'INY_TOVAR'));
      await s.tap('pick.close_parcel');
      expect(s.server.parcels['000000000000000064']!['status'], 'closed');
    });

    await s.nothingLost();

    await s.step('08:15', 'Parcel check …0040: Vyhodnotiť without a scan → question, Zrušiť; item, Vyhodnotiť', () async {
      s.server.parcelStock[s.server.parcels['000000000000000040']!['parcel_id'] as int] = {41: 1};
      await s.back();
      await s.tap('menu.pcheck');
      await s.scan('000000000000000040');
      await s.tap('pcheck.finish');
      expect(find.text('Nenaskenoval si nič — balík je prázdny?'), findsOneWidget);
      await s.answer('no');
      expect(s.sent('finish_parcel_check'), isEmpty);
      await s.scan('8580000000099');
      await s.tap('pcheck.finish');
      expect(s.sent('finish_parcel_check'), hasLength(1));
      expect(find.byKey(const Key('pcheck.clean')), findsOneWidget);
    });
  });

  // VY-P1 is picked in two parts (the main area and area B, both mine); VY-H1 is another picker's big order to help on.
  Map<String, Object?> card(int order, String doc, {bool split = false, String? area, bool help = false}) => {
        'order_id': order, 'erp_doc_no': doc, 'first_place': 'A-01-02', 'places': 2, 'later': 0, 'mine': false,
        'units': [{'uom': 'ks', 'qty': '2'}], 'split': split, 'pick_area': area, 'help': help,
        'pickers': help ? ['Kolega'] : <String>[],
      };

  FakeServer parts() => sheet()
    ..pickRows = [
      row(21, 5, 'VY-P1', 40, '1.000', part: true),
      row(22, 5, 'VY-P1', 41, '1.000', part: true),
      row(23, 5, 'VY-P1', 40, '1.000', part: true, area: 'B'),
      row(24, 5, 'VY-P1', 41, '1.000', part: true, area: 'B'),
      row(31, 6, 'VY-H1', 40, '1.000'),
      row(32, 6, 'VY-H1', 41, '1.000'),
    ]
    ..orderRows = [card(5, 'VY-P1', split: true), card(5, 'VY-P1', split: true, area: 'B'), card(6, 'VY-H1', help: true)]
    ..docNos.addAll({5: 'VY-P1', 6: 'VY-H1'}); // remembered from the list, like the server knows them

  testWidgets('paper test 18.12. 06:44–06:56: the parts of an order and the helper order', (tester) async {
    final s = await FieldSession.start(tester, 'papierový test 18.12. — časti', parts());
    await s.tap('menu.pick');

    await s.step('06:44-06:45', 'main part: new label …0071, location, item, Potvrdiť, Dokončiť neskôr', () async {
      await s.tap('pick.order.5.');
      await s.scan('000000000000000071');
      expect(s.sent('open_parcel').single, containsPair('pick_area', ''));
      await s.scan('A-01-02');
      await s.scan('8580000000001');
      await s.tap('pick.confirm');
      await s.answer('yes');
      await s.tap('pick.finish_later');
      expect(find.byKey(const Key('pick.order.5.B')), findsOneWidget);
    });

    // not in the model: 06:46 Dokončiť neskôr in part B — no parcel of the part is open, today that strip is not shown
    await s.step('06:45-06:46', 'part B: the label …0071 of the main part is refused; back', () async {
      await s.tap('pick.order.5.B');
      await s.scan('000000000000000071');
      expect(s.message, 'Tento balík patrí inej časti výdajky — použi štítok svojej časti');
      expect(find.byKey(const Key('pick.finish_later')), findsNothing, reason: 'no parcel of part B is open');
      await s.back();
      expect(s.sent('open_parcel'), hasLength(1));
      expect(s.sent('reopen_parcel'), isEmpty);
    });

    await s.step('06:50-06:51', 'part B again: …0071 refused, back; the main part: …0071 continues, the second line, '
        'Uzavrieť balík', () async {
      await s.tap('pick.order.5.B');
      await s.scan('000000000000000071');
      expect(s.message, 'Tento balík patrí inej časti výdajky — použi štítok svojej časti');
      await s.back();
      await s.tap('pick.order.5.');
      await s.scan('000000000000000071');
      expect(s.sent('open_parcel'), hasLength(1), reason: 'the label of the open parcel opened another one');
      await s.scan('B-05-01');
      await s.scan('8580000000099');
      await s.tap('pick.confirm');
      await s.answer('yes');
      await s.tap('pick.close_parcel');
      expect(s.server.parcels['000000000000000071']!['status'], 'closed');
    });

    await s.step('06:52', 'helper order („Pomôcť — robí ju Kolega“): the closed …0071 belongs to VY-P1; new label …0088',
        () async {
      expect(find.textContaining('Pomôcť — robí ju Kolega'), findsOneWidget);
      await s.tap('pick.order.6');
      await s.scan('000000000000000071');
      expect(s.message, 'Balík …0071 patrí výdajke VY-P1');
      await s.scan('000000000000000088');
      expect(s.sent('open_parcel').last, containsPair('sscc', '000000000000000088'));
      expect(s.prompt, 'Naskenuj miesto A-01-02');
    });

    await s.step('06:52-06:53', 'the place of another line and the wanted item there: said at once; the right place, '
        'item, Potvrdiť, question: Nie, je to inak', () async {
      await s.scan('B-05-01');
      expect(s.message, 'Najprv iný riadok dokladu: FIL-200');
      // in the record the reader let Potvrdiť go and the server refused it (insufficient_stock); today said at once
      await s.scan('8580000000001');
      expect(s.message, 'Na B-05-01 BRZ-100 podľa evidencie nie je. Naskenuj A-01-02.');
      await s.scan('A-01-02');
      await s.scan('8580000000001');
      await s.tap('pick.confirm');
      await s.answer('no');
      expect(s.sent('pick'), hasLength(3));
    });

    await s.step('06:53-06:55', 'a wrong place, the right one, item, Potvrdiť, „Áno, sedí to“; Uzavrieť balík', () async {
      await s.scan('NEZARADENE');
      expect(s.message, 'Na NEZARADENE FIL-200 podľa evidencie nie je. Naskenuj B-05-01.');
      expect(s.prompt, 'Naskenuj miesto B-05-01', reason: 'a wrong place was taken');
      await s.scan('B-05-01');
      await s.scan('8580000000099');
      await s.tap('pick.confirm');
      await s.answer('yes');
      await s.tap('pick.close_parcel');
      expect(s.server.parcels['000000000000000088']!['status'], 'closed');
    });

    await s.step('06:55-06:56', 'part B: new label …0118, both lines, Uzavrieť balík; OBNOVIŤ, back', () async {
      await s.tap('pick.order.5.B');
      await s.scan('000000000000000118');
      expect(s.sent('open_parcel').last, containsPair('pick_area', 'B'));
      await s.scan('A-01-02');
      await s.scan('8580000000001');
      await s.tap('pick.confirm');
      await s.answer('yes');
      await s.scan('B-05-01');
      await s.scan('8580000000099');
      await s.tap('pick.confirm');
      await s.answer('yes');
      await s.tap('pick.close_parcel');
      expect(s.server.parcels['000000000000000118']!['status'], 'closed');
      expect(s.server.pickRows, isEmpty);
      await s.back();
      expect(find.byKey(const Key('menu.pick')), findsOneWidget);
    });
    expect(s.server.refused, 0, reason: 'the server refused a step: ${s.server.lastRefusal}');
  });
}
