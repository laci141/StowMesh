import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/api.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/step_queue.dart';
import 'package:stowmesh_scanner/widgets/work_steps.dart';

import 'fake_server.dart';
import 'review_v21_test.dart' show carry, loggedIn, move, sent, serverOf, url;

/// Review v21 A22: fixes of v20 no test failed without. Each test here was run with its fix taken away.

class _Probe extends StatefulWidget {
  const _Probe({super.key});

  @override
  State<_Probe> createState() => _ProbeState();
}

/// A work screen that only sends steps.
class _ProbeState extends State<_Probe> with WorkSteps<_Probe> {
  @override
  Future<void> retry() async {}

  @override
  Widget build(BuildContext context) => const SizedBox();
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  test('a step leaves the queue only once it is kept on the device', () async {
    final disk = Completer<void>(), gone = <String>[];
    final q = StepQueue(MemoryStore(), write: (_, _) => disk.future);
    await q.open(url, 5);
    final step = move(1), added = q.add(step, 'stock:1');
    final sending = q.flush((s) async {
      gone.add(s.id);
      return {'ok': true};
    });
    await Future<void>.delayed(const Duration(milliseconds: 20));
    expect(gone, isEmpty);
    disk.complete();
    expect(await added, isTrue);
    await sending;
    expect(gone, [step.id]);
  });

  group('a step of a work screen', () {
    Future<(FakeServer, Session, _ProbeState)> screen(WidgetTester tester) async {
      final server = serverOf('aaa'), s = await loggedIn(server, MemoryStore());
      final hub = ScanHub(), key = GlobalKey<_ProbeState>();
      addTearDown(hub.dispose);
      await tester.pumpWidget(StowmeshApp(session: s, scanner: hub));
      await tester.pumpAndSettle();
      unawaited(tester.state<NavigatorState>(find.byType(Navigator).first)
          .push(MaterialPageRoute<void>(builder: (_) => _Probe(key: key))));
      await tester.pumpAndSettle();
      return (server, s, key.currentState!);
    }

    testWidgets('sent directly goes after an older one waiting in the queue', (tester) async {
      final (server, s, probe) = await screen(tester);
      final older = carry(), newer = carry(103);
      await s.queue.add(older, 'tag:TG0000000034');
      final r = await probe.run(newer);
      expect(r, isNotNull);
      expect(sent(server), [older.id, newer.id]);
    });

    testWidgets('does not wait for an older one of another document: it goes behind it into the queue', (tester) async {
      final (server, s, probe) = await screen(tester);
      final older = carry(), newer = carry(103);
      server.latency = const Duration(seconds: 3);
      await s.queue.add(older, 'tag:1');
      unawaited(s.flushQueue());
      await tester.pump(const Duration(milliseconds: 100));
      expect(s.queue.online, isTrue);
      Map<String, dynamic>? r;
      unawaited(probe.runQueued(newer, 'tag:2').then((x) => r = x));
      await tester.pump(const Duration(milliseconds: 100));
      expect(r, WorkSteps.queued);
      for (var i = 0; i < 10; i++) {
        await tester.pump(const Duration(seconds: 1));
      }
      expect(sent(server), [older.id, newer.id]);
      expect(s.queue.length, 0);
    });

    testWidgets('does not replace the one left without an answer on another screen: that waits in Not through (review run 353)',
        (tester) async {
      final (server, s, probe) = await screen(tester);
      final left = move(1), next = carry(103);
      s.unsent = UnsentStep(left, 5, 'the first one');
      server.loseNextRequest = true;
      expect(await probe.run(next), isNull);
      final q = s.queue.refused.single;
      expect((q.step.id, q.label, s.unsent?.step.id), (left.id, 'the first one', next.id));
      expect(await probe.run(next), isNotNull); // "Retry" of its own step
      expect((sent(server).single, s.queue.length, s.unsent), (next.id, 1, null));
    });

    testWidgets('waits behind a refused one of its document; one of another document goes', (tester) async {
      final (server, s, probe) = await screen(tester);
      await s.queue.add(move(1), 'receipt:1');
      await s.queue.flush((_) async => throw ApiException(409, 'bad_state', 'refused'));
      expect((s.queue.refused.length, s.queue.hasNext, s.queue.online), (1, false, true));
      final same = carry(), other = carry(103);
      expect(await probe.runQueued(same, 'receipt:1'), WorkSteps.queued);
      expect(await probe.runQueued(other, 'receipt:2'), isNot(WorkSteps.queued));
      expect(sent(server), [other.id]);
      expect(s.queue.waiting, 1);
    });
  });

  testWidgets('closing a notice of somebody else\'s steps keeps the own step without an answer', (tester) async {
    final server = serverOf('aaa'), s = await loggedIn(server, MemoryStore()), hub = ScanHub();
    addTearDown(hub.dispose);
    await tester.pumpWidget(StowmeshApp(session: s, scanner: hub));
    await tester.pumpAndSettle();
    final step = carry();
    s.unsent = UnsentStep(step, s.user!.id);
    for (final (code, left) in [('queue_other', step.id), ('unsent_unknown', null)]) {
      s.notice = (code, null);
      await tester.pumpWidget(StowmeshApp(key: UniqueKey(), session: s, scanner: hub));
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const Key('home.notice_close')));
      await tester.pumpAndSettle();
      // its own one comes back with "Send again" (review v22 A12)
      expect((s.notice?.$1, s.unsent?.step.id), (left == null ? null : 'unsent_left', left));
    }
    expect(s.queue.refused.single.step.id, step.id); // its own notice closed: it waits in "Not through"
  });
}
