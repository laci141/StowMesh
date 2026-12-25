import 'dart:async';
import 'dart:convert';
import 'dart:io' show HttpDate;

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:stowmesh_scanner/api.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/step_queue.dart';
import 'package:stowmesh_scanner/steps.dart';
import 'package:stowmesh_scanner/strings.dart';

import 'fake_server.dart';

/// Review v21 (25. 12. 2026, main 9458815): the queue belongs to the installation of the server (A8), the step kept apart
/// does not overtake it (A16), only the server refuses a step (A17), a step held back does not end the work offline (A18),
/// an ended session is said (A20).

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

WorkStep move(int i) => WorkStep('putaway', {'stock_id': i, 'qty': '1', 'to_location_id': 5});

/// A session whose calls [hook] may answer instead of the server.
Future<Session> hooked(FakeServer server, MemoryStore store, Future<http.Response?> Function(http.Request r) hook) async {
  newSession(server, store);
  final s = Session(store,
      clientFactory: (u) => ApiClient(u, client: MockClient((r) async => await hook(r) ?? await server.handle(r))));
  await s.connect(url, deviceToken);
  await s.login('jano', '1234');
  return s;
}

http.Response ok([Map<String, Object?> body = const {'ok': true}, int status = 200]) =>
    http.Response.bytes(utf8.encode(jsonEncode(body)), status, headers: {'content-type': 'application/json'});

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

  group('A16 the step kept apart goes after the older ones in the queue', () {
    Future<(FakeServer, Session, WorkStep, WorkStep)> kept() async {
      final server = serverOf('aaa'), s = await loggedIn(server, MemoryStore());
      final older = carry(), apart = carry(103);
      server.commandsDown = true;
      s.queue.online = false;
      await s.queue.add(older, 'tag:TG0000000034');
      s.unsent = UnsentStep(apart, 5);
      return (server, s, older, apart);
    }

    test('"Send again" on the home screen', () async {
      final (server, s, older, apart) = await kept();
      await s.retryUnsent();
      expect((sent(server).length, s.notice?.$1, s.unsent?.step.id), (0, 'unsent_unknown', apart.id));
      server.commandsDown = false;
      await s.retryUnsent();
      expect(sent(server), [older.id, apart.id]);
      expect((s.notice?.$1, s.unsent), ('unsent_ok', null));
    });

    test('a new login', () async {
      final (server, s, older, apart) = await kept();
      await s.logout(why: 'idle');
      server.commandsDown = false;
      await s.login('jano', '1234');
      expect(sent(server), [older.id, apart.id]);
    });
  });

  for (final status in [302, 401, 403, 404, 408, 429]) {
    test('A17 HTTP $status without the error of the API (a proxy, the login page of a Wi-Fi) refuses nothing', () async {
      final s = await hooked(serverOf('aaa'), MemoryStore(), (r) async => r.url.path.startsWith('/v1/commands/')
          ? http.Response('<html>login</html>', status, headers: {'content-type': 'text/html'})
          : null);
      await s.queue.add(move(1), 'stock:1');
      await s.queue.add(move(2), 'stock:2');
      await s.flushQueue();
      expect((s.queue.refused.length, s.queue.waiting, s.stage, s.queue.online), (0, 2, Stage.loggedIn, false));
      s.queue.close();
    });
  }

  test('A17 a body too large for the proxy is refused: it would never pass', () {
    expect(ApiException(413, 'http_413', 'HTTP 413').isUnanswered, isFalse);
    expect(ApiException(404, 'not_found', 'x').isUnanswered, isFalse);
  });

  test('A18 a step behind a refused one of its document does not end the work without network', () async {
    var now = DateTime.now().toUtc();
    final q = StepQueue(MemoryStore(), clock: () => now);
    await q.open(url, 5);
    await q.add(move(1), 'receipt:1');
    await q.add(move(2), 'receipt:1');
    await q.flush((_) async => throw ApiException(409, 'bad_state', 'refused'));
    now = now.add(const Duration(hours: 9));
    expect((q.refused.length, q.waiting, q.full), (1, 1, false));
    expect(await q.add(move(3), 'receipt:2'), isTrue);
    now = now.add(const Duration(hours: 9)); // this one could be sent: its age counts
    expect(q.full, isTrue);
  });

  test('a device with its clock 9 h ahead works without network as the others', () async {
    addTearDown(() => serverClockOffset = Duration.zero);
    final now = DateTime.now();
    learnServerClock(HttpDate.format(now.subtract(const Duration(hours: 9)).toUtc()), now);
    final q = StepQueue(MemoryStore());
    await q.open(url, 5);
    expect(await q.add(move(1), 'stock:1'), isTrue);
    expect(await q.add(move(2), 'stock:2'), isTrue);
  });

  test('A20 the queue refused for an ended session sends the person to the login; the step waits', () async {
    final server = serverOf('aaa'), store = MemoryStore(), step = carry();
    final s = await loggedIn(server, store);
    server.session = 'another';
    await s.queue.add(step, 'tag:TG0000000034');
    await s.flushQueue();
    await Future<void>.delayed(Duration.zero);
    expect((s.stage, s.loggedOutWhy), (Stage.loggedOut, 'expired'));
    await s.login('jano', '1234');
    await s.flushQueue();
    expect(sent(server), [step.id]);
  });

  test('a colleague logs in while a step of the previous person is on the way: their own queue goes on', () async {
    final server = serverOf(null), store = MemoryStore(), his = carry(), hers = move(1);
    final f = StepQueue(store);
    await f.open(url, 6);
    await f.add(his, 'tag:TG0000000034');
    final slow = Completer<void>();
    final s = await hooked(server, store, (r) async {
      if (!r.body.contains(hers.id)) return null;
      await slow.future;
      return ok();
    });
    await s.queue.add(hers, 'stock:1');
    final sending = s.flushQueue();
    await Future<void>.delayed(const Duration(milliseconds: 5));
    await s.logout(why: 'idle');
    await s.login('fero', '1234');
    expect(s.queue.waiting, 1);
    slow.complete();
    await sending;
    expect(sent(server), [his.id]);
    expect(s.queue.length, 0);
  });

  test('a step waiting for a replan is not written under a colleague who logged in meanwhile', () async {
    final step = carry(), gate = Completer<void>(), first = Completer<void>(), by = <String?>[];
    final s = await hooked(serverOf('aaa'), MemoryStore(), (r) async {
      if (r.url.path.endsWith('process_replan')) return ok();
      if (!r.url.path.startsWith('/v1/commands/') || !r.body.contains(step.id)) return null;
      by.add(r.headers['Authorization']);
      if (by.length > 1) return ok();
      first.complete();
      await gate.future;
      return ok({'status': 'pending_replan', 'code': 'moved', 'message': 'x', 'replan_ids': [1]}, 202);
    });
    final sending = s.queue.add(step, 'tag:TG0000000034').then((_) => s.flushQueue());
    await first.future;
    await s.logout(why: 'idle');
    await s.login('fero', '1234');
    gate.complete();
    await sending;
    expect((by.length, by.toSet().length), (2, 1));
  });

  test('a damaged record is put aside once and its whole steps go on', () async {
    final server = serverOf(null), store = MemoryStore();
    final a = StepQueue(store);
    await a.open(url, 5);
    final first = WorkStep('tag_move', {'tag_code': r'T"{\', 'to_location_id': 102});
    await a.add(first, 'tag:1', label: 'a } "b"');
    await a.add(carry(), 'tag:2');
    final key = StepQueue.keyOf(url, 5), raw = store.values[key]!;
    store.values[key] = raw.substring(0, raw.length - 5);
    server.commandsDown = true;
    for (var i = 0; i < 3; i++) {
      final s = await loggedIn(server, store);
      expect([for (final q in s.queue.steps) q.step.id], [first.id]);
      expect(s.notice?.$1, i == 0 ? 'queue_broken' : null);
      s.queue.close();
      await Future<void>.delayed(const Duration(milliseconds: 3));
    }
    expect(store.values.keys.where((k) => k.startsWith('broken_')), hasLength(1));
  });

  test('the office still sees a step that got no answer: the call that carries it again counts it', () async {
    final said = <String?>[];
    final s = await hooked(serverOf('aaa'), MemoryStore(), (r) async {
      if (!r.url.path.startsWith('/v1/commands/')) return null;
      said.add(r.headers['X-Stowmesh-Queue']?.split(';').first);
      return ok({'error': 'unavailable', 'message': 'x'}, 503);
    });
    await s.queue.add(carry(), 'tag:TG0000000034');
    await s.flushQueue();
    await s.flushQueue();
    expect(said, ['0', '1']);
    s.queue.close();
  });
}
