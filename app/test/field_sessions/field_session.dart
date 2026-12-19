import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/testing.dart';
import 'package:stowmesh_scanner/api.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/update.dart';
import 'package:stowmesh_scanner/widgets/scan_bar.dart' show PadAnswer;

import '../fake_server.dart';
import '../review_helpers.dart';
import '../zebra_screen.dart';

/// Model sessions of the field tests (app/test/field_sessions/README.md): what a person really did on the reader,
/// step by step as meant (not tap by tap), with the behaviour the app must show today. A failing step names the
/// field test, the time of the event in its record and what the person did.
///
/// MONKEY_SCREEN=zebra runs them on the Zebra MC3300x screen (the release gate does both).
class FieldSession {
  FieldSession._(this.tester, this.name, this.server, this.hub);

  final WidgetTester tester;
  final String name;
  final FakeServer server;
  final ScanHub hub;

  /// Logged in on the menu, the keypad of the reader on, like a picker who just turned the reader on.
  static Future<FieldSession> start(WidgetTester tester, String name, FakeServer server) async {
    if (Platform.environment['MONKEY_SCREEN'] == 'zebra') useZebraScreen(tester);
    // a tap that hits something else (a panel over the button) did nothing for the person: the step fails
    WidgetController.hitTestWarningShouldBeFatal = true;
    addTearDown(() => WidgetController.hitTestWarningShouldBeFatal = false);
    final session = Session(MemoryStore(), clientFactory: (s) => ApiClient(s, client: MockClient(server.handle)));
    final hub = ScanHub();
    await session.start();
    await session.connect('http://10.0.0.5:8080', deviceToken);
    await session.login('jano', '1234');
    await tester.pumpWidget(StowmeshApp(session: session, scanner: hub));
    await tester.pumpAndSettle();
    hub.startKeyboard();
    addTearDown(hub.dispose);
    return FieldSession._(tester, name, server, hub);
  }

  /// One step of the record: [at] is the time in the record, [did] what the person did, [check] what must follow.
  Future<void> step(String at, String did, Future<void> Function() check) async {
    try {
      await check();
    } on TestFailure catch (e) {
      throw TestFailure('$name $at — $did\n${e.message}');
    }
  }

  Future<void> scan(String code) async {
    hub.add(Scan(code, ScanSource.device));
    await tester.pumpAndSettle();
  }

  Future<void> tap(String key) async {
    if (find.byKey(Key(key)).evaluate().isEmpty && find.byType(Scrollable).evaluate().isNotEmpty) {
      // scrolled away (and not built) on the small screen: the person scrolls back up to it
      await tester.scrollUntilVisible(find.byKey(Key(key)), -200, scrollable: find.byType(Scrollable).first);
    }
    await tester.ensureVisible(find.byKey(Key(key)));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(Key(key)));
    await tester.pumpAndSettle();
  }

  /// A tap on "+"/"−"; a switched-off button (at the most / at 0) takes no tap, as on the reader.
  Future<void> tapIcon(IconData icon) async {
    final b = find.widgetWithIcon(IconButton, icon).last;
    if (tester.widget<IconButton>(b).onPressed == null) return;
    await tester.ensureVisible(b);
    await tester.pumpAndSettle();
    await tester.tap(b);
    await tester.pumpAndSettle();
  }

  /// The answer of a question, after the person read it (an answer before that is not taken).
  Future<void> answer(String which) async {
    await tester.pump(PadAnswer.armAfter);
    await tester.tap(find.byKey(Key('ask.$which')));
    await tester.pumpAndSettle();
  }

  Future<void> back() async {
    await tester.binding.handlePopRoute();
    await tester.pumpAndSettle();
  }

  String get prompt => promptOf(tester);
  String? get message => messageOf(tester);
  String qty() => field(tester, 'pick.qty');

  /// What the list or the menu says to a scan it does not take.
  String? get snack {
    final f = find.descendant(of: find.byKey(const Key('scan.not_here')), matching: find.byType(Text));
    return f.evaluate().isEmpty ? null : tester.widget<Text>(f.first).data;
  }

  /// The PIN typed on the reader's own keys (no tap on the screen keypad in the record), then PRIHLÁSIŤ. The keys
  /// go both ways on the reader: as key events (the scanner listens to them) and as text into the field.
  Future<void> keysPin(String pin) async {
    await tap('login.pin');
    for (final d in pin.split('')) {
      await tester.sendKeyEvent(LogicalKeyboardKey(LogicalKeyboardKey.digit0.keyId + int.parse(d)));
    }
    await tester.enterText(find.byKey(const Key('login.pin')), pin);
    await tester.pumpAndSettle();
    await tap('login.button');
  }

  /// "Update": downloaded whole, checked and handed to Android (the installation itself is the system's); the
  /// checksums of what was handed over.
  Future<List<String>> update() async {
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
    await tester.tap(find.byKey(const Key('update.button')));
    for (var i = 0; i < 100 && asked.isEmpty; i++) { // file I/O runs outside the fake clock
      await tester.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 20)));
      await tester.pump();
    }
    await tester.pumpAndSettle();
    return asked;
  }

  /// Commands of [name] the reader sent (each step once: a repeat of the same step id is not counted).
  List<Map<String, dynamic>> sent(String name) => server.sent(name).toList();

  /// The rule of the warehouse the random simulator did not check (test #70 R2): nothing started is lost. At the
  /// end of a session (on the pick list) every open parcel is reachable from it (its order card is there), and every
  /// refusal of the server was one the session expected.
  Future<void> nothingLost({int refusals = 0}) async {
    await step('end', 'nothing in progress is lost', () async {
      for (final p in server.parcels.values.where((p) => p['status'] == 'open')) {
        expect(find.byKey(Key('pick.order.${p['outbound_order_id']}')), findsOneWidget,
            reason: 'open parcel ${p['sscc']} of order ${p['outbound_order_id']} cannot be found on the pick list');
      }
      expect(server.refused, refusals, reason: 'the server refused a step: ${server.lastRefusal}');
    });
  }
}

String promptOf(WidgetTester tester) => prompt(tester);
String? messageOf(WidgetTester tester) => message(tester);
