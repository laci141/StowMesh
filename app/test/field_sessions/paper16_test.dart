import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import '../fake_server.dart';
import 'field_session.dart';

/// The first paper test (16.12.2026 evening, the manager on the phone camera, 18:59–19:36, record 1216_1859): a
/// run taken, the menu tiles tapped many times before Picking opened, three orders with parcels from the printed
/// sheet — a neighbouring place, "+"/"−" over the task, an item picked at a place where the system has none (the
/// server refused it after Confirm), a place scanned instead of the label, a wrong item, the label of the closed
/// parcel of the order before, a part picked twice and the rest not found — then counting a place where the count
/// did not match the stock (counted once more), and the language switched to English and back.
void main() {
  Map<String, Object?> row(int task, int order, String doc, int item, String qty) => {
        'task_id': task, 'order_id': order, 'erp_doc_no': doc, 'item_id': item,
        'sku': item == 40 ? 'BRZ-100' : 'FIL-200', 'item_name': item == 40 ? 'Brzdové platničky' : 'Olejový filter',
        'uom': 'ks', 'location_id': item == 40 ? 101 : 102, 'place_code': item == 40 ? 'A-01-02' : 'B-05-01',
        'location_code': item == 40 ? 'A-01-02' : 'B-05-01', 'qty_to_pick': qty, 'later_at': null,
      };

  FakeServer sheet() => FakeServer()..strictFilters = true
    ..userCommands = [
      'pick', 'pick_later', 'pick_short', 'open_parcel', 'close_parcel', 'reopen_parcel', 'take_next_run',
      'count_scan', 'finish_location',
    ]
    ..itemPlaces = {40: {101}, 41: {102}}
    ..stock = [
      FakeServer.stockRow(201, 40, 'A-01-02', 'A-01-02', '9.000'),
      FakeServer.stockRow(202, 41, 'B-05-01', 'B-05-01', '9.000'),
    ]
    ..pickRows = [
      row(7, 3, 'VY-P1', 40, '1.000'),
      row(8, 3, 'VY-P1', 41, '1.000'),
      row(9, 4, 'VY-P2', 40, '1.000'),
      row(10, 5, 'VY-P3', 40, '4.000'),
    ];

  testWidgets('paper test 16.12.: a run, three orders with parcels, counting with a check, language', (tester) async {
    final s = await FieldSession.start(tester, 'papierový test 16.12.', sheet());

    await s.step('18:59', 'My run: take the next run', () async {
      await s.tap('menu.run');
      await s.tap('run.take');
      expect(s.sent('take_next_run'), hasLength(1));
    });

    await s.step('19:03-19:06', 'Späť to the menu; Picking, Tag store, My run touched a dozen times while scrolling, '
        'then Picking', () async {
      await s.tapIcon(Icons.arrow_back);
      for (var i = 0; i < 3; i++) {
        await tester.drag(find.byType(Scrollable).first, const Offset(0, -300));
        await tester.pumpAndSettle();
        await tester.drag(find.byType(Scrollable).first, const Offset(0, 300));
        await tester.pumpAndSettle();
      }
      expect(find.byKey(const Key('menu.pick')), findsOneWidget, reason: 'a scroll opened a screen');
      await s.tap('menu.pick');
      expect(find.byKey(const Key('pick.order.3')), findsOneWidget, reason: 'one tap on Picking did not open it');
    });

    await s.step('19:09', 'issue P1, label from the sheet → new parcel', () async {
      await s.tap('pick.order.3');
      await s.scan('000000000000000057');
      expect(s.sent('open_parcel'), hasLength(1));
      expect(s.prompt, 'Naskenuj miesto A-01-02');
    });

    await s.step('19:13', 'neighbouring location', () async {
      await s.scan('A-01-03');
      expect(s.message, 'Na A-01-03 BRZ-100 podľa evidencie nie je. Naskenuj A-01-02.');
      expect(s.prompt, 'Naskenuj miesto A-01-02');
    });

    await s.step('19:17', 'right location, item, „+“ „+“ „−“ „+“ on a 1 pc task, Potvrdiť, question: Áno', () async {
      await s.scan('A-01-02');
      await s.scan('8580000000001');
      for (final i in [Icons.add, Icons.add, Icons.remove, Icons.add]) {
        await s.tapIcon(i);
      }
      expect(s.qty(), '1', reason: 'more than the task was let through');
      await s.tap('pick.confirm');
      await s.answer('yes');
      expect(s.sent('pick').single, containsPair('qty', '1'));
    });

    await s.step('19:18', 'item at a location where the system does not record it — the server refused it after Potvrdiť', () async {
      await s.scan('A-01-02'); // FIL-200 is not there
      expect(s.message, 'Na A-01-02 FIL-200 podľa evidencie nie je. Naskenuj B-05-01.');
      await s.scan('8580000000099');
      expect(s.sent('pick'), hasLength(1), reason: 'a pick at a place without the item was sent');
      expect(s.prompt, 'Naskenuj miesto B-05-01');
    });

    await s.step('19:21', 'right location, item, Potvrdiť, Áno → done, Uzavrieť balík', () async {
      await s.scan('B-05-01');
      await s.scan('8580000000099');
      await s.tap('pick.confirm');
      await s.answer('yes');
      await s.tap('pick.close_parcel');
      expect(s.server.parcels['000000000000000057']!['status'], 'closed');
      expect(find.byKey(const Key('pick.order.3')), findsNothing);
    });

    await s.step('19:22', 'issue P2: a location instead of the label', () async {
      await s.tap('pick.order.4');
      await s.scan('A-01-02');
      expect(s.message, 'A-01-02 nie je štítok balíka (18 číslic)');
      expect(s.prompt, 'Naskenuj štítok balíka');
      expect(s.sent('open_parcel'), hasLength(1));
    });

    await s.step('19:23', 'label, location, a foreign item, the right item, Potvrdiť, Uzavrieť balík', () async {
      await s.scan('000000000000000033');
      await s.scan('A-01-02');
      await s.scan('8580000000099');
      expect(s.message, 'Iný artikel: 8580000000099');
      expect(s.sent('pick'), hasLength(2));
      await s.scan('8580000000001');
      await s.tap('pick.confirm');
      await s.answer('yes');
      await s.tap('pick.close_parcel');
      expect(s.server.parcels['000000000000000033']!['status'], 'closed');
    });

    await s.step('19:25', 'issue P3: label of the closed parcel of P2, then a new label', () async {
      await s.tap('pick.order.5');
      await s.scan('000000000000000033');
      expect(s.message, 'Balík …0033 patrí výdajke VY-P2');
      expect(s.prompt, 'Naskenuj štítok balíka');
      await s.scan('000000000000000064');
      expect(s.server.parcels['000000000000000064']!['status'], 'open');
      expect(s.prompt, 'Naskenuj miesto A-01-02');
    });

    await s.step('19:26', 'task 4 pcs: 2 pcs, then 1 pc, the rest Nenašiel som, Uzavrieť balík', () async {
      await s.scan('A-01-02');
      await s.scan('8580000000001');
      expect(s.qty(), '4');
      await s.tapIcon(Icons.remove);
      await s.tapIcon(Icons.remove);
      await s.tap('pick.confirm');
      await s.answer('yes');
      expect(s.sent('pick').last, containsPair('qty', '2'));
      expect(s.prompt, 'Naskenuj miesto A-01-02', reason: '2 pieces are still left at the place');
      await s.scan('A-01-02');
      await s.scan('8580000000001');
      expect(s.qty(), '2');
      await s.tapIcon(Icons.remove);
      await s.tap('pick.confirm');
      await s.answer('yes');
      expect(s.sent('pick').last, containsPair('qty', '1'));
      await s.tap('pick.short');
      await s.answer('yes');
      expect(s.sent('pick_short'), hasLength(1));
      await s.tap('pick.close_parcel');
      expect(s.server.parcels['000000000000000064']!['status'], 'closed');
    });

    await s.nothingLost();

    await s.step('19:28', 'Stock count: location, item 2 pcs (system has 3), Miesto spočítané → 2 pcs once more', () async {
      s.server
        ..countCheck = true
        ..entries.removeWhere((e) => e['tag_code'] != null);
      await s.back();
      await s.tap('menu.count');
      await s.scan('A-01-02');
      await s.scan('8580000000001');
      await s.tester.enterText(find.byKey(const Key('count.qty')), '2');
      await tester.pumpAndSettle();
      await s.tap('count.confirm');
      await s.tap('count.finish');
      expect(s.message, startsWith('Počet nesedí so stavom: '));
      await s.tap('count.check.40');
      expect(find.text('2 ks'), findsNothing, reason: 'the check count must be blind');
      await s.tester.enterText(find.byKey(const Key('count.qty')), '2');
      await tester.pumpAndSettle();
      await s.tap('count.check_btn');
      expect(s.sent('count_scan').last, containsPair('mode', 'check'));
      expect(s.message, 'Miesto A-01-02 je spočítané');
    });

    await s.step('19:35', 'language SK → English → Slovenčina; logged out, name and PIN on the keypad again', () async {
      await s.back();
      await s.tap('lang.button');
      await s.tap('lang.en');
      expect(find.text('Picking'), findsOneWidget);
      await s.tap('lang.button');
      await s.tap('lang.sk');
      expect(find.text('Vychystávanie'), findsOneWidget);
      await s.tap('home.menu');
      await s.tap('home.logout');
      expect(find.byKey(const Key('login.button')), findsOneWidget);
      await tester.enterText(find.byKey(const Key('login.login')), 'jano');
      await s.tap('login.pin');
      for (final d in '1234'.split('')) {
        await s.tap('login.key.$d');
      }
      await s.tap('login.button');
      expect(find.byKey(const Key('menu.pick')), findsOneWidget);
      expect(find.text('Vychystávanie'), findsOneWidget, reason: 'the language changed with the new login');
    });
  });
}
