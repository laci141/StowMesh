import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/screens/returns.dart' show forgetReturnPlaces;
import 'package:stowmesh_scanner/session.dart';

import 'count_offline_test.dart' show count, openCounting, waitForQueue;
import 'fake_server.dart';
import 'review_v22_queue_test.dart' show again, back, message, queueOn, scan, start, tap;
import 'review_helpers.dart' show typeOnKeypad;

/// Review v22, area 5: counting and returns after a step from "Not through". 

const place = 'A-01-02', brake = '8580000000001', otherTag = 'TG0000000034';

String? done(WidgetTester tester, String key) {
  final f = find.byKey(Key('count.done.$key'));
  if (f.evaluate().isEmpty) return null;
  return tester.widgetList<Text>(find.descendant(of: f, matching: find.byType(Text))).map((t) => t.data).join(' | ');
}

/// "Discard" of the only step in "Not through" (the button asks and then calls these two).
Future<void> drop(Session s) async {
  await s.queue.discard(s.queue.refused.single);
  await s.flushQueue();
}

/// "Place counted", with "yes" to its question about the items not counted.
Future<void> finish(WidgetTester tester) async {
  await tap(tester, 'count.finish');
  if (find.byKey(const Key('ask.yes')).evaluate().isEmpty) return;
  await tester.pump(const Duration(seconds: 1));
  await tap(tester, 'ask.yes');
}

void main() {
  // ================================================================ counting
  /// 5 pcs of the item counted at A-01-02, no answer, set aside by the button of the queue: "Not through" has them.
  Future<(FakeServer, ScanHub, Session)> aside(WidgetTester tester, {bool late = false, bool check = false}) async {
    final (server, hub, s) = await openCounting(tester);
    server
      ..countCheck = check
      ..nextCommandLate = late
      ..lateHeld = late
      ..commandsDown = true;
    await scan(tester, hub, place);
    await scan(tester, hub, brake);
    await count(tester, '5', 'count.confirm');
    await s.queue.setAside(s.queue.steps.single);
    await tester.pumpAndSettle();
    expect(s.queue.refused, hasLength(1));
    expect(find.byKey(const Key('count.done.40')), findsNothing); // not counted by the server
    return (server, hub, s);
  }

  testWidgets('C1 a count set aside and written late: opened again it is counted, once, and only then finished', (tester) async {
    final (server, hub, s) = await aside(tester, late: true);
    await server.lateArrives();
    server.commandsDown = false;
    await back(tester);
    await scan(tester, hub, place);
    expect(done(tester, '40'), contains('5 ks'));
    await finish(tester);
    expect(server.sent('finish_location'), isEmpty);
    await again(tester);
    expect(s.queue.length, 0);
    expect(done(tester, '40'), contains('5 ks'));
    expect(server.entries.first['qty_counted'], '5');
  });

  testWidgets('C2 a count set aside and sent again is counted; the place is finished', (tester) async {
    final (server, _, s) = await aside(tester);
    server.commandsDown = false;
    await again(tester);
    expect((s.queue.length, server.sent('count_scan').length), (0, 1));
    expect(done(tester, '40'), contains('5 ks'));
    await finish(tester);
    expect(server.sent('finish_location'), hasLength(1));
  });

  testWidgets('C3 a count dropped: the item is to be counted, finishing with the check asks about it', (tester) async {
    final (server, _, s) = await aside(tester, check: true);
    server.commandsDown = false;
    await drop(s);
    await waitForQueue(tester);
    expect((s.queue.length, server.dropped.length), (0, 1));
    expect(find.byKey(const Key('count.todo.40')), findsOneWidget);
    await finish(tester);
    expect(find.byKey(const Key('count.not_found.40')), findsOneWidget);
    expect(find.text(place), findsWidgets);                    // still on the place
  });

  testWidgets('C3b a count dropped though written late: the item is shown counted', (tester) async {
    final (server, _, s) = await aside(tester, late: true);
    await server.lateArrives();
    server.commandsDown = false;
    await drop(s);
    await waitForQueue(tester);
    expect((s.queue.length, s.notice?.$1), (0, 'drop_written'));
    expect(done(tester, '40'), contains('5 ks'));
  });

  testWidgets('C4 a newer count of the same item waits behind the older one in "Not through": the newer one holds', (tester) async {
    final (server, hub, s) = await aside(tester);
    server.commandsDown = false;
    s.queue.online = true;
    await scan(tester, hub, brake);
    await count(tester, '7', 'count.confirm');
    expect(done(tester, '40'), contains('7 ks'));
    expect(server.sent('count_scan'), isEmpty);
    await again(tester);
    await waitForQueue(tester);
    expect([for (final x in server.sent('count_scan')) x['qty']], ['5', '7']);
    expect(server.entries.first['qty_counted'], '7');
    expect(done(tester, '40'), contains('7 ks'));
  });

  testWidgets('C5 the place left, its count sent again without network and the place opened from the copy: counted', (tester) async {
    final (server, hub, s) = await aside(tester);
    await back(tester);
    server.down = true;
    await again(tester);
    expect(s.queue.waiting, 1);
    await scan(tester, hub, place);
    expect(message(tester), contains('v zariadení'));
    expect(done(tester, '40'), contains('5 ks'));
    server
      ..down = false
      ..commandsDown = false;
    await waitForQueue(tester);
    expect((s.queue.length, server.entries.first['qty_counted']), (0, '5'));
    expect(done(tester, '40'), contains('5 ks'));
  });

  testWidgets('C5b the place left, its count sent again and written, then opened without network: counted', (tester) async {
    final (server, hub, s) = await aside(tester);
    await back(tester);
    server.commandsDown = false;
    await again(tester);
    expect(s.queue.length, 0);
    server.down = true;
    await scan(tester, hub, place);
    expect(done(tester, '40'), contains('5 ks'));
  });

  testWidgets('C6 a count the server wants again (the goods moved meanwhile), written after the place was left: the copy '
      'does not show it as counted', (tester) async {
    final (server, hub, s) = await openCounting(tester);
    await scan(tester, hub, place);
    await scan(tester, hub, brake);
    await count(tester, '5', 'count.confirm');                 // online
    server.commandsDown = true;
    await scan(tester, hub, brake);
    await count(tester, '3', 'count.add');                     // waits
    await back(tester);
    server
      ..moveBetweenEntries = true                              // picked from the place before the count came
      ..commandsDown = false;
    await waitForQueue(tester);
    expect((s.queue.length, server.entries.first['needs_recount']), (0, true));
    server.down = true;
    await scan(tester, hub, place);
    expect(done(tester, '40'), isNull);
  });

  /// A tag the list of the place does not have, counted there (needs the server): lost, left, its notice closed
  /// ([notice] false: the notice still open, the step is not in the queue yet).
  Future<(FakeServer, ScanHub, Session)> foundTag(WidgetTester tester, {bool notice = true}) async {
    final (server, hub, s) = await openCounting(tester);
    await scan(tester, hub, place);
    await scan(tester, hub, brake);
    await count(tester, '5', 'count.confirm');
    await scan(tester, hub, 'TG0000000026');
    await count(tester, '2', 'count.confirm');
    await scan(tester, hub, otherTag);
    await typeOnKeypad(tester, '4');
    server.loseNextRequest = true;
    await tap(tester, 'count.confirm');
    expect(find.byKey(const Key('work.retry')), findsOneWidget);
    await tester.pumpWidget(const SizedBox());                 // left with the step unanswered
    await tester.pumpWidget(StowmeshApp(session: s, scanner: hub));
    await tester.pumpAndSettle();
    if (notice) await tap(tester, 'home.notice_close');
    expect((s.queue.refused.length, s.unsent?.step.command), notice ? (1, null) : (0, 'count_scan'));
    await tap(tester, 'menu.count');
    await scan(tester, hub, place);
    return (server, hub, s);
  }

  testWidgets('C7 a place is not finished while the count of a tag found there is in "Not through"', (tester) async {
    final (server, _, s) = await foundTag(tester);
    await finish(tester);
    final finished = server.sent('finish_location').length;
    await again(tester);
    expect(finished, 0);
  });

  testWidgets('C9 the same with its notice on the home screen left open (review run 383)', (tester) async {
    final (server, _, s) = await foundTag(tester, notice: false);
    await finish(tester);
    expect(server.sent('finish_location'), isEmpty);
    expect(message(tester), contains('neprešl'));
    expect((s.queue.refused.single.step.command, s.unsent), ('count_scan', null));
    await again(tester);
    await finish(tester);
    expect(server.sent('finish_location'), hasLength(1));
  });

  testWidgets('C8 the count of a tag found there, sent again and waiting for the network, is shown as counted', (tester) async {
    final (server, _, s) = await foundTag(tester);
    server.commandsDown = true;
    await again(tester);
    expect(s.queue.waiting, 1);
    await finish(tester);
    expect(server.sent('finish_location'), isEmpty);           // one order for all steps
    server.commandsDown = false;
    await waitForQueue(tester);
    expect(done(tester, otherTag), contains('4 ks'));
  });

  // ================================================================ returns
  Future<void> give(WidgetTester tester, ScanHub hub, String qty, {String? to = 'RAMPA'}) async {
    await scan(tester, hub, brake);
    await typeOnKeypad(tester, qty);
    await tap(tester, 'ret.cond.sellable');
    await tap(tester, 'ret.reason.WRONG_PART');
    await tap(tester, 'ret.confirm');
    if (to != null) await scan(tester, hub, to);
  }

  /// 2 pcs of the announced return DV-5 lost on the way; the screen left, the notice closed ([notice] false: still
  /// open, the step is not in the queue yet). [other]: another item came through before.
  Future<(FakeServer, ScanHub, Session)> lostReturn(WidgetTester tester,
      {bool late = false, bool own = false, bool notice = true, bool other = false, Map<String, int> offline = queueOn}) async {
    forgetReturnPlaces();
    final server = FakeServer()
      ..userCommands = ['receive_return', 'create_return', 'cancel_return', 'close_receipt', 'correct_receipt']
      ..offline = offline;
    final (hub, s) = await start(tester, server);
    await tap(tester, 'menu.returns');
    if (own) {
      await tap(tester, 'ret.new');
      await tap(tester, 'ret.create');
    } else {
      await tap(tester, 'ret.order.5');
    }
    if (other) {
      await scan(tester, hub, '8580000000099');
      await typeOnKeypad(tester, '1');
      await tap(tester, 'ret.cond.sellable');
      await tap(tester, 'ret.reason.WRONG_PART');
      await tap(tester, 'ret.confirm');
      await scan(tester, hub, 'RAMPA');
      expect(server.sent('receive_return'), hasLength(1));
    }
    if (late) {
      server
        ..nextCommandLate = true
        ..lateHeld = true;
    } else {
      server.loseNextRequest = true;
    }
    await give(tester, hub, '2', to: other ? null : 'RAMPA');
    expect(find.byKey(const Key('work.retry')), findsOneWidget);
    await tester.pumpWidget(const SizedBox());
    await tester.pumpWidget(StowmeshApp(session: s, scanner: hub));
    await tester.pumpAndSettle();
    if (notice) await tap(tester, 'home.notice_close');
    expect((s.queue.refused.length, s.unsent?.step.command), notice ? (1, null) : (0, 'receive_return'));
    await tap(tester, 'menu.returns');
    return (server, hub, s);
  }

  Finder order(FakeServer server) => find.byKey(Key('ret.order.${server.returnOrders.last['order_id']}'));

  testWidgets('R1 returned goods set aside and written late are in the total, sent again they are there once', (tester) async {
    final (server, _, s) = await lostReturn(tester, late: true);
    await server.lateArrives();
    await tap(tester, 'ret.order.5');
    expect(find.text('2 / 2 ks'), findsOneWidget);
    await again(tester);
    expect(s.queue.length, 0);
    expect(find.text('2 / 2 ks'), findsOneWidget);
  });

  testWidgets('R2 returned goods dropped: not in the total and received again once', (tester) async {
    final (server, hub, s) = await lostReturn(tester);
    await tap(tester, 'ret.order.5');
    await drop(s);
    await waitForQueue(tester);
    expect((s.queue.length, server.dropped.length), (0, 1));
    expect(find.text('0 / 2 ks'), findsOneWidget);
    await give(tester, hub, '2');
    expect(find.text('2 / 2 ks'), findsOneWidget);
  });

  testWidgets('R3 returned goods dropped though written late: the open return shows them', (tester) async {
    final (server, _, s) = await lostReturn(tester, late: true);
    await tap(tester, 'ret.order.5');
    expect(find.text('0 / 2 ks'), findsOneWidget);
    await server.lateArrives();
    await drop(s);
    await waitForQueue(tester);
    expect(s.notice?.$1, 'drop_written');
    expect(find.text('2 / 2 ks'), findsOneWidget);
  });

  testWidgets('R4 returned goods sent again and waiting for the network are not offered for receiving again', (tester) async {
    final (server, _, s) = await lostReturn(tester);
    server.commandsDown = true;
    await again(tester);
    expect(s.queue.waiting, 1);
    await tap(tester, 'ret.order.5');
    expect(find.text('0 / 2 ks'), findsNothing);
    server.commandsDown = false;
    await waitForQueue(tester);
    expect(find.text('2 / 2 ks'), findsOneWidget);
  });

  testWidgets('R5 a return is not closed while its goods are in "Not through"', (tester) async {
    final (server, hub, s) = await lostReturn(tester, own: true);
    await tester.tap(order(server));
    await tester.pumpAndSettle();
    await scan(tester, hub, '8580000000099');                  // another item came through
    await typeOnKeypad(tester, '1');
    await tap(tester, 'ret.cond.sellable');
    await tap(tester, 'ret.reason.WRONG_PART');
    await tap(tester, 'ret.confirm');
    if (server.sent('receive_return').isEmpty) await scan(tester, hub, 'RAMPA');
    await tap(tester, 'ret.close');
    expect(server.sent('close_receipt'), isEmpty);
  });

  testWidgets('R6 a return is not cancelled without a word while its goods are in "Not through"', (tester) async {
    final (server, _, s) = await lostReturn(tester, own: true);
    await tester.tap(order(server));
    await tester.pumpAndSettle();
    await tap(tester, 'ret.cancel');
    if (find.byKey(const Key('ask.yes')).evaluate().isNotEmpty) {
      await tester.pump(const Duration(seconds: 1));
      await tap(tester, 'ask.yes');
    }
    expect(server.sent('cancel_return'), isEmpty);
  });

  testWidgets('R8 a return is not cancelled while its goods have no answer and their notice is still open (review run 383)',
      (tester) async {
    final (server, _, s) = await lostReturn(tester, own: true, notice: false);
    await tester.tap(order(server));
    await tester.pumpAndSettle();
    await tap(tester, 'ret.cancel');
    await tester.pump(const Duration(seconds: 1));
    await tap(tester, 'ask.yes');
    expect(server.sent('cancel_return'), isEmpty);
    expect(message(tester), contains('neprešl'));
    expect((s.queue.refused.single.step.command, s.unsent), ('receive_return', null));
  });

  testWidgets('R9 a return is not closed while its goods have no answer and their notice is still open (review run 383)',
      (tester) async {
    final (server, _, s) = await lostReturn(tester, notice: false, other: true);
    await tap(tester, 'ret.order.5');
    await tap(tester, 'ret.close');
    expect(server.sent('close_receipt'), isEmpty);
    expect(message(tester), contains('neprešl'));
    expect((s.queue.refused.single.step.command, s.unsent), ('receive_return', null));
    await again(tester);
    expect(find.text('2 / 2 ks'), findsOneWidget);
    await tap(tester, 'ret.close');
    expect(server.sent('close_receipt'), hasLength(1));
  });

  testWidgets('R10 nor in a warehouse that keeps no steps without network (offline_max_steps 0)', (tester) async {
    final (server, _, s) = await lostReturn(tester, own: true, notice: false, offline: {'max_steps': 0, 'max_hours': 8});
    await tester.tap(order(server));
    await tester.pumpAndSettle();
    await tap(tester, 'ret.cancel');
    await tester.pump(const Duration(seconds: 1));
    await tap(tester, 'ask.yes');
    expect(server.sent('cancel_return'), isEmpty);
    await again(tester);                                       // "Not through" sends it there too
    expect((s.queue.length, server.sent('receive_return').length), (0, 1));
    expect(find.byKey(const Key('ret.cancel')), findsNothing); // the goods are there: closed, not cancelled
    await tap(tester, 'ret.close');
    expect(server.sent('close_receipt'), hasLength(1));
  });

  testWidgets('R7 returned goods sent again, a reading after it lost: they are in the total once', (tester) async {
    final (server, _, s) = await lostReturn(tester);
    await tap(tester, 'ret.order.5');
    expect(find.text('0 / 2 ks'), findsOneWidget);
    await tap(tester, 'queue.badge');
    server.loseNextGet = '/v1/inbound-orders/5';
    await tap(tester, 'queue.again');
    await back(tester);
    expect((s.queue.length, server.loseNextGet), (0, null));
    final retry = find.byKey(const Key('work.retry'));
    if (retry.evaluate().isNotEmpty) await tap(tester, 'work.retry');
    expect(find.text('2 / 2 ks'), findsOneWidget);
    expect(retry, findsNothing);
  });
}
