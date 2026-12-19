import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import '../fake_server.dart';
import 'field_session.dart';

/// Field test #70 (18.12.2026, the picker on ZEBRA-01, 12:34–12:56, record 1218_1135 from 12:34): the session ended,
/// "Update", the PIN typed on the reader's keys under a wrong name refused twice, then a priority order with a note, the whole line "nothing here" with a reason, a neighbouring place twice, more typed than the place
/// has, "Not found" → "back, I keep looking", Later, then Back on the last item: "Don't save" slipped, the next tap hit
/// Confirm — the order was done and left with its parcel open (lost from the list: R2). The second order: Finish
/// later, back to it, a new label while the old parcel was open, an item code of another item, the item scanned while
/// the place was wanted, "Not found" without a reason; between them a colleague's order helped on (its help card:
/// spec_pick_test V-D5).
void main() {
  Map<String, Object?> row(int task, int order, String doc, int item, String qty, {int priority = 50}) => {
        'task_id': task, 'order_id': order, 'erp_doc_no': doc, 'item_id': item,
        'sku': item == 40 ? 'BRZ-100' : 'FIL-200', 'item_name': item == 40 ? 'Brzdové platničky' : 'Olejový filter',
        'uom': 'ks', 'location_id': item == 40 ? 101 : 102, 'place_code': item == 40 ? 'A-01-02' : 'B-05-01',
        'location_code': item == 40 ? 'A-01-02' : 'B-05-01', 'qty_to_pick': qty, 'later_at': null,
        'priority': priority,
      };

  FakeServer orders() => FakeServer()..strictFilters = true
    ..askAfterPick = null
    ..itemPlaces = {40: {101}, 41: {102}}
    ..stock = [
      FakeServer.stockRow(201, 40, 'A-01-02', 'A-01-02', '9.000'),
      FakeServer.stockRow(202, 41, 'B-05-01', 'B-05-01', '1.000'),
    ]
    ..shortReasons = [
      {'code': 'POSKODENE', 'name': 'Poškodené'},
      {'code': 'WRONG', 'name': 'Zlý tovar na mieste'},
    ]
    ..orderNotes[3] = 'Poistky zabaliť zvlášť'
    ..pickRows = [
      row(7, 3, 'VY-R2', 40, '8.000', priority: 90),
      row(8, 3, 'VY-R2', 41, '1.000', priority: 90),
      row(9, 4, 'VY-R1', 40, '1.000'),
      row(10, 4, 'VY-R1', 41, '2.000'),
      row(11, 5, 'VY-H1', 40, '1.000'), // a colleague's order helped on (the help card itself: spec_pick_test V-D5)
      row(12, 5, 'VY-H1', 41, '1.000'),
    ];

  testWidgets('field test #70: priority order, nothing here with a reason, Back on the last item; finish later',
      (tester) async {
    final s = await FieldSession.start(tester, 'skúška #70', orders());

    await s.step('12:34-12:36', 'the session ended → login; AKTUALIZOVAŤ; the PIN on the reader\'s keys under a '
        'wrong name refused twice; the name corrected, the PIN → the menu', () async {
      s.server.session = null;
      s.server.appOffer = {'version': '9.0.0+1', 'sha256': 'abc170', 'size': s.server.apk.length};
      await s.tap('menu.pick');
      expect(find.byKey(const Key('login.button')), findsOneWidget);
      expect(await s.update(), ['abc170']);
      s.server.appOffer = null;
      await tester.enterText(find.byKey(const Key('login.login')), 'peter');
      for (var i = 0; i < 2; i++) {
        await s.keysPin('1234');
        expect(find.byKey(const Key('login.error')), findsOneWidget, reason: 'a wrong name said nothing');
        expect(s.server.logins.last['pin'], '1234', reason: 'the reader\'s keys did not type the PIN');
      }
      await s.tap('login.login');
      await tester.enterText(find.byKey(const Key('login.login')), 'jano');
      await s.keysPin('1234');
      expect(find.byKey(const Key('menu.pick')), findsOneWidget, reason: 'the right name and PIN did not log in');
    });
    await s.tap('menu.pick');

    await s.step('12:40', 'priority issue R2: note, ROZUMIEM, label', () async {
      expect(find.text('PRIORITA'), findsWidgets);
      await s.tap('pick.order.3');
      expect(find.text('Poistky zabaliť zvlášť'), findsWidgets);
      await s.scan('000000000000000155');
      expect(s.sent('open_parcel'), isEmpty, reason: 'a scan went past the note');
      await s.tap('pick.note_ok');
      await s.scan('000000000000000155');
      expect(s.prompt, 'Naskenuj miesto A-01-02');
    });

    await s.step('12:41', '8 pcs: „−“ down to 0 → NIČ TU NIE JE, reason Poškodené', () async {
      await s.scan('A-01-02');
      await s.scan('8580000000001');
      for (var i = 0; i < 8; i++) {
        await s.tapIcon(Icons.remove);
      }
      expect(s.qty(), '0');
      await s.tap('pick.nothing_here');
      await s.tap('pick.short_reason.POSKODENE');
      expect(s.sent('pick_short').single, containsPair('short_reason', 'POSKODENE'));
      expect(s.sent('pick'), isEmpty);
      expect(s.prompt, 'Naskenuj miesto B-05-01');
    });

    await s.step('12:41', 'neighbouring location twice', () async {
      for (var i = 0; i < 2; i++) {
        await s.scan('A-01-03');
        expect(s.message, 'Na A-01-03 FIL-200 podľa evidencie nie je. Naskenuj B-05-01.');
      }
    });

    await s.step('12:43', 'Nenašiel som → „Späť, hľadám ďalej“, then Neskôr', () async {
      await s.scan('B-05-01');
      await s.scan('8580000000099');
      await s.tap('pick.short');
      await s.answer('no');
      expect(s.sent('pick_short'), hasLength(1), reason: '"back, I keep looking" wrote a shortage');
      await s.tap('pick.later');
      expect(s.prompt, contains('B-05-01'), reason: 'the only place left is offered again');
    });

    await s.step('12:42', 'typed 2 pcs, the location has 1 for the task → Potvrdiť', () async {
      if (s.prompt.startsWith('Naskenuj miesto')) await s.scan('B-05-01');
      await s.scan('8580000000099');
      await tester.enterText(find.byKey(const Key('pick.qty')), '2');
      await tester.pump();
      await s.tap('pick.confirm');
      expect(s.message, 'Z tohto miesta treba vziať najviac 1 ks');
      expect(s.sent('pick'), isEmpty);
      await s.tapIcon(Icons.remove);
      expect(s.qty(), '1');
    });

    // not in the model: 12:44 ask.no.zone — logged beside „Neukladať“ just before the tap on Potvrdiť (R2); the person
    // ended with Potvrdiť, which is what the step does
    await s.step('12:44', 'Späť on the last piece: „Neukladať“ did not register, the next tap hit Potvrdiť 1 ks (R2)',
        () async {
      await s.back();
      expect(find.text('Potvrdiť 1 ks pred prerušením?'), findsOneWidget);
      await s.answer('yes');
      expect(s.sent('pick'), hasLength(1));
      expect(find.byKey(const Key('pick.close_parcel')), findsOneWidget, reason: 'the done order left, parcel open');
      expect(find.text('Uzavri balík …0155'), findsOneWidget);
    });

    await s.step('12:44', 'left anyway (Späť → Neskôr): the issue stays on the list until the parcel is closed', () async {
      await s.back();
      await s.answer('no');
      expect(find.textContaining('hotová · uzavri balík …0155'), findsOneWidget);
    });

    await s.step('12:45', 'label on the list, issue R1, label, 1 pc, Dokončiť neskôr', () async {
      await s.scan('000000000000000155');
      expect(s.snack, 'To je štítok balíka. Najprv ťukni na výdajku, štítok naskenuj až v nej');
      await s.tap('pick.order.4');
      await s.scan('000000000000000162');
      await s.scan('A-01-02');
      await s.scan('8580000000001');
      await s.tap('pick.confirm');
      await s.tap('pick.finish_later');
      expect(find.textContaining('rozrobená · balík …0162'), findsOneWidget);
    });

    await s.step('12:47-12:50', 'the colleague\'s order: new label …0179, place, item, Potvrdiť, „Áno, sedí to“; place, '
        'another item → said so, the right one, Potvrdiť, Uzavrieť balík', () async {
      s.server.askAfterPick = {'question': 'empty', 'location_id': 101, 'item_id': 40};
      await s.tap('pick.order.5');
      await s.scan('000000000000000179');
      await s.scan('A-01-02');
      await s.scan('8580000000001');
      await s.tap('pick.confirm');
      await s.answer('yes');
      s.server.askAfterPick = null;
      await s.scan('B-05-01');
      await s.scan('8580000000001');
      expect(s.message, contains('8580000000001'), reason: 'another item was not named');
      await s.scan('8580000000099');
      await s.tap('pick.confirm');
      await s.tap('pick.close_parcel');
      expect(s.server.parcels['000000000000000179']!['status'], 'closed');
      expect(find.byKey(const Key('pick.order.5')), findsNothing);
    });

    await s.step('12:50', 'back to R1, a new label while …0162 is open → Uzavrieť, new parcel', () async {
      await s.tap('pick.order.4');
      await s.scan('000000000000000186');
      expect(find.text('Balík …0162 je ešte otvorený. Uzavrieť ho a pokračovať do nového?'), findsOneWidget);
      await s.answer('yes');
      expect(s.server.parcels['000000000000000162']!['status'], 'closed');
      expect(s.server.parcels['000000000000000186']!['status'], 'open');
      expect(s.prompt, 'Naskenuj miesto B-05-01');
    });

    await s.step('12:51', 'a foreign EAN and the code of another item, then the right one; 1 of 2 pcs', () async {
      await s.scan('B-05-01');
      await s.scan('8591686075038');
      expect(s.message, contains('8591686075038'));
      await s.scan('BRZ-100');
      expect(s.message, contains('BRZ-100'));
      await s.scan('8580000000099');
      await s.tapIcon(Icons.remove);
      await s.tap('pick.confirm');
      expect(s.sent('pick'), hasLength(5), reason: 'R2 1 pc, R1 1 pc, the colleague\'s order 2, now 1 of 2');
    });

    await s.step('12:53', 'item again while a location is expected (2×)', () async {
      for (var i = 0; i < 2; i++) {
        await s.scan('8580000000099');
        expect(s.message, 'To je artikel. Najprv naskenuj miesto B-05-01, potom artikel');
      }
    });

    await s.step('12:54', 'the rest: Nenašiel som, Nahlásiť, BEZ DÔVODU, Uzavrieť balík', () async {
      await s.scan('B-05-01');
      await s.scan('8580000000099');
      await s.tap('pick.short');
      await s.answer('yes');
      await s.tap('pick.short_reason.none');
      expect(s.sent('pick_short').last.containsKey('short_reason'), isFalse);
      await s.tap('pick.close_parcel');
      expect(s.server.parcels['000000000000000186']!['status'], 'closed');
      expect(find.byKey(const Key('pick.order.4')), findsNothing);
    });

    await s.step('12:54', 'issue R2 is still on the list with an open parcel: tap, Uzavrieť balík', () async {
      await s.tap('pick.order.3');
      expect(find.text('Poistky zabaliť zvlášť'), findsWidgets, reason: 'the note is for packing too');
      await s.tap('pick.note_ok');
      await s.tap('pick.close_parcel');
      expect(s.server.parcels['000000000000000155']!['status'], 'closed');
    });

    await s.nothingLost();

    await s.step('12:55', 'back to the menu, Zaskladnenie → opens, back', () async {
      await s.back();
      await s.tap('menu.putaway');
      expect(find.byKey(const Key('menu.putaway')), findsNothing, reason: 'putaway did not open');
      await s.back();
      expect(find.byKey(const Key('menu.putaway')), findsOneWidget);
    });
  });
}
