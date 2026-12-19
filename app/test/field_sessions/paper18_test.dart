import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import '../fake_server.dart';
import 'field_session.dart';

/// The second paper test (18.12.2026 morning, the manager on the phone camera, 06:20–08:16, record 1218_0527): the
/// printed test sheet. Finish later before anything was picked and back with the same label, the order opened and
/// left again and again, a new label while the parcel was open, "Close" in the middle and the label scanned again
/// (open again), the order overview with its parcels, a place of another line and the way back, an item while the
/// place was wanted, a critical quantity, "it is otherwise" on the question, the whole line "nothing here" with a
/// reason, the label of another order's parcel — and at the end the parcel check of the closed parcel, first with
/// nothing scanned. (Parts of an order and the helper order: spec_pick_test V-D1…V-D5.)
void main() {
  Map<String, Object?> row(int task, int order, String doc, int item, String qty,
          {int priority = 50, bool critical = false}) =>
      {
        'task_id': task, 'order_id': order, 'erp_doc_no': doc, 'item_id': item,
        'sku': item == 40 ? 'BRZ-100' : 'FIL-200', 'item_name': item == 40 ? 'Brzdové platničky' : 'Olejový filter',
        'uom': 'ks', 'location_id': item == 40 ? 101 : 102, 'place_code': item == 40 ? 'A-01-02' : 'B-05-01',
        'location_code': item == 40 ? 'A-01-02' : 'B-05-01', 'qty_to_pick': qty, 'later_at': null,
        'priority': priority, 'critical': critical,
      };

  FakeServer sheet() => FakeServer()..strictFilters = true
    ..userCommands = [
      'pick', 'pick_later', 'pick_short', 'open_parcel', 'close_parcel', 'reopen_parcel', 'finish_parcel_check',
    ]
    ..itemPlaces = {40: {101}, 41: {102}}
    ..stock = [
      FakeServer.stockRow(201, 40, 'A-01-02', 'A-01-02', '20.000'),
      FakeServer.stockRow(202, 41, 'B-05-01', 'B-05-01', '20.000'),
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

    await s.step('06:28', 'Q1: a new label while …0033 is open → Uzavrieť, new parcel; the label once more', () async {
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

    await s.step('06:39', 'item instead of the location, then the location, Dokončiť neskôr', () async {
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

    await s.step('06:42', 'last item, Potvrdiť, Uzavrieť balík', () async {
      await s.scan('A-01-02');
      await s.scan('8580000000001');
      await s.tap('pick.confirm');
      await s.answer('yes');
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
}
