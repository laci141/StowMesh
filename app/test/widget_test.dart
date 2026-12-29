import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:stowmesh_scanner/api.dart';
import 'package:stowmesh_scanner/app_scope.dart';
import 'package:stowmesh_scanner/connect_link.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/strings.dart';
import 'package:stowmesh_scanner/ui_log.dart';
import 'package:stowmesh_scanner/update.dart';
import 'package:stowmesh_scanner/version.dart';
import 'package:stowmesh_scanner/widgets/work_steps.dart';

import 'fake_server.dart';
import 'temp_dir.dart';

void main() {
  group('ConnectLink', () {
    test('round trip', () {
      const l = ConnectLink('http://10.0.0.5:8080', 'abc');
      final p = ConnectLink.parse(l.format())!;
      expect(p.server, 'http://10.0.0.5:8080');
      expect(p.token, 'abc');
    });
    test('other barcodes are not links', () {
      expect(ConnectLink.parse('8590123456789'), isNull);
      expect(ConnectLink.parse('stowmesh://connect?server=x'), isNull);
      expect(ConnectLink.parse('https://example.com/connect?server=x&token=y'), isNull);
    });
  });

  test('base url is normalized', () {
    expect(ApiClient.normalizeBaseUrl(' 10.0.0.5:8080/ '), 'https://10.0.0.5:8080'); // M14: https unless written out
    expect(ApiClient.normalizeBaseUrl('http://10.0.0.5:8080'), 'http://10.0.0.5:8080');
    expect(ApiClient.normalizeBaseUrl('https://wms.example.com'), 'https://wms.example.com');
    expect(ApiClient.normalizeBaseUrl('https://example.com/stowmesh/'), 'https://example.com/stowmesh');
    // Y9: plain http is recognised in any letter case
    for (final u in ['http://x', 'HTTP://x', 'Http://10.0.0.5:8080/']) {
      expect(ApiClient.isPlainHttp(u), isTrue, reason: u);
    }
    for (final u in ['https://x', 'HTTPS://x', 'x:8080']) {
      expect(ApiClient.isPlainHttp(u), isFalse, reason: u);
    }
  });

  test('server errors: Slovak keeps the exact server message, other languages get the code translated', () {
    final e = ApiException(409, 'insufficient_stock', 'Na lokácii je voľných 3, nie 5');
    expect(errorText(T('sk'), e), 'Na lokácii je voľných 3, nie 5');
    expect(errorText(T('en'), e), 'Not enough free stock there');
    expect(errorText(T('xx'), e), 'Not enough free stock there');            // unknown language = English
    expect(errorText(T('sk'), ApiException(500, 'internal', 'Interná chyba servera')), 'Chyba servera — povedz vedúcemu');
    // a code newer than the app: server text only in the server language, otherwise a translated general text
    expect(errorText(T('sk'), ApiException(409, 'brand_new', 'Nový kód')), 'Nový kód');
    expect(errorText(T('en'), ApiException(409, 'brand_new', 'Nový kód')),
        'The server refused the step (brand_new) — tell the supervisor');
    expect(errorText(T('de'), ApiException(409, 'brand_new', '')), contains('(brand_new)'));
    // errors met on the floor are in the worker's language, never the server's Slovak text
    for (final (code, sk) in [
      ('wrong_location', 'Tovar úlohy je rezervovaný na inom mieste'),
      ('device_locked', 'Priveľa chybných PIN na tomto zariadení — skúste o 15 min'),
      ('not_at_location', 'Úloha na tomto mieste už nič nemá — pokračuj na ďalšie miesto'),
    ]) {
      for (final lang in ['de', 'fr', 'uk']) {
        final text = errorText(T(lang), ApiException(409, code, sk));
        expect(text, isNot(sk));
        expect(text, T(lang)('err.$code'));
      }
    }
    expect(errorText(T('sk'), ApiException(409, 'bad_qty', '')), 'Nesprávny počet');
    expect(errorText(T('en'), ApiException(0, 'network', 'x')), 'Server not reachable. Check Wi-Fi and the server address.');
  });

  test('server errors with their language: the exact message only when it is in the language of the app', () {
    final en = ApiException(409, 'insufficient_stock', 'There are 3 free on the location, not 5', null, 'en');
    expect(errorText(T('en'), en), 'There are 3 free on the location, not 5');
    expect(errorText(T('sk'), en), T('sk')('err.insufficient_stock'));     // English text never shown in Slovak
    expect(errorText(T('de'), en), T('de')('err.insufficient_stock'));
    final sk = ApiException(409, 'insufficient_stock', 'Na lokácii je voľných 3, nie 5', null, 'sk');
    expect(errorText(T('sk'), sk), 'Na lokácii je voľných 3, nie 5');
    expect(errorText(T('en'), sk), 'Not enough free stock there');
    expect(errorText(T('en'), ApiException(409, 'brand_new', 'A new code', null, 'en')), 'A new code');
    expect(errorText(T('sk'), ApiException(409, 'brand_new', 'A new code', null, 'en')), contains('(brand_new)'));
  });

  test('formatQty', () {
    expect(formatQty('2.000'), '2');
    expect(formatQty('1.500'), '1.5');
    expect(formatQty('10'), '10');
  });

  group('Session', () {
    test('connect, login, restart keeps the session, logout', () async {
      final server = FakeServer();
      final store = MemoryStore();
      final s = newSession(server, store);
      await s.start();
      expect(s.stage, Stage.disconnected);
      await s.connect('127.0.0.1:8080', deviceToken);
      expect(s.stage, Stage.loggedOut);
      expect(store.values['server'], 'https://127.0.0.1:8080');
      await expectLater(s.login('jano', '0000'), throwsA(isA<ApiException>().having((e) => e.code, 'code', 'bad_login')));
      await s.login('jano', '1234');
      expect(s.stage, Stage.loggedIn);
      expect(s.user!.displayName, 'Ján');
      expect(s.can('pick'), isTrue);
      expect(s.can('count_scan'), isFalse);

      final again = newSession(server, store);
      await again.start();
      expect(again.stage, Stage.loggedIn);

      await again.logout();
      expect(again.stage, Stage.loggedOut);
      expect(server.loggedOut, isTrue);
      expect(store.values.containsKey('session_token'), isFalse);
    });

    test('wrong device token does not connect', () async {
      final s = newSession(FakeServer());
      await expectLater(s.connect('127.0.0.1:8080', 'nope'), throwsA(isA<ApiException>()));
      expect(s.api, isNull);
    });

    test('revoked device token: login and start go to the connect screen, never "wrong PIN" (pilot 16.12.)',
        () async {
      final server = FakeServer();
      final store = MemoryStore();
      final s = newSession(server, store);
      await s.start();
      await s.connect('127.0.0.1:8080', deviceToken);
      server.deviceRevoked = true; // a new connection sheet was printed
      await s.login('jano', '1234'); // no exception: the login screen is replaced, it shows no error
      expect(s.stage, Stage.disconnected);
      expect(s.disconnectedWhy, 'revoked');
      expect(store.values['device_token'], isNull);

      // the same on start: an app left on the login screen does not wait for a PIN that cannot work
      server.deviceRevoked = false;
      await s.connect('127.0.0.1:8080', deviceToken);
      expect(s.disconnectedWhy, isNull);
      server.deviceRevoked = true;
      final again = newSession(server, store);
      await again.start();
      expect(again.stage, Stage.disconnected);
      expect(again.disconnectedWhy, 'revoked');

      // a logged-in session that the server ended also checks the device
      server.deviceRevoked = false;
      await again.connect('127.0.0.1:8080', deviceToken);
      await again.login('jano', '1234');
      server.session = null;
      server.deviceRevoked = true;
      final third = newSession(server, store);
      await third.start();
      expect(third.stage, Stage.disconnected);

      // a person who disconnects on purpose sees no warning
      server.deviceRevoked = false;
      await third.connect('127.0.0.1:8080', deviceToken);
      await third.disconnect();
      expect(third.disconnectedWhy, isNull);
    });

    test('M15: after a long pause the next refresh logs out; disconnect ends the session on the server', () async {
      final server = FakeServer();
      var now = DateTime(2026, 12, 9, 8);
      final s = Session(MemoryStore(),
          clientFactory: (u) => ApiClient(u, client: MockClient(server.handle)), clock: () => now);
      await s.start();
      await s.connect('127.0.0.1:8080', deviceToken);
      await s.login('jano', '1234');
      now = now.add(const Duration(minutes: 20));
      await s.refresh();
      expect(s.stage, Stage.loggedIn);
      now = now.add(const Duration(minutes: 31));
      await s.refresh();
      expect(s.stage, Stage.loggedOut);
      expect(server.loggedOut, isTrue);

      server.loggedOut = false;
      await s.login('jano', '1234');
      await s.disconnect();
      expect(s.stage, Stage.disconnected);
      await pumpEventQueue(); // the server is told in the background (U17)
      expect(server.loggedOut, isTrue);
    });

    test('U17: the idle limit comes from the server; disconnect does not wait for the network', () async {
      final server = FakeServer()..idleMinutes = 5;
      var now = DateTime(2026, 12, 9, 8);
      final store = MemoryStore();
      final s = Session(store, clientFactory: (u) => ApiClient(u, client: MockClient(server.handle)), clock: () => now);
      await s.start();
      await s.connect('127.0.0.1:8080', deviceToken);
      await s.login('jano', '1234');
      expect(s.idleLimit, const Duration(minutes: 5));
      now = now.add(const Duration(minutes: 6));
      await s.refresh();
      expect(s.stage, Stage.loggedOut);

      server.idleMinutes = 0; // only the longest session on the server: the app does not log out by itself
      await s.login('jano', '1234');
      expect(s.idleLimit, isNull);
      now = now.add(const Duration(hours: 3));
      await s.refresh();
      expect(s.stage, Stage.loggedIn);
      final again = Session(store, clientFactory: (u) => ApiClient(u, client: MockClient(server.handle)));
      await again.start();
      expect(again.idleLimit, isNull); // kept on the device for the next start

      final hang = Completer<http.Response>();
      final offline = Session(MemoryStore(), clientFactory: (u) => ApiClient(u, client: MockClient((r) {
            if (r.url.path == '/v1/auth/logout') return hang.future; // no network: never answers
            return server.handle(r);
          })));
      await offline.start();
      await offline.connect('127.0.0.1:8080', deviceToken);
      await offline.login('jano', '1234');
      await offline.disconnect().timeout(const Duration(seconds: 1));
      expect(offline.stage, Stage.disconnected);
      hang.complete(http.Response('{}', 200));
    });

    test('U17: plain http forbidden by the platform is not a network error', () {
      final t = T('en');
      final e = ApiException(0, 'insecure_http', 'Bad state: Insecure HTTP is not allowed by platform: http://x');
      expect(errorText(t, e), t('err.insecure_http'));
      expect(errorText(t, ApiException(0, 'network', 'SocketException')), t('err.network'));
    });

    test('expired session at start goes to login', () async {
      final server = FakeServer();
      final store = MemoryStore()
        ..values.addAll({'server': 'http://x', 'device_token': deviceToken, 'session_token': 'old'});
      final s = newSession(server, store);
      await s.start();
      expect(s.stage, Stage.loggedOut);
      expect(store.values.containsKey('session_token'), isFalse);
    });
  });

  testWidgets('M14: plain http address shows a warning, https does not', (tester) async {
    final session = newSession(FakeServer());
    await tester.pumpWidget(StowmeshApp(session: session, scanner: ScanHub()));
    await session.start();
    await tester.pumpAndSettle();
    final warn = find.byKey(const Key('connect.insecure'));
    expect(warn, findsNothing);
    await tester.enterText(find.byKey(const Key('connect.server')), 'http://10.0.0.5:8080');
    await tester.pump();
    expect(warn, findsOneWidget);
    await tester.enterText(find.byKey(const Key('connect.server')), '10.0.0.5:8080');
    await tester.pump();
    expect(warn, findsNothing);
  });

  testWidgets('scanner test works without a server and keeps nothing', (tester) async {
    final server = FakeServer();
    final session = newSession(server);
    final scanner = ScanHub();
    await tester.pumpWidget(StowmeshApp(session: session, scanner: scanner));
    await session.start();
    await tester.pumpAndSettle();

    await tester.tap(find.byKey(const Key('connect.scantest')));
    await tester.pumpAndSettle();
    expect(find.text('Scanner test'), findsOneWidget);
    scanner.add(const Scan('8580000000001', ScanSource.device, 'LABEL-TYPE-EAN13'));
    scanner.add(const Scan('A-01-02', ScanSource.keyboard));
    scanner.add(Scan(const ConnectLink('http://10.0.0.5:8080', deviceToken).format(), ScanSource.device));
    await tester.pumpAndSettle();
    final list = find.byKey(const Key('scantest.list'));
    expect(find.descendant(of: list, matching: find.byType(ListTile)), findsNWidgets(3));
    expect(find.textContaining('EAN13  ·  the built-in scanner'), findsOneWidget);
    expect(find.textContaining('a scanner acting as a keyboard'), findsOneWidget);
    expect(tester.widget<Text>(find.byKey(const Key('scantest.count'))).data, '3');
    expect(session.stage, Stage.disconnected);   // even a connection code only shows up in the list
    expect(server.calls, isEmpty);

    String? copied;
    tester.binding.defaultBinaryMessenger.setMockMethodCallHandler(SystemChannels.platform, (call) async {
      if (call.method == 'Clipboard.setData') copied = (call.arguments as Map)['text'] as String;
      return null;
    });
    await tester.tap(find.byKey(const Key('scantest.copy')));
    await tester.pumpAndSettle();
    final lines = copied!.split('\n');
    expect(lines.first, 'Scanner test');
    expect(lines[1], endsWith('8580000000001  (13)  EAN13  the built-in scanner')); // oldest first
    expect(lines[2], contains('A-01-02  (7)'));
    expect(lines[3], contains('stowmesh://… (connection code, hidden)'));
    expect(copied, isNot(contains(deviceToken)));
    expect(find.text('Copied. Paste it into a message.'), findsOneWidget);
    expect(server.calls, isEmpty);
    tester.binding.defaultBinaryMessenger.setMockMethodCallHandler(SystemChannels.platform, null);

    await tester.tap(find.byKey(const Key('scantest.clear')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('scantest.list')), findsNothing);
    scanner.dispose();
  });

  testWidgets('scanner test shows what DataWedge answered about the app profile', (tester) async {
    final session = newSession(FakeServer());
    final scanner = ScanHub();
    await tester.pumpWidget(StowmeshApp(session: session, scanner: scanner));
    await session.start();
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('connect.scantest')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('scantest.datawedge')), findsNothing); // no DataWedge (not a Zebra)

    scanner.dataWedge.value = DataWedgeStatus.fromMap(const {
      'version': '11.4.40',
      'profile': 'FAILURE',
      'codes': ['APP_ALREADY_ASSOCIATED'],
    });
    await tester.pump();
    expect(find.text('DataWedge 11.4.40  ·  Stowmesh profile refused: APP_ALREADY_ASSOCIATED'), findsOneWidget);

    scanner.dataWedge.value = const DataWedgeStatus(version: '11.4.40', profile: 'SUCCESS');
    await tester.pump();
    expect(find.text('DataWedge 11.4.40  ·  Stowmesh profile active'), findsOneWidget);
    scanner.dispose();
  });

  testWidgets('revoked device: the PIN screen turns into the connect screen that says to scan the new code',
      (tester) async {
    final server = FakeServer();
    final session = newSession(server);
    final scanner = ScanHub();
    await tester.pumpWidget(StowmeshApp(session: session, scanner: scanner));
    await session.start();
    await session.connect('https://10.0.0.5', deviceToken);
    await tester.pumpAndSettle();
    server.deviceRevoked = true;
    await tester.enterText(find.byKey(const Key('login.login')), 'jano');
    await tester.enterText(find.byKey(const Key('login.pin')), '1234');
    await tester.tap(find.byKey(const Key('login.button')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('connect.revoked')), findsOneWidget);
    expect(find.textContaining('Scan the new connection QR code'), findsOneWidget);
    expect(find.text('The device token is not valid'), findsNothing); // the old message that read as a wrong PIN

    server.deviceRevoked = false; // the new sheet's code
    scanner.add(Scan(const ConnectLink('https://10.0.0.5', deviceToken).format(), ScanSource.device));
    await tester.pumpAndSettle();
    expect(session.stage, Stage.loggedOut);
    expect(find.byKey(const Key('login.button')), findsOneWidget);
    scanner.dispose();
  });

  test('a newer app version compares number by number', () {
    expect(isNewerVersion('0.1.0+10', '0.1.0+9'), isTrue); // not as text: "10" < "9"
    expect(isNewerVersion('0.2.0+1', '0.1.9+40'), isTrue);
    expect(isNewerVersion(appVersion, appVersion), isFalse);
    expect(isNewerVersion('0.1.0+8', '0.1.0+9'), isFalse);
    // 0.2.0+50 is on devices and does not know the number of the installation (docs/deployment.md, Backup): this app
    // must be offered to them and told apart from them
    expect(isNewerVersion(appVersion, '0.2.0+50'), isTrue);
  });

  testWidgets('a running app: ⋮ → Check for updates asks the server again (pilot 17.12.)',
      (tester) async {
    final server = FakeServer()..userLang = null;
    final session = newSession(server);
    await tester.pumpWidget(StowmeshApp(session: session, scanner: ScanHub()));
    await session.start();
    await session.connect('https://10.0.0.5', deviceToken);
    await session.login('jano', '1234');
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('update.banner')), findsNothing);

    Future<void> menuCheck() async {
      await tester.tap(find.byKey(const Key('home.menu')));
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const Key('home.check_update')));
      await tester.pumpAndSettle();
    }

    await menuCheck(); // nothing newer: a line says so
    expect(find.text('You have the newest version $appVersion.'), findsOneWidget);
    expect(find.byKey(const Key('update.banner')), findsNothing);

    server.appOffer = {'version': '9.0.0+1', 'sha256': 'abc', 'size': 1}; // published while the app runs
    await menuCheck();
    expect(find.text('New app version 9.0.0+1'), findsOneWidget);
    await tester.pumpAndSettle(const Duration(seconds: 10)); // the "newest" line goes away
  });

  testWidgets('update from inside the app: the server offers a newer version, one tap downloads and installs it',
      (tester) async {
    final server = FakeServer()
      ..appOffer = {'version': appVersion, 'sha256': 'x', 'size': 1}
      ..userLang = null; // texts in the device language (test: en)
    final session = newSession(server);
    final scanner = ScanHub();
    await tester.pumpWidget(StowmeshApp(session: session, scanner: scanner));
    await session.start();
    await session.connect('https://10.0.0.5', deviceToken);
    await tester.pumpAndSettle();
    expect(server.calls, contains('GET /v1/app/latest'));
    expect(find.byKey(const Key('update.banner')), findsNothing); // the same version: nothing to offer

    server.appOffer = {'version': '9.0.0+1', 'sha256': 'abc123', 'size': server.apk.length};
    await session.login('jano', '1234');
    await tester.pumpAndSettle();
    expect(find.text('New app version 9.0.0+1'), findsOneWidget); // on the home screen after login

    final dir = Directory.systemTemp.createTempSync('stowmesh_update');
    final asked = <String>[];
    final answers = ['permission', 'bad_hash', 'aborted'];
    final notices = <String>[];
    updateDir = () async => dir;
    updateNotice = (text, pct) async => notices.add(text == null ? 'end' : '$pct $text');
    installApk = (path, sha) async {
      notices.add('install');
      asked.add('$sha ${File(path).readAsStringSync()}');
      return answers.removeAt(0);
    };
    Future<void> tapUpdate() async {
      final before = asked.length;
      await tester.tap(find.byKey(const Key('update.button')));
      bool busy() => tester.widget<FilledButton>(find.byKey(const Key('update.button'))).onPressed == null;
      for (var i = 0; i < 1500 && (asked.length == before || busy()); i++) { // file I/O runs outside the fake clock; up to 30 s
        await tester.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 20)));
        await tester.pump();
      }
      await tester.pumpAndSettle();
    }

    int downloads() => server.calls.where((c) => c == 'GET /v1/app/apk').length;
    // installing apps not allowed yet: the setting opens BEFORE the download, nothing is fetched for nothing
    var allowed = false;
    final settings = <bool>[];
    installAllowed = ({bool ask = false}) async {
      if (ask && !allowed) settings.add(true);
      return allowed;
    };
    await tester.tap(find.byKey(const Key('update.button')));
    await tester.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 50)));
    await tester.pumpAndSettle();
    expect(settings, hasLength(1));
    expect(downloads(), 0);
    expect(find.textContaining('Allow installing first'), findsOneWidget);
    // the person allows it and comes back: the update goes on by itself, no second tap
    allowed = true;
    notices.clear();
    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.inactive);
    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
    for (var i = 0; i < 1500 && asked.isEmpty; i++) {
      await tester.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 20)));
      await tester.pump();
    }
    await tester.pumpAndSettle();
    expect(asked, ['abc123 PK new app']); // downloaded whole, checked against the server's SHA-256 on the device
    expect(downloads(), 1);
    // the download runs under the guard (switching apps does not cut it), the bar says how far; it ends after
    expect(notices.first, '-1 Downloading the new version… …');
    expect(notices.sublist(notices.length - 3),
        ['-2 The update is downloaded. Tap here and confirm the installation.', 'install', 'end']);
    expect(find.textContaining('Allow installing first'), findsOneWidget); // permission taken back meanwhile
    await tapUpdate();
    expect(downloads(), 1); // the whole file from before is reused, not fetched again
    expect(find.text('The downloaded file is incomplete. Tap Update again.'), findsOneWidget);
    await tapUpdate(); // the person cancelled the system window: the offer stays
    expect(downloads(), 2); // a file that failed the check is fetched anew
    expect(find.text('New app version 9.0.0+1'), findsOneWidget);
    expect(asked, hasLength(3));
    installAllowed = ({bool ask = false}) async => true;
    removeTemp(dir);
    scanner.dispose();
  });

  testWidgets('connect by scanning the code, log in, see the pick list', (tester) async {
    final server = FakeServer();
    final session = newSession(server);
    final scanner = ScanHub();
    await tester.pumpWidget(StowmeshApp(session: session, scanner: scanner));
    await session.start();
    await tester.pumpAndSettle();

    scanner.add(const Scan('8580000000001', ScanSource.device, 'LABEL-TYPE-EAN13'));     // not a connection code
    await tester.pumpAndSettle();
    expect(find.text('This is not a Stowmesh connection code'), findsOneWidget);   // device language (test: en)
    expect(find.text('Read by the built-in scanner:'), findsOneWidget);           // scanner check without a server
    expect(find.text('8580000000001  ·  EAN13'), findsOneWidget);
    scanner.add(const Scan('A-01-02', ScanSource.keyboard));
    await tester.pumpAndSettle();
    expect(find.text('Read by a scanner acting as a keyboard:'), findsOneWidget);
    expect(find.text('A-01-02'), findsOneWidget);
    await tester.enterText(find.byKey(const Key('connect.server')), '10.0.0.5:8080');    // manual, wrong token
    await tester.enterText(find.byKey(const Key('connect.token')), 'nope');
    await tester.tap(find.byKey(const Key('connect.button')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('connect.read')), findsNothing);   // only this attempt's error, not the old card
    expect(session.stage, Stage.disconnected);
    scanner.add(Scan(const ConnectLink('http://10.0.0.5:8080', deviceToken).format(), ScanSource.device));
    await tester.pumpAndSettle();
    // U17: a code with plain http only fills the fields — the warning is seen and the person connects by hand
    expect(session.stage, Stage.disconnected);
    expect(find.byKey(const Key('connect.insecure')), findsOneWidget);
    await tester.tap(find.byKey(const Key('connect.button')));
    await tester.pumpAndSettle();
    expect(session.stage, Stage.loggedOut);

    await tester.enterText(find.byKey(const Key('login.login')), 'jano');
    await tester.enterText(find.byKey(const Key('login.pin')), '1234');
    await tester.tap(find.byKey(const Key('login.button')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('home.who')));
    await tester.pumpAndSettle();
    expect(find.text('Ján'), findsOneWidget);
    await tester.tapAt(const Offset(10, 10));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('menu.pick')), findsOneWidget);
    expect(find.byKey(const Key('menu.count')), findsNothing); // no counter role

    await tester.tap(find.byKey(const Key('menu.pick')));
    await tester.pumpAndSettle();
    expect(find.text('A-01-02'), findsOneWidget);
    expect(find.text('2 ks'), findsOneWidget);

    server.session = null; // session revoked on the server -> back to login on refresh
    await tester.drag(find.text('A-01-02'), const Offset(0, 900));   // pull to refresh (a quarter of the screen)
    await tester.pumpAndSettle();
    expect(session.stage, Stage.loggedOut);
    expect(find.byKey(const Key('login.button')), findsOneWidget);
  });

  testWidgets('login with the personal card: scan, PIN; the card code stays out of the record', (tester) async {
    final server = FakeServer();
    final session = newSession(server);
    await session.start();
    await session.connect('http://10.0.0.5:8080', deviceToken);
    final scanner = ScanHub();
    uiLog
      ..enabled = null // not said yet: events are kept in memory
      ..queue.clear();
    await tester.pumpWidget(StowmeshApp(session: session, scanner: scanner));
    await tester.pumpAndSettle();
    expect(find.text(T('en')('login.badge_hint')), findsOneWidget);

    scanner.add(const Scan('CARD-NOBODY', ScanSource.device));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('login.badge')), findsOneWidget);
    expect(find.byKey(const Key('login.login')), findsNothing);
    await tester.enterText(find.byKey(const Key('login.pin')), '1234');
    await tester.tap(find.byKey(const Key('login.button')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('login.error')), findsOneWidget);           // unknown card
    expect(find.byKey(const Key('login.badge')), findsOneWidget);           // stays: scan again or go back to typing

    await tester.tap(find.byKey(const Key('login.badge_clear')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('login.login')), findsOneWidget);
    scanner.add(const Scan('CARD-JANO', ScanSource.keyboard));
    await tester.pumpAndSettle();
    await tester.enterText(find.byKey(const Key('login.pin')), '1234');
    await tester.tap(find.byKey(const Key('login.button')));
    await tester.pumpAndSettle();
    expect(session.stage, Stage.loggedIn);
    expect(server.logins.last, {'badge': 'CARD-JANO', 'pin': '1234'});
    final logged = jsonEncode(uiLog.queue);
    expect(logged, contains('"scan"'));
    expect(logged.contains('CARD-'), isFalse);                              // only the length of the card code
  });

  testWidgets('home: work waiting on the tiles; a newly allowed command shows up without logging out', (tester) async {
    final server = FakeServer();
    final session = newSession(server);
    await session.start();
    await session.connect('http://10.0.0.5:8080', deviceToken);
    await session.login('jano', '1234');
    await tester.pumpWidget(StowmeshApp(session: session, scanner: ScanHub()));
    await tester.pumpAndSettle();
    expect(find.text('1 doklad'), findsOneWidget);                  // one pick order waits
    expect(find.byKey(const Key('menu.returns')), findsNothing);

    server.userCommands = [...server.userCommands, 'receive_return'];   // new version / new role on the server
    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.paused);
    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('menu.returns')), findsOneWidget);
    expect(session.stage, Stage.loggedIn);
  });

  testWidgets('language: chosen on the device before logging in, then the person’s own kept on the server',
      (tester) async {
    final server = FakeServer()..userLang = null;
    final session = newSession(server);
    await session.start();
    await session.connect('http://10.0.0.5:8080', deviceToken);
    await tester.pumpWidget(StowmeshApp(session: session, scanner: ScanHub()));
    await tester.pumpAndSettle();
    final en = T('en'), sk = T('sk');
    expect(find.text(en('login.title')), findsWidgets);                  // device language (test: en)

    Future<void> choose(String code) async {
      await tester.tap(find.byKey(const Key('lang.button')));
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(Key('lang.$code')));
      await tester.pumpAndSettle();
    }

    await choose('sk');
    expect(find.text(sk('login.title')), findsWidgets);
    expect(await session.store.read('lang'), 'sk');                        // kept on the device
    expect(server.calls.where((c) => c.startsWith('PUT')), isEmpty);       // nobody logged in

    await session.login('jano', '1234');                                    // no language of their own yet
    await tester.pumpAndSettle();
    expect(find.byTooltip(sk('home.menu')), findsOneWidget);
    await choose('en');
    expect(server.userLang, 'en');                                          // the person's language, on the server
    expect(find.byTooltip(en('home.menu')), findsOneWidget);

    await tester.tap(find.byKey(const Key('home.menu')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('home.logout')));
    await tester.pumpAndSettle();
    expect(find.text(sk('login.title')), findsWidgets);                   // the device keeps its own
    await session.login('jano', '1234');
    await tester.pumpAndSettle();
    expect(find.byTooltip(en('home.menu')), findsOneWidget);           // follows the person

    await choose('device');                                                 // back to the language of the device
    expect(server.userLang, isNull);
    expect(find.byTooltip(sk('home.menu')), findsOneWidget);
  });
}
