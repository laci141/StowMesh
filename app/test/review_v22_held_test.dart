import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:stowmesh_scanner/api.dart';
import 'package:stowmesh_scanner/file_store.dart';
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/step_queue.dart';
import 'package:stowmesh_scanner/steps.dart';

import 'fake_server.dart';
import 'temp_dir.dart';

/// Review v22, area 3, 4 and 6: what the first report said from reading only, run.
const url = 'https://example.invalid', moved = 'https://other.invalid';

WorkStep carry([int to = 102, String tag = 'TG0000000034']) => WorkStep('tag_move', {'tag_code': tag, 'to_location_id': to});

FakeServer serverOf([String? number = 'aaa']) => FakeServer()
  ..offline = {'max_steps': 2000, 'max_hours': 8}
  ..installation = number;

/// A session whose requests [hook] may answer itself (null = the fake server does).
Session sessionOf(FakeServer server, Store store, [Future<http.Response?> Function(http.Request r)? hook]) {
  newSession(server, store).dispose(); // sets the directories of the tests
  return Session(store, clientFactory: (s) => ApiClient(s, client: MockClient((r) async => await hook?.call(r) ?? await server.handle(r))));
}

Future<Session> login(Session s, [String at = url]) async {
  await s.connect(at, deviceToken);
  await s.login('jano', '1234');
  return s;
}

http.Response fails(int status, String code) =>
    http.Response(jsonEncode({'error': code, 'message': 'x'}), status, headers: {'content-type': 'application/json'});

/// The secure storage of the device; the app is killed at the [killAt]-th write into it.
class KilledStore extends MemoryStore {
  int? killAt;
  int writes = 0;
  @override
  Future<void> write(String key, String? value) async {
    if (killAt != null && writes++ >= killAt!) throw const _Killed();
    return super.write(key, value);
  }
}

class _Killed implements Exception {
  const _Killed();
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  for (final waits in [false, true]) {
    test('H1 a step dropped while the server fails${waits ? ', the drop still waiting' : ''}, the app restarted: told once '
        'later, the step is never written', () async {
      final server = serverOf(), store = MemoryStore(), step = carry();
      final s = await login(sessionOf(server, store, (r) async => r.url.path.endsWith('/drop_refused_step') ? fails(500, 'internal') : null));
      server.refuseNext = ('tag_move', 'bad_state', 'x');
      await s.queue.add(step, 'tag:TG0000000034', label: 'the pallet');
      await s.flushQueue();
      await s.queue.discard(s.queue.refused.single);
      for (var i = 0; i < (waits ? 2 : StepQueue.maxServerErrors); i++) {
        await s.flushQueue();
      }
      expect((server.dropped.length, s.queue.waiting, s.queue.refused.length), (0, waits ? 1 : 0, waits ? 0 : 1));
      s.queue.close();
      final again = sessionOf(server, store);
      await again.start();
      expect((again.stage, again.queue.length), (Stage.loggedIn, 1));
      if (!waits) await again.queue.again(again.queue.refused);
      await again.flushQueue();
      expect((server.dropped.keys.single, again.queue.length), (step.id, 0));
      expect(server.acceptedSteps, isNot(contains(step.id)));
      final last = sessionOf(server, store);
      await last.start();
      expect(last.queue.length, 0);
      again.queue.close();
      last.queue.close();
    });
  }

  for (final written in [false, true]) {
    test('H2 the network goes in the middle of the question about the step (the server ${written ? 'has' : 'has not'} it), '
        'the app restarted: it waits and is written once', () async {
      final server = serverOf(), store = MemoryStore(), step = carry();
      var asked = 0, first = true;
      final s = await login(sessionOf(server, store, (r) async {
        if (r.url.path == '/v1/sync/steps') {
          asked++;
          throw http.ClientException('connection reset');
        }
        if (!r.url.path.startsWith('/v1/commands/')) return null;
        if (written && first) {
          first = false;
          await server.handle(r); // written, the answer lost
        }
        throw http.ClientException('connection reset');
      }));
      await s.queue.add(step, 'tag:TG0000000034');
      for (var i = 0; i < 20; i++) {
        await s.flushQueue();
      }
      expect(asked, greaterThan(3));
      expect((s.queue.waiting, s.queue.refused.length), (1, 0)); // no answer to the question says nothing of the step
      s.queue.close();
      final again = sessionOf(server, store);
      await again.start();
      await again.flushQueue();
      expect((again.queue.length, server.acceptedSteps.where((x) => x == step.id).length), (0, 1));
      again.queue.close();
    });
  }

  test('H3 the server at a new address: the waiting steps, "Not through" and the step without an answer go with it', () async {
    // after the login the step without an answer goes by itself
    final server = serverOf()..userCommands = ['tag_move', 'receive'], store = MemoryStore();
    final waiting = carry(), refused = carry(103, 'TG0000000026'), apart = WorkStep('receive', {'inbound_line_id': 61, 'qty': '2', 'location_id': 103});
    final s = await login(sessionOf(server, store));
    server.refuseNext = ('tag_move', 'bad_state', 'x');
    await s.queue.add(refused, 'tag:TG0000000026');
    await s.flushQueue();
    server.down = true;
    s.queue.online = false;
    await s.queue.add(waiting, 'tag:TG0000000034');
    s.unsent = UnsentStep(apart, 5, '2 ks');
    await s.saveDraft('x', null);
    s.queue.close();
    server.down = false;
    final there = await login(sessionOf(server, store), moved);
    expect(there.queue.refused.single.step.id, refused.id);
    await there.flushQueue();
    expect(there.unsent, isNull);
    expect(server.commands.map((c) => c['step_id']), containsAll([waiting.id, apart.id]));
    expect({for (final c in server.commands) c['step_id']}.length, server.commands.length);
    there.queue.close();
  });

  group('files', () {
    late Directory dir;
    final real = stepFilesDir;
    setUp(() {
      dir = Directory.systemTemp.createTempSync('sm_v22');
      stepFilesDir = () async => Directory('${dir.path}/steps');
    });
    tearDown(() {
      stepFilesDir = real;
      removeTemp(dir);
    });

    test('H4 the move of the steps of an older app killed at any write: after the next start each step is there and is sent once', () async {
      for (var kill = 0; kill < 12; kill++) {
        if (dir.existsSync()) dir.listSync().forEach((f) => f.deleteSync(recursive: true));
        final server = serverOf(null), secure = KilledStore(), a = carry(), b = carry(103), apart = carry(104, 'TG0000000026');
        final old = await login(sessionOf(server, secure));
        server.down = true;
        old.queue.online = false;
        await old.queue.add(a, 'tag:TG0000000034');
        await old.queue.add(b, 'tag:TG0000000034');
        old.unsent = UnsentStep(apart, 5);
        await old.saveDraft('x', null);
        old.queue.close();

        secure
          ..killAt = kill
          ..writes = 0;
        final killed = sessionOf(server, FileStore(secure));
        var died = false;
        await runZonedGuarded(() async {                       // the process is gone: nobody hears what fails in it
          await killed.start();
          await Future<void>.delayed(const Duration(milliseconds: 30));
        }, (e, _) => e is _Killed ? died = true : throw e)!.timeout(const Duration(milliseconds: 300), onTimeout: () {});
        final died2 = died || secure.writes > kill;
        killed.queue.close();
        secure.killAt = null;

        server.down = false;
        final next = sessionOf(server, FileStore(secure));
        await next.start();
        final found = [for (final q in next.queue.steps) q.step.id], left = next.unsent?.step.id;
        await next.retryUnsent();
        await next.flushQueue();
        expect((found.join(','), left), ('${a.id},${b.id}', apart.id), reason: 'killed at write $kill');
        expect(server.acceptedSteps, [a.id, b.id, apart.id], reason: 'killed at write $kill'); // written once, in order
        await next.saveDraft('x', null);
        next.queue.close();
        final last = sessionOf(server, FileStore(secure));
        await last.start();
        expect((last.queue.length, last.unsent), (0, null), reason: 'killed at write $kill');
        last.queue.close();
        debugLog.add('$kill:$died2');
      }
      // ignore: avoid_print
      print('H4 killed at: $debugLog');
      expect(debugLog.where((x) => x.endsWith('true')), isNotEmpty);
    });

    test('H5 killed between the write aside and the rename: the older record is read, the cut one is not', () async {
      final server = serverOf(), secure = MemoryStore(), a = carry();
      final s = await login(sessionOf(server, FileStore(secure)));
      server.commandsDown = true;
      s.queue.online = false;
      await s.queue.add(a, 'tag:TG0000000034');
      s.queue.close();
      final f = Directory('${dir.path}/steps').listSync().whereType<File>().firstWhere((f) => f.readAsStringSync().startsWith('[{"step"'));
      File('${f.path}.tmp').writeAsStringSync(f.readAsStringSync().substring(0, 40));
      server.commandsDown = false;
      final again = sessionOf(server, FileStore(secure));
      await again.start();
      expect((again.queue.steps.single.step.id, again.notice), (a.id, null));
      await again.flushQueue();
      expect(server.commands.map((c) => c['step_id']), [a.id]);
      again.queue.close();
    });
  });
}

final debugLog = <String>[];
