import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/connect_link.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/update.dart';

import '../fake_server.dart';
import 'field_session.dart';

/// The third run of the paper test (18.12.2026 noon, the manager on the phone camera, 11:35–12:11, record 1218_1135
/// up to 12:11; from 12:34 the same record is the picker's test #70, pilot70_picker_test). The sheet had been printed
/// again: the old QR code was refused, the new one connected; the update on the login screen and later on the menu;
/// the priority order left after a scan with nothing confirmed ("Neukladať"), a place where the item is not, the
/// critical quantity and the check question, finish later and back with the same label; an EAN the camera misread
/// while the place was wanted, a foreign item, "not found" without a reason; the parcel check and Info on the menu;
/// then the label of another order's parcel twice and the helper order with the check question after each piece.
/// (The parts of an order and the helper order as such: spec_pick_test V-D2…V-D5.)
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
    ]
    ..orderNotes[4] = 'Volať pred odoslaním'
    ..pickRows = [
      row(10, 4, 'VY-Q2', 41, '8.000', priority: 90, critical: true),
      row(11, 4, 'VY-Q2', 40, '1.000', priority: 90),
      row(7, 3, 'VY-Q1', 40, '1.000'),
      row(8, 3, 'VY-Q1', 41, '2.000'),
      row(20, 5, 'VY-Q3', 40, '1.000'),
      row(30, 6, 'VY-Q4', 41, '1.000'),
      row(31, 6, 'VY-Q4', 40, '1.000'),
    ];

  /// "Update": downloaded whole, checked and handed to Android (the installation itself is the system's).
  Future<List<String>> update(FieldSession s) async {
    final asked = <String>[];
    final dir = Directory.systemTemp.createTempSync('stowmesh_field_update');
    addTearDown(() => dir.deleteSync(recursive: true));
    updateDir = () async => dir;
    updateNotice = (text, pct) async {};
    installAllowed = ({bool ask = false}) async => true;
    installApk = (path, sha) async {
      asked.add(sha);
      return 'aborted';
    };
    await s.tester.tap(find.byKey(const Key('update.button')));
    for (var i = 0; i < 100 && asked.isEmpty; i++) { // file I/O runs outside the fake clock
      await s.tester.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 20)));
      await s.tester.pump();
    }
    await s.tester.pumpAndSettle();
    return asked;
  }

  Future<void> pinLogin(FieldSession s) async {
    await s.tester.enterText(find.byKey(const Key('login.login')), 'jano');
    await s.tap('login.pin');
    for (final d in '1234'.split('')) {
      await s.tap('login.key.$d');
    }
    await s.tap('login.button');
  }

  testWidgets('paper test 18.12. noon: old QR refused, new QR, updates, leaving with nothing confirmed, misread EAN, '
      'not found without a reason, Info, helper order', (tester) async {
    final s = await FieldSession.start(tester, 'papierový test 18.12. 11:35', sheet());
    final link = const ConnectLink('https://10.0.0.5', deviceToken).format();

    await s.step('11:35', 'the sheet was printed again: the session and the device token are void → connect screen',
        () async {
      s.server.session = null;
      s.server.deviceRevoked = true;
      await s.tap('menu.pick');
      await pinLogin(s);
      expect(find.byKey(const Key('connect.revoked')), findsOneWidget);
    });

    await s.step('11:36', 'NASKENOVAŤ QR KÓD: the code of the old sheet → refused, still the connect screen', () async {
      s.hub.add(Scan(link, ScanSource.camera));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('login.button')), findsNothing, reason: 'a void device token connected');
      expect(find.byKey(const Key('scan.big')), findsOneWidget, reason: 'the connect screen did not stay');
    });

    await s.step('11:38', 'NASKENOVAŤ QR KÓD: the new sheet → login; AKTUALIZOVAŤ; PIN, PRIHLÁSIŤ', () async {
      s.server.deviceRevoked = false;
      s.server.appOffer = {'version': '9.0.0+1', 'sha256': 'abc123', 'size': s.server.apk.length};
      s.hub.add(Scan(link, ScanSource.camera));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('login.button')), findsOneWidget, reason: 'the new code did not connect');
      expect(await update(s), ['abc123']);
      await pinLogin(s);
      expect(find.byKey(const Key('menu.pick')), findsOneWidget);
    });

    await s.step('11:39', 'priority Q2: ROZUMIEM, label, location, item — 16 minutes later back → Neukladať', () async {
      s.server.appOffer = null;
      await s.tap('menu.pick');
      await s.tap('pick.order.4');
      await s.tap('pick.note_ok');
      await s.scan('000000000000000033');
      await s.scan('B-05-01');
      await s.scan('8580000000099');
      await tester.pump(const Duration(minutes: 16));
      await s.back();
      await s.answer('no');
      expect(s.sent('pick'), isEmpty, reason: '"Neukladať" picked');
      expect(find.byKey(const Key('pick.order.4')), findsOneWidget, reason: 'back did not return to the list');
    });

    await s.step('11:57', 'back to the menu, AKTUALIZOVAŤ on the menu', () async {
      await s.back();
      s.server.appOffer = {'version': '9.0.0+2', 'sha256': 'def456', 'size': s.server.apk.length};
      await s.tap('home.menu');
      await s.tap('home.check_update');
      await tester.pumpAndSettle(const Duration(seconds: 10));
      expect(await update(s), ['def456']);
      s.server.appOffer = null;
    });

    await s.step('12:01', 'Q2: the same label, a place where the item is not → told the right one', () async {
      await s.tap('menu.pick');
      await s.tap('pick.order.4');
      await s.tap('pick.note_ok');
      await s.scan('000000000000000033');
      expect(s.sent('open_parcel'), hasLength(1), reason: 'the same label opened a second parcel');
      await s.scan('A-01-03');
      expect(s.message, 'Na A-01-03 FIL-200 podľa evidencie nie je. Naskenuj B-05-01.');
    });

    await s.step('12:01', 'right place, item, POTVRDIŤ 8 ks → „Áno, 8 ks“, check: „Áno, sedí to“', () async {
      await s.scan('B-05-01');
      await s.scan('8580000000099');
      await s.tap('pick.confirm');
      expect(find.text('Áno, 8 ks'), findsOneWidget, reason: 'a critical quantity is not asked again');
      await s.answer('yes');
      expect(s.sent('pick').single, containsPair('qty', '8'));
      if (find.byKey(const Key('ask.yes')).evaluate().isNotEmpty) await s.answer('yes'); // the check, when asked
      expect(s.prompt, 'Naskenuj miesto A-01-02');
    });

    await s.step('12:01', 'place of the next line, Dokončiť neskôr; back with the same label, item, POTVRDIŤ, '
        'UZAVRIEŤ BALÍK', () async {
      await s.scan('A-01-02');
      await s.tap('pick.finish_later');
      expect(find.byKey(const Key('pick.order.4')), findsOneWidget);
      await s.tap('pick.order.4');
      await s.tap('pick.note_ok');
      await s.scan('000000000000000033');
      await s.scan('A-01-02');
      await s.scan('8580000000001');
      await s.tap('pick.confirm');
      if (find.byKey(const Key('ask.yes')).evaluate().isNotEmpty) await s.answer('yes');
      await s.tap('pick.close_parcel');
      expect(s.server.parcels['000000000000000033']!['status'], 'closed');
      expect(find.byKey(const Key('pick.order.4')), findsNothing);
    });

    await s.step('12:02', 'Q1: new label, place, item, POTVRDIŤ', () async {
      await s.tap('pick.order.3');
      await s.scan('000000000000000040');
      await s.scan('A-01-02');
      await s.scan('8580000000001');
      await s.tap('pick.confirm');
      if (find.byKey(const Key('ask.yes')).evaluate().isNotEmpty) await s.answer('yes');
      expect(s.prompt, 'Naskenuj miesto B-05-01');
    });

    await s.step('12:02', 'an EAN misread by the camera while the place is wanted → "not in the system"', () async {
      await s.scan('959229617752');
      expect(s.message, 'Miesto 959229617752 nie je v systéme');
      expect(s.prompt, 'Naskenuj miesto B-05-01', reason: 'the misread code moved the step');
    });

    await s.step('12:03', 'place, a foreign item → "another item", the right item; „+“, POTVRDIŤ 1 of 2', () async {
      await s.scan('B-05-01');
      await s.scan('8580000000001');
      expect(s.message, 'Iný artikel: 8580000000001');
      expect(s.sent('pick'), hasLength(3), reason: 'the foreign item was picked');
      await s.scan('8580000000099');
      while (s.qty() != '1') {
        await s.tapIcon(Icons.remove);
      }
      await s.tap('pick.confirm');
      if (find.byKey(const Key('ask.yes')).evaluate().isNotEmpty) await s.answer('yes');
      expect(s.sent('pick').last, containsPair('qty', '1'));
    });

    await s.step('12:03', 'Nenašiel som → „Nahlásiť: nie je tu“ → BEZ DÔVODU, UZAVRIEŤ BALÍK', () async {
      await s.tap('pick.short');
      await s.answer('yes');
      await s.tap('pick.short_reason.none');
      expect(s.sent('pick_short').single['short_reason'], isNull);
      await s.tap('pick.close_parcel');
      expect(s.server.parcels['000000000000000040']!['status'], 'closed');
      expect(find.byKey(const Key('pick.order.3')), findsNothing);
    });

    await s.step('12:04', 'menu: Kontrola balíka „nič nečaká“ → opens, back', () async {
      await s.back();
      await s.tap('menu.pcheck');
      expect(find.byKey(const Key('menu.pcheck')), findsNothing);
      await s.back();
    });

    await s.step('12:04', 'Info: SKENOVAŤ a place, tap on the goods there, back to the menu', () async {
      await s.tap('menu.info');
      await s.scan('A-01-02');
      expect(find.byKey(const Key('info.place')), findsOneWidget, reason: 'the place is not shown');
      await s.tap('info.stock.201');
      expect(find.byKey(const Key('info.sku')), findsOneWidget, reason: 'a tap on the goods did not show them');
      await s.back();
      expect(find.byKey(const Key('menu.info')), findsOneWidget);
      expect(s.server.commands.where((c) => c['command'] != 'pick' && c['command'] != 'pick_short' &&
          !'${c['command']}'.contains('parcel') && c['command'] != 'answer_check'), isEmpty, reason: 'Info wrote');
    });

    await s.step('12:07', 'Q3: the label of the Q1 parcel twice → refused, a new label, place, item, POTVRDIŤ, '
        'UZAVRIEŤ BALÍK', () async {
      await s.tap('menu.pick');
      await s.tap('pick.order.5');
      for (var i = 0; i < 2; i++) {
        await s.scan('000000000000000040');
        expect(s.message, 'Balík …0040 patrí výdajke VY-Q1');
      }
      await s.scan('000000000000000064');
      await s.scan('A-01-02');
      await s.scan('8580000000001');
      await s.tap('pick.confirm');
      if (find.byKey(const Key('ask.yes')).evaluate().isNotEmpty) await s.answer('yes');
      await s.tap('pick.close_parcel');
      expect(s.server.parcels['000000000000000064']!['status'], 'closed');
    });

    await s.step('12:09', 'Q4: label, place, item, POTVRDIŤ, Dokončiť neskôr', () async {
      await s.tap('pick.order.6');
      await s.scan('000000000000000071');
      await s.scan('B-05-01');
      await s.scan('8580000000099');
      await s.tap('pick.confirm');
      if (find.byKey(const Key('ask.yes')).evaluate().isNotEmpty) await s.answer('yes');
      await s.tap('pick.finish_later');
      expect(find.textContaining('…0071'), findsWidgets, reason: 'the list does not say the parcel is open');
    });

    await s.step('12:10', 'Q4 again: the same label, place, a foreign item, the right one, POTVRDIŤ, UZAVRIEŤ BALÍK',
        () async {
      await s.tap('pick.order.6');
      await s.scan('000000000000000071');
      expect(s.sent('open_parcel'), hasLength(4), reason: 'the same label opened another parcel');
      await s.scan('A-01-02');
      await s.scan('8580000000099');
      expect(s.message, 'Iný artikel: 8580000000099');
      await s.scan('8580000000001');
      await s.tap('pick.confirm');
      if (find.byKey(const Key('ask.yes')).evaluate().isNotEmpty) await s.answer('yes');
      await s.tap('pick.close_parcel');
      expect(s.server.parcels['000000000000000071']!['status'], 'closed');
    });

    await s.nothingLost();
  });
}
