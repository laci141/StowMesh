import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/step_queue.dart';

import 'count_offline_test.dart' show waitForQueue;
import 'fake_server.dart';
import 'pick_test.dart' show prompt, scan;

/// B2 offline (design 20, chapter 4) on the pick screen: a server with the queue.
/// [fake]: another warehouse (its own codes), with the queue on.
Future<(FakeServer, ScanHub, Session)> openOffline(WidgetTester tester, [FakeServer? fake]) async {
  final server = (fake ??
      (FakeServer()
        ..askAfterPick = null
        ..pickCodes = ['A-01-02', '8580000000001']))
    ..offline = {'max_steps': 2000, 'max_hours': 8};
  final session = newSession(server);
  final scanner = ScanHub();
  await session.start();
  await session.connect('http://10.0.0.5:8080', deviceToken);
  await session.login('jano', '1234');
  await tester.pumpWidget(StowmeshApp(session: session, scanner: scanner));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(const Key('menu.pick')));
  await tester.pumpAndSettle();
  await tester.tap(find.text('A-01-02'));
  await tester.pumpAndSettle();
  return (server, scanner, session);
}

void main() {
  testWidgets('without network a pick at the place of the task goes into the queue and the order goes on; the parcel '
      'closes only after the queue of the order is through', (tester) async {
    final (server, hub, session) = await openOffline(tester);
    await scan(tester, hub, '000000000000000123');                // the parcel opens online (its label)
    server.down = true;
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    expect(prompt(tester), 'Skontroluj počet a potvrď');
    await tester.tap(find.byKey(const Key('pick.confirm')));
    await tester.pumpAndSettle();
    expect(session.queue.waiting, 1);
    expect(session.queue.steps.single.label, '2 ks · BRZ-100 · A-01-02 · VY-001');
    expect(server.sent('pick'), isEmpty);
    expect(find.text('Doklad VY-001 je vychystaný'), findsWidgets);

    await tester.tap(find.byKey(const Key('pick.close_parcel')));
    await tester.pumpAndSettle();
    expect(server.sent('close_parcel'), isEmpty);                 // the pick goes first
    expect(find.textContaining('počkaj na sieť'), findsOneWidget);
    expect(find.byKey(const Key('pick.close_parcel')), findsOneWidget);

    server.down = false;
    await waitForQueue(tester);
    expect(session.queue.length, 0);
    expect(server.sent('pick').single, containsPair('qty', '2'));
    expect(server.picks, 1);
    await tester.tap(find.byKey(const Key('pick.close_parcel')));
    await tester.pumpAndSettle();
    expect(server.sent('close_parcel').single['parcel_id'], 50);
  });

  testWidgets('a pick from a tag needs the server: without network it is not kept, "Retry" stays', (tester) async {
    final (server, hub, session) = await openOffline(tester);
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'TG0000000026');
    server.down = true;
    await tester.tap(find.byKey(const Key('pick.confirm')));
    await tester.pumpAndSettle();
    expect(session.queue.length, 0);
    expect(find.byKey(const Key('work.retry')), findsOneWidget);
    server.down = false;
    await tester.tap(find.byKey(const Key('work.retry')));
    await tester.pumpAndSettle();
    expect(server.picks, 1);
  });

  // 26.12.2026, as putaway monkey seed 777884: a pick from a tag never goes into the queue by itself
  testWidgets('a pick left without an answer and sent again from "Not through" is not offered again', (tester) async {
    final (server, hub, session) = await openOffline(tester);
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'TG0000000026');
    server.loseNextRequest = true;
    await tester.tap(find.byKey(const Key('pick.confirm')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('work.retry')), findsOneWidget);
    session.queue.close();
    final again = newSession(server, session.store as MemoryStore), hub2 = ScanHub(); // the app is started again
    addTearDown(hub2.dispose);
    await tester.pumpWidget(const SizedBox());
    await again.start();
    expect(await again.setUnsentAside(), isTrue);                // its notice closed
    await tester.pumpWidget(StowmeshApp(session: again, scanner: hub2));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('menu.pick')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('A-01-02'));
    await tester.pumpAndSettle();
    expect(find.text('Doklad VY-001 je vychystaný'), findsNothing);
    await tester.tap(find.byKey(const Key('queue.badge')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('queue.again')));
    await tester.pumpAndSettle();
    await tester.binding.handlePopRoute();
    await tester.pumpAndSettle();
    expect((again.queue.length, server.picks), (0, 1));
    expect(find.text('Doklad VY-001 je vychystaný'), findsWidgets);
  });

  // review run 386: a new label (or a closed parcel opened again) closes the open parcel of the order too
  group('a pick from a tag without an answer keeps its parcel open:', () {
    const first = '000000000000000123', second = '000000000000000130';

    /// The pick into [first] gets no answer, the app is started again and the order opened.
    Future<(FakeServer, ScanHub, Session)> unanswered(WidgetTester tester, {bool closeNotice = false, bool closedBefore = false}) async {
      final (server, hub, session) = await openOffline(tester);
      if (closedBefore) {
        server.parcels[second] = {'parcel_id': 90, 'sscc': second, 'outbound_order_id': 3, 'status': 'closed', 'units': 1};
      }
      await scan(tester, hub, first);
      await scan(tester, hub, 'TG0000000026');
      server.loseNextRequest = true;
      await tester.tap(find.byKey(const Key('pick.confirm')));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('work.retry')), findsOneWidget);
      session.queue.close();
      final again = newSession(server, session.store as MemoryStore), hub2 = ScanHub();
      addTearDown(hub2.dispose);
      await tester.pumpWidget(const SizedBox());
      await again.start();
      await tester.pumpWidget(StowmeshApp(session: again, scanner: hub2));
      await tester.pumpAndSettle();
      expect(again.unsent?.of, 'pick:3');
      if (closeNotice) {
        await tester.tap(find.byKey(const Key('home.notice_close')));
        await tester.pumpAndSettle();
        expect(again.queue.refused, hasLength(1));
      }
      await tester.tap(find.byKey(const Key('menu.pick')));
      await tester.pumpAndSettle();
      await tester.tap(find.text('A-01-02'));
      await tester.pumpAndSettle();
      return (server, hub2, again);
    }

    Future<void> scanAndSayYes(WidgetTester tester, ScanHub hub, String code) async {
      await scan(tester, hub, code);
      await tester.pump(const Duration(seconds: 1));
      await tester.tap(find.byKey(const Key('ask.yes')));
      await tester.pumpAndSettle();
    }

    Future<void> sendAgain(WidgetTester tester, FakeServer server, Session session) async {
      await session.queue.again(session.queue.refused);
      await session.flushQueue();
      await tester.pumpAndSettle();
      expect((session.queue.length, server.picks, server.refused), (0, 1, 0));
    }

    for (final closeNotice in [false, true]) {
      testWidgets('a new label, the notice ${closeNotice ? 'closed' : 'still open'}', (tester) async {
        final (server, hub, session) = await unanswered(tester, closeNotice: closeNotice);
        await scanAndSayYes(tester, hub, second);
        expect(server.sent('open_parcel'), hasLength(1));
        expect(server.parcels[first]!['status'], 'open');
        expect(find.byKey(const Key('work.error')), findsOneWidget);
        // the network is fine, waiting for it would never help (picker seed 836807)
        expect(find.textContaining('otvor Neprešlo'), findsOneWidget);
        expect(find.textContaining('počkaj na sieť'), findsNothing);
        await sendAgain(tester, server, session);
      });

      testWidgets('another parcel opened again, the notice ${closeNotice ? 'closed' : 'still open'}', (tester) async {
        final (server, hub, session) = await unanswered(tester, closeNotice: closeNotice, closedBefore: true);
        await scanAndSayYes(tester, hub, second);
        expect(server.sent('reopen_parcel'), isEmpty);
        expect(server.parcels[first]!['status'], 'open');
        expect(find.byKey(const Key('work.error')), findsOneWidget);
        await sendAgain(tester, server, session);
      });

      testWidgets('its own parcel, closed meanwhile, can be opened again for it, the notice '
          '${closeNotice ? 'closed' : 'still open'}', (tester) async {
        final (server, hub, session) = await unanswered(tester, closeNotice: closeNotice);
        await tester.binding.handlePopRoute();
        await tester.pumpAndSettle();
        server.parcels[first]!['status'] = 'closed'; // e.g. by the office
        await tester.tap(find.text('A-01-02'));
        await tester.pumpAndSettle();
        await scanAndSayYes(tester, hub, first);
        expect(server.sent('reopen_parcel'), hasLength(1));
        expect(server.parcels[first]!['status'], 'open');
        await sendAgain(tester, server, session);
      });
    }
  });

  // operator monkey with outages, seed 578270: the request came to the server after the order was read again
  testWidgets('a pick set aside, written late and then dropped is not offered again', (tester) async {
    final (server, hub, session) = await openOffline(tester);
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    server
      ..nextCommandLate = true
      ..lateHeld = true
      ..commandsDown = true;
    await tester.tap(find.byKey(const Key('pick.confirm')));
    await tester.pumpAndSettle();
    await session.queue.setAside(session.queue.steps.single);
    await tester.pumpAndSettle();
    expect(find.text('Doklad VY-001 je vychystaný'), findsNothing); // offered again: nobody knows that it is written
    await server.lateArrives();
    expect(server.picks, 1);
    server.commandsDown = false;
    await session.queue.discard(session.queue.refused.single);
    await session.flushQueue();
    await tester.pumpAndSettle();
    expect((session.queue.length, server.picks), (0, 1));
    expect(find.text('Doklad VY-001 je vychystaný'), findsWidgets);
  });

  // review run 359: the screen is closed when the server says it, so nothing reads the order again
  group('a copy of the order kept before a step was written late does not offer its goods again without network:', () {
    Future<void> leave(WidgetTester tester) async {
      await tester.binding.handlePopRoute();
      await tester.pumpAndSettle();
      if (find.byKey(const Key('ask.no')).evaluate().isNotEmpty) {
        await tester.tap(find.byKey(const Key('ask.no')));         // its parcel stays open
        await tester.pumpAndSettle();
      }
      expect(find.byKey(const Key('pick.confirm')), findsNothing);
    }

    Future<void> notOffered(WidgetTester tester, FakeServer server, Session session) async {
      expect((session.queue.length, server.picks), (0, 1));
      server.down = true;
      await tester.tap(find.text('A-01-02'));                      // the list was read before the step was written
      await tester.pumpAndSettle();
      expect(find.text('0 / 1'), findsNothing);                    // nothing picked, by the old copy
      expect(find.byKey(const Key('work.retry')), findsOneWidget);
      server.down = false;
      await tester.tap(find.byKey(const Key('work.retry')));
      await tester.pumpAndSettle();
      expect(find.text('Doklad VY-001 je vychystaný'), findsWidgets);
    }

    for (final restarted in [false, true]) {
      testWidgets('dropped in "Not through"${restarted ? ', the app started again before the server knows' : ''}', (tester) async {
        var (server, hub, session) = await openOffline(tester);
        await scan(tester, hub, '000000000000000123');
        await scan(tester, hub, 'A-01-02');
        await scan(tester, hub, '8580000000001');
        server
          ..nextCommandLate = true
          ..lateHeld = true
          ..commandsDown = true;
        await tester.tap(find.byKey(const Key('pick.confirm')));
        await tester.pumpAndSettle();
        await session.queue.setAside(session.queue.steps.single);
        await tester.pumpAndSettle();
        expect(await session.kept.read('pick:3'), isNotNull);
        await leave(tester);
        await session.queue.discard(session.queue.refused.single);
        expect(QueuedStep.fromJson(session.queue.steps.single.toJson())!.of, 'pick:3');
        if (restarted) {
          await tester.pumpWidget(const SizedBox());
          session.queue.close();
          session = newSession(server, session.store as MemoryStore);
          hub = ScanHub();
          addTearDown(hub.dispose);
          await session.start();
          await tester.pumpWidget(StowmeshApp(session: session, scanner: hub));
          await tester.pumpAndSettle();
          await tester.tap(find.byKey(const Key('menu.pick')));
          await tester.pumpAndSettle();
        }
        await server.lateArrives();
        server.commandsDown = false;
        await session.flushQueue();
        await waitForQueue(tester);
        expect(session.notice?.$1, 'drop_written');
        await notOffered(tester, server, session);
      });
    }

    for (final aside in [true, false]) {
      testWidgets(aside ? 'sent again from "Not through"' : 'sent again from the home screen', (tester) async {
        final (server, hub, session) = await openOffline(tester);
        await scan(tester, hub, '000000000000000123');
        await scan(tester, hub, 'TG0000000026');                   // a tag never goes into the queue by itself
        server.loseNextRequest = true;
        await tester.tap(find.byKey(const Key('pick.confirm')));
        await tester.pumpAndSettle();
        await tester.pumpWidget(const SizedBox());                 // left with the step unanswered
        await tester.pumpWidget(StowmeshApp(session: session, scanner: hub));
        await tester.pumpAndSettle();
        await tester.tap(find.byKey(const Key('menu.pick')));
        await tester.pumpAndSettle();
        await tester.tap(find.text('A-01-02'));                    // read again: not written yet
        await tester.pumpAndSettle();
        expect(await session.kept.read('pick:3'), isNotNull);
        await leave(tester);
        if (aside) {
          expect(await session.setUnsentAside(), isTrue);
          await session.queue.again(session.queue.refused);
          await session.flushQueue();
        } else {
          await session.retryUnsent();
        }
        await tester.pumpAndSettle();
        await notOffered(tester, server, session);
      });
    }
  });

  // review run 361: the order was read again after the late write, its copy holds the pick already
  testWidgets('a part picked, set aside, written late and sent again is once in the copy of the order: the rest is still '
      'offered', (tester) async {
    final (server, hub, session) = await openOffline(tester, FakeServer()
      ..askAfterPick = null
      ..itemPlaces = {40: {101}}
      ..pickCodes = ['A-01-02', '8580000000001']);
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    await tester.enterText(find.byKey(const Key('pick.qty')), '1');
    await tester.pumpAndSettle();
    server
      ..nextCommandLate = true
      ..lateHeld = true
      ..commandsDown = true;
    await tester.tap(find.byKey(const Key('pick.confirm')));
    await tester.pumpAndSettle();
    expect(session.queue.steps.single.step.args['qty'], '1');
    await session.queue.setAside(session.queue.steps.single);
    await tester.pumpAndSettle();
    await server.lateArrives();
    expect(server.pickedQty[7], 1);
    Future<void> leave() async {
      await tester.binding.handlePopRoute();
      await tester.pumpAndSettle();
      if (find.byKey(const Key('ask.no')).evaluate().isNotEmpty) {
        await tester.tap(find.byKey(const Key('ask.no')));         // its parcel stays open
        await tester.pumpAndSettle();
      }
    }

    await leave();
    await tester.tap(find.text('A-01-02'));                        // read again: 1 of 2 left
    await tester.pumpAndSettle();
    await leave();
    server.commandsDown = false;
    await session.queue.again(session.queue.refused);
    await session.flushQueue();
    await tester.pumpAndSettle();
    expect((session.queue.length, server.pickedQty[7]), (0, 1));
    server.down = true;
    await tester.tap(find.text('A-01-02'));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('work.retry')), findsNothing);     // opened from the copy
    expect(find.text('Doklad VY-001 je vychystaný'), findsNothing);
    expect(find.text('0 / 1'), findsWidgets);                      // the second piece is still to pick
  });

  testWidgets('the pick screen opened again shows the picks still in the queue as done', (tester) async {
    final (server, hub, session) = await openOffline(tester);
    await scan(tester, hub, '000000000000000123');
    server.commandsDown = true;                                  // the lists load, the commands get no answer
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    await tester.tap(find.byKey(const Key('pick.confirm')));
    await tester.pumpAndSettle();
    expect(session.queue.steps.single.doc, 'pick:3');

    await tester.binding.handlePopRoute();                       // leave the order, its parcel stays open
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('ask.no')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('A-01-02'));                       // the server still has the row to pick
    await tester.pumpAndSettle();
    expect(find.text('Doklad VY-001 je vychystaný'), findsWidgets);
    expect(find.byKey(const Key('pick.confirm')), findsNothing); // never offered a second time
    expect(server.picks, 0);

    server.commandsDown = false;
    await waitForQueue(tester);
    expect(server.picks, 1);
  });

  // review run 343: opening the parcel drops the copy of the order kept on the device, so the lost load after a refusal
  // had nothing to fall back to — the goods not picked were gone from the list
  testWidgets('a kept pick the server refuses while the load after it is lost keeps Retry, which offers the goods again',
      (tester) async {
    final (server, hub, session) = await openOffline(tester);
    await scan(tester, hub, '000000000000000123');
    server.commandsDown = true;
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    await tester.tap(find.byKey(const Key('pick.confirm')));
    await tester.pumpAndSettle();
    expect(find.text('Doklad VY-001 je vychystaný'), findsWidgets);

    server
      ..refuseNext = ('pick', 'not_enough', 'Na mieste nie je dosť tovaru')
      ..loseNextGet = '/v1/work/pick'
      ..commandsDown = false;
    await waitForQueue(tester);
    expect(session.queue.refused, hasLength(1));
    expect(server.loseNextGet, isNull);                          // the load after the refusal was lost
    expect(server.picks, 0);
    await tester.tap(find.byKey(const Key('work.retry')));
    await tester.pumpAndSettle();
    expect(find.text('Doklad VY-001 je vychystaný'), findsNothing);
    expect(find.text('A-01-02'), findsWidgets);                  // offered again
    expect(find.byKey(const Key('work.retry')), findsNothing);
  });
}
