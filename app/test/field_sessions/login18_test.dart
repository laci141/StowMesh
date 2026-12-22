import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/connect_link.dart';
import 'package:stowmesh_scanner/scan.dart';

import '../fake_server.dart';
import 'field_session.dart';

/// The manager's sign-ins on 18.12.2026 (records 1218_0527, 1218_0925 and 1218_1502), the parts that are not picking:
/// 05:44 the old device token void after a test sheet printed overnight — the new QR code by the camera, "Update" on
/// the login screen twice, the PIN mistyped and typed again, menu tiles touched while scrolling, at 07:57 the session
/// ended, "Update", name and PIN, at 08:16 "Next parcel" after the parcel check; 09:25 the session had ended overnight — the login screen offered the new version, "Update", then the PIN typed on
/// the keypad, the parcel check with nothing waiting and the pick list refreshed; 15:02 the preparation of a test had
/// printed a new connection sheet — the PIN was refused, the app asked for the new QR code, read by the camera, the PIN
/// again, "Update" on the menu, then My history, Move and Loans opened and left. The PIN itself is not in the record
/// (ui_log hidePin); here it is the fake server's.
void main() {
  FakeServer pilot() => FakeServer()
    ..strictFilters = true
    ..userCommands = ['pick', 'pick_later', 'pick_short', 'open_parcel', 'close_parcel', 'reopen_parcel',
        'finish_parcel_check', 'putaway', 'tag_move', 'lend', 'return_loan'];

  /// The PIN as the person types it: the login (soft keyboard, not in the record), the PIN field, digit by digit.
  Future<void> pinLogin(FieldSession s, String pin) async {
    await s.tester.enterText(find.byKey(const Key('login.login')), 'jano');
    await s.tap('login.pin');
    for (final d in pin.split('')) {
      await s.tap('login.key.$d');
    }
    await s.tap('login.button');
  }

  testWidgets('18.12. 09:25: session ended overnight — update on the login screen, PIN on the keypad, empty parcel '
      'check, pick list refreshed', (tester) async {
    final s = await FieldSession.start(tester, 'sign-ins 18.12. 09:25', pilot());

    await s.step('09:25', 'reader after the night: session ended, first server call → login', () async {
      s.server.session = null;
      s.server.appOffer = {'version': '9.0.0+1', 'sha256': 'abc123', 'size': s.server.apk.length};
      await s.tap('menu.pick');
      expect(find.byKey(const Key('login.button')), findsOneWidget, reason: 'an ended session did not ask for the PIN');
    });

    await s.step('09:25', 'AKTUALIZOVAŤ on the login screen', () async {
      expect(find.byKey(const Key('update.button')), findsOneWidget, reason: 'the new version is not offered');
      expect(await s.update(), ['abc123'], reason: 'the update was not downloaded and checked');
    });

    await s.step('09:26', 'PIN on the keypad, PRIHLÁSIŤ', () async {
      await pinLogin(s, '1234');
      expect(find.byKey(const Key('menu.pick')), findsOneWidget, reason: 'the PIN did not log in');
    });

    await s.step('09:26', 'Kontrola balíka „nič nečaká“ → opens, back', () async {
      await s.tap('menu.pcheck');
      expect(find.byKey(const Key('menu.pcheck')), findsNothing, reason: 'the parcel check did not open');
      await s.back();
      expect(find.byKey(const Key('menu.pcheck')), findsOneWidget);
    });

    await s.step('09:26', 'Vychystávanie, OBNOVIŤ, back', () async {
      await s.tap('menu.pick');
      final before = s.server.calls.where((c) => c.startsWith('GET /v1/work/pick')).length;
      await s.tester.drag(find.byType(Scrollable).first, const Offset(0, 500)); // pull to refresh
      await tester.pumpAndSettle();
      expect(s.server.calls.where((c) => c.startsWith('GET /v1/work/pick')).length, greaterThan(before));
      await s.back();
      expect(find.byKey(const Key('menu.pick')), findsOneWidget);
    });
  });

  testWidgets('18.12. 15:02: a new connection sheet — PIN refused, new QR by the camera, PIN again, update on the '
      'menu, My history, Move, Loans', (tester) async {
    final s = await FieldSession.start(tester, 'sign-ins 18.12. 15:02', pilot());

    await s.step('15:02', 'test preparation printed a new sheet: the session and the old device token are void', () async {
      s.server.session = null;
      s.server.deviceRevoked = true;
      await s.tap('menu.pick');
      expect(find.byKey(const Key('login.button')), findsOneWidget);
    });

    await s.step('15:03', 'PIN on the keypad, PRIHLÁSIŤ → the app says to scan the new QR code', () async {
      await pinLogin(s, '1234');
      expect(find.byKey(const Key('connect.revoked')), findsOneWidget,
          reason: 'a refused device token read as a wrong PIN');
    });

    await s.step('15:08', 'NASKENOVAŤ QR KÓD with the camera → login', () async {
      s.server.deviceRevoked = false; // the new sheet's code
      s.hub.add(Scan(const ConnectLink('https://10.0.0.5', deviceToken).format(), ScanSource.camera));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('login.button')), findsOneWidget, reason: 'the new code did not connect');
    });

    await s.step('15:08', 'PIN again, PRIHLÁSIŤ', () async {
      await pinLogin(s, '1234');
      expect(find.byKey(const Key('menu.pick')), findsOneWidget);
    });

    await s.step('15:08', 'AKTUALIZOVAŤ on the menu', () async {
      s.server.appOffer = {'version': '9.0.0+1', 'sha256': 'def456', 'size': s.server.apk.length};
      await s.tap('home.menu');
      await s.tap('home.check_update');
      await tester.pumpAndSettle(const Duration(seconds: 10));
      expect(await s.update(), ['def456']);
    });

    for (final (at, key, name) in [
      ('15:09', 'menu.history', 'Moja história'),
      ('15:10', 'menu.putaway', 'Presun'),
      ('15:10', 'menu.loans', 'Výpožičky'),
      ('15:10', 'menu.info', 'Info'),
    ]) {
      await s.step(at, '$name → opens, back', () async {
        await s.tap(key);
        expect(find.byKey(Key(key)), findsNothing, reason: '$name did not open');
        await s.back();
        expect(find.byKey(Key(key)), findsOneWidget, reason: 'back from $name did not return to the menu');
      });
    }
    expect(s.server.refused, 0, reason: 'the server refused a step: ${s.server.lastRefusal}');
  });

  testWidgets('18.12. 05:27: the old device token void — new QR by the camera, update twice, PIN mistyped, menu tiles '
      'while scrolling, session ended, update, name and PIN, the parcel check goes on to the next parcel',
      (tester) async {
    final s = await FieldSession.start(tester, 'sign-ins 18.12. 05:27', pilot());

    await s.step('05:44', 'the device token void (a test sheet printed overnight): NASKENOVAŤ QR KÓD with the camera '
        '→ login', () async {
      s.server.session = null;
      s.server.deviceRevoked = true;
      await s.tap('menu.pick');
      await pinLogin(s, '1234');
      expect(find.byKey(const Key('connect.revoked')), findsOneWidget);
      s.server.deviceRevoked = false;
      s.server.appOffer = {'version': '9.0.0+1', 'sha256': 'abc777', 'size': s.server.apk.length};
      s.hub.add(Scan(const ConnectLink('https://10.0.0.5', deviceToken).format(), ScanSource.camera));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('login.button')), findsOneWidget, reason: 'the new code did not connect');
    });

    await s.step('05:44-05:45', 'AKTUALIZOVAŤ on the login screen, the app restarted, AKTUALIZOVAŤ again', () async {
      expect(find.byKey(const Key('update.button')), findsOneWidget, reason: 'the new version is not offered');
      expect(await s.update(), ['abc777']);
      expect(await s.update(), ['abc777'], reason: 'the second AKTUALIZOVAŤ did nothing');
    });

    await s.step('05:45', 'PIN with a digit taken back, refused; PIN again → the menu', () async {
      await tester.enterText(find.byKey(const Key('login.login')), 'jano');
      await s.tap('login.pin');
      for (final k in ['1', '2', 'back', '4', '5', '6']) {
        await s.tap('login.key.$k');
      }
      await s.tap('login.button');
      expect(find.byKey(const Key('login.error')), findsOneWidget, reason: 'a wrong PIN said nothing');
      await s.tap('login.key.clear');
      for (final k in ['1', '2', '3', '4']) {
        await s.tap('login.key.$k');
      }
      await s.tap('login.button');
      expect(find.byKey(const Key('menu.pick')), findsOneWidget);
    });

    await s.step('05:46-05:53', 'Vychystávanie, back; AKTUALIZOVAŤ on the menu twice', () async {
      await s.tap('menu.pick');
      expect(find.byKey(const Key('menu.pick')), findsNothing);
      await s.back();
      s.server.appOffer = {'version': '9.0.0+2', 'sha256': 'abc778', 'size': s.server.apk.length};
      await s.tap('home.menu');
      await s.tap('home.check_update');
      await tester.pumpAndSettle(const Duration(seconds: 10));
      expect(await s.update(), ['abc778']);
      expect(await s.update(), ['abc778']);
    });

    Future<void> scrollMenu() async {
      await tester.drag(find.byType(Scrollable).first, const Offset(0, -300));
      await tester.pumpAndSettle();
      await tester.drag(find.byType(Scrollable).first, const Offset(0, 300));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('menu.pick')), findsOneWidget, reason: 'a scroll opened a screen');
    }

    await s.step('06:59', 'tiles touched while scrolling the menu (Príjem, Výpožičky)', scrollMenu);

    await s.step('07:20-07:21', 'tiles touched while scrolling (Inventúra, Výdaj bez dokladu, Výpožičky, Vratky), '
        'AKTUALIZOVAŤ', () async {
      await scrollMenu();
      s.server.appOffer = {'version': '9.0.0+3', 'sha256': 'abc779', 'size': s.server.apk.length};
      await s.tap('home.menu');
      await s.tap('home.check_update');
      await tester.pumpAndSettle(const Duration(seconds: 10));
      expect(await s.update(), ['abc779']);
    });

    await s.step('07:57', 'the session ended on the menu → login; AKTUALIZOVAŤ there', () async {
      s.server.session = null;
      await s.tap('menu.pick');
      expect(find.byKey(const Key('login.button')), findsOneWidget);
      expect(await s.update(), ['abc779']);
    });

    await s.step('08:09', 'name and PIN on the keypad → the menu; tiles touched (Presun, Výpožičky), AKTUALIZOVAŤ',
        () async {
      await s.tap('login.login');
      await pinLogin(s, '1234');
      expect(find.byKey(const Key('menu.pick')), findsOneWidget);
      await scrollMenu();
      s.server.appOffer = {'version': '9.0.0+4', 'sha256': 'abc780', 'size': s.server.apk.length};
      await s.tap('home.menu');
      await s.tap('home.check_update');
      await tester.pumpAndSettle(const Duration(seconds: 10));
      expect(await s.update(), ['abc780']);
    });

    // 08:14–08:16 the parcel check of …0040 itself: paper18_test (it needs the parcel picked there)
    await s.step('08:14-08:16', 'Zaskladnenie touched; Kontrola balíka: a checked parcel, ĎALŠÍ BALÍK, back', () async {
      await scrollMenu();
      s.server.parcels['000000000000000040'] = {
        'parcel_id': 60, 'sscc': '000000000000000040', 'outbound_order_id': 3, 'status': 'closed', 'units': 1,
        'erp_doc_no': 'VY-Q1',
      };
      s.server.parcelStock[60] = {40: 1};
      await s.tap('menu.pcheck');
      await s.scan('000000000000000040');
      await s.scan('8580000000001');
      await s.tap('pcheck.finish');
      expect(find.byKey(const Key('pcheck.clean')), findsOneWidget);
      await s.tap('pcheck.next');
      expect(find.byKey(const Key('pcheck.clean')), findsNothing, reason: 'ĎALŠÍ BALÍK did not start a new check');
      await s.back();
      expect(find.byKey(const Key('menu.pick')), findsOneWidget);
    });
    expect(s.server.refused, 0, reason: 'the server refused a step: ${s.server.lastRefusal}');
  });
}
