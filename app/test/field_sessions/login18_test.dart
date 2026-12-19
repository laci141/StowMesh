import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/connect_link.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/update.dart';

import '../fake_server.dart';
import 'field_session.dart';

/// The manager's two sign-ins on 18.12.2026 (records 1218_0925 and 1218_1502), the parts that are not picking:
/// 09:25 the session had ended overnight — the login screen offered the new version, "Update", then the PIN typed on
/// the keypad, the parcel check with nothing waiting and the pick list refreshed; 15:02 the preparation of a test had
/// printed a new connection sheet — the PIN was refused, the app asked for the new QR code, read by the camera, the PIN
/// again, "Update" on the menu, then My history, Move and Loans opened and left. The PIN itself is not in the record
/// (ui_log hidePin); here it is the fake server's.
void main() {
  FakeServer pilot() => FakeServer()
    ..strictFilters = true
    ..userCommands = ['pick', 'pick_later', 'pick_short', 'open_parcel', 'close_parcel', 'reopen_parcel',
        'finish_parcel_check', 'tag_move', 'lend', 'return_loan'];

  /// The PIN as the person types it: the login (soft keyboard, not in the record), the PIN field, digit by digit.
  Future<void> pinLogin(FieldSession s, String pin) async {
    await s.tester.enterText(find.byKey(const Key('login.login')), 'jano');
    await s.tap('login.pin');
    for (final d in pin.split('')) {
      await s.tap('login.key.$d');
    }
    await s.tap('login.button');
  }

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
      expect(await update(s), ['abc123'], reason: 'the update was not downloaded and checked');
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
      expect(await update(s), ['def456']);
    });

    for (final (at, key, name) in [
      ('15:09', 'menu.history', 'Moja história'),
      ('15:10', 'menu.tag_store', 'Presun'),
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
}
