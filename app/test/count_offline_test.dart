import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/session.dart';

import 'count_test.dart' show message, scan, tap;
import 'fake_server.dart';
import 'review_helpers.dart' show typeOnKeypad;

/// B2 offline (design 20, chapter 4) on the counting screen: a server with the queue (GET /v1/auth/me → offline).
Future<(FakeServer, ScanHub, Session)> openCounting(WidgetTester tester, {Map<String, int>? offline}) async {
  final server = FakeServer()
    ..userCommands = ['count_scan', 'finish_location', 'tag_move']
    ..offline = offline ?? {'max_steps': 2000, 'max_hours': 8}
    ..countCodes = ['8580000000001', 'TG0000000026'];
  final session = newSession(server);
  final scanner = ScanHub();
  scanner.startKeyboard();
  addTearDown(scanner.dispose);
  await session.start();
  await session.connect('http://10.0.0.5:8080', deviceToken);
  await session.login('jano', '1234');
  await tester.pumpWidget(StowmeshApp(session: session, scanner: scanner));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(const Key('menu.count')));
  await tester.pumpAndSettle();
  return (server, scanner, session);
}

Future<void> count(WidgetTester tester, String qty, String button) async {
  await typeOnKeypad(tester, qty);
  await tap(tester, button);
}

/// Lets the queue try again after its pause (1 s … 30 s).
Future<void> waitForQueue(WidgetTester tester) async {
  for (var i = 0; i < 4; i++) {
    await tester.pump(const Duration(seconds: 31));
    await tester.pumpAndSettle();
  }
}

void main() {
  testWidgets('without network the counts of a place go into the queue and the screen goes on; back online they are '
      'written once and in order, and only then the place is finished', (tester) async {
    final (server, hub, session) = await openCounting(tester);
    await scan(tester, hub, 'A-01-02');
    server.down = true;

    await scan(tester, hub, '8580000000001');           // read from the codes of the place, no call
    await count(tester, '5', 'count.confirm');
    expect(message(tester), 'BRZ-100: 5 ks');
    expect(find.byKey(const Key('count.done.40')), findsOneWidget);
    await scan(tester, hub, '8580000000001');
    expect(find.text('Doteraz zadané: 5 ks'), findsOneWidget);
    await count(tester, '3', 'count.add');
    expect(message(tester), 'BRZ-100: 8 ks');           // the sum as the server will write it
    await tap(tester, 'count.todo.TG0000000026');
    await count(tester, '0', 'count.confirm');
    expect(session.queue.waiting, 3);
    expect(server.sent('count_scan'), isEmpty);

    await tap(tester, 'count.finish');                  // finishing never goes offline: the counts go first
    expect(message(tester), contains('(3)'));
    expect(server.sent('finish_location'), isEmpty);
    expect(find.text('A-01-02'), findsOneWidget);       // still on the place

    server.down = false;
    await waitForQueue(tester);
    expect(session.queue.length, 0);
    final sent = server.sent('count_scan').toList();
    expect([for (final s in sent) (s['mode'], s['qty'], s['from_qty'])],
        [('set', '5', null), ('add', '3', '5'), ('set', '0', null)]);
    expect({for (final s in sent) s['step_id']}.length, 3);
    expect(server.entries.firstWhere((e) => e['item_id'] == 40)['qty_counted'], '8');

    await tap(tester, 'count.finish');
    expect(server.sent('finish_location').length, 1);
    expect(message(tester), 'Miesto A-01-02 je spočítané');
  });

  // review run 254: the entries come from the server; the counts still in the queue must be in them after a reopen
  testWidgets('a place opened again shows its counts still in the queue; back online they are written once',
      (tester) async {
    final (server, hub, session) = await openCounting(tester);
    await scan(tester, hub, 'A-01-02');
    server.commandsDown = true;                          // the place loads, the commands get no answer
    await scan(tester, hub, '8580000000001');
    await count(tester, '5', 'count.confirm');
    await scan(tester, hub, '8580000000001');
    await count(tester, '3', 'count.add');
    expect(session.queue.waiting, 2);

    await tester.tap(find.byType(BackButton));           // leave the place, the server has nothing counted
    await tester.pumpAndSettle();
    if (find.byKey(const Key('ask.yes')).evaluate().isNotEmpty) await tap(tester, 'ask.yes');
    await scan(tester, hub, 'A-01-02');
    expect(find.byKey(const Key('count.done.40')), findsOneWidget);
    await scan(tester, hub, '8580000000001');
    expect(find.text('Doteraz zadané: 8 ks'), findsOneWidget); // not "not counted yet": 5 + 3 wait on the device

    server.commandsDown = false;
    await waitForQueue(tester);
    expect([for (final s in server.sent('count_scan')) (s['mode'], s['qty'])], [('set', '5'), ('add', '3')]);
    expect(server.entries.firstWhere((e) => e['item_id'] == 40)['qty_counted'], '8');
  });

  // review run 343: a count kept before the place was opened again has nothing to take back on the screen, and without
  // the copy of the place a lost load after the refusal left it shown as counted
  testWidgets('a count kept before the place was opened again, refused while the load after it is lost, keeps Retry',
      (tester) async {
    final (server, hub, session) = await openCounting(tester);
    await scan(tester, hub, 'A-01-02');
    server.commandsDown = true;
    await scan(tester, hub, '8580000000001');
    await count(tester, '5', 'count.confirm');
    final doc = session.queue.steps.single.doc;
    await tester.tap(find.byType(BackButton));
    await tester.pumpAndSettle();
    if (find.byKey(const Key('ask.yes')).evaluate().isNotEmpty) await tap(tester, 'ask.yes');
    await scan(tester, hub, 'A-01-02');
    expect(find.byKey(const Key('count.done.40')), findsOneWidget);
    await session.kept.drop(doc);                        // as a step the screen does not foretell does

    server
      ..refuseNext = ('count_scan', 'bad_qty', 'Neplatné množstvo')
      ..loseNextGet = '/v1/work/count/'
      ..commandsDown = false;
    await waitForQueue(tester);
    expect(session.queue.refused, hasLength(1));
    expect(server.loseNextGet, isNull);                  // the load after the refusal was lost
    await tap(tester, 'work.retry');
    expect(find.byKey(const Key('count.done.40')), findsNothing); // the server has no count of it
    expect(find.byKey(const Key('work.retry')), findsNothing);
  });

  testWidgets('a refused count, the place read after it lost: the reason stays, "Retry" reads the place (review run 394)',
      (tester) async {
    final (server, hub, _) = await openCounting(tester);
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    server
      ..refuseNext = ('count_scan', 'count_conflict', 'Medzitým zadal niekto iný')
      ..loseNextGet = '/v1/work/count/';
    await count(tester, '5', 'count.confirm');
    expect(server.loseNextGet, isNull);
    expect(message(tester), 'Medzitým zadal niekto iný');
    await tap(tester, 'work.retry');
    expect(find.byKey(const Key('work.message')), findsNothing);
    expect(find.byKey(const Key('work.retry')), findsNothing);
  });

  // review run 260: a restart while the Wi-Fi is down (Android killed the app) — the person goes on counting from
  // what the device kept; a device left alone past the idle limit asks for the login; a session the server ended
  // in the meantime goes to the login when the network is back, and the counts wait for the same person
  // review run 263: 'outage goes on' — the list and the place open from the copies kept on the device, no read answers
  for (final after in ['network back', 'idle', 'session ended', 'outage goes on']) {
    testWidgets('a restart with no network at all: $after', (tester) async {
      final (server, hub, session) = await openCounting(tester);
      await scan(tester, hub, 'A-01-02');
      server.commandsDown = true;
      await scan(tester, hub, '8580000000001');
      await count(tester, '5', 'count.confirm');
      expect(session.queue.waiting, 1);

      session.queue.close();
      server.down = true;
      final store = session.store as MemoryStore;
      if (after == 'idle') {
        store.values['last_activity'] = DateTime.now().toUtc().subtract(const Duration(minutes: 31)).toIso8601String();
      }
      final again = newSession(server, store);
      final hub2 = ScanHub()..startKeyboard();
      addTearDown(hub2.dispose);
      await tester.pumpWidget(const SizedBox());
      await again.start();
      if (after == 'idle') {
        expect(again.stage, Stage.loggedOut);
        expect(again.loggedOutWhy, 'idle');
        expect(again.queue.isOpen, isFalse);
        expect(store.values['session_token'], isNull);
        expect(store.values['me'], isNull);
        return;
      }
      expect(again.stage, Stage.loggedIn);
      expect(again.queue.waiting, 1);
      await tester.pumpWidget(StowmeshApp(session: again, scanner: hub2));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('queue.state.offline')), findsOneWidget);

      if (after == 'session ended') {
        server.session = null;                              // the server ended the session meanwhile
        server.down = false;
        server.commandsDown = false;
        await again.refresh();
        expect(again.stage, Stage.loggedOut);
        expect(again.loggedOutWhy, 'expired');
        expect(server.sent('count_scan'), isEmpty);
        await again.login('jano', '1234');                  // the same person: the count goes with its own id
        await waitForQueue(tester);
        expect(again.queue.length, 0);
        expect(server.sent('count_scan').map((s) => s['qty']), ['5']);
        return;
      }
      if (after != 'outage goes on') server.down = false;
      server.commandsDown = true;                           // the reads load (or nothing does), the commands do not
      await tester.tap(find.byKey(const Key('menu.count')));
      await tester.pumpAndSettle();
      await scan(tester, hub2, 'A-01-02');
      await scan(tester, hub2, '8580000000001');
      expect(find.text('Doteraz zadané: 5 ks'), findsOneWidget); // the kept place and the 5 waiting
      await count(tester, '3', 'count.add');
      expect(message(tester), 'BRZ-100: 8 ks');
      expect(again.queue.waiting, 2);
      expect(server.sent('count_scan'), isEmpty);
      server.down = false;
      server.commandsDown = false;
      await waitForQueue(tester);
      expect(again.queue.length, 0);
      expect([for (final s in server.sent('count_scan')) (s['mode'], s['qty'])], [('set', '5'), ('add', '3')]);
      expect(server.entries.firstWhere((e) => e['item_id'] == 40)['qty_counted'], '8');
    });
  }

  // design 20 4.3: a count that comes late after the goods moved is "count again" — the place that kept it says so
  testWidgets('a kept count the server answers later with "count again" puts the item back to count, in red',
      (tester) async {
    final (server, hub, session) = await openCounting(tester);
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    await count(tester, '5', 'count.confirm');            // online: 5
    server.commandsDown = true;
    await scan(tester, hub, '8580000000001');
    await count(tester, '3', 'count.add');                // kept: 8 foretold
    expect(message(tester), 'BRZ-100: 8 ks');
    expect(find.byKey(const Key('count.done.40')), findsOneWidget);

    server
      ..moveBetweenEntries = true                          // picked from the place before the count arrives
      ..commandsDown = false;
    await waitForQueue(tester);
    expect(session.queue.length, 0);
    expect(server.entries.firstWhere((e) => e['item_id'] == 40)['needs_recount'], true);
    expect(find.byKey(const Key('count.done.40')), findsNothing);
    expect(find.byKey(const Key('count.todo.40')), findsOneWidget);
    expect(find.byKey(const Key('work.error')), findsOneWidget);
  });

  testWidgets('a counted item whose reload is lost shows the total the server answered', (tester) async {
    final (server, hub, _) = await openCounting(tester);
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    server.loseNextGet = '/v1/work/count/';
    await count(tester, '9', 'count.confirm');
    expect(find.byKey(const Key('count.done.40')), findsOneWidget);
    expect(find.descendant(of: find.byKey(const Key('count.done.40')), matching: find.text('9 ks')), findsOneWidget);
  });

  testWidgets('a count whose answer is lost goes into the queue with its own id — no "Retry", written once',
      (tester) async {
    final (server, hub, session) = await openCounting(tester);
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    server.loseNextAnswer = true;                        // written, the answer lost
    await count(tester, '5', 'count.confirm');
    expect(message(tester), 'BRZ-100: 5 ks');
    expect(find.byKey(const Key('work.retry')), findsNothing);
    await waitForQueue(tester);
    expect(session.queue.length, 0);
    final sent = server.sent('count_scan').toList();
    expect(sent.length, 2);                              // the same step again, the server answers what it wrote
    expect(sent[0]['step_id'], sent[1]['step_id']);
    expect(server.entries.firstWhere((e) => e['item_id'] == 40)['qty_counted'], '5');
  });

  testWidgets('a server whose warehouse keeps no steps (offline_max_steps 0) counts online as before, with "Retry"',
      (tester) async {
    final (server, hub, session) = await openCounting(tester, offline: {'max_steps': 0, 'max_hours': 8});
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    server.down = true;
    await count(tester, '5', 'count.confirm');
    expect(find.byKey(const Key('work.retry')), findsOneWidget);
    expect(session.queue.length, 0);
    server.down = false;
    await tap(tester, 'work.retry');
    expect(server.sent('count_scan').length, 1);
    expect(message(tester), 'BRZ-100: 5 ks');
  });
}
