import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

import '../fake_server.dart';
import 'field_session.dart';

/// Field test #67 (17.12.2026, the picker on ZEBRA-01, 12:23–13:08, record 1217_1159): four orders. Then: a
/// neighbouring place, "+"/"−" back and forth, wrong items with Enter, a part picked and the rest "not found",
/// "Close" pressed to interrupt (an empty parcel closed), and labels of closed parcels scanned eleven times
/// ("this parcel belongs to another order or is closed") — the order could not go on.
void main() {
  Map<String, Object?> row(int task, int order, String doc, int item, String qty) => {
        'task_id': task, 'order_id': order, 'erp_doc_no': doc, 'item_id': item,
        'sku': item == 40 ? 'BRZ-100' : 'FIL-200', 'item_name': item == 40 ? 'Brzdové platničky' : 'Olejový filter',
        'uom': 'ks', 'location_id': item == 40 ? 101 : 102, 'place_code': item == 40 ? 'A-01-02' : 'B-05-01',
        'location_code': item == 40 ? 'A-01-02' : 'B-05-01', 'qty_to_pick': qty, 'later_at': null,
      };

  FakeServer orders() => FakeServer()..strictFilters = true
    ..itemPlaces = {40: {101}, 41: {102}}
    ..stock = [
      FakeServer.stockRow(201, 40, 'A-01-02', 'A-01-02', '9.000'),
      FakeServer.stockRow(202, 41, 'B-05-01', 'B-05-01', '9.000'),
    ]
    ..pickRows = [
      row(7, 3, 'VY-037', 40, '4.000'),
      row(8, 3, 'VY-037', 41, '1.000'),
      row(9, 4, 'VY-039', 41, '1.000'),
      row(10, 5, 'VY-040', 40, '1.000'),
      row(11, 6, 'VY-038', 40, '1.000'),
      row(12, 6, 'VY-038', 41, '1.000'),
    ];

  testWidgets('field test #67: four orders, a part not found, Close to interrupt, closed labels', (tester) async {
    final s = await FieldSession.start(tester, 'skúška #67', orders());

    Future<void> scrollMenu() async {
      await tester.drag(find.byType(Scrollable).first, const Offset(0, -300));
      await tester.pumpAndSettle();
      await tester.drag(find.byType(Scrollable).first, const Offset(0, 300));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('menu.pick')), findsOneWidget, reason: 'a scroll opened a screen');
    }

    await s.step('11:59-12:01', 'the manager: the session ended, AKTUALIZOVAŤ twice on the login screen, name and PIN '
        'on the keypad; tiles touched while scrolling (Príjem, Presun), Vychystávanie', () async {
      s.server.session = null;
      s.server.appOffer = {'version': '9.0.0+1', 'sha256': 'abc167', 'size': s.server.apk.length};
      await s.tap('menu.pick');
      expect(await s.update(), ['abc167']);
      expect(await s.update(), ['abc167']);
      s.server.appOffer = null;
      await s.tap('login.login');
      await tester.enterText(find.byKey(const Key('login.login')), 'jano');
      await s.tap('login.pin');
      for (final d in '1234'.split('')) {
        await s.tap('login.key.$d');
      }
      await s.tap('login.button');
      await scrollMenu();
      await s.tap('menu.pick');
      expect(find.byKey(const Key('menu.pick')), findsNothing);
    });

    await s.step('12:10', 'the session ended on the pick list → login; the system Back there', () async {
      s.server.session = null;
      await s.tester.drag(find.byType(Scrollable).first, const Offset(0, 500)); // pull to refresh: a server call
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('login.button')), findsOneWidget, reason: 'an ended session did not ask for the PIN');
      await s.back();
    });

    await s.step('12:18-12:23', 'back to the menu, Vychystávanie; the app started again → the login, the PIN on the '
        'reader\'s keys', () async {
      if (find.byKey(const Key('login.button')).evaluate().isEmpty) {
        // Back left the login screen: whatever is shown asks the server again, which sends to the login
        while (find.byKey(const Key('menu.pick')).evaluate().isEmpty &&
            find.byKey(const Key('login.button')).evaluate().isEmpty) {
          await s.back();
        }
        if (find.byKey(const Key('menu.pick')).evaluate().isNotEmpty) await s.tap('menu.pick');
      }
      expect(find.byKey(const Key('login.button')), findsOneWidget, reason: 'the pick list opened without a session');
      expect(s.server.commands, isEmpty, reason: 'something was written without a session');
      // the name typed on the reader's keys into the focused field: no tap in the record
      await tester.enterText(find.byKey(const Key('login.login')), 'jano');
      await s.keysPin('1234');
      expect(find.byKey(const Key('login.button')), findsNothing, reason: 'the PIN on the reader\'s keys did not log in');
    });

    await s.step('12:23-12:26', 'the picker: tiles touched while scrolling (Inventúra, Vratky, Presun, Príjem), '
        'Vychystávanie', () async {
      if (find.byKey(const Key('menu.pick')).evaluate().isEmpty) await s.back();
      await scrollMenu();
      await s.tap('menu.pick');
    });

    await s.step('12:27', 'label on the list, then issue 037 and its label', () async {
      await s.scan('000000000000000070');
      expect(s.snack, 'To je štítok balíka. Najprv ťukni na výdajku, štítok naskenuj až v nej');
      await s.tap('pick.order.3');
      await s.scan('000000000000000070');
      expect(s.prompt, 'Naskenuj miesto A-01-02');
    });

    await s.step('12:28', 'neighbouring location where the records do not have the item', () async {
      await s.scan('A-01-03');
      expect(s.message, 'Na A-01-03 BRZ-100 podľa evidencie nie je. Naskenuj A-01-02.');
      expect(s.prompt, 'Naskenuj miesto A-01-02');
    });

    // the record: 24 taps of „+“ and „−“ in six runs, then POTVRDIŤ 1 ks and „Áno, sedí to“ (earlier written here as
    // 3 pcs and „Nie“ — found by tools/session_coverage.py)
    await s.step('12:29', '„+“ and „−“ round and round, finally 1 pc, Potvrdiť, question: Áno', () async {
      await s.scan('A-01-02');
      await s.scan('8580000000001');
      expect(s.qty(), '4');
      for (final (icon, n) in [
        (Icons.remove, 4), (Icons.add, 3), (Icons.remove, 4), (Icons.add, 2), (Icons.remove, 1),
      ]) {
        for (var i = 0; i < n; i++) {
          await s.tapIcon(icon);
        }
      }
      expect(s.qty(), '1');
      await s.tap('pick.confirm');
      await s.answer('yes');
      expect(s.sent('pick').single, containsPair('qty', '1'));
      expect(s.sent('answer_check'), hasLength(1));
    });

    await s.step('12:33', 'rest of the line: Nenašiel som, Nahlásiť', () async {
      expect(s.prompt, 'Naskenuj miesto A-01-02', reason: '3 pieces are still left at the place');
      await s.tap('pick.short');
      await s.answer('yes');
      expect(s.sent('pick_short'), hasLength(1));
      expect(s.prompt, 'Naskenuj miesto B-05-01');
    });

    await s.step('12:30', 'a foreign item twice, Enter three times', () async {
      await s.scan('B-05-01');
      await s.scan('6936397443202');
      expect(s.message, contains('6936397443202'));
      for (var i = 0; i < 3; i++) {
        await s.tester.sendKeyEvent(LogicalKeyboardKey.enter);
        await tester.pumpAndSettle();
      }
      await s.scan('99030786301');
      expect(s.message, contains('99030786301'));
      expect(s.sent('pick'), hasLength(1), reason: 'Enter on a wrong item picked something');
    });

    await s.step('12:31', 'right item, Enter, question: Áno → done, Uzavrieť balík', () async {
      await s.scan('8580000000099');
      await s.tester.sendKeyEvent(LogicalKeyboardKey.enter);
      await tester.pumpAndSettle();
      await s.answer('yes');
      expect(s.sent('pick'), hasLength(2));
      await s.tap('pick.close_parcel');
      expect(s.server.parcels['000000000000000070']!['status'], 'closed');
      expect(find.byKey(const Key('pick.order.3')), findsNothing);
    });

    await s.step('12:34', 'issue 039: label, item, Uzavrieť balík', () async {
      await s.tap('pick.order.4');
      await s.scan('000000000000000117');
      await s.scan('B-05-01');
      await s.scan('8580000000099');
      await s.tap('pick.confirm');
      await s.answer('yes');
      await s.tap('pick.close_parcel');
      expect(s.server.parcels['000000000000000117']!['status'], 'closed');
    });

    await s.step('12:38', 'issue 040: label and straight away „Uzavrieť“ — meant to pause', () async {
      await s.tap('pick.order.5');
      await s.scan('000000000000000124');
      await s.tap('pick.close_parcel_now');
      expect(find.text('Je balík …0124 plný?'), findsOneWidget);
      expect(find.textContaining('Ak chceš len prerušiť, daj Dokončiť neskôr'), findsOneWidget);
      await s.answer('yes'); // as he did: the parcel was empty
      expect(s.server.parcels['000000000000000124']!['status'], 'cancelled');
      await s.back();
    });

    await s.step('12:39', 'issue 038: one piece, „Uzavrieť“ in the middle, Áno', () async {
      await s.tap('pick.order.6');
      await s.scan('000000000000000100');
      await s.scan('A-01-02');
      await s.scan('8580000000001');
      await s.tap('pick.confirm');
      await s.answer('yes');
      await s.tap('pick.close_parcel_now');
      await s.answer('yes');
      expect(s.server.parcels['000000000000000100']!['status'], 'closed');
      await s.back();
    });

    await s.step('12:39', 'back to 040: label of a closed parcel of another issue, then its own cancelled label',
        () async {
      await s.tap('pick.order.5');
      await s.scan('000000000000000117');
      expect(s.message, 'Balík …0117 patrí výdajke VY-039', reason: 'the message does not say which parcel and why');
      expect(s.prompt, 'Naskenuj štítok balíka');
      await s.scan('000000000000000124');
      expect(s.server.parcels['000000000000000124']!['status'], 'open', reason: 'the freed label was not taken');
      expect(s.prompt, 'Naskenuj miesto A-01-02');
      await s.scan('A-01-02');
      await s.scan('8580000000001');
      await s.tap('pick.confirm');
      await s.answer('yes');
      await s.tap('pick.close_parcel');
      expect(find.byKey(const Key('pick.order.5')), findsNothing);
    });

    await s.step('12:40', 'back to 038 (in progress): label of its closed parcel four times', () async {
      await s.tap('pick.order.6');
      await s.scan('000000000000000100');
      expect(find.text('Balík …0100 je uzavretý. Otvoriť ho znova a pokračovať doň?'), findsOneWidget);
      await s.answer('yes');
      expect(s.sent('reopen_parcel'), hasLength(1));
      expect(s.prompt, 'Naskenuj miesto B-05-01');
      await s.scan('B-05-01');
      await s.scan('8580000000099');
      await s.tap('pick.confirm');
      await s.answer('yes');
      await s.tap('pick.close_parcel');
      expect(s.server.parcels['000000000000000100']!['status'], 'closed');
    });

    await s.step('13:08', 'Späť in the top bar → the pick list', () async {
      // here the order is finished; on the reader it was not (the label refused), Späť left it to the list
      if (find.byKey(const Key('pick.finish_later')).evaluate().isNotEmpty) await s.tapIcon(Icons.arrow_back);
      expect(find.byKey(const Key('pick.finish_later')), findsNothing);
      expect(s.server.parcels.values.where((p) => p['status'] == 'open'), isEmpty, reason: 'a parcel was left open');
    });

    await s.nothingLost();
  });
}
