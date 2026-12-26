import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/step_queue.dart';
import 'package:stowmesh_scanner/steps.dart';

import 'fake_server.dart';
import 'review_helpers.dart' show typeOnKeypad;
import 'review_v22_queue_test.dart' show back, queueOn, scan, start, tap;
import 'review_v22_store_test.dart' show PickyStore, carry, loggedIn, serverOf;

/// Review v22: what the tests of the reviewer do not reach - the item of a step (A5), a conflict (A4), the records of the
/// device moved to the installation on a full device (A28), a pick kept before the parts had their own documents (A27).
void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  for (final knows in [true, false]) {
    testWidgets('A5 a move says its item to a server that ${knows ? 'takes' : 'does not know'} it', (tester) async {
      final server = FakeServer()
        ..userCommands = ['putaway', 'tag_move']
        ..offline = queueOn
        ..stepItem = knows
        ..putawayCodes = ['8580000000001', 'A-01-02'];
      final (hub, s) = await start(tester, server);
      await tap(tester, 'menu.putaway');
      await scan(tester, hub, '8580000000001');
      await scan(tester, hub, 'A-01-02');
      await typeOnKeypad(tester, '4');
      await tap(tester, 'put.confirm');
      expect(server.sent('putaway').single['step_item_id'], knows ? 40 : null);
      expect(server.badRequests, isEmpty);
      expect(s.queue.length, 0);
    });
  }

  test('A5 the item stays with the step on the device and goes with its drop', () async {
    final step = WorkStep('putaway', {'stock_id': 201, 'qty': '4', 'to_location_id': 101}, item: 40);
    expect(WorkStep.fromJson(step.toJson())!.item, 40);
    expect(step.withArgs({...step.args, 'qty': '3'}).item, 40);
    final server = serverOf('aaa'), s = await loggedIn(server, MemoryStore());
    server.refuseNext = ('putaway', 'wrong_item', 'x');
    await s.queue.add(step, 'stock:201');
    await s.flushQueue();
    await s.queue.discard(s.queue.refused.single);
    await s.flushQueue();
    expect(server.dropped[step.id]!['dropped_args'], containsPair('item_id', 40));
    s.queue.close();
  });

  testWidgets('A4 the server has the step with another quantity: the goods stay, no other quantity is offered', (tester) async {
    final server = FakeServer()
      ..userCommands = ['pick']
      ..offline = queueOn;
    final (_, s) = await start(tester, server);
    server.refuseNext = ('pick', 'step_conflict', 'Krok už bol použitý');
    await s.queue.add(WorkStep('pick', {'task_id': 7, 'qty': '3', 'location_id': 101}), 'pick:3', label: '3 ks · BRZ-100');
    await s.flushQueue();
    await tester.pumpAndSettle();
    await tap(tester, 'queue.badge');
    expect(tester.widget<Text>(find.byKey(const Key('queue.refused.action'))).data, contains('Server tento krok už má'));
    expect(find.byKey(const Key('queue.resend')), findsNothing);
    await back(tester);
  });

  test('A9 a step sent directly does not go to another database either', () async {
    final server = serverOf('aaa'), s = await loggedIn(server, MemoryStore());
    server.installation = 'bbb';
    await expectLater(runStep(s, carry()), throwsA(anything));
    expect(server.commands, isEmpty);
    await s.refresh();
    expect((s.stage, s.loggedOutWhy), (Stage.loggedOut, 'expired'));
    await s.login('jano', '1234'); // the other database is known now
    await runStep(s, carry());
    expect(server.commands, hasLength(1));
    s.queue.close();
  });

  test('A28 the steps of the person that could not be moved are worked with where they are, a colleague\'s are not said to be '
      'for another server', () async {
    for (final stuck in [5, 6]) {
      final server = serverOf(null), store = PickyStore();
      for (final who in ['jano', 'fero']) {
        server.down = false;
        final old = await loggedIn(server, store, login: who);
        server.down = true;
        old.queue.online = false;
        await old.queue.add(carry(who == 'jano' ? 102 : 103, who == 'jano' ? 'TG0000000034' : 'TG0000000026'), 'tag:1');
        old.queue.close();
      }
      server
        ..down = false
        ..commandsDown = true
        ..installation = 'aaa';
      store.full = (k) => k == StepQueue.keyOf('inst:aaa', stuck);
      final s = await loggedIn(server, store);
      expect((s.queue.length, s.stepsElsewhere), (1, 0), reason: 'stuck: $stuck');
      s.queue.close();
      store.full = null;
      for (final who in ['jano', 'fero']) {
        final next = await loggedIn(server, store, login: who);
        expect((next.queue.length, next.stepsElsewhere), (1, 0), reason: 'stuck: $stuck, then $who');
        next.queue.close();
      }
      expect(store.values.keys.where((k) => k.startsWith('queue|http')), isEmpty);
    }
  });

  test('A27 a pick kept by an older version of the app belongs to each part of the order', () {
    final q = QueuedStep(WorkStep('pick', {'task_id': 7, 'qty': '1'}), 'pick:3');
    expect([for (final d in ['pick:3', 'pick:3:B', 'pick:33', 'receipt:3']) q.isOf(d)], [true, true, false, false]);
  });
}
