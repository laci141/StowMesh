import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import '../fake_server.dart';
import 'field_session.dart';

/// The dry run of the paper test (16.12.2026 late evening, the manager on the phone camera, 22:48–23:22, record
/// 1216_2248): the session ended, the update tried three times on the login screen, name and PIN on the keypad;
/// three orders from the printed sheet — an item before its place, a place instead of the label (twice), left
/// unfinished and the app updated, then a neighbouring place, a foreign item, a quantity lowered with "−"; the
/// menu tiles touched while scrolling.
void main() {
  Map<String, Object?> row(int task, int order, String doc, int item, String qty) => {
        'task_id': task, 'order_id': order, 'erp_doc_no': doc, 'item_id': item,
        'sku': item == 40 ? 'BRZ-100' : 'FIL-200', 'item_name': item == 40 ? 'Brzdové platničky' : 'Olejový filter',
        'uom': 'ks', 'location_id': item == 40 ? 101 : 102, 'place_code': item == 40 ? 'A-01-02' : 'B-05-01',
        'location_code': item == 40 ? 'A-01-02' : 'B-05-01', 'qty_to_pick': qty, 'later_at': null,
      };

  FakeServer sheet() => FakeServer()..strictFilters = true
    ..userCommands = ['pick', 'pick_later', 'pick_short', 'open_parcel', 'close_parcel', 'reopen_parcel']
    ..itemPlaces = {40: {101}, 41: {102}}
    ..stock = [
      FakeServer.stockRow(201, 40, 'A-01-02', 'A-01-02', '9.000'),
      FakeServer.stockRow(202, 41, 'B-05-01', 'B-05-01', '9.000'),
    ]
    ..pickRows = [
      row(7, 3, 'VY-P1', 40, '1.000'),
      row(8, 3, 'VY-P1', 41, '1.000'),
      row(9, 4, 'VY-P2', 40, '1.000'),
      row(10, 4, 'VY-P2', 41, '1.000'),
      row(11, 5, 'VY-P3', 40, '3.000'),
    ];

  testWidgets('dry run of the paper test 16.12.: login after the night, three orders by the camera, an update between',
      (tester) async {
    final s = await FieldSession.start(tester, 'papierový test nanečisto 16.12.', sheet());

    Future<void> scrollMenu() async {
      await tester.drag(find.byType(Scrollable).first, const Offset(0, -300));
      await tester.pumpAndSettle();
      await tester.drag(find.byType(Scrollable).first, const Offset(0, 300));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('menu.pick')), findsOneWidget, reason: 'a scroll opened a screen');
    }

    await s.step('22:48-22:52', 'the session ended: the login screen, AKTUALIZOVAŤ three times', () async {
      s.server.session = null;
      s.server.appOffer = {'version': '9.0.0+1', 'sha256': 'abc248', 'size': s.server.apk.length};
      await s.tap('menu.pick');
      expect(find.byKey(const Key('login.button')), findsOneWidget, reason: 'an ended session did not ask for the PIN');
      for (var i = 0; i < 3; i++) {
        expect(await s.update(), ['abc248']);
      }
      s.server.appOffer = null;
    });

    await s.step('22:53', 'name and PIN on the keypad, PRIHLÁSIŤ, Vychystávanie', () async {
      await tester.enterText(find.byKey(const Key('login.login')), 'jano');
      await s.tap('login.pin');
      for (final d in '1234'.split('')) {
        await s.tap('login.key.$d');
      }
      await s.tap('login.button');
      if (find.byKey(const Key('menu.pick')).evaluate().isNotEmpty) await s.tap('menu.pick');
      expect(find.byKey(const Key('pick.order.3')), findsOneWidget);
    });

    await s.step('22:54-22:57', 'P1: label, place, item, Potvrdiť, Áno', () async {
      await s.tap('pick.order.3');
      await s.scan('000000000000000019');
      expect(s.sent('open_parcel'), hasLength(1));
      await s.scan('A-01-02');
      await s.scan('8580000000001');
      await s.tap('pick.confirm');
      await s.answer('yes');
      expect(s.sent('pick').single, containsPair('qty', '1'));
    });

    await s.step('22:57-23:00', 'the item before its place → told; place, item, Potvrdiť, Áno; Uzavrieť balík', () async {
      await s.scan('8580000000099');
      expect(s.message, 'To je artikel. Najprv naskenuj miesto B-05-01, potom artikel');
      expect(s.sent('pick'), hasLength(1));
      await s.scan('B-05-01');
      await s.scan('8580000000099');
      await s.tap('pick.confirm');
      await s.answer('yes');
      await s.tap('pick.close_parcel');
      expect(s.server.parcels['000000000000000019']!['status'], 'closed');
      expect(find.byKey(const Key('pick.order.3')), findsNothing);
    });

    await s.step('23:00', 'P2: a place instead of the label, twice', () async {
      await s.tap('pick.order.4');
      for (var i = 0; i < 2; i++) {
        await s.scan('A-01-02');
        expect(s.message, 'A-01-02 nie je štítok balíka (18 číslic)');
      }
      expect(s.prompt, 'Naskenuj štítok balíka');
      expect(s.sent('open_parcel'), hasLength(1));
    });

    await s.step('23:11', 'Späť to the list and to the menu; tiles touched while scrolling', () async {
      await s.tapIcon(Icons.arrow_back);
      expect(find.byKey(const Key('pick.order.4')), findsOneWidget, reason: 'the order went off the list');
      await s.tapIcon(Icons.arrow_back);
      await scrollMenu();
    });

    await s.step('23:13-23:14', 'the app started again; AKTUALIZOVAŤ on the menu twice', () async {
      s.server.appOffer = {'version': '9.0.0+2', 'sha256': 'abc249', 'size': s.server.apk.length};
      await s.tap('home.menu'); // the start asks the server for a newer version; here the menu does it
      await s.tap('home.check_update');
      await tester.pumpAndSettle(const Duration(seconds: 10));
      expect(await s.update(), ['abc249']);
      expect(await s.update(), ['abc249']);
      s.server.appOffer = null;
    });

    await s.step('23:16-23:17', 'P2 again: label, place, item, Potvrdiť; a neighbouring place, the item before its place, '
        'the place, a foreign item, the right one, Potvrdiť; Uzavrieť balík', () async {
      await s.tap('menu.pick');
      await s.tap('pick.order.4');
      await s.scan('000000000000000057');
      expect(s.sent('open_parcel'), hasLength(2));
      await s.scan('A-01-02');
      await s.scan('8580000000001');
      await s.tap('pick.confirm');
      await s.answer('yes');
      await s.scan('A-01-03');
      expect(s.message, 'Na A-01-03 FIL-200 podľa evidencie nie je. Naskenuj B-05-01.');
      await s.scan('8580000000099');
      expect(s.message, 'To je artikel. Najprv naskenuj miesto B-05-01, potom artikel');
      await s.scan('B-05-01');
      await s.scan('8580000000001');
      expect(s.message, 'Iný artikel: 8580000000001');
      expect(s.sent('pick'), hasLength(3));
      await s.scan('8580000000099');
      await s.tap('pick.confirm');
      await s.answer('yes');
      await s.tap('pick.close_parcel');
      expect(s.server.parcels['000000000000000057']!['status'], 'closed');
    });

    await s.step('23:18', 'P3: label, place, item, "−" 3 → 2, Potvrdiť; the last piece; Uzavrieť balík; Späť', () async {
      await s.tap('pick.order.5');
      await s.scan('000000000000000026');
      await s.scan('A-01-02');
      await s.scan('8580000000001');
      expect(s.qty(), '3');
      await s.tapIcon(Icons.remove);
      await s.tap('pick.confirm');
      await s.answer('yes');
      expect(s.sent('pick').last, containsPair('qty', '2'));
      await s.scan('A-01-02');
      await s.scan('8580000000001');
      expect(s.qty(), '1');
      await s.tap('pick.confirm');
      await s.answer('yes');
      await s.tap('pick.close_parcel');
      expect(s.server.parcels['000000000000000026']!['status'], 'closed');
      expect(find.byKey(const Key('pick.order.5')), findsNothing);
      if (find.byKey(const Key('menu.pick')).evaluate().isEmpty) await s.tapIcon(Icons.arrow_back);
    });

    await s.step('23:20', 'Príjem, Presun nálepiek touched while scrolling the menu', () async {
      await scrollMenu();
    });

    await s.nothingLost();
  });
}
