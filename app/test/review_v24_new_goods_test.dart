import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/screens/new_goods.dart';
import 'package:stowmesh_scanner/session.dart';

import 'review_helpers.dart' show typeOnKeypad;
import 'review_v22_queue_test.dart' show start, message, queueOn;
import 'review_v23_away_test.dart' show SlowServer;
import 'review_v24_away_test.dart' show say, press;

final _jpeg = Uint8List.fromList([0xff, 0xd8, 0xff, 0xe0, ...List.filled(40, 1)]);

/// Review v24 A4, the part its patch leaves: the New goods screen and a receipt with a label stuck now. Each of their
/// steps is a document of its own, so nothing asked about the older one after the reader was switched off.
void main() {
  setUp(() => takeGoodsPhoto = ({required bool gallery}) async => _jpeg);

  Future<void> photo(WidgetTester tester) => press(tester, 'ng.take');

  Future<void> known(WidgetTester tester, ScanHub hub) async {
    await say(tester, hub, '8580000000001');
    await press(tester, 'ask.yes');
    await say(tester, hub, 'B-05-01');
    await typeOnKeypad(tester, '3');
    await press(tester, 'ng.save');
  }

  Future<void> coded(WidgetTester tester, ScanHub hub) async {
    await photo(tester);
    await say(tester, hub, '4006381333931');
    await say(tester, hub, 'B-05-01');
    await press(tester, 'ng.save');
  }

  Future<void> codeless(WidgetTester tester, ScanHub hub) async {
    await photo(tester);
    await say(tester, hub, 'B-05-01');
    await press(tester, 'ng.save');
  }

  Future<void> newLabel(WidgetTester tester, ScanHub hub) async {
    await say(tester, hub, 'B-05-01');
    await say(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '5');
    await say(tester, hub, '6C21K9B2');
    await tester.pump(const Duration(seconds: 1));             // a careful question: too early is not taken
    await press(tester, 'ask.yes');
    await press(tester, 'rcf.add');
    await press(tester, 'rcf.send');
    await tester.pump(const Duration(seconds: 1));
    await press(tester, 'ask.yes');
  }

  /// The step is written, the reader goes off before its answer and is switched on again.
  Future<(SlowServer, ScanHub, Session)> offAfter(WidgetTester tester, String command, String tile,
      Future<void> Function(WidgetTester, ScanHub) work) async {
    final server = SlowServer()
      ..offline = queueOn
      ..tagPatterns = const [r'[0-9A-V][1-9A-C](0[1-9]|[12][0-9]|3[01])[0-9A-Q][0-9A-V]{3}']
      ..userCommands = ['capture_new_goods', 'receive_unexpected', 'receive_free'];
    final store = MemoryStore();
    final (hub, _) = await start(tester, server, store);
    await press(tester, tile);
    server.commandAnswerDelay = const Duration(seconds: 6);
    await work(tester, hub);
    expect(server.sent(command), hasLength(1), reason: 'said: ${message(tester)}');
    final off = MemoryStore()..values.addAll(store.values);
    await tester.pumpWidget(const SizedBox());
    server.commandAnswerDelay = Duration.zero;
    await tester.pump(const Duration(seconds: 7));
    final (hub2, s2) = await start(tester, server, off);
    expect(s2.unsent?.step.command, command);
    await press(tester, tile);
    return (server, hub2, s2);
  }

  Set<Object?> ids(SlowServer server, String command) => {for (final c in server.sent(command)) c['step_id']};

  for (final (what, command, tile, work) in [
    ('a known item', 'receive_unexpected', 'menu.new_goods', known),
    ('goods with a barcode', 'capture_new_goods', 'menu.new_goods', coded),
    ('goods without any code', 'capture_new_goods', 'menu.new_goods', codeless),
    ('a receipt with a label stuck now', 'receive_free', 'menu.receive_free', newLabel),
  ]) {
    testWidgets('A4 $what written, the reader switched off before its answer, entered again: written once', (tester) async {
      final (server, hub, s) = await offAfter(tester, command, tile, work);
      await work(tester, hub);
      expect(message(tester), startsWith('Neodoslané. Starší krok už prešiel'));
      await tester.pumpAndSettle();
      expect(ids(server, command), hasLength(1));
      expect(s.unsent, null);
      expect(s.queue.refused, isEmpty);                        // written: it does not wait in "Not through"
    });
  }

  testWidgets('A4 other goods than the step without an answer go at once', (tester) async {
    final (server, hub, _) = await offAfter(tester, 'capture_new_goods', 'menu.new_goods', coded);
    await photo(tester);
    await say(tester, hub, '4006381333948');
    await say(tester, hub, 'B-05-01');
    await press(tester, 'ng.save');
    expect(message(tester), startsWith('Uložené do frontu'));
    expect(ids(server, 'capture_new_goods'), hasLength(2));
  });

  testWidgets('A4 held back: an impatient press saves nothing, a press after reading it asks (really more goods)', (tester) async {
    final (server, hub, _) = await offAfter(tester, 'receive_unexpected', 'menu.new_goods', known);
    await say(tester, hub, '8580000000001');
    await press(tester, 'ask.yes');
    await say(tester, hub, 'B-05-01');
    await typeOnKeypad(tester, '3');
    await tester.tap(find.byKey(const Key('ng.save')));
    await tester.pump(const Duration(milliseconds: 300));
    expect(message(tester), startsWith('Neodoslané'));
    await tester.tap(find.byKey(const Key('ng.save')), warnIfMissed: false);
    await tester.pump(const Duration(milliseconds: 300));
    expect(ids(server, 'receive_unexpected'), hasLength(1));
    await tester.pump(const Duration(seconds: 2));
    await press(tester, 'ng.save');
    await tester.pump(const Duration(seconds: 1));
    expect(ids(server, 'receive_unexpected'), hasLength(1));
    expect(find.textContaining('Starší krok už prešiel'), findsWidgets);
    await press(tester, 'ask.no');
    expect(ids(server, 'receive_unexpected'), hasLength(1));
    await press(tester, 'ng.save');
    await tester.pump(const Duration(seconds: 1));
    await press(tester, 'ask.yes');
    expect(ids(server, 'receive_unexpected'), hasLength(2));
  });
}
