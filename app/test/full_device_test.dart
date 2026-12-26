import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/steps.dart';
import 'package:stowmesh_scanner/strings.dart';
import 'package:stowmesh_scanner/widgets/work_steps.dart';

import 'fake_server.dart';
import 'review_v20_test.dart' show FlakyStore;
import 'review_v21_test.dart' show carry, hooked, loggedIn, ok, sent, serverOf;

/// Review run 355 (A19): the device cannot write the queue (it is full). The step with goods left without an answer
/// keeps its own record until the queue has it, and the person is told.

class _Probe extends StatefulWidget {
  const _Probe({super.key});

  @override
  State<_Probe> createState() => _ProbeState();
}

class _ProbeState extends State<_Probe> with WorkSteps<_Probe> {
  @override
  Future<void> retry() async {}

  @override
  Widget build(BuildContext context) => const SizedBox();
}

/// Holds a write of the queue until [hold] is completed.
class _SlowStore extends FlakyStore {
  Completer<void>? hold;

  @override
  Future<void> write(String key, String? value) async {
    if (key.startsWith('queue|')) await hold?.future;
    return super.write(key, value);
  }
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  WorkStep issue() => WorkStep('issue_stock', {
        'warehouse_id': 1,
        'reason': 'DAMAGED',
        'issue_lines': [{'item_id': 11, 'qty': '2', 'location_id': 102}],
      });

  Future<(FakeServer, FlakyStore, Session, WorkStep)> left([FlakyStore? own]) async {
    final server = serverOf('aaa')..userCommands = ['issue_stock', 'tag_move'], store = own ?? FlakyStore(), step = issue();
    final s = await loggedIn(server, store);
    s.unsent = UnsentStep(step, 5, '2 ks · BRZ-100');
    s.notice = ('unsent_left', null);
    return (server, store, s, step);
  }

  /// The steps the device still knows after a restart: kept apart and in "Not through".
  Future<List<String>> afterRestart(FakeServer server, FlakyStore store) async {
    final s = newSession(server, store);
    await s.start();
    return [?s.unsent?.step.id, for (final q in s.queue.steps) q.step.id];
  }

  testWidgets('closing the notice: it stays with "Send again" and says why; closed once the device writes', (tester) async {
    final (server, store, s, step) = await left();
    final hub = ScanHub();
    addTearDown(hub.dispose);
    await tester.pumpWidget(StowmeshApp(session: s, scanner: hub));
    await tester.pumpAndSettle();
    store.failWrites = 1;
    await tester.tap(find.byKey(const Key('home.notice_close')));
    await tester.pumpAndSettle();
    expect(await afterRestart(server, store), [step.id]);
    expect((s.unsent?.step.id, s.queue.length), (step.id, 0));
    expect(tester.widget<Text>(find.byKey(const Key('home.notice'))).data, T('sk')('home.unsent_not_kept'));
    expect(find.byKey(const Key('home.notice_retry')), findsOneWidget);
    expect(tester.takeException(), isNull);

    await tester.tap(find.byKey(const Key('home.notice_close')));
    await tester.pumpAndSettle();
    expect((s.notice, s.unsent, s.queue.refused.single.step.id), (null, null, step.id));
    expect(await afterRestart(server, store), [step.id]);
  });

  test('sent again and refused: its record stays until "Not through" has it', () async {
    final (server, store, s, step) = await left();
    server.refuseNext = ('issue_stock', 'insufficient_stock', 'x');
    store.failWrites = 1;
    await s.retryUnsent();
    expect(await afterRestart(server, store), [step.id]);
    expect((s.unsent?.step.id, s.queue.length, s.notice?.$1), (step.id, 0, 'unsent_refused'));
    expect(await s.setUnsentAside(), isTrue); // its notice closed, the device writes again
    expect((s.unsent, s.queue.refused.single.step.id), (null, step.id));
  });

  testWidgets('another step does not take its place: it is not sent before the older one is kept', (tester) async {
    final (server, store, s, step) = await left();
    final hub = ScanHub(), key = GlobalKey<_ProbeState>();
    addTearDown(hub.dispose);
    await tester.pumpWidget(StowmeshApp(session: s, scanner: hub));
    await tester.pumpAndSettle();
    unawaited(tester.state<NavigatorState>(find.byType(Navigator).first)
        .push(MaterialPageRoute<void>(builder: (_) => _Probe(key: key))));
    await tester.pumpAndSettle();
    final probe = key.currentState!, next = carry();
    store.failWrites = 1;
    expect(await probe.run(next), isNull);
    expect(await afterRestart(server, store), [step.id]);
    expect((sent(server).length, probe.error, probe.pending?.id), (0, T('sk')('home.unsent_not_kept'), next.id));
    expect(await probe.run(next), isNotNull); // "Retry"
    expect((sent(server).single, s.unsent, s.queue.refused.single.step.id), (next.id, null, step.id));
  });

  testWidgets('a screen left while the older step is being kept: the new one waits on the home screen', (tester) async {
    final slow = _SlowStore();
    final (server, _, s, step) = await left(slow);
    final hub = ScanHub(), key = GlobalKey<_ProbeState>();
    addTearDown(hub.dispose);
    await tester.pumpWidget(StowmeshApp(session: s, scanner: hub));
    await tester.pumpAndSettle();
    final nav = tester.state<NavigatorState>(find.byType(Navigator).first);
    unawaited(nav.push(MaterialPageRoute<void>(builder: (_) => _Probe(key: key))));
    await tester.pumpAndSettle();
    s.notice = null;
    final next = carry(), disk = slow.hold = Completer<void>(), running = key.currentState!.run(next);
    nav.pop();
    await tester.pumpAndSettle();
    disk.complete();
    await running;
    await tester.pumpAndSettle();
    // sent, or waiting with its notice: never gone
    expect([...sent(server), if (s.notice != null) ?s.unsent?.step.id], [next.id]);
    expect(s.queue.refused.single.step.id, step.id);
  });

  testWidgets('"Retry" that puts the new step into the queue leaves the record of the older one (run 356)', (tester) async {
    final (server, store, s, step) = await left();
    final hub = ScanHub(), key = GlobalKey<_ProbeState>();
    addTearDown(hub.dispose);
    await tester.pumpWidget(StowmeshApp(session: s, scanner: hub));
    await tester.pumpAndSettle();
    unawaited(tester.state<NavigatorState>(find.byType(Navigator).first)
        .push(MaterialPageRoute<void>(builder: (_) => _Probe(key: key))));
    await tester.pumpAndSettle();
    final probe = key.currentState!, next = carry();
    s.queue.online = false;
    store.failWrites = 2; // the queue takes neither the new step nor the older one
    expect(await probe.runQueued(next, 'tag:TG0000000034'), isNull);
    expect((probe.pending?.id, s.unsent?.step.id, sent(server).length), (next.id, step.id, 0));
    s.queue.online = false;
    expect(await probe.runQueued(next, 'tag:TG0000000034'), WorkSteps.queued); // "Retry", the device writes again
    await tester.pumpAndSettle();
    expect((probe.pending, sent(server).single), (null, next.id));
    expect(await afterRestart(server, store), [step.id]);
  });

  testWidgets('a late answer of a screen already left does not take the record of the step sent after it', (tester) async {
    final server = serverOf('aaa')..userCommands = ['issue_stock', 'tag_move'], store = FlakyStore();
    final answer = Completer<void>(), first = issue(), next = carry();
    final s = await hooked(server, store, (r) async {
      if (r.url.path.endsWith('/issue_stock')) {
        await answer.future;
        return ok();
      }
      if (r.url.path.endsWith('/tag_move')) throw http.ClientException('no network');
      return null;
    });
    final hub = ScanHub(), one = GlobalKey<_ProbeState>(), two = GlobalKey<_ProbeState>();
    addTearDown(hub.dispose);
    await tester.pumpWidget(StowmeshApp(session: s, scanner: hub));
    await tester.pumpAndSettle();
    final nav = tester.state<NavigatorState>(find.byType(Navigator).first);
    unawaited(nav.push(MaterialPageRoute<void>(builder: (_) => _Probe(key: one))));
    await tester.pumpAndSettle();
    final running = one.currentState!.run(first);
    nav.pop();
    await tester.pumpAndSettle();
    unawaited(nav.push(MaterialPageRoute<void>(builder: (_) => _Probe(key: two))));
    await tester.pumpAndSettle();
    expect(await two.currentState!.run(next), isNull);
    expect((two.currentState!.pending?.id, s.unsent?.step.id), (next.id, next.id));
    answer.complete();
    await running;
    await tester.pumpAndSettle();
    expect(s.unsent?.step.id, next.id);
    expect(await afterRestart(server, store), contains(next.id));
  });
}
