import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/steps.dart';

import 'fake_server.dart';
import 'review_v22_held_test.dart' show sessionOf;
import 'review_v22_queue_test.dart' show back, queueOn, start, tap;
import 'review_v22_store_test.dart' show serverOf;

/// Review v23 (A1): a step in "Not through" the office settled meanwhile (booked by hand). The scanner learns it from the
/// answer to "Send again" or to the drop and must not tell the person the opposite of what the office did.
void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  for (final (command, args) in [
    ('pick', {'task_id': 7, 'qty': '3', 'location_id': 101}),
    ('putaway', {'stock_id': 201, 'qty': '3', 'to_location_id': 101}),
  ]) {
    testWidgets('S1 $command settled by the office, sent again: the person is not told to take the goods back', (tester) async {
      final server = FakeServer()
        ..userCommands = ['pick', 'putaway']
        ..offline = queueOn;
      final (_, s) = await start(tester, server);
      server.refuseNext = (command, 'step_settled', 'Kancelária tento krok už vybavila — znova sa nezapíše');
      await s.queue.add(WorkStep(command, args), 'pick:3', label: '3 ks · BRZ-100');
      await s.flushQueue();
      await tester.pumpAndSettle();
      await tap(tester, 'queue.badge');
      final said = tester.widget<Text>(find.byKey(const Key('queue.refused.action'))).data!;
      expect(said, isNot(anyOf(contains('Vráť tovar'), contains('stále na pôvodnom mieste'))), reason: said);
      await back(tester);
    });
  }

  test('S2 dropped after the office settled it: the person learns that the office has dealt with the goods', () async {
    final server = serverOf('aaa');
    final s = sessionOf(server, MemoryStore(), (r) async => r.url.path.endsWith('/drop_refused_step')
        ? http.Response('{"status": "settled"}', 200, headers: {'content-type': 'application/json'})
        : null);
    await s.connect('https://example.invalid', deviceToken);
    await s.login('jano', '1234');
    server.refuseNext = ('putaway', 'bad_state', 'x');
    await s.queue.add(WorkStep('putaway', {'stock_id': 201, 'qty': '3', 'to_location_id': 101}), 'stock:201', label: '3 ks');
    await s.flushQueue();
    await s.queue.discard(s.queue.refused.single);
    await s.flushQueue();
    expect(s.queue.length, 0);
    expect(s.notice, isNotNull, reason: 'nobody says that the office has booked the goods meanwhile');
    s.queue.close();
  });

  testWidgets('S3 dropped after the office settled it, the server not told yet: still not told to take the goods back', (tester) async {
    final server = FakeServer()
      ..userCommands = ['pick', 'putaway']
      ..offline = queueOn;
    final (_, s) = await start(tester, server);
    server.refuseNext = ('pick', 'step_settled', 'Kancelária tento krok už vybavila — znova sa nezapíše');
    await s.queue.add(WorkStep('pick', {'task_id': 7, 'qty': '3', 'location_id': 101}), 'pick:3', label: '3 ks · BRZ-100');
    await s.flushQueue();
    await tester.pumpAndSettle();
    await tap(tester, 'queue.badge');
    expect(find.byKey(const Key('queue.resend')), findsNothing); // another quantity would be refused the same way
    server.failNext = (409, '{"error": "concurrent_change", "message": "x"}');
    await tap(tester, 'queue.discard');
    expect(find.descendant(of: find.byType(AlertDialog), matching: find.textContaining('Vráť tovar')), findsNothing);
    await tap(tester, 'queue.discard.yes');
    final said = tester.widget<Text>(find.byKey(const Key('queue.refused.action'))).data!;
    expect(said, contains('Kancelária'));
    await back(tester);
  });

  // Capability review 415: the office settles the step only after the server refused it for another reason - the usual
  // order. The person opens the list in the evening and does what it says before tapping anything.
  Future<(FakeServer, Session)> refusedBefore(WidgetTester tester, String command, Map<String, Object?> args) async {
    final server = FakeServer()
      ..userCommands = ['pick', 'putaway']
      ..offline = queueOn;
    final (_, s) = await start(tester, server);
    server.refuseNext = (command, 'bad_state', 'Dôvod odmietnutia');
    await s.queue.add(WorkStep(command, args), 'pick:3', label: '3 ks · BRZ-100');
    await s.flushQueue();
    await tester.pumpAndSettle();
    return (server, s);
  }

  String card(WidgetTester tester) => tester.widget<Text>(find.byKey(const Key('queue.refused.action'))).data!;
  final old = anyOf(contains('Vráť tovar'), contains('stále na pôvodnom mieste'));

  for (final (command, args) in [
    ('pick', {'task_id': 7, 'qty': '3', 'location_id': 101}),
    ('putaway', {'stock_id': 201, 'qty': '3', 'to_location_id': 101}),
  ]) {
    testWidgets('S4 $command settled after its refusal: the opened list does not say the opposite of the office', (tester) async {
      final (server, s) = await refusedBefore(tester, command, args);
      server.officeSettled.add(s.queue.refused.single.step.id);
      await tap(tester, 'queue.badge');
      expect(card(tester), contains('Kancelária'));
      expect(find.byKey(const Key('queue.resend')), findsNothing);
      await back(tester);
    });

    testWidgets('S5 $command settled while the list is open: the question before the drop knows it', (tester) async {
      final (server, s) = await refusedBefore(tester, command, args);
      await tap(tester, 'queue.badge');
      expect(card(tester), old); // not settled: the goods go back
      server.officeSettled.add(s.queue.refused.single.step.id);
      await tap(tester, 'queue.discard');
      final asked = find.byType(AlertDialog);
      expect(find.descendant(of: asked, matching: find.textContaining('Kancelária')), findsOneWidget);
      expect(find.descendant(of: asked, matching: find.textContaining('Vráť tovar')), findsNothing);
      await tap(tester, 'queue.discard.yes');
      expect(s.queue.length, 0);
    });
  }

  testWidgets('S6 slow Wi-Fi: no instruction before the answer, one question for two taps', (tester) async {
    final (server, s) = await refusedBefore(tester, 'pick', {'task_id': 7, 'qty': '3', 'location_id': 101});
    server
      ..officeSettled.add(s.queue.refused.single.step.id)
      ..latency = const Duration(seconds: 5);
    await tester.tap(find.byKey(const Key('queue.badge')).first);
    await tester.pump();
    await tester.pump(const Duration(seconds: 1));
    expect(card(tester), isNot(old));
    await tester.tap(find.byKey(const Key('queue.discard')));
    await tester.pump();
    await tester.tap(find.byKey(const Key('queue.discard')), warnIfMissed: false);
    await tester.pump(const Duration(milliseconds: 2500)); // longer than the person waits: what the scanner knows
    expect(card(tester), old);
    await tester.pump(const Duration(seconds: 3)); // the late answer still changes it
    await tester.pumpAndSettle();
    expect(card(tester), contains('Kancelária'));
    expect(find.byType(AlertDialog), findsOneWidget);
    server.latency = Duration.zero;
    await tester.pumpAndSettle(const Duration(seconds: 1));
  });

  testWidgets('S7 dropped, the server not told yet, settled meanwhile: the list knows it', (tester) async {
    final (server, s) = await refusedBefore(tester, 'pick', {'task_id': 7, 'qty': '3', 'location_id': 101});
    final id = s.queue.refused.single.step.id;
    server.refuseNext = ('drop_refused_step', 'concurrent_change', 'x');
    await s.queue.discard(s.queue.refused.single);
    await s.flushQueue();
    await tester.pumpAndSettle();
    server.officeSettled.add(id);
    await tap(tester, 'queue.badge');
    expect(card(tester), contains('Kancelária'));
    await tap(tester, 'queue.again');
    expect(s.queue.length, 0);
  });
}
