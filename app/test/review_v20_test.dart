import 'dart:async';
import 'dart:convert';
import 'dart:io' show HttpDate;

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:stowmesh_scanner/api.dart';
import 'package:stowmesh_scanner/code_kind.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/step_queue.dart';
import 'package:stowmesh_scanner/steps.dart';
import 'package:stowmesh_scanner/strings.dart';
import 'package:stowmesh_scanner/warehouse_codes.dart';

import 'count_offline_test.dart' show openCounting;
import 'count_test.dart' show scan;
import 'fake_server.dart';
import 'review_helpers.dart' show typeOnKeypad;

/// Review v20 (24. 12. 2026, main a131abb): the queue of steps on the device — one order for all steps (A2), never
/// dropped without a word (A3), sent only once kept (A4), a failed server is no refusal (A6), a lost server does not
/// slow each scan (A17), the clock survives a restart (A20), a logout says what waits (A22).

WorkStep move(int i) => WorkStep('putaway', {'stock_id': i, 'qty': '1', 'to_location_id': 5});

/// A move the fake server knows and writes.
WorkStep carry() => WorkStep('tag_move', {'tag_code': 'TG0000000034', 'to_location_id': 102});

/// The store of a device that refuses a write of the queue (a full disk, a busy keystore).
class FlakyStore extends MemoryStore {
  int failWrites = 0;

  @override
  Future<void> write(String key, String? value) async {
    if (failWrites > 0 && key.startsWith('queue|')) {
      failWrites--;
      throw StateError('No space left on device');
    }
    return super.write(key, value);
  }
}

Future<(FakeServer, Session)> loggedIn(MemoryStore store) async {
  final server = FakeServer()..offline = {'max_steps': 2000, 'max_hours': 8};
  final s = newSession(server, store);
  await s.connect('https://example.invalid', deviceToken);
  await s.login('jano', '1234');
  return (server, s);
}

Iterable<String> queues(MemoryStore store) => store.values.keys.where((k) => k.startsWith('queue|'));

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  testWidgets('A2 a count does not overtake the older moves waiting in the queue', (tester) async {
    final (server, hub, session) = await openCounting(tester);
    await scan(tester, hub, 'A-01-02');
    session.queue.online = false;
    for (var i = 1; i <= 5; i++) {
      await session.queue.add(WorkStep('tag_move', {'tag_code': 'TG000000009$i', 'to_location_id': 12}), 'tag:TG000000009$i');
    }
    server.latency = const Duration(seconds: 1); // the network is back but slow
    unawaited(session.flushQueue());
    for (var i = 0; i < 11 && session.queue.waiting > 4; i++) {
      await tester.pump(const Duration(milliseconds: 200));
    }
    await tester.pump(const Duration(milliseconds: 100));
    expect(session.queue.online, isTrue);
    expect(session.queue.waiting, greaterThan(2));

    hub.add(const Scan('8580000000001', ScanSource.device));
    await tester.pump(const Duration(milliseconds: 50));
    await typeOnKeypad(tester, '5');
    await tester.tap(find.byKey(const Key('count.confirm')));
    await tester.pump(const Duration(milliseconds: 50));
    for (var i = 0; i < 60; i++) {
      await tester.pump(const Duration(milliseconds: 500));
    }
    expect([for (final c in server.commands) c['command']], [...List.filled(5, 'tag_move'), 'count_scan']);
  });

  test('A3 a new connection code keeps the steps not sent; they go after the login of their person', () async {
    final store = MemoryStore();
    final (server, s) = await loggedIn(store);
    s.queue.online = false;
    final step = carry();
    expect(await s.queue.add(step, 'tag:TG0000000034'), isTrue);
    await s.logout(why: 'idle');
    await s.connect('https://example.invalid', 'another-$deviceToken').catchError((Object _) {});
    expect(queues(store), hasLength(1));

    final again = newSession(server, store);
    await again.connect('https://example.invalid', deviceToken);
    await again.login('jano', '1234');
    await again.flushQueue();
    expect(server.commands.where((c) => c['step_id'] == step.id), hasLength(1));
    expect(queues(store), isEmpty);
  });

  test('A3 a damaged record of the queue is put aside and said, its readable steps stay', () async {
    final store = MemoryStore();
    final a = StepQueue(store);
    await a.open('https://example.invalid', 5);
    await a.add(move(1), 'stock:1');
    await a.add(move(2), 'stock:2');
    final key = StepQueue.keyOf('https://example.invalid', 5), raw = store.values[key]!;

    store.values[key] = raw.substring(0, raw.length - 5); // the last write was cut
    final (_, s) = await loggedIn(store);
    expect(s.notice?.$1, 'queue_broken');
    await s.queue.add(move(3), 'stock:3'); // the work goes on and writes its own record
    expect(store.values.entries.where((e) => e.key.startsWith('broken_') && e.value.contains('"stock_id":1')),
        hasLength(1));

    final list = jsonDecode(raw) as List;
    store.values[key] = jsonEncode([list.first, {'doc': 'stock:2'}]); // one step of two is unreadable
    final b = StepQueue(store);
    await b.open('https://example.invalid', 5);
    expect((b.broken, b.length), (true, 1));
  });

  test('A4 a step the device could not keep is not in the queue; the next one is kept', () async {
    final store = FlakyStore();
    final (server, s) = await loggedIn(store);
    s.queue.online = false;
    store.failWrites = 1;
    final step = carry();
    expect(await s.queue.add(step, 'tag:TG0000000034'), isFalse); // the screen sends it online with the same id
    expect(s.queue.length, 0);
    expect(await s.queue.add(step, 'tag:TG0000000034'), isTrue);
    expect(queues(store), hasLength(1));
    await s.flushQueue();
    expect(server.commands.where((c) => c['command'] == 'tag_move'), hasLength(1));
  });

  test('A6 a failed server is no refusal: the step waits; one it can never process ends in Not through', () async {
    final q = StepQueue(MemoryStore());
    await q.open('https://example.invalid', 5);
    await q.add(move(1), 'stock:1');
    await q.add(move(2), 'stock:2');
    Future<Map<String, dynamic>> send(WorkStep s) async =>
        s.args['stock_id'] == 1 ? throw ApiException(500, 'internal', 'Internal server error') : {'ok': true};
    for (var i = 1; i < StepQueue.maxServerErrors; i++) {
      await q.flush(send);
      expect((q.refused.length, q.waiting, q.online), (0, 2, false));
    }
    await q.flush(send);
    expect(q.refused.single.step.args['stock_id'], 1);
    expect(q.waiting, 0); // the other step went through
    q.dispose();
  });

  test('A6 a server out of reach (503) never turns a step into a refused one', () async {
    final q = StepQueue(MemoryStore());
    await q.open('https://example.invalid', 5);
    await q.add(move(1), 'stock:1');
    for (var i = 0; i < StepQueue.maxServerErrors * 2; i++) {
      await q.flush((_) async => throw ApiException(503, 'db_unavailable', 'The database does not answer'));
    }
    expect((q.refused.length, q.waiting), (0, 1));
    q.dispose();
  });

  test('A17 a code the device knows does not wait out the call to a lost server at each scan', () async {
    var asked = 0;
    final api = ApiClient('http://wms', timeout: const Duration(milliseconds: 200), client: MockClient((_) {
      asked++;
      return Completer<http.Response>().future; // the connection hangs
    }));
    var now = DateTime(2026, 12, 24, 8);
    final codes = WarehouseCodes()
      ..open('http://wms')
      ..clock = () => now;
    await codes.sync((p, q) async => q.containsKey('bucket')
        ? {
            'location_columns': ['location_id', 'code', 'warehouse_id'],
            'item_columns': ['item_id', 'sku'],
            'parts': {
              '0': {'hash': 'h', 'rows': [['A-01', 'A-01', 'location', [1], [5, 'A-01', 1]]]},
            },
          }
        : {'buckets': ['h']}, 1);
    Future<void> scanOne() async {
      final s = await scanCode((p, q) => api.get(p, token: 't', query: q), 'A-01', warehouseId: 1, offline: codes);
      expect(s.kind, 'location');
    }

    for (var i = 0; i < 3; i++) {
      await scanOne();
    }
    expect(asked, 1);
    now = now.add(const Duration(minutes: 2)); // after a while the server is asked again
    await scanOne();
    expect(asked, 2);
  });

  test('A17 a step the server wrote ends the reading of codes from the device', () async {
    final (_, s) = await loggedIn(MemoryStore());
    s.codes.serverLost = true;
    await runStep(s, carry());
    expect(s.codes.serverLost, isFalse);
  });

  test('A19 a step refused yesterday does not end the work without network', () async {
    var now = DateTime.now().toUtc();
    final q = StepQueue(MemoryStore(), clock: () => now);
    await q.open('https://example.invalid', 5);
    await q.add(move(1), 'stock:1');
    await q.flush((_) async => throw ApiException(409, 'bad_state', 'refused'));
    now = now.add(const Duration(hours: 9));
    expect((q.refused.length, q.waiting), (1, 0));
    expect(await q.add(move(2), 'stock:2'), isTrue);
  });

  test('A20 the offset of the server clock survives a restart without network', () async {
    addTearDown(() => serverClockOffset = Duration.zero);
    final store = MemoryStore();
    final (server, _) = await loggedIn(store);
    final now = DateTime.now(); // the clock of the reader is 2 h ahead
    learnServerClock(HttpDate.format(now.subtract(const Duration(hours: 2)).toUtc()), now);
    await Future<void>.delayed(Duration.zero);
    serverClockOffset = Duration.zero; // a new process of the app
    server.down = true;
    await newSession(server, store).start();
    expect(serverClockOffset.inMinutes, closeTo(-120, 1));
  });

  test('Z102 each call tells how many steps wait on the device, of everybody, without the one being sent', () async {
    final said = <(String, String?)>[];
    final server = FakeServer()..offline = {'max_steps': 2000, 'max_hours': 8};
    final s = Session(MemoryStore(), clientFactory: (u) => ApiClient(u, client: MockClient((r) {
      said.add((r.url.path, r.headers['X-Stowmesh-Queue']));
      return server.handle(r);
    })));
    await s.connect('https://example.invalid', deviceToken);
    await s.login('jano', '1234');
    expect(said.firstWhere((e) => e.$1 == '/v1/auth/login').$2, isNull); // nobody logged in: not known
    s.queue.online = false;
    await s.queue.add(carry(), 'tag:TG0000000034');
    await s.queue.add(move(1), 'stock:1');
    said.clear();
    await s.api!.get('/v1/auth/me', token: s.token);
    expect(said.last.$2, matches(r'^2;\d+$'));

    await s.logout(why: 'idle');
    await s.login('fero', '1234');
    said.clear();
    await s.api!.get('/v1/auth/me', token: s.token);
    expect(said.last.$2, matches(r'^2;\d+$')); // the colleague's calls still tell of them

    await s.logout(why: 'idle');
    said.clear();
    await s.login('jano', '1234');
    await s.flushQueue();
    final sent = [for (final e in said) if (e.$1.startsWith('/v1/commands/')) e.$2!.split(';').first];
    expect(sent.take(2), ['1', '0']);
  });

  group('A22', () {
    Future<(FakeServer, Session)> home(WidgetTester tester) async {
      final (server, s) = await loggedIn(MemoryStore());
      final hub = ScanHub();
      addTearDown(hub.dispose);
      await tester.pumpWidget(StowmeshApp(session: s, scanner: hub));
      await tester.pumpAndSettle();
      return (server, s);
    }

    Future<void> logout(WidgetTester tester) async {
      await tester.tap(find.byKey(const Key('home.menu')));
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const Key('home.logout')));
      await tester.pumpAndSettle();
    }

    testWidgets('a logout with steps not sent asks first, and the next person is told of them', (tester) async {
      final (server, s) = await home(tester);
      server.down = true;
      s.queue.online = false;
      await s.queue.add(move(1), 'stock:1');
      await logout(tester);
      expect(find.byKey(const Key('home.logout_q')), findsOneWidget);
      await tester.tap(find.text(T('sk')('common.cancel')));
      await tester.pumpAndSettle();
      expect(s.stage, Stage.loggedIn);

      await logout(tester);
      await tester.tap(find.byKey(const Key('home.logout_yes')));
      await tester.pumpAndSettle();
      expect(s.stage, isNot(Stage.loggedIn));

      server.down = false;
      await s.login('fero', '1234');
      await tester.pumpAndSettle();
      expect(server.commands, isEmpty);
      expect(tester.widget<Text>(find.byKey(const Key('home.notice'))).data, T('sk')('home.queue_other'));
    });

    testWidgets('with network the waiting steps go before the logout and nothing is asked', (tester) async {
      final (server, s) = await home(tester);
      await s.queue.add(carry(), 'tag:TG0000000034');
      await logout(tester);
      expect(find.byKey(const Key('home.logout_q')), findsNothing);
      expect(s.stage, isNot(Stage.loggedIn));
      expect(server.commands.where((c) => c['command'] == 'tag_move'), hasLength(1));
    });
  });
}
