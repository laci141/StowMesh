import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/step_queue.dart';
import 'package:stowmesh_scanner/steps.dart';
import 'package:stowmesh_scanner/strings.dart';

import 'fake_server.dart';

/// Review v21 (25. 12. 2026, main 9458815): the queue belongs to the installation of the server (A8).

const url = 'https://example.invalid', moved = 'https://sklad.example.invalid';

WorkStep carry([int to = 102]) => WorkStep('tag_move', {'tag_code': 'TG0000000034', 'to_location_id': to});

FakeServer serverOf(String? installation) => FakeServer()
  ..installation = installation
  ..offline = {'max_steps': 2000, 'max_hours': 8};

Future<Session> loggedIn(FakeServer server, MemoryStore store, {String at = url, String login = 'jano'}) async {
  final s = newSession(server, store);
  await s.connect(at, deviceToken);
  await s.login(login, '1234');
  return s;
}

/// The person works without network: [step] stays in the queue, then the device is disconnected.
Future<void> leave(Session s, FakeServer server, WorkStep step) async {
  server.down = true;
  s.queue.online = false;
  expect(await s.queue.add(step, 'tag:TG0000000034'), isTrue);
  await s.disconnect();
  server.down = false;
}

List<Object?> sent(FakeServer s) => [for (final c in s.commands) c['step_id']];
Iterable<String> records(MemoryStore store) =>
    store.values.keys.where((k) => k.startsWith('queue|') || k.startsWith('unsent|'));

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  test('A8 the steps find their server at a new address', () async {
    final server = serverOf('aaa'), store = MemoryStore(), step = carry();
    await leave(await loggedIn(server, store), server, step);
    final s = await loggedIn(server, store, at: moved);
    await s.flushQueue();
    expect(sent(server), [step.id]);
    expect((records(store).length, s.notice), (0, null));
  });

  test('A8 the steps of a trial do not go to the live database at the same address; both persons have number 5', () async {
    final trial = serverOf('aaa'), live = serverOf('bbb'), store = MemoryStore(), step = carry();
    final before = await loggedIn(trial, store);
    before.unsent = UnsentStep(carry(103), 5);
    await leave(before, trial, step);
    final s = await loggedIn(live, store);
    await s.flushQueue();
    expect(live.commands, isEmpty);
    expect((s.queue.length, s.unsent, s.notice?.$1, s.stepsElsewhere), (0, null, 'queue_elsewhere', 2));
    await s.disconnect();
    final back = await loggedIn(trial, store); // the trial again: they are sent
    await back.flushQueue();
    expect(sent(trial), contains(step.id));
    expect(trial.commands, hasLength(2));
  });

  test('A8 the records kept under the address move to the installation once the server has a number', () async {
    final server = serverOf(null), store = MemoryStore(), steps = [carry(), carry(103), carry(104)];
    final old = await loggedIn(server, store);
    server.down = true;
    old.queue.online = false;
    await old.queue.add(steps[0], 'tag:1');
    await old.logout(why: 'idle');
    server.down = false;
    final fero = await loggedIn(server, store, login: 'fero');
    server.down = true;
    fero.queue.online = false;
    await fero.queue.add(steps[1], 'tag:1');
    expect(records(store), {StepQueue.keyOf(url, 5), StepQueue.keyOf(url, 6)});

    server
      ..down = false
      ..commandsDown = true
      ..installation = 'aaa';
    final s = await loggedIn(server, store);
    expect(records(store), {StepQueue.keyOf('inst:aaa', 5), StepQueue.keyOf('inst:aaa', 6)});
    expect((s.queue.length, s.notice?.$1), (1, 'queue_other'));

    // a record under the address again (the server was an older one for a while): its steps go first, none twice
    final now = jsonDecode(store.values[StepQueue.keyOf('inst:aaa', 5)]!) as List;
    store.values[StepQueue.keyOf(url, 5)] = jsonEncode([{...now.first as Map, 'step': steps[2].toJson()}, ...now]);
    store.values['draft_keys'] = jsonEncode([StepQueue.keyOf(url, 5), ...jsonDecode(store.values['draft_keys']!) as List]);
    final again = await loggedIn(server, store);
    expect([for (final q in again.queue.steps) q.step.id], [steps[2].id, steps[0].id]);
    again.queue.close();
  });

  test('A8 a restart without network opens the queue of the installation', () async {
    final server = serverOf('aaa'), store = MemoryStore(), step = carry();
    final s = await loggedIn(server, store);
    server.down = true;
    s.queue.online = false;
    await s.queue.add(step, 'tag:TG0000000034');
    final again = newSession(server, store);
    await again.start();
    expect((again.stage, again.queue.steps.single.step.id), (Stage.loggedIn, step.id));
    again.queue.close();
  });

  testWidgets('A8 the home screen says it; only a lead drops them, after a question', (tester) async {
    final trial = serverOf('aaa'), live = serverOf('bbb'), store = MemoryStore();
    await leave(await loggedIn(trial, store), trial, carry());
    for (final roles in [['picker'], ['picker', 'supervisor']]) {
      live.userRoles = roles;
      final s = await loggedIn(live, store);
      final hub = ScanHub();
      addTearDown(hub.dispose);
      await tester.pumpWidget(StowmeshApp(key: UniqueKey(), session: s, scanner: hub));
      await tester.pumpAndSettle();
      expect(tester.widget<Text>(find.byKey(const Key('home.notice'))).data, T('sk')('home.queue_elsewhere', {'n': 1}));
      expect(tester.takeException(), isNull);
      expect(find.byKey(const Key('home.notice_drop')).evaluate().isNotEmpty, roles.length == 2);
    }
    await tester.tap(find.byKey(const Key('home.notice_drop')));
    await tester.pumpAndSettle();
    await tester.tap(find.text(T('sk')('common.cancel')));
    await tester.pumpAndSettle();
    expect(records(store), hasLength(1));
    await tester.tap(find.byKey(const Key('home.notice_drop')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('home.elsewhere_drop_yes')));
    await tester.pumpAndSettle();
    expect((records(store).length, find.byKey(const Key('home.notice')).evaluate().length), (0, 0));
    final s = await loggedIn(live, store);
    expect(s.notice, isNull);
  });
}
