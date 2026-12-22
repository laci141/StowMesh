// The app against a real server (review v19 T12): receipt → Move → FULL → the second piece of the same item, over
// real HTTP, so a difference between the fake server of the app tests and the real one shows here.
// Run by tests/test_app_live.py, which starts the server on a fresh database and checks the stock afterwards:
//   STOWMESH_APP_LIVE=1 python -m pytest tests/test_app_live.py
// (outside test/, so the analyzer does not see it as a test)
// ignore_for_file: invalid_use_of_visible_for_testing_member
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/screens/receive.dart' show forgetReceivingPlace;
import 'package:stowmesh_scanner/session.dart';

const server = String.fromEnvironment('STOWMESH_URL');
const token = String.fromEnvironment('STOWMESH_TOKEN');
const pin = String.fromEnvironment('STOWMESH_PIN');
const orderId = String.fromEnvironment('STOWMESH_ORDER');
const barcode = String.fromEnvironment('STOWMESH_BARCODE');

Future<ScanHub> openTile(WidgetTester tester, String tile) async {
  final session = Session(MemoryStore());
  final hub = ScanHub();
  hub.startKeyboard();
  addTearDown(hub.dispose);
  await session.start();
  await session.connect(server, token);
  await session.login('jano', pin);
  await tester.pumpWidget(StowmeshApp(session: session, scanner: hub));
  await settle(tester);
  await tap(tester, tile);
  return hub;
}

/// Real HTTP takes real time: pump until the screen stops changing and no request is waiting.
Future<void> settle(WidgetTester tester) async {
  await tester.pumpAndSettle(const Duration(milliseconds: 50), EnginePhase.sendSemanticsUpdate,
      const Duration(seconds: 20));
  await tester.pump(const Duration(milliseconds: 300));
  await tester.pumpAndSettle(const Duration(milliseconds: 50), EnginePhase.sendSemanticsUpdate,
      const Duration(seconds: 20));
}

Future<void> scan(WidgetTester tester, ScanHub hub, String code) async {
  hub.add(Scan(code, ScanSource.device));
  await settle(tester);
}

Future<void> tap(WidgetTester tester, String key) async {
  await tester.ensureVisible(find.byKey(Key(key))); // the window of the test is smaller than a reader with a big font
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(Key(key)));
  await settle(tester);
}

const _digits = [
  LogicalKeyboardKey.digit0, LogicalKeyboardKey.digit1, LogicalKeyboardKey.digit2, LogicalKeyboardKey.digit3,
  LogicalKeyboardKey.digit4, LogicalKeyboardKey.digit5, LogicalKeyboardKey.digit6, LogicalKeyboardKey.digit7,
  LogicalKeyboardKey.digit8, LogicalKeyboardKey.digit9,
];

/// The keypad of the reader, one key after another — no tap into the field.
Future<void> type(WidgetTester tester, String digits) async {
  for (final ch in digits.split('')) {
    await tester.sendKeyEvent(_digits[int.parse(ch)]);
    await tester.pump(const Duration(milliseconds: 150));
  }
  await settle(tester);
}

String message(WidgetTester tester) => tester.widget<Text>(find.byKey(const Key('work.message'))).data!;

void main() {
  LiveTestWidgetsFlutterBinding.ensureInitialized().framePolicy = LiveTestWidgetsFlutterBindingFramePolicy.fullyLive;
  setUp(() => HttpOverrides.global = null); // real sockets, not the 400 answers of flutter_test

  testWidgets('receipt: 2 pieces onto the ramp, the receipt closes without differences', (tester) async {
    forgetReceivingPlace();
    final hub = await openTile(tester, 'menu.receive');
    await tap(tester, 'recv.order.$orderId');
    await scan(tester, hub, 'PRIJEM');
    await scan(tester, hub, barcode);
    expect(find.byKey(const Key('recv.sku')), findsOneWidget);
    await type(tester, '2');
    await tap(tester, 'recv.confirm');
    expect(message(tester), startsWith('Prijaté 2 ks X-100'));
    await tap(tester, 'recv.close');
    expect(message(tester), contains('je uzavretá'));
  });

  testWidgets('Move: the place where the item lies is FULL, the next suggestion takes one piece', (tester) async {
    final hub = await openTile(tester, 'menu.putaway');
    await scan(tester, hub, barcode);
    expect(find.text('Choď na A-01-02'), findsOneWidget);
    await tap(tester, 'put.full');
    expect(message(tester), 'A-01-02 je plné — ďalší návrh');
    expect(find.text('Choď na B-05-01'), findsOneWidget);
    await scan(tester, hub, 'B-05-01');
    await type(tester, '1');
    await tap(tester, 'put.confirm');
    expect(message(tester), 'Presunuté 1 ks na B-05-01');
  });

  testWidgets('Move: the second piece of the same item is not sent to the full place', (tester) async {
    final hub = await openTile(tester, 'menu.putaway');
    await scan(tester, hub, barcode);
    expect(find.text('Choď na B-05-01'), findsOneWidget);
    await scan(tester, hub, 'B-05-01');
    await tap(tester, 'put.confirm');
    expect(message(tester), 'Presunuté 1 ks na B-05-01');
  });
}
