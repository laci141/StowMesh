import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/step_queue.dart';
import 'package:stowmesh_scanner/steps.dart';

import 'fake_server.dart';

/// Review v22, area 3 and 6: the installation of the server and the files of the queue. 
const url = 'https://example.invalid';

WorkStep carry([int to = 102, String tag = 'TG0000000034']) => WorkStep('tag_move', {'tag_code': tag, 'to_location_id': to});

FakeServer serverOf(String? number) => FakeServer()
  ..offline = {'max_steps': 2000, 'max_hours': 8}
  ..installation = number;

/// Fails the writes of the keys [full] says.
class PickyStore extends MemoryStore {
  bool Function(String key)? full;
  @override
  Future<void> write(String key, String? value) async {
    if (value != null && (full?.call(key) ?? false)) throw StateError('No space left on device');
    return super.write(key, value);
  }
}

Future<Session> loggedIn(FakeServer server, Store store, {String login = 'jano'}) async {
  final s = newSession(server, store);
  await s.connect(url, deviceToken);
  await s.login(login, '1234');
  return s;
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  test('U2 a damaged record of the queue on a full device does not stop the app', () async {
    final server = serverOf('aaa'), store = PickyStore(), step = carry();
    final s = await loggedIn(server, store);
    server.commandsDown = true;
    s.queue.online = false;
    await s.queue.add(step, 'tag:1');
    await s.queue.add(carry(103, 'TG0000000026'), 'tag:2');
    s.queue.close();
    final key = StepQueue.keyOf('inst:aaa', 5), raw = store.values[key]!;
    store.values[key] = raw.substring(0, raw.length - 30);
    store.full = (k) => k.startsWith('broken_') || k.startsWith('queue|') || k == 'draft_keys';
    final again = newSession(server, store);
    Object? error;
    try {
      await again.start();
    } catch (e) {
      error = e;
    }
    expect((error, again.stage), (null, Stage.loggedIn));
    expect(again.queue.steps.first.step.id, step.id);
    again.queue.close();
  });

  test('U3 the steps do not go to another installation that answers at the address while the person is logged in', () async {
    final server = serverOf('aaa'), store = MemoryStore();
    final s = await loggedIn(server, store);
    server.down = true;
    s.queue.online = false;
    await s.queue.add(carry(), 'tag:1');
    // a copy of the database (new-installation was run) answers at the address; the sessions were copied with it
    server
      ..installation = 'bbb'
      ..down = false;
    await s.refresh();
    await s.flushQueue();
    final sent = server.commands.length;
    s.queue.close();
    expect(sent, 0);
  });

  test('U3b the same after a restart without network', () async {
    final server = serverOf('aaa'), store = MemoryStore();
    final s = await loggedIn(server, store);
    server.down = true;
    s.queue.online = false;
    await s.queue.add(carry(), 'tag:1');
    s.queue.close();
    final again = newSession(server, store);
    await again.start();
    server
      ..installation = 'bbb'
      ..down = false;
    await again.flushQueue();
    final sent = server.commands.length;
    again.queue.close();
    expect(sent, 0);
  });

  test('U6 the move of the records that stops half way (a full device) does not hide the steps already moved', () async {
    final server = serverOf(null), store = PickyStore(), step = carry();
    for (final who in ['jano', 'fero']) {
      server.down = false;
      final old = await loggedIn(server, store, login: who);
      server.down = true;
      old.queue.online = false;
      await old.queue.add(who == 'jano' ? step : carry(103, 'TG0000000026'), 'tag:1');
      old.queue.close();
    }
    server
      ..down = false
      ..commandsDown = true
      ..installation = 'aaa';
    store.full = (k) => k == StepQueue.keyOf('inst:aaa', 6);
    final s = await loggedIn(server, store);
    final n = s.queue.length;
    s.queue.close();
    store.full = null; // room again: the next login finds them
    final next = await loggedIn(server, store);
    next.queue.close();
    expect(n, 1);
  });

  test('U8 a damaged record of the step without an answer is said, as a damaged queue is', () async {
    final server = serverOf('aaa'), store = MemoryStore();
    final s = await loggedIn(server, store);
    s.unsent = UnsentStep(WorkStep('issue_stock', {'issue_lines': [{'item_id': 11, 'qty': '2', 'location_id': 102}]}), 5, 'x');
    await s.saveDraft('x', null);
    final key = store.values.keys.singleWhere((k) => k.startsWith('unsent|'));
    store.values[key] = store.values[key]!.substring(0, 60);
    final again = newSession(server, store);
    await again.start();
    again.queue.close();
    expect(again.notice, isNotNull);
  });
}
