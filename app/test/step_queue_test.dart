import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/api.dart';
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/step_queue.dart';
import 'package:stowmesh_scanner/steps.dart';

/// B2 offline (design 20, chapters 4 and 8): the queue of steps on the device sends them in order, once each, with
/// their own ids, through a network that drops in the middle, a restart of the app and a logout.
class FakeServer {
  final written = <String>[]; // step ids in the order the server wrote them
  final _results = <String, Map<String, dynamic>>{};
  bool down = false;
  bool loseAnswer = false; // the step is written, the answer is lost on the way back
  int? loggedOutFor; // 401 until the login
  final refuse = <String, String>{}; // step id -> error code

  Future<Map<String, dynamic>> send(WorkStep s) async {
    if (down) throw ApiException(0, 'network', 'no network');
    if (loggedOutFor != null) throw ApiException(401, 'unauthorized', 'logged out');
    final code = refuse[s.id];
    if (code != null) throw ApiException(409, code, 'refused');
    final seen = _results[s.id];
    if (seen != null) return {...seen, 'replayed': true};
    written.add(s.id);
    final r = _results[s.id] = {'ok': true, 'line': s.args['line']};
    if (loseAnswer) {
      loseAnswer = false;
      throw ApiException(0, 'network', 'answer lost');
    }
    return r;
  }
}

WorkStep receive(int line) => WorkStep('receive', {'order_id': 1, 'line': line, 'qty': 1});

void main() {
  late MemoryStore store;
  late FakeServer server;

  setUp(() {
    store = MemoryStore();
    server = FakeServer();
  });

  Future<StepQueue> opened({int who = 7}) async {
    final q = StepQueue(store);
    await q.open('https://wms', who);
    return q;
  }

  // receive monkey, seed 33373: the copy of the receipt took the step as one in "Not through" and did not count it
  for (final answerLost in [false, true]) {
    test('a step set aside while it is on the way and written${answerLost ? ' (its answer lost)' : ''} is not in "Not through"',
        () async {
      final q = await opened();
      expect(await q.add(receive(1), 'receipt:1'), isTrue);
      final refused = <Object?>[];
      q
        ..maxAge = Duration.zero // the server is asked after the first lost answer
        ..sentListeners.add((s, _) => refused.add(s.refused))
        ..ask = (_) async {
          await q.setAside(q.steps.single);
          return (written: true, result: {'ok': true});
        };
      await q.flush((_) async {
        if (answerLost) throw ApiException(0, 'network', 'answer lost');
        await q.setAside(q.steps.single);
        return {'ok': true};
      });
      expect(refused, [null]);
      expect(q.length, 0);
      expect(await store.read(StepQueue.keyOf('https://wms', 7)), isNull); // nor after a restart
    });
  }

  test('300 receipt lines through a network that drops, a lost answer and a restart: each written once, in order',
      () async {
    var q = await opened();
    final steps = [for (var i = 1; i <= 300; i++) receive(i)];
    for (final s in steps.take(120)) {
      expect(await q.add(s, 'receipt:1'), isTrue);
    }
    await q.flush(server.send);
    expect(server.written.length, 120);
    server.down = true; // Wi-Fi gone in the middle of the receipt
    for (final s in steps.skip(120).take(100)) {
      await q.add(s, 'receipt:1');
    }
    await q.flush(server.send);
    expect((q.online, q.length, server.written.length), (false, 100, 120));
    q.dispose(); // the app restarts with 100 steps waiting
    q = await opened();
    expect(q.length, 100);
    for (final s in steps.skip(220)) {
      await q.add(s, 'receipt:1');
    }
    server.down = false;
    server.loseAnswer = true; // the first one is written, its answer lost: sent again with the same id
    await q.flush(server.send);
    expect(q.online, isFalse);
    await q.flush(server.send);
    expect(q.length, 0);
    expect(server.written, [for (final s in steps) s.id]);
    expect(store.values.keys.where((k) => k.startsWith('queue|')), isEmpty);
    q.dispose();
  });

  test('a refused step holds back only the later steps of its own document', () async {
    final q = await opened();
    final a1 = receive(1), a2 = receive(2), c1 = WorkStep('count_scan', {'count_id': 5}), a3 = receive(3);
    for (final (s, doc) in [(a1, 'receipt:1'), (a2, 'receipt:1'), (c1, 'count:5'), (a3, 'receipt:1')]) {
      await q.add(s, doc);
    }
    server.refuse[a2.id] = 'over_tolerance';
    await q.flush(server.send);
    expect(server.written, [a1.id, c1.id]); // the count goes on, the receipt waits behind its refused line
    expect((q.length, q.refused.single.step.id, q.refused.single.refused!['code']), (2, a2.id, 'over_tolerance'));
    expect(q.hasDoc('receipt:1'), isTrue);
    expect(q.hasDoc('count:5'), isFalse);
    server.refuse.clear();
    await q.resend(q.refused.single, {'order_id': 1, 'line': 2, 'qty': 0.5}); // corrected, the same id
    await q.flush(server.send);
    expect(server.written, [a1.id, c1.id, a2.id, a3.id]);
    q.dispose();
  });

  test('a dropped refused step lets its document go on', () async {
    final q = await opened();
    final a1 = receive(1), a2 = receive(2);
    await q.add(a1, 'receipt:1');
    await q.add(a2, 'receipt:1');
    server.refuse[a1.id] = 'closed';
    await q.flush(server.send);
    await q.discard(q.refused.single);
    final told = q.steps.first.step;
    expect((told.command, told.args['dropped_step']), (StepQueue.dropCommand, a1.id));
    await q.flush(server.send);
    expect(server.written, [told.id, a2.id]);
    expect(q.length, 0);
    q.dispose();
  });

  test('logged out: the queue waits for the same person; a colleague neither sees nor sends it', () async {
    var q = await opened(who: 7);
    final s = receive(1);
    await q.add(s, 'receipt:1');
    server.loggedOutFor = 7;
    await q.flush(server.send);
    expect((q.waitsForLogin, q.length), (true, 1));
    q.close();
    server.loggedOutFor = null;
    final other = await opened(who: 8);
    expect(other.length, 0);
    await other.flush(server.send);
    expect(server.written, isEmpty);
    other.close();
    q = await opened(who: 7);
    await q.flush(server.send);
    expect(server.written, [s.id]);
    q.dispose();
  });

  test('the limits of the warehouse: a full queue takes no step, from 80 % it warns', () async {
    var now = DateTime.utc(2026, 12, 22, 8);
    final q = StepQueue(store, maxSteps: 10, maxAge: const Duration(hours: 8), clock: () => now);
    await q.open('https://wms', 7);
    server.down = true;
    for (var i = 1; i <= 8; i++) {
      expect(await q.add(WorkStep('receive', {'line': i}), 'receipt:1'), isTrue);
    }
    expect((q.nearLimit, q.full), (true, false));
    await q.add(receive(9), 'receipt:1');
    await q.add(receive(10), 'receipt:1');
    expect(await q.add(receive(11), 'receipt:1'), isFalse);
    expect(q.length, 10);
    q.maxSteps = 2000;
    expect(q.full, isFalse);
    now = DateTime.now().toUtc().add(const Duration(hours: 8, minutes: 1)); // the oldest step waits 8 h
    expect((q.full, await q.add(receive(12), 'receipt:1')), (true, false));
    q.dispose();
  });

  test('without the network it tries again by itself', () async {
    final q = await opened();
    final s = receive(1);
    await q.add(s, 'receipt:1');
    server.down = true;
    await q.flush(server.send);
    server.down = false;
    await Future<void>.delayed(const Duration(milliseconds: 1300)); // the first pause is 1 s
    expect(server.written, [s.id]);
    expect((q.length, q.online), (0, true));
    q.dispose();
  });

  test('two screens reading at once hold the queue: the step waiting goes when the later one ends (seed 768403)', () async {
    for (var apart = 0; apart < 8; apart++) { // how much later the second reading ends, in turns of the event loop
      final q = await opened(who: apart);
      final s = receive(apart);
      await q.add(s, 'receipt:1');
      Future<void> reading(int turns) async {
        try {
          await q.hold(() async {
            for (var i = 0; i < turns; i++) {
              await null;
            }
          });
        } finally {
          q.flush(server.send).ignore(); // as WorkSteps.settled
        }
      }

      await Future.wait([reading(3), reading(3 + apart)]);
      await pumpEventQueue();
      expect((server.written.contains(s.id), q.length), (true, 0), reason: 'the second reading ended $apart turns later');
      q.dispose();
    }
  });

  test('a reading that holds the queue does not cancel its next try', () async {
    final q = await opened();
    final s = receive(1);
    await q.add(s, 'receipt:1');
    server.down = true;
    await q.flush(server.send);
    server.down = false;
    await q.hold(() => q.flush(server.send)); // nothing is sent while it reads
    expect(server.written, isEmpty);
    await Future<void>.delayed(const Duration(milliseconds: 1300));
    expect(server.written, [s.id]);
    q.dispose();
  });
}
