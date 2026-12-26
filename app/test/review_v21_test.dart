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

import 'count_test.dart' show scan, tap;
import 'fake_server.dart';
import 'review_helpers.dart' show typeOnKeypad;

/// Review v21 (25. 12. 2026, main 9458815): the queue belongs to the installation of the server (A8), the step kept apart
/// does not overtake it (A16), only the server refuses a step (A17), a step held back does not end the work offline (A18),
/// an ended session is said (A20), a step without an answer does not hold the others (A7), each goes again as it is (A9).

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

  group('A7 a step the server does not answer', () {
    /// [bad] never gets an answer; the question whether it is written gets [written] (null = no answer either).
    Future<(FakeServer, Session, WorkStep, List<String>)> stuck({bool? written = false, bool results = true, MemoryStore? store}) async {
      final server = serverOf('aaa'), bad = move(1), asked = <String>[];
      final s = await hooked(server, store ?? MemoryStore(), (r) async {
        if (r.url.path == '/v1/sync/steps') {
          asked.add(r.url.queryParameters['step_id']!);
          return written == null
              ? ok({'error': 'unavailable', 'message': 'x'}, 503)
              : ok({'written': [if (written) bad.id], if (written && results) 'results': {bad.id: {'needs_recount': true}}});
        }
        return r.body.contains(bad.id) ? ok({'error': 'unavailable', 'message': 'x'}, 503) : null;
      });
      await s.queue.add(bad, 'stock:1', label: 'the slow one');
      await s.queue.add(carry(), 'tag:TG0000000034');
      return (server, s, bad, asked);
    }

    Future<void> tryAgain(Session s, int times) async {
      for (var i = 0; i < times; i++) {
        await s.flushQueue();
      }
    }

    test('goes to Not through when the server answers otherwise; the others go on and the office still counts it', () async {
      final store = MemoryStore();
      final (server, s, bad, asked) = await stuck(store: store);
      const last = StepQueue.askAfter + StepQueue.maxSilent - 1;
      await tryAgain(s, StepQueue.askAfter - 1);
      expect((asked.length, s.queue.stuck), (0, null));
      await tryAgain(s, last - StepQueue.askAfter);
      expect((s.queue.waiting, s.queue.stuck?.step.id, sent(server).length), (2, bad.id, 0));
      await tryAgain(s, 1);
      expect(asked, List.filled(StepQueue.maxSilent, bad.id));
      expect((s.queue.waiting, s.queue.refused.single.step.id, s.queue.refused.single.refused!['code']), (0, bad.id, 'no_answer'));
      expect((sent(server).length, s.queue.online, s.queue.unsent.$1), (1, true, 1));
      final again = StepQueue(store); // after a restart too
      await again.open('inst:aaa', 5);
      expect((again.refused.single.isLocal, again.unsent.$1), (true, 1));
    });

    test('waits when the whole server is out of reach', () async {
      final (server, s, _, asked) = await stuck(written: null);
      await tryAgain(s, 20);
      expect((asked.length, s.queue.refused.length, s.queue.waiting, s.queue.online), (15, 0, 2, false));
      expect((sent(server).length, s.queue.stuck), (0, null));
      s.queue.close();
    });

    test('is through when the server has written it and only the answer is lost each time', () async {
      final (server, s, bad, _) = await stuck(written: true);
      final answers = <(String, Object?)>[];
      s.queue.sentListeners.add((q, r) => answers.add((q.step.id, r['needs_recount'])));
      await tryAgain(s, StepQueue.askAfter);
      expect((s.queue.length, sent(server).length, s.queue.online), (0, 1, true));
      expect(answers.first, (bad.id, true)); // the screen gets the answer that was lost
    });

    test('waits for its answer when an older server says only that it is written', () async {
      final (_, s, _, _) = await stuck(written: true, results: false);
      await tryAgain(s, 20);
      expect((s.queue.waiting, s.queue.refused.length), (2, 0));
      s.queue.close();
    });

    test('at the age limit it gives way at once, so the work goes on with the network', () async {
      var now = DateTime.now().toUtc();
      final q = StepQueue(MemoryStore(), clock: () => now)..ask = (_) async => (written: false, result: null);
      await q.open(url, 5);
      final bad = move(1);
      await q.add(bad, 'stock:1');
      Future<Map<String, dynamic>> send(WorkStep s) async => throw ApiException(504, 'http_504', 'HTTP 504');
      await q.flush(send);
      expect(q.waiting, 1);
      now = now.add(const Duration(hours: 9));
      expect(q.full, isTrue);
      await q.flush(send);
      expect((q.refused.single.step.id, q.full, q.hasNext), (bad.id, false, false));
      expect(await q.add(move(2), 'stock:2'), isTrue);
      q.close();
    });

    testWidgets('can be set aside at once and sent again with its id', (tester) async {
      final (server, s, bad, _) = await stuck();
      final hub = ScanHub();
      addTearDown(hub.dispose);
      await tester.pumpWidget(StowmeshApp(session: s, scanner: hub));
      await tester.pumpAndSettle();
      await tryAgain(s, 1);
      await tester.pump();
      await tester.tap(find.byKey(const Key('queue.badge')));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('queue.set_aside')), findsNothing); // one lost answer is an ordinary thing
      await tryAgain(s, StepQueue.askAfter - 1);
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const Key('queue.set_aside')));
      await tester.pumpAndSettle();
      expect((sent(server).length, s.queue.refused.single.step.id, s.queue.unsent.$1), (1, bad.id, 1));
      expect(find.text(T('sk')('offline.aside')), findsOneWidget);
      expect(find.text(T('sk')('offline.act_again')), findsOneWidget);
      expect(tester.takeException(), isNull);
      await tester.tap(find.byKey(const Key('queue.again')));
      await tester.pumpAndSettle();
      expect((s.queue.refused.length, s.queue.steps.single.step.id), (0, bad.id)); // waits again, no answer yet
      s.queue.close();
    });
  });

  group('a step sent again from the home screen and refused', () {
    testWidgets('an issue of two lines stays in Not through with its lines, and goes again with its id', (tester) async {
      final server = serverOf('aaa')..userCommands = ['issue_stock'], store = MemoryStore();
      final s = await loggedIn(server, store), hub = ScanHub();
      addTearDown(hub.dispose);
      await tester.pumpWidget(StowmeshApp(session: s, scanner: hub));
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const Key('menu.issue')));
      await tester.pumpAndSettle();
      hub.startKeyboard();
      for (final qty in ['2', '3']) {
        await scan(tester, hub, 'B-05-01');
        await scan(tester, hub, '8580000000001');
        await typeOnKeypad(tester, qty);
        await tap(tester, 'iss.add');
      }
      await tap(tester, 'iss.reason.DAMAGED');
      server.loseNextRequest = true;
      await tap(tester, 'iss.send');
      await tap(tester, 'ask.yes');
      final step = s.unsent!.step;
      final again = newSession(server, store); // the app was killed: the screen with the lines is gone
      await again.start();
      server.refuseNext = ('issue_stock', 'insufficient_stock', 'Na mieste toľko nie je');
      await again.retryUnsent();
      expect((again.notice?.$1, again.unsent), ('unsent_refused', null));
      await tester.pumpWidget(StowmeshApp(key: UniqueKey(), session: again, scanner: hub));
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const Key('queue.badge')));
      await tester.pumpAndSettle();
      final shown = again.queue.refused.single.label!.split('\n');
      expect(shown, ['2 riadky · B-05-01', '2 ks · BRZ-100 · B-05-01', '3 ks · BRZ-100 · B-05-01']);
      expect(find.text(shown.join('\n')), findsOneWidget);
      expect(find.text(T('sk')('offline.act_pick')), findsOneWidget);
      expect(tester.takeException(), isNull);
      await tester.tap(find.byKey(const Key('queue.again')));
      await tester.pumpAndSettle();
      final body = server.commands.lastWhere((c) => c['command'] == 'issue_stock');
      expect((body['step_id'], (body['issue_lines'] as List).length, again.queue.length), (step.id, 2, 0));
    });

    test('a tag moved stays in Not through and goes again with its id, or the server is told of its drop (review run 350)', () async {
      for (final drop in [false, true]) {
        final server = serverOf('aaa'), store = MemoryStore(), step = carry(), s = await loggedIn(server, store);
        s.unsent = UnsentStep(step, 5);
        server.refuseNext = ('tag_move', 'bad_location', 'x');
        await s.retryUnsent();
        expect((s.notice?.$1, s.unsent), ('unsent_refused', null));
        expect([for (final q in s.queue.refused) q.step.id], [step.id]);
        await s.queue.add(carry(103), 'tag:TG0000000034'); // moved on meanwhile: it does not overtake the refused one
        await s.flushQueue();
        expect(sent(server), isEmpty);
        final again = newSession(server, store); // after a restart too
        await again.start();
        final q = again.queue.refused.single;
        drop ? await again.queue.discard(q) : await again.queue.again([q]);
        await again.flushQueue();
        expect(again.queue.length, 0);
        expect([for (final c in server.commands) c['to_location_id']], drop ? [103] : [102, 103]);
        expect(sent(server).contains(step.id), !drop);
        expect(server.dropped.keys, drop ? [step.id] : isEmpty);
      }
    });

    testWidgets('the tag and the place are named in Not through, also of a move that needs the server (onto the ramp)', (tester) async {
      final server = serverOf('aaa')..userCommands = ['putaway', 'tag_move'], store = MemoryStore();
      final hub = ScanHub();
      addTearDown(hub.dispose);
      await tester.pumpWidget(StowmeshApp(session: await loggedIn(server, store), scanner: hub));
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const Key('menu.putaway')));
      await tester.pumpAndSettle();
      hub.startKeyboard();
      await scan(tester, hub, 'TG0000000034');
      await scan(tester, hub, 'RAMPA');
      server.loseNextRequest = true;
      await tap(tester, 'put.whole_tag');
      final again = newSession(server, store); // the app was killed
      await again.start();
      final step = again.unsent!.step;
      server.refuseNext = ('tag_move', 'bad_location', 'x');
      await again.retryUnsent();
      await tester.pumpWidget(StowmeshApp(key: UniqueKey(), session: again, scanner: hub));
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const Key('queue.badge')));
      await tester.pumpAndSettle();
      expect(find.text('TG0000000034 → RAMPA'), findsOneWidget);
      expect(find.text(T('sk')('offline.act_move')), findsOneWidget);
      expect(find.byKey(const Key('queue.discard')), findsOneWidget);
      expect(tester.takeException(), isNull);
      await tester.tap(find.byKey(const Key('queue.again')));
      await tester.pumpAndSettle();
      expect((sent(server).single, again.queue.length), (step.id, 0));
    });

    test('a step without goods only says so', () async {
      final server = serverOf('aaa')..userCommands = ['close_receipt'], s = await loggedIn(server, MemoryStore());
      s.unsent = UnsentStep(WorkStep('close_receipt', {'order_id': 7}), 5);
      server.refuseNext = ('close_receipt', 'bad_state', 'x');
      await s.retryUnsent();
      expect((s.notice?.$1, s.queue.length, s.unsent), ('unsent_refused', 0, null));
    });
  });

  group('a step with goods left without an answer never vanishes (review run 353)', () {
    WorkStep issue() => WorkStep('issue_stock', {
          'warehouse_id': 1,
          'reason': 'DAMAGED',
          'issue_lines': [{'item_id': 11, 'qty': '2', 'location_id': 102}],
        });

    /// The person left the screen of [step] before its answer came.
    Future<(FakeServer, Session, WorkStep)> left(WidgetTester tester, [MemoryStore? store]) async {
      final server = serverOf('aaa')..userCommands = ['issue_stock'], step = issue();
      final s = await loggedIn(server, store ?? MemoryStore());
      s.unsent = UnsentStep(step, 5, '2 ks · BRZ-100');
      s.notice = ('unsent_left', null);
      final hub = ScanHub();
      addTearDown(hub.dispose);
      await tester.pumpWidget(StowmeshApp(session: s, scanner: hub));
      await tester.pumpAndSettle();
      return (server, s, step);
    }

    testWidgets('closing its notice puts it into Not through; its drop is told to the server', (tester) async {
      final store = MemoryStore();
      final (server, s, step) = await left(tester, store);
      await tester.tap(find.byKey(const Key('home.notice_close')));
      await tester.pumpAndSettle();
      expect((s.notice, s.unsent, s.queue.refused.single.step.id), (null, null, step.id));
      expect((s.queue.refused.single.isLocal, s.queue.unsent.$1), (true, 1)); // the office still counts it
      final kept = StepQueue(store); // after a restart too
      await kept.open('inst:aaa', 5);
      expect(kept.refused.single.step.id, step.id);
      await tester.tap(find.byKey(const Key('queue.badge')));
      await tester.pumpAndSettle();
      expect(find.text('2 ks · BRZ-100'), findsOneWidget);
      expect(find.byKey(const Key('queue.again')), findsOneWidget);
      expect(tester.takeException(), isNull);
      await s.queue.discard(s.queue.refused.single);
      await s.flushQueue();
      expect(server.dropped[step.id]!['dropped_args'], {
        'warehouse_id': 1,
        'issue_lines': [{'item_id': 11, 'qty': '2', 'location_id': 102}],
      });
      expect((s.queue.length, sent(server).length), (0, 0));
    });

    testWidgets('a logout by the person asks and keeps it for their next login', (tester) async {
      final (server, s, step) = await left(tester);
      await tester.tap(find.byKey(const Key('home.menu')));
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const Key('home.logout')));
      await tester.pumpAndSettle();
      expect(tester.widget<Text>(find.byKey(const Key('home.logout_q'))).data, T('sk')('offline.logout_q', {'n': 1}));
      await tester.tap(find.byKey(const Key('home.logout_yes')));
      await tester.pumpAndSettle();
      expect(s.stage, Stage.loggedOut);
      await s.login('jano', '1234');
      await tester.pumpAndSettle();
      expect((sent(server).single, s.notice?.$1, s.unsent), (step.id, 'unsent_ok', null));
    });

  });

  group('A10 the server is told of a dropped step', () {
    Future<(FakeServer, Session, WorkStep)> refused() async {
      final server = serverOf('aaa'), s = await loggedIn(server, MemoryStore()), step = carry();
      server.refuseNext = ('tag_move', 'bad_state', 'x');
      await s.queue.add(step, 'tag:TG0000000034');
      await s.queue.add(carry(103), 'tag:TG0000000034');
      await s.flushQueue();
      expect((s.queue.refused.single.step.id, s.queue.waiting), (step.id, 1));
      return (server, s, step);
    }

    test('also after an outage and a restart, before the later steps of its document', () async {
      final (server, s, step) = await refused();
      server.down = true;
      await s.queue.discard(s.queue.refused.single);
      await s.flushQueue();
      expect((server.dropped.length, s.queue.waiting), (0, 2));
      s.queue.close();
      server.down = false;
      final again = newSession(server, s.store as MemoryStore);
      await again.start();
      await again.flushQueue();
      final told = server.dropped[step.id]!;
      expect((told['dropped_command'], told['dropped_time']), ('tag_move', step.at.toIso8601String()));
      expect(told['dropped_args'], {'tag_code': 'TG0000000034', 'to_location_id': 102});
      expect((again.queue.length, sent(server).length, again.notice), (0, 1, null));
    });

    test('with the goods of its lines (review run 328)', () async {
      final server = serverOf('aaa'), s = await loggedIn(server, MemoryStore());
      final step = WorkStep('receive_free', {
        'warehouse_id': 1,
        'receipt_lines': [
          {'item_id': 11, 'qty': '5', 'location_id': 102, 'best_before': '2031-01-01'},
          {'item_id': 12, 'qty': '1.5', 'location_id': null, 'tag_code': 'TG0000000034', 'adopt': false},
        ],
        'note': 'x',
      });
      server.refuseNext = ('receive_free', 'bad_state', 'x');
      await s.queue.add(step, 'free:1');
      await s.flushQueue();
      await s.queue.discard(s.queue.refused.single);
      await s.flushQueue();
      expect(server.dropped[step.id]!['dropped_args'], {
        'warehouse_id': 1,
        'receipt_lines': [
          {'item_id': 11, 'qty': '5', 'location_id': 102},
          {'item_id': 12, 'qty': '1.5', 'tag_code': 'TG0000000034'},
        ],
      });
    });

    test('a server that does not know the command holds nothing back', () async {
      final (server, s, _) = await refused();
      server.refuseNext = ('drop_refused_step', 'not_found', 'x');
      await s.queue.discard(s.queue.refused.single);
      await s.flushQueue();
      expect((s.queue.length, server.dropped.length, sent(server).length), (0, 0, 1));
    });

    for (final (status, code, times) in [
      (500, 'internal', StepQueue.maxServerErrors),
      (503, 'unavailable', StepQueue.askAfter + StepQueue.maxSilent - 1),
    ]) {
      testWidgets('a server that fails on it ($status) learns of it later (review run 333)', (tester) async {
        final server = serverOf('aaa'), store = MemoryStore(), step = carry(), ids = <Object?>{};
        var failing = true;
        final s = await hooked(server, store, (r) async {
          if (failing && r.url.path == '/v1/sync/steps') return ok({'written': <String>[]});
          if (!r.url.path.endsWith('/drop_refused_step')) return null;
          ids.add((jsonDecode(r.body) as Map)['step_id']);
          return failing ? ok({'error': code, 'message': 'x'}, status) : null;
        });
        server.refuseNext = ('tag_move', 'bad_state', 'x');
        await s.queue.add(step, 'tag:TG0000000034', label: 'the pallet');
        await s.queue.add(carry(103), 'tag:TG0000000034');
        await s.flushQueue();
        await s.queue.discard(s.queue.refused.single);
        for (var i = 0; i < times; i++) {
          await s.flushQueue();
        }
        // the later step of the document goes on, the drop is kept, also over a restart, and the office counts it
        expect((sent(server).length, server.dropped.length, s.queue.waiting), (1, 0, 0));
        expect((s.queue.refused.single.step.args['dropped_step'], s.queue.unsent.$1), (step.id, 1));
        final kept = StepQueue(store);
        await kept.open('inst:aaa', 5);
        expect((kept.refused.single.step.id, kept.refused.single.isLocal), (s.queue.refused.single.step.id, true));

        final hub = ScanHub();
        addTearDown(hub.dispose);
        await tester.pumpWidget(StowmeshApp(session: s, scanner: hub));
        await tester.pumpAndSettle();
        await tester.tap(find.byKey(const Key('queue.badge')));
        await tester.pumpAndSettle();
        expect(find.text('the pallet'), findsOneWidget);
        expect(find.text(T('sk')('offline.drop_untold')), findsOneWidget);
        expect(find.text(T('sk')('offline.act_move')), findsOneWidget); // not "leave the goods and send the step"
        expect(find.byKey(const Key('queue.discard')), findsNothing); // dropped already
        expect(tester.takeException(), isNull);
        failing = false;
        await tester.tap(find.byKey(const Key('queue.again')));
        await tester.pumpAndSettle();
        expect((server.dropped.keys.single, s.queue.length, ids.length), (step.id, 0, 1));
      });
    }

    test('a step the server has written after all is said to the person', () async {
      final (server, s, step) = await refused();
      server.stepResults[step.id] = {'ok': true};
      await s.queue.discard(s.queue.refused.single);
      await s.flushQueue();
      expect((s.notice?.$1, s.queue.length), ('drop_written', 0));
      expect(T('sk')('home.drop_written'), contains('vedúcemu'));
    });
  });

  testWidgets('A9 steps the failed server did not process go again all at once: the same ids, in order; one refused by the '
      'server goes again on its own', (tester) async {
    final server = serverOf('aaa'), s = await loggedIn(server, MemoryStore());
    final hub = ScanHub();
    addTearDown(hub.dispose);
    await tester.pumpWidget(StowmeshApp(session: s, scanner: hub));
    await tester.pumpAndSettle();
    final steps = [carry(), carry(103), carry(104)];
    for (final (i, step) in steps.indexed) {
      await s.queue.add(step, 'tag:$i');
    }
    for (var i = 0; i < StepQueue.maxServerErrors * 2; i++) {
      await s.queue.flush((x) async => throw x.id == steps[2].id
          ? ApiException(409, 'bad_state', 'refused')
          : ApiException(500, 'internal', 'Internal server error'));
    }
    await tester.pumpAndSettle();
    expect([for (final q in s.queue.refused) q.isLocal], [true, true, false]);
    await tester.tap(find.byKey(const Key('queue.badge')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('queue.again_all')));
    await tester.pumpAndSettle();
    expect(sent(server), [steps[0].id, steps[1].id]);
    expect(find.byKey(const Key('queue.resend')), findsNothing); // no quantity to correct
    await tester.tap(find.byKey(const Key('queue.again')));
    await tester.pumpAndSettle();
    expect((sent(server).last, s.queue.length), (steps[2].id, 0));
  });
}
