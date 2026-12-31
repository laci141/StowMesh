import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/screens/receive.dart' show forgetReceivingPlace;
import 'package:stowmesh_scanner/screens/returns.dart' show forgetReturnPlaces;
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/steps.dart';

import 'package:stowmesh_scanner/widgets/stow_ui.dart' show QtyHero;
import 'package:stowmesh_scanner/widgets/work_steps.dart' show qtyText;

import 'fake_server.dart';
import 'review_helpers.dart' show typeOnKeypad;
import 'review_v22_queue_test.dart' show start, message, queueOn;
import 'review_v23_away_test.dart' show SlowServer, settle;
import 'review_v24_away_test.dart' show say, press, has, leave, open, openAgain;

/// Review v24, area 3: moves, steps of many lines, a step sent twice without an answer, a restart.
num ramp(FakeServer s) => num.parse('${s.stock.firstWhere((x) => x['stock_id'] == 201)['qty']}');

/// What the ramp offers of the row 201.
String row201(WidgetTester tester) => find.byKey(const Key('put.row.201')).evaluate().isEmpty
    ? 'gone'
    : qtyText(num.parse(tester
        .widget<QtyHero>(find.descendant(of: find.byKey(const Key('put.row.201')), matching: find.byType(QtyHero)))
        .qty));

/// The next question about a step is answered at once, the answer comes only when [answer] opens.
class LateAnswer extends SlowServer {
  Completer<void>? answer;
  List<String>? asked;

  @override
  Future<http.Response> handle(http.Request r) async {
    final res = await super.handle(r), wait = answer;
    if (wait != null && asked == null && r.url.path == '/v1/sync/steps' && r.url.queryParameters['results'] == 'true') {
      asked = r.url.queryParametersAll['step_id'];
      await wait.future;
    }
    return res;
  }
}

/// The ramp is read when [reading] opens.
class SlowRamp extends SlowServer {
  Completer<void>? reading;
  int waiting = 0;

  @override
  Future<http.Response> handle(http.Request r) async {
    final res = await super.handle(r), wait = reading;
    if (wait != null && r.url.path == '/v1/work/putaway') {
      waiting++;
      await wait.future;
    }
    return res;
  }
}

void main() {
  const moves = ['putaway', 'tag_move', 'mark_full'];

  Future<void> moveFour(WidgetTester tester, ScanHub scanner) async {
    await press(tester, 'put.row.201');
    await say(tester, scanner, 'B-05-01');
    await typeOnKeypad(tester, '4');
    await press(tester, 'put.confirm');
  }

  for (final lost in [false, true]) {
    testWidgets('B1 a move written at once, its answer slow, Move opened again${lost ? ', the reading after it lost' : ''}: the ramp keeps what is left',
        (tester) async {
      final (server, hub, s) = await open(tester, moves, 'menu.putaway');
      expect(row201(tester), '10');
      server.commandAnswerDelay = const Duration(seconds: 8);  // written, the answer is slow
      await moveFour(tester, hub);
      server.commandAnswerDelay = Duration.zero;
      expect(ramp(server), 6);
      await openAgain(tester, 'menu.putaway');
      expect(row201(tester), '6');
      if (lost) server.unreachable.addAll(['/v1/work/putaway', '/v1/work/putaway-carts']);
      await tester.pump(const Duration(seconds: 8));
      await settle(tester);
      expect(s.unsent, null);
      expect(row201(tester), '6', reason: 'said: ${message(tester)}');
      if (!lost) {
        server.down = true;                                    // later without the network: the copy of the device
        await openAgain(tester, 'menu.putaway');
        expect(row201(tester), '6', reason: 'said: ${message(tester)}');
      }
    });
  }

  testWidgets('B2 a move written after Move was opened again, the reading lost, no copy: moved once', (tester) async {
    final (server, hub, _) = await open(tester, moves, 'menu.putaway', offline: const {'max_steps': 0, 'max_hours': 8});
    final gate = server.gate = Completer<void>();
    await moveFour(tester, hub);
    server.gate = null;
    await openAgain(tester, 'menu.putaway');
    server.unreachable.addAll(['/v1/work/putaway', '/v1/work/putaway-carts']);
    gate.complete();
    await settle(tester);
    server.unreachable.clear();
    final shown = row201(tester), said = message(tester);
    if (shown == '10') await moveFour(tester, hub);
    await tester.pumpAndSettle();
    expect(ramp(server), 6, reason: 'shown: $shown, said: $said');
  });

  testWidgets('B3 a move held back, Confirm pressed again: moved once', (tester) async {
    final (server, hub, _) = await open(tester, moves, 'menu.putaway');
    final gate = server.gate = Completer<void>();
    await moveFour(tester, hub);
    server.gate = null;
    await openAgain(tester, 'menu.putaway');
    await moveFour(tester, hub);
    expect(message(tester), startsWith('Neodoslané'));
    gate.complete();
    await tester.pump(const Duration(milliseconds: 300));
    if (has('put.confirm')) await press(tester, 'put.confirm');
    await tester.pumpAndSettle();
    expect(ramp(server), 6, reason: 'said: ${message(tester)}');
  });

  // a step that names its goods in lines has no key of its goods: nothing asks about the older one
  Future<void> free(WidgetTester tester, ScanHub hub) async {
    await say(tester, hub, 'B-05-01');
    await say(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '5');
    await press(tester, 'rcf.add');
    await press(tester, 'rcf.send');
    await tester.pump(const Duration(seconds: 1));
    await press(tester, 'ask.yes');
  }

  Future<void> issue(WidgetTester tester, ScanHub hub) async {
    await say(tester, hub, 'B-05-01');
    await say(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '1');
    await press(tester, 'iss.add');
    final reason = find.byWidgetPredicate((w) => w.key is ValueKey<String> && (w.key as ValueKey<String>).value.startsWith('iss.reason.'));
    await tester.ensureVisible(reason.first);
    await tester.tap(reason.first);
    await settle(tester);
    await press(tester, 'iss.send');
    await tester.pump(const Duration(seconds: 1));
    await press(tester, 'ask.yes');
  }

  for (final (command, tile, work) in [('receive_free', 'menu.receive_free', free), ('issue_stock', 'menu.issue', issue)]) {
    testWidgets('B4 $command written, the reader switched off before its answer, entered again: written once', (tester) async {
      final server = SlowServer()
        ..offline = queueOn
        ..userCommands = [command];
      final store = MemoryStore();
      final (hub, _) = await start(tester, server, store);
      await press(tester, tile);
      server.commandAnswerDelay = const Duration(seconds: 6);
      await work(tester, hub);
      expect(server.sent(command), hasLength(1), reason: 'said: ${message(tester)}');
      final off = MemoryStore()..values.addAll(store.values);  // what is on the device when it goes off
      await tester.pumpWidget(const SizedBox());               // the battery
      server.commandAnswerDelay = Duration.zero;
      await tester.pump(const Duration(seconds: 7));
      final (hub2, s2) = await start(tester, server, off);
      expect(s2.unsent?.step.command, command);
      await press(tester, tile);
      await work(tester, hub2);
      final said = message(tester);
      await tester.pumpAndSettle();
      expect({for (final c in server.sent(command)) c['step_id']}, hasLength(1),
          reason: 'said: $said; not through: ${s2.queue.refused.map((q) => q.refused)}');

      // capability review 444: the lines stay, one more Send with the usual Yes must not write them a second time
      expect(said, startsWith('Neodoslané. Starší krok už prešiel'));
      final send = command == 'issue_stock' ? 'iss.send' : 'rcf.send';
      await tester.pump(const Duration(seconds: 2));
      await press(tester, send);
      await tester.pump(const Duration(seconds: 1));
      final asked = has('ask.detail') ? tester.widget<Text>(find.byKey(const Key('ask.detail'))).data : null;
      if (asked == null) await press(tester, 'ask.yes');
      await tester.pumpAndSettle();
      expect({for (final c in server.sent(command)) c['step_id']}, hasLength(1), reason: 'sent again with the usual Yes');
      expect(asked, contains('Starší krok už prešiel'));
      await press(tester, 'ask.no');
      expect({for (final c in server.sent(command)) c['step_id']}, hasLength(1));
      final again = MemoryStore()..values.addAll(off.values);   // restarted: the lines come back and still ask
      await tester.pumpWidget(const SizedBox());
      await start(tester, server, again);
      await press(tester, tile);
      await tester.pump(const Duration(seconds: 1));
      await press(tester, 'ask.yes');
      await press(tester, send);                               // really more goods: on purpose
      await tester.pump(const Duration(seconds: 1));
      expect(tester.widget<Text>(find.byKey(const Key('ask.detail'))).data, contains('Starší krok už prešiel'));
      await press(tester, 'ask.yes');
      await tester.pumpAndSettle();
      expect({for (final c in server.sent(command)) c['step_id']}, hasLength(2));
    });
  }

  // capability review 462: started without network, the reader puts the new step into the queue at once; the older one is
  // still kept outside it (Session.unsent) and has to be told apart there too
  Future<void> four(WidgetTester tester, ScanHub hub) async {
    await say(tester, hub, 'rampa');
    await say(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '4');
    await press(tester, 'recv.confirm');
  }

  for (final (command, tiles, work) in [
    ('receive_free', ['menu.receive_free'], free),
    ('receive', ['menu.receive', 'recv.order.7'], four),
  ]) {
    testWidgets('B7 $command lost, the reader switched off and started without network, entered again: what it says does not write it twice',
        (tester) async {
      forgetReceivingPlace();
      final server = SlowServer()
        ..offline = queueOn
        ..userCommands = [command];
      final store = MemoryStore();
      final (hub, s) = await start(tester, server, store);
      Future<void> openWork() async {
        for (final k in tiles) {
          await press(tester, k);
        }
      }

      await openWork();
      server.gate = Completer<void>();                         // never opens: the request does not come to the server
      await work(tester, hub);
      expect(server.held, [command], reason: 'said: ${message(tester)}');
      final off = MemoryStore()..values.addAll(store.values);  // what is on the device when it goes off
      await tester.pumpWidget(const SizedBox());               // the battery
      s.queue.close();                                         // it sends nothing any more
      await tester.pump(const Duration(minutes: 1));
      server
        ..gate = null
        ..down = true;
      forgetReceivingPlace();
      final (hub2, s2) = await start(tester, server, off);
      final old = s2.unsent!.step.id;
      expect(s2.queue.online, false);
      server.down = false;                                     // Wi-Fi is back
      await openWork();
      await work(tester, hub2);
      final said = message(tester);
      await tester.pumpAndSettle();
      expect(server.sent(command), hasLength(1), reason: 'said: $said');
      expect(server.sent(command).single['step_id'], isNot(old));
      expect(s2.unsent, null, reason: 'the home screen would offer to send it again without a word');
      expect(s2.queue.refused.single.step.id, old);
      await press(tester, 'queue.badge');
      expect(tester.widget<Text>(find.byKey(const Key('queue.refused.action'))).data, startsWith('Ten istý tovar si potom zapísal znova.'));
      expect(has('queue.again_all'), false);
    });
  }

  // capability review 470: "entered again" holds only while the new step is not refused, whatever is done after it
  const again = 'Ten istý tovar si potom zapísal znova.';

  /// What "Not through" says of the step [id].
  Future<String> card(WidgetTester tester, String id) async {
    await press(tester, 'queue.badge');
    return tester.widget<Text>(find.descendant(
        of: find.byKey(ValueKey('queue.refused.$id')), matching: find.byKey(const Key('queue.refused.action')))).data!;
  }

  /// [work] lost on its way and the reader switched off; started again, its step is still kept.
  Future<(SlowServer, ScanHub, Session, String)> lostStep(WidgetTester tester, List<String> commands, List<String> tiles,
      Future<void> Function(WidgetTester, ScanHub) work, {bool network = true, SlowServer? on}) async {
    forgetReceivingPlace();
    final server = (on ?? SlowServer())
      ..offline = queueOn
      ..moveToPlaces = true
      ..userCommands = commands;
    final store = MemoryStore();
    final (hub, s) = await start(tester, server, store);
    for (final k in tiles) {
      await press(tester, k);
    }
    server.gate = Completer<void>();                         // never opens: the request does not come to the server
    await work(tester, hub);
    expect(server.held, [commands.first], reason: 'said: ${message(tester)}');
    final off = MemoryStore()..values.addAll(store.values);
    await tester.pumpWidget(const SizedBox());
    s.queue.close();
    await tester.pump(const Duration(minutes: 1));
    server
      ..gate = null
      ..down = !network;
    forgetReceivingPlace();
    final (hub2, s2) = await start(tester, server, off);
    server.down = false;
    for (final k in tiles) {
      await press(tester, k);
    }
    return (server, hub2, s2, s2.unsent!.step.id);
  }

  for (final then in ['mark_full', 'tag_move']) {
    testWidgets('B8 a move lost, entered again and refused, then $then: "Not through" does not say it was entered again', (tester) async {
      final (server, hub, s, old) = await lostStep(tester, moves, ['menu.putaway'], moveFour);
      server.refuseNext = ('putaway', 'location_blocked', 'Miesto je zablokované');
      await moveFour(tester, hub);
      expect(server.refuseNext, null, reason: 'said: ${message(tester)}');
      expect(s.queue.refused.single.step.id, old);
      await press(tester, 'put.cancel');
      if (then == 'mark_full') {
        await press(tester, 'put.row.201');
        await press(tester, 'put.full');
      } else {
        await say(tester, hub, 'TG0000000034');
        await say(tester, hub, 'B-05-01');
        await press(tester, 'put.whole_tag');
      }
      await tester.pumpAndSettle();
      expect(server.sent(then), hasLength(1), reason: 'said: ${message(tester)}');
      expect(ramp(server), 10);                              // nothing of the goods was moved
      expect(await card(tester, old), isNot(startsWith(again)));
    });
  }

  testWidgets('B8 a move lost, entered again without an answer, "Retry" refused: it was not entered again', (tester) async {
    final (server, hub, s, old) = await lostStep(tester, moves, ['menu.putaway'], moveFour);
    s.queue.maxSteps = 0;                                    // the queue is full: the step waits for "Retry"
    server.loseNextRequest = true;
    await moveFour(tester, hub);
    server.down = false;
    expect(has('work.retry'), true, reason: 'said: ${message(tester)}');
    server.refuseNext = ('putaway', 'location_blocked', 'Miesto je zablokované');
    await press(tester, 'work.retry');
    expect(server.refuseNext, null, reason: 'said: ${message(tester)}');
    expect(ramp(server), 10);
    expect(await card(tester, old), isNot(startsWith(again)));
  });

  testWidgets('B8 a line lost, entered again into the queue and refused there: not entered again until it goes through', (tester) async {
    final (server, hub, s, old) = await lostStep(tester, ['receive'], ['menu.receive', 'recv.order.7'], four, network: false);
    server.refuseNext = ('receive', 'location_blocked', 'Miesto je zablokované');
    await four(tester, hub);
    await tester.pumpAndSettle();
    expect(server.refuseNext, null, reason: 'said: ${message(tester)}');
    expect(s.queue.refused, hasLength(2));
    expect(await card(tester, old), isNot(startsWith(again)));
    await s.queue.again([s.queue.refused.singleWhere((q) => q.step.id != old)]); // the office unblocked the place
    await s.flushQueue();
    await tester.pumpAndSettle();
    expect(server.sent('receive'), hasLength(1));
    expect(tester.widget<Text>(find.byKey(const Key('queue.refused.action'))).data, startsWith(again));
  });

  // capability review 473: both steps are in "Not through"; whichever is written first, the card of the other one says so
  for (final first in ['older', 'later']) {
    for (final refusedToo in [false, true]) {
      testWidgets('B9 a line lost, entered again and refused, the $first one sent again${refusedToo ? ' after the older one was refused too' : ''}: '
          'the other one says the goods are entered, also after a restart', (tester) async {
        var (server, hub, s, old) = await lostStep(tester, ['receive'], ['menu.receive', 'recv.order.7'], four, network: false);
        server.refuseNext = ('receive', 'location_blocked', 'Miesto je zablokované');
        await four(tester, hub);
        await tester.pumpAndSettle();
        expect(s.queue.refused, hasLength(2), reason: 'said: ${message(tester)}');
        final later = s.queue.refused.singleWhere((q) => q.step.id != old).step.id;
        Future<void> send(String id) async {
          await s.queue.again([s.queue.refused.singleWhere((q) => q.step.id == id)]);
          await s.flushQueue();
          await tester.pumpAndSettle();
        }

        if (refusedToo) {
          server.refuseNext = ('receive', 'location_blocked', 'Miesto je zablokované');
          await send(old);
          expect(server.refuseNext, null);
          expect([for (final q in s.queue.refused) s.queue.isRepeated(q)], [false, false]); // nothing is written yet
        }
        final (sent, left) = first == 'older' ? (old, later) : (later, old);
        expect(await card(tester, sent), isNot(startsWith(again)));
        await send(sent);                                        // the office unblocked the place
        expect(server.sent('receive').single['step_id'], sent);
        String said() => tester.widget<Text>(find.byKey(const Key('queue.refused.action'))).data!;
        expect(s.queue.refused.single.step.id, left);
        expect(said(), startsWith(again));
        final off = MemoryStore()..values.addAll((s.store as MemoryStore).values);
        await tester.pumpWidget(const SizedBox());
        (hub, s) = await start(tester, server, off);
        await press(tester, 'queue.badge');
        expect(said(), startsWith(again));
      });
    }
  }

  testWidgets('B10 a move lost, entered again without an answer, the older one sent from "Not through": "Retry" does not move it twice', (tester) async {
    final (server, hub, s, old) = await lostStep(tester, moves, ['menu.putaway'], moveFour);
    s.queue.maxSteps = 0;                                    // the queue is full: the step waits for "Retry"
    server.loseNextRequest = true;
    await moveFour(tester, hub);
    server.down = false;
    expect(has('work.retry'), true, reason: 'said: ${message(tester)}');
    final later = s.unsent!.step.id;
    expect(await card(tester, old), startsWith(again));
    await press(tester, 'queue.again');
    await tester.pumpAndSettle();
    expect(ramp(server), 6);
    expect(s.unsent, null, reason: 'the home screen would offer to send it again without a word');
    expect(s.queue.refused.single.step.id, later);
    expect(tester.widget<Text>(find.byKey(const Key('queue.refused.action'))).data, startsWith(again));
    await tester.tapAt(const Offset(10, 10));                // the list closed
    await tester.pumpAndSettle();
    if (has('work.retry')) await press(tester, 'work.retry');
    await tester.pumpAndSettle();
    expect(ramp(server), 6, reason: 'said: ${message(tester)}');
    expect(message(tester), startsWith('Neodoslané. Starší krok už prešiel'));
    expect(row201(tester), '6');
  });

  // capability review 474: both steps were sent again from "Not through" and refused there, the work screen still offers
  // "Retry" of the later one. A move waits behind the refused one of the same stock, a line of a receipt is refused itself
  for (final (command, tiles, work) in [
    ('putaway', ['menu.putaway'], moveFour),
    ('receive', ['menu.receive', 'recv.order.7'], four),
  ]) {
    for (final olderWritten in [true, false]) {
      testWidgets('B11 $command lost, entered again without an answer, sent again from "Not through" and refused'
          '${olderWritten ? ', the older one then written' : ''}: "Retry" does not write it twice', (tester) async {
        final (server, hub, s, old) = await lostStep(tester, command == 'putaway' ? moves : [command], tiles, work);
        s.queue.maxSteps = 0;                                // the queue is full: the step waits for "Retry"
        server.loseNextRequest = true;
        await work(tester, hub);
        server.down = false;
        expect(has('work.retry'), true, reason: 'said: ${message(tester)}');
        final later = s.unsent!.step.id;
        Finder of(String id, String key) => find.descendant(of: find.byKey(ValueKey('queue.refused.$id')), matching: find.byKey(Key(key)));
        Future<void> send(String id) async {
          await tester.ensureVisible(of(id, 'queue.again'));
          await tester.tap(of(id, 'queue.again'));
          await tester.pumpAndSettle();
        }

        Set<Object?> written() => {for (final c in server.sent(command)) c['step_id']};
        String state() => 'written ${[for (final id in written()) id == old ? 'older' : 'later']}, '
            'queue ${[for (final q in s.queue.steps) (q.step.id == old ? 'older' : 'later', q.refused?['code'])]}, said: ${message(tester)}';
        await press(tester, 'queue.badge');
        for (final id in [old, later]) {
          server.refuseNext = (command, 'location_blocked', 'Miesto je zablokované');
          await send(id);
        }
        server.refuseNext = null;                            // the office unblocked the place
        expect(written(), isEmpty, reason: state());
        if (olderWritten && command == 'receive') await send(old);
        await tester.tapAt(const Offset(10, 10));            // the list closed
        await tester.pumpAndSettle();
        if (has('work.retry')) await press(tester, 'work.retry');
        await tester.pumpAndSettle();
        expect(written(), olderWritten && command == 'receive' ? {old} : isEmpty, reason: state());
        expect(message(tester), startsWith(olderWritten && command == 'receive' ? 'Neodoslané. Starší krok už prešiel' : 'Neprešlo'));
        expect(has('work.retry'), false, reason: state());
      });
    }
  }

  testWidgets('B12 a move lost, entered again, the older one sent from "Not through" while the queue goes first: moved once', (tester) async {
    final (server, hub, s, old) = await lostStep(tester, moves, ['menu.putaway'], moveFour);
    server.commandsDown = true;
    await s.queue.add(WorkStep('mark_full', {'location_id': 5, 'item_id': 1}), 'full:5');
    s.queue.maxSteps = 0;                                    // the queue is full: the move goes directly, after the queue
    await s.flushQueue();
    final gate = server.gate = Completer<void>();
    server.commandsDown = false;
    await moveFour(tester, hub);
    expect(s.unsent, isNotNull, reason: 'said: ${message(tester)}');
    expect(s.unsent!.step.id, isNot(old));
    await press(tester, 'queue.badge');
    await tester.tap(find.descendant(of: find.byKey(ValueKey('queue.refused.$old')), matching: find.byKey(const Key('queue.again'))));
    await tester.pump(const Duration(milliseconds: 300));
    server.gate = null;
    gate.complete();
    await settle(tester);
    await tester.pumpAndSettle();
    expect([for (final c in server.sent('putaway')) c['step_id']], [old], reason: 'ramp ${ramp(server)}, said: ${message(tester)}');
    expect(ramp(server), 6);
  });

  // capability review 475: the older step is sent again from "Not through" while the server is asked about it for the new
  // one, its answer "not written" comes after that. A move goes through the queue (its stock is there), a line directly
  for (final (command, tiles, work) in [
    ('putaway', ['menu.putaway'], moveFour),
    ('receive', ['menu.receive', 'recv.order.7'], four),
  ]) {
    for (final older in ['written', 'on its way', 'refused', 'dropped']) {
      testWidgets('B13 $command lost, entered again, the older one $older while the server is asked about it: not written twice', (tester) async {
        final server = LateAnswer();
        final (_, hub, s, old) = await lostStep(tester, command == 'putaway' ? moves : [command], tiles, work, on: server);
        expect(await s.setUnsentAside(), true);
        await settle(tester);
        expect(s.queue.refused.single.isLocal, true);
        final answer = server.answer = Completer<void>();
        await work(tester, hub);
        expect(server.asked, [old], reason: 'said: ${message(tester)}');
        expect(server.sent(command), isEmpty);
        final gate = Completer<void>();
        if (older == 'dropped') {
          await s.queue.discard(s.queue.refused.single);
          await s.flushQueue();
        } else {
          if (older == 'on its way') server.gate = gate;
          if (older == 'refused') server.refuseNext = (command, 'location_blocked', 'Miesto je zablokované');
          await press(tester, 'queue.badge');
          await press(tester, 'queue.again');
          await settle(tester);
          await tester.tapAt(const Offset(10, 10));          // the list closed
          await settle(tester);
        }
        List<Object?> written() => [for (final c in server.sent(command)) c['step_id'] == old ? 'older' : 'later'];
        expect(written(), older == 'written' ? ['older'] : isEmpty);
        answer.complete();
        await settle(tester);
        final said = message(tester);
        server.gate = null;
        gate.complete();
        await tester.pumpAndSettle();
        final state = 'said: $said, queue ${[for (final q in s.queue.steps) (q.step.id == old ? 'older' : 'later', q.refused?['code'])]}';
        switch (older) {
          case 'written' || 'on its way':
            expect(written(), ['older'], reason: state);
            expect(said, startsWith(older == 'written' ? 'Neodoslané. Starší krok už prešiel' : 'Neodoslané. Najprv musí prejsť starší krok'));
            expect(has('work.retry'), false, reason: state);
          case 'refused' when command == 'putaway':           // it waits behind the refused one of the same stock
            expect(s.queue.steps, hasLength(2), reason: state);
          default:
            expect(written(), ['later'], reason: state);
        }
      });
    }
  }

  // capability review 477: the older step is sent again from "Not through" while the same goods are typed, not confirmed
  Future<void> typeLine(WidgetTester tester, ScanHub hub) async {
    await say(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '4');
  }

  Future<void> typeBack(WidgetTester tester, ScanHub hub) async {
    await say(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '1');
    for (final k in ['ret.cond.sellable', 'ret.reason.WRONG_PART']) {
      await press(tester, k);
    }
  }

  Future<void> typeMove(WidgetTester tester, ScanHub hub) async {
    await press(tester, 'put.row.201');
    await say(tester, hub, 'B-05-01');
    await typeOnKeypad(tester, '4');
  }

  Future<void> sendBack(WidgetTester tester, ScanHub hub) async {
    forgetReturnPlaces();
    await typeBack(tester, hub);
    await press(tester, 'ret.confirm');
    await say(tester, hub, 'RAMPA');
  }

  Future<void> typeBatch(WidgetTester tester, ScanHub hub) async {
    await press(tester, 'put.batch');
    await say(tester, hub, 'A-01-02');
    await say(tester, hub, '8580000000001');
    await tester.enterText(find.byKey(const Key('ts.row_qty')), '4');
    await tester.pump();
  }

  Future<void> sendBatch(WidgetTester tester, ScanHub hub) async {
    await typeBatch(tester, hub);
    await press(tester, 'ts.move');
  }

  for (final (commands, tiles, work, choose, confirm) in [
    (['putaway', 'tag_move'], ['menu.putaway'], sendBatch, typeBatch, 'ts.move'),
    (['receive'], ['menu.receive', 'recv.order.7'], four, typeLine, 'recv.confirm'),
    (['receive_return', 'create_return', 'cancel_return', 'close_receipt', 'correct_receipt'], ['menu.returns', 'ret.order.5'], sendBack, typeBack, 'ret.confirm'),
    (moves, ['menu.putaway'], moveFour, typeMove, 'put.confirm'),
  ]) {
    for (final net in ['works', 'takes no steps', 'is down']) {
      testWidgets('B14 ${commands.first}${confirm == 'ts.move' ? ' in a batch' : ''} lost, the same typed again, the older one sent from "Not through" before Confirm, the network $net: '
          'written once', (tester) async {
        final (server, hub, s, old) = await lostStep(tester, commands, tiles, work);
        expect(await s.setUnsentAside(), true);
        await settle(tester);
        expect(s.queue.refused.single.isLocal, true);
        if (commands.first == 'receive') await say(tester, hub, 'rampa');
        await choose(tester, hub);
        expect(has(confirm), true, reason: 'said: ${message(tester)}');
        server
          ..commandsDown = net == 'takes no steps'
          ..down = net == 'is down';
        await press(tester, 'queue.badge');
        await press(tester, 'queue.again');
        await tester.tapAt(const Offset(10, 10));            // the list closed
        await settle(tester);
        final said = message(tester);
        if (has(confirm)) await press(tester, confirm);
        await settle(tester);
        server
          ..commandsDown = false
          ..down = false;
        await tester.pump(const Duration(seconds: 31));      // the queue goes again
        await tester.pumpAndSettle();
        if (has('work.retry')) await press(tester, 'work.retry');
        await tester.pumpAndSettle();
        expect({for (final c in server.sent(commands.first)) c['step_id'] == old ? 'older' : 'later'}, {'older'},
            reason: 'said: $said, then: ${message(tester)}');
        expect(said, startsWith('Neodoslané. ${net == 'works' ? 'Starší krok už prešiel' : 'Najprv musí prejsť starší krok'}'));
      });
    }
  }

  // the same for work no screen counts while it waits: a loan, an issue, a receipt without a document, goods the receipt does not have
  Future<void> typeLoan(WidgetTester tester, ScanHub hub) async {
    await press(tester, 'loan.lend');
    for (final code in ['OS-42', 'A-01-02', '8580000000001']) {
      await say(tester, hub, code);
    }
  }

  Future<void> typeIssue(WidgetTester tester, ScanHub hub) async {
    await say(tester, hub, 'B-05-01');
    await say(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '1');
    await press(tester, 'iss.add');
    final reason = find.byWidgetPredicate((w) => w.key is ValueKey<String> && (w.key as ValueKey<String>).value.startsWith('iss.reason.'));
    await tester.ensureVisible(reason.first);
    await tester.tap(reason.first);
    await settle(tester);
  }

  Future<void> typeFree(WidgetTester tester, ScanHub hub) async {
    await say(tester, hub, 'B-05-01');
    await say(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '5');
    await press(tester, 'rcf.add');
  }

  Future<void> typeOff(WidgetTester tester, ScanHub hub) async {
    await say(tester, hub, 'rampa');
    await say(tester, hub, '8580000000099');
    await press(tester, 'ask.yes');
    await typeOnKeypad(tester, '2');
  }

  for (final (commands, tiles, choose, send) in [
    (['lend', 'return_loan'], ['menu.loans'], typeLoan, 'loan.confirm'),
    (['issue_stock'], ['menu.issue'], typeIssue, 'iss.send'),
    (['receive_free'], ['menu.receive_free'], typeFree, 'rcf.send'),
    (['receive_unexpected', 'receive'], ['menu.receive', 'recv.order.7'], typeOff, 'recv.confirm'),
  ]) {
    for (final net in ['works', 'takes no steps', 'is down']) {
      testWidgets('B15 ${commands.first} lost, the same typed again, the older one sent from "Not through" before it is sent, the network $net: '
          'not written twice without a word', (tester) async {
        Future<String?> confirm(WidgetTester tester) async {
          if (!has(send)) return null;
          await press(tester, send);
          await tester.pump(const Duration(seconds: 1));
          final asked = has('ask.detail') ? tester.widget<Text>(find.byKey(const Key('ask.detail'))).data : null;
          if (has('ask.yes')) await press(tester, asked == null ? 'ask.yes' : 'ask.no');
          return asked;
        }

        final (server, hub, s, old) = await lostStep(tester, commands, tiles, on: SlowServer()..inboundLines.removeWhere((l) => l['line_id'] == 62), (tester, hub) async {
          await choose(tester, hub);
          await confirm(tester);
        });
        expect(await s.setUnsentAside(), true);
        await settle(tester);
        await choose(tester, hub);
        expect(has(send), true, reason: 'said: ${message(tester)}');
        server
          ..commandsDown = net == 'takes no steps'
          ..down = net == 'is down';
        await press(tester, 'queue.badge');
        await press(tester, 'queue.again');
        await tester.tapAt(const Offset(10, 10));            // the list closed
        await settle(tester);
        final before = message(tester), asked = await confirm(tester), said = message(tester);
        server
          ..commandsDown = false
          ..down = false;
        await tester.pump(const Duration(seconds: 31));      // the queue goes again
        await tester.pumpAndSettle();
        if (has('work.retry')) await press(tester, 'work.retry');
        await tester.pumpAndSettle();
        expect({for (final c in server.sent(commands.first)) c['step_id'] == old ? 'older' : 'later'}, {'older'},
            reason: 'said: $before, asked: $asked, said: $said, then: ${message(tester)}');
        expect(said, startsWith('Neodoslané. ${net == 'works' ? 'Starší krok už prešiel' : 'Najprv musí prejsť starší krok'}'));
      });
    }
  }

  // capability review 478: the same loan, its older step a return or a loss, then either of them typed again
  for (final (older, later) in [
    ('lose_loan', 'lose_loan'),
    ('lose_loan', 'return_loan'),
    ('return_loan', 'return_loan'),
    ('return_loan', 'lose_loan'),
  ]) {
    for (final net in ['works', 'takes no steps', 'is down']) {
      testWidgets('B16 $older lost, $later of the same piece typed, the older one sent from "Not through" before it is sent, the network $net: '
          'not written twice without a word', (tester) async {
        Future<void> choose(String command) async {
          await tester.enterText(find.byKey(const Key('loan.return_qty')), '1');
          await tester.pump();
          if (command == 'return_loan') return;
          await press(tester, 'loan.cond.lost');
          await press(tester, 'loan.reason.DAMAGED');
        }

        /// Says yes only to a question without the older step; returns what it said of it.
        Future<String?> send(ScanHub hub, String command) async {
          command == 'return_loan' ? await say(tester, hub, 'A-01-02') : await press(tester, 'loan.lose');
          await tester.pump(const Duration(seconds: 1));
          final asked = has('ask.detail') ? tester.widget<Text>(find.byKey(const Key('ask.detail'))).data : null;
          if (has('ask.yes')) await press(tester, asked == null ? 'ask.yes' : 'ask.no');
          return asked;
        }

        final (server, hub, s, old) = await lostStep(tester, [...{older, 'lend', 'return_loan', 'lose_loan'}], ['menu.loans', 'loan.80'],
            (tester, hub) async {
          await choose(older);
          await send(hub, older);
        });
        expect(await s.setUnsentAside(), true);
        await settle(tester);
        await choose(later);
        server
          ..commandsDown = net == 'takes no steps'
          ..down = net == 'is down';
        await press(tester, 'queue.badge');
        await press(tester, 'queue.again');
        await tester.tapAt(const Offset(10, 10));            // the list closed
        await settle(tester);
        final before = message(tester), asked = await send(hub, later), said = message(tester);
        server
          ..commandsDown = false
          ..down = false;
        await tester.pump(const Duration(seconds: 31));      // the queue goes again
        await tester.pumpAndSettle();
        if (has('work.retry')) await press(tester, 'work.retry');
        await tester.pumpAndSettle();
        List<Object?> written() => {for (final c in [...server.sent('lose_loan'), ...server.sent('return_loan')]) c['step_id']}.toList();
        final state = 'said: $before, asked: $asked, said: $said, then: ${message(tester)}';
        expect(written(), [old], reason: state);
        expect(num.parse('${server.loans.single['outstanding_qty']}'), 1, reason: state);
        final noPlace = net == 'is down' && later == 'return_loan'; // the place scanned is not known without the network
        expect(said, startsWith(noPlace ? 'Tento kód bez siete nepoznám' : 'Neodoslané. ${net == 'works' ? 'Starší krok už prešiel' : 'Najprv musí prejsť starší krok'}'));
        await choose(later);
        final next = await send(hub, later);
        expect(noPlace ? message(tester) : next, startsWith('Neodoslané.'), reason: 'one more piece only after a word of the older step');
        expect(written(), [old]);
      });
    }
  }

  // putaway simulator, seed 653585
  for (final net in ['works', 'takes no steps']) {
    testWidgets('B17 a move sent again from "Not through", Move left while the ramp is read, the network $net: no exception, moved once', (tester) async {
      final server = SlowRamp();
      final (_, _, s, old) = await lostStep(tester, moves, ['menu.putaway'], moveFour, on: server);
      expect(await s.setUnsentAside(), true);
      await settle(tester);
      final reading = server.reading = Completer<void>();
      server.commandsDown = net == 'takes no steps';
      await press(tester, 'queue.badge');
      await press(tester, 'queue.again');
      await tester.tapAt(const Offset(10, 10));              // the list closed
      await settle(tester);
      expect(server.waiting, greaterThan(0));
      await leave(tester);
      expect(has('menu.putaway'), true);
      reading.complete();
      await settle(tester);
      expect(tester.takeException(), null);
      server.commandsDown = false;
      await tester.pump(const Duration(seconds: 31));        // the queue goes again
      await tester.pumpAndSettle();
      expect([for (final c in server.sent('putaway')) c['step_id']], [old]);
      expect(ramp(server), 6);
    });
  }

  // the second step has been sent already, only "Retry" is pressed: the question about the older one must not let go of it
  testWidgets('B5 "Retry" of a step sent without an answer, the network still down: it stays pending', (tester) async {
    final (server, hub, s) = await open(tester,
        ['receive_return', 'create_return', 'cancel_return', 'close_receipt', 'correct_receipt'], 'menu.returns', doc: 'ret.order.5');
    Future<void> one() async {
      await say(tester, hub, '8580000000001');
      await typeOnKeypad(tester, '1');
      for (final k in ['ret.cond.sellable', 'ret.reason.WRONG_PART', 'ret.confirm']) {
        await press(tester, k);
      }
    }

    server.loseNextRequest = true;                             // the first never comes to the server
    await one();
    await say(tester, hub, 'RAMPA');
    expect(s.unsent, isNotNull);
    await openAgain(tester, 'ret.order.5');
    server.down = false;
    // known not to be written: the second goes, and is lost too
    server.commandsDown = true;
    await one();
    final second = s.unsent!.step.id;
    expect(s.queue.refused, hasLength(1));
    server.down = true;
    await press(tester, 'work.retry');
    final said = message(tester);
    expect(has('work.retry'), true, reason: 'said: $said');
    await leave(tester);
    expect(s.unsent?.step.id, second);
    expect(s.notice?.$1, 'unsent_left', reason: 'said: $said');
  });

  testWidgets('B6 an older move refused while a quantity is being confirmed: the press does not move what was not read', (tester) async {
    final (server, hub, s) = await open(tester, moves, 'menu.putaway');
    server.commandsDown = true;
    await moveFour(tester, hub);                               // waits in the queue: the ramp says 6
    expect(row201(tester), '6');
    await press(tester, 'put.row.201');
    await say(tester, hub, 'B-05-01');
    await typeOnKeypad(tester, '6');                           // the six he has in hand
    server
      ..commandsDown = false
      ..refuseNext = ('putaway', 'location_blocked', 'Miesto je zablokované');
    await s.flushQueue();
    await tester.pump(const Duration(milliseconds: 300));
    await tester.tap(find.byKey(const Key('put.confirm')), warnIfMissed: false);
    await settle(tester);
    await tester.pumpAndSettle();
    expect(message(tester), isNot(contains('10 ks')), reason: 'typed 6, the ramp has ${ramp(server)}');
  });
}
