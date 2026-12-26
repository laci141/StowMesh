import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/step_queue.dart';
import 'package:stowmesh_scanner/widgets/stow_ui.dart';

import 'count_offline_test.dart' show waitForQueue;
import 'fake_server.dart';
import 'putaway_test.dart' show message, openPutaway, scan;
import 'review_helpers.dart' show typeOnKeypad;

void main() {
  testWidgets('B2: without network a move to a known place goes into the queue; the ramp read again (also after '
      'leaving) shows the stock without it, back online it is written once', (tester) async {
    final server = FakeServer()
      ..userCommands = ['putaway', 'tag_move']
      ..offline = {'max_steps': 2000, 'max_hours': 8}
      ..putawayCodes = ['8580000000001', 'A-01-02'];
    final session = newSession(server);
    final hub = ScanHub()..startKeyboard();
    addTearDown(hub.dispose);
    await session.start();
    await session.connect('http://10.0.0.5:8080', deviceToken);
    await session.login('jano', '1234');
    await tester.pumpWidget(StowmeshApp(session: session, scanner: hub));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('menu.putaway')));
    await tester.pumpAndSettle();
    expect(find.text('10 ks'), findsOneWidget);

    server.down = true;
    await scan(tester, hub, '8580000000001');                 // no answer to the hold: the suggestion of the list stays
    expect(find.byKey(const Key('put.sku')), findsOneWidget);
    await scan(tester, hub, 'a-01-02');                       // a place of the list, recognised on the device
    await typeOnKeypad(tester, '4');
    await tester.tap(find.byKey(const Key('put.confirm')));
    await tester.pumpAndSettle();
    expect(session.queue.waiting, 1);
    expect(server.sent('putaway'), isEmpty);
    expect(find.text('6 ks'), findsOneWidget);                // the ramp of the screen without the move

    // a second move of the same row: the ramp loses only it, not the first one again (6 − 1 = 5, not 6 − 4 − 1)
    await scan(tester, hub, '8580000000001');
    await scan(tester, hub, 'a-01-02');
    await typeOnKeypad(tester, '1');
    await tester.tap(find.byKey(const Key('put.confirm')));
    await tester.pumpAndSettle();
    expect(session.queue.waiting, 2);
    expect(find.text('5 ks'), findsOneWidget);

    // the lists come back but the commands do not: the ramp read again must not offer the same 4 a second time
    server.down = false;
    server.commandsDown = true;
    await tester.binding.handlePopRoute();
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('menu.putaway')));
    await tester.pumpAndSettle();
    expect(find.text('5 ks'), findsOneWidget);
    expect(find.text('10 ks'), findsNothing);

    server.commandsDown = false;
    await waitForQueue(tester);
    expect(server.sent('putaway').map((s) => s['qty']), ['4', '1']);
    expect(session.queue.waiting, 0);
  });

  /// The put away screen with the queue of the device on and the codes of the moves kept on the device.
  Future<(FakeServer, ScanHub, Session)> openQueued(WidgetTester tester, {bool full = false}) async {
    final server = FakeServer()
      ..userCommands = ['putaway', 'tag_move', if (full) 'mark_full']
      ..offline = {'max_steps': 2000, 'max_hours': 8}
      ..putawayCodes = ['8580000000001', 'A-01-02', 'RAMPA', 'TG0000000034'];
    final session = newSession(server);
    final hub = ScanHub()..startKeyboard();
    addTearDown(hub.dispose);
    await session.start();
    await session.connect('http://10.0.0.5:8080', deviceToken);
    await session.login('jano', '1234');
    await tester.pumpWidget(StowmeshApp(session: session, scanner: hub));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('menu.putaway')));
    await tester.pumpAndSettle();
    return (server, hub, session);
  }

  testWidgets('putaway monkey: a written move whose lists do not read back keeps "Retry", never an empty ramp',
      (tester) async {
    final (server, hub) = await openPutaway(tester);
    await scan(tester, hub, '8580000000001');
    await scan(tester, hub, 'A-01-02');
    await typeOnKeypad(tester, '4');
    server.loseNextGet = '/v1/work/putaway';
    await tester.tap(find.byKey(const Key('put.confirm')));
    await tester.pumpAndSettle();
    expect(server.sent('putaway'), hasLength(1));
    expect(find.byKey(const Key('work.retry')), findsOneWidget);
    expect(find.byType(EmptyState), findsNothing);              // the ramp is not empty, it is not read
    await tester.tap(find.byKey(const Key('work.retry')));
    await tester.pumpAndSettle();
    expect(find.text('6 ks'), findsOneWidget);
    expect(server.sent('putaway'), hasLength(1));               // reading again, not moving again
  });

  testWidgets('putaway monkey: without network a quantity over the row is said at once, never kept in the queue',
      (tester) async {
    final (server, hub, session) = await openQueued(tester);
    server.down = true;
    await scan(tester, hub, '8580000000001');
    await scan(tester, hub, 'a-01-02');
    await typeOnKeypad(tester, '12');                          // 10 lie on the ramp
    await tester.tap(find.byKey(const Key('put.confirm')));
    await tester.pumpAndSettle();
    expect(message(tester), 'Na mieste nie je dosť voľného tovaru');
    expect(session.queue.length, 0);
    expect(find.byKey(const Key('put.confirm')), findsOneWidget); // the move stays to be corrected
  });

  testWidgets('putaway monkey: out of a tag onto the ramp needs the server (the ramp gains a row the screen cannot '
      'foretell)', (tester) async {
    final (server, hub, session) = await openQueued(tester);
    server
      ..moveToPlaces = true
      ..down = true;
    await scan(tester, hub, 'TG0000000034');
    await scan(tester, hub, 'RAMPA');
    await tester.tap(find.byKey(const Key('put.confirm')));
    await tester.pumpAndSettle();
    expect(session.queue.length, 0);
    expect(find.byKey(const Key('work.retry')), findsOneWidget);
    server.down = false;
    await tester.tap(find.byKey(const Key('work.retry')));
    await tester.pumpAndSettle();
    expect(server.sent('putaway'), hasLength(1));
    expect(find.text('4 ks'), findsOneWidget);                  // the filters out of the tag, loose on the ramp
  });

  // review run 264: a restart while the outage goes on opens the ramp from its copy kept on the device, less the moves
  // written since and the moves still waiting, and the moves go on into the queue with no request answered
  testWidgets('a restart while the outage goes on opens the ramp from the device and the moves go on into the queue',
      (tester) async {
    final (server, hub, session) = await openQueued(tester);
    Future<void> move(ScanHub h, String qty) async {
      await scan(tester, h, '8580000000001');
      await scan(tester, h, 'a-01-02');
      await typeOnKeypad(tester, qty);
      await tester.tap(find.byKey(const Key('put.confirm')));
      await tester.pumpAndSettle();
    }

    server.commandsDown = true;
    await move(hub, '4');                                       // kept in the queue
    server.commandsDown = false;
    await waitForQueue(tester);                                 // written from the queue, after the copy was kept
    expect(server.sent('putaway').map((s) => s['qty']), ['4']);
    server.commandsDown = true;
    await move(hub, '1');                                       // waits in the queue
    expect(session.queue.waiting, 1);

    session.queue.close();
    server.down = true;                                         // nothing answers from here on
    final again = newSession(server, session.store as MemoryStore);
    final hub2 = ScanHub()..startKeyboard();
    addTearDown(hub2.dispose);
    await tester.pumpWidget(const SizedBox());
    await again.start();
    expect(again.stage, Stage.loggedIn);
    await tester.pumpWidget(StowmeshApp(session: again, scanner: hub2));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('menu.putaway')));
    await tester.pumpAndSettle();
    expect(find.text('5 ks'), findsOneWidget);                  // kept 10 − written 4 − waiting 1
    expect(message(tester), contains('v zariadení'));
    await move(hub2, '2');
    expect(again.queue.waiting, 2);
    expect(find.text('3 ks'), findsOneWidget);
    expect(server.sent('putaway'), hasLength(1));

    server.down = false;
    server.commandsDown = false;
    await waitForQueue(tester);
    expect(again.queue.length, 0);
    expect(server.sent('putaway').map((s) => s['qty']), ['4', '1', '2']);
    expect({for (final s in server.sent('putaway')) s['step_id']}.length, 3);
  });

  testWidgets('a move set aside is offered again; sent again it is not (review v21 A7, A9)', (tester) async {
    final (server, hub, session) = await openQueued(tester);
    server.commandsDown = true;
    await scan(tester, hub, '8580000000001');
    await scan(tester, hub, 'a-01-02');
    await typeOnKeypad(tester, '4');
    await tester.tap(find.byKey(const Key('put.confirm')));
    await tester.pumpAndSettle();
    expect(find.text('6 ks'), findsOneWidget);
    await session.queue.setAside(session.queue.steps.single);
    await tester.pumpAndSettle();
    expect(find.text('10 ks'), findsOneWidget);
    expect(find.byKey(const Key('work.error')), findsOneWidget);
    await session.queue.again(session.queue.refused);
    await tester.pumpAndSettle();
    expect(find.text('6 ks'), findsOneWidget);                  // on its way: not a second time
    expect(find.byKey(const Key('work.error')), findsNothing);
    server.commandsDown = false;
    await waitForQueue(tester);
    expect(server.sent('putaway').map((s) => s['qty']), ['4']);
    expect(find.text('6 ks'), findsOneWidget);
  });

  // precheck 26.12.2026, putaway monkey seed 777884: a server without the queue of the device
  testWidgets('a move left without an answer and sent again from "Not through" is not offered again', (tester) async {
    for (final byNextMove in [false, true]) {
      final server = FakeServer()
        ..userCommands = ['putaway', 'tag_move']
        ..moveToPlaces = true;
      final session = newSession(server), hub = ScanHub()..startKeyboard();
      addTearDown(hub.dispose);
      await session.start();
      await session.connect('http://10.0.0.5:8080', deviceToken);
      await session.login('jano', '1234');
      await tester.pumpWidget(StowmeshApp(session: session, scanner: hub));
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const Key('menu.putaway')));
      await tester.pumpAndSettle();
      await scan(tester, hub, '8580000000001');
      await scan(tester, hub, 'A-01-02');
      server.loseNextRequest = true;
      await tester.tap(find.byKey(const Key('put.confirm')));   // all 10, lost on the way
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('work.retry')), findsOneWidget);
      await tester.binding.handlePopRoute();
      await tester.pumpAndSettle();
      if (!byNextMove) expect(await session.setUnsentAside(), isTrue); // its notice closed
      await tester.tap(find.byKey(const Key('menu.putaway')));
      await tester.pumpAndSettle();
      if (byNextMove) {
        await scan(tester, hub, 'TG0000000034');
        await scan(tester, hub, 'A-01-02');
        await tester.tap(find.byKey(const Key('put.confirm')));
        await tester.pumpAndSettle();
        expect(message(tester), startsWith('Presunut'));        // the tag went through: no red word of the older move
      }
      expect(session.queue.refused, hasLength(1));
      expect(find.byKey(const Key('put.row.201'), skipOffstage: false), findsOneWidget);

      await tester.tap(find.byKey(const Key('queue.badge')));
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const Key('queue.again')));
      await tester.pumpAndSettle();
      await tester.binding.handlePopRoute();
      await tester.pumpAndSettle();
      expect(session.queue.length, 0);
      expect(server.sent('putaway').where((s) => s['stock_id'] == 201).map((s) => s['qty']), ['10']);
      expect(find.byKey(const Key('put.row.201'), skipOffstage: false), findsNothing);
      await tester.pumpWidget(const SizedBox());
    }
  });

  // putaway monkey with a step without an answer, seed 578001: such a move never goes into the queue by itself
  testWidgets('a move onto the ramp sent again from "Not through": the ramp shows its new row once it is written',
      (tester) async {
    for (final reopened in [false, true]) {
      final (server, hub, session) = await openQueued(tester);
      server
        ..moveToPlaces = true
        ..loseNextRequest = true;
      await scan(tester, hub, 'TG0000000034');
      await scan(tester, hub, 'RAMPA');
      await tester.tap(find.byKey(const Key('put.confirm')));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('work.retry')), findsOneWidget);
      await tester.binding.handlePopRoute();
      await tester.pumpAndSettle();
      expect(await session.setUnsentAside(), isTrue);
      server.commandsDown = true;
      if (reopened) await session.queue.again(session.queue.refused); // it waits already when the screen opens
      await tester.tap(find.byKey(const Key('menu.putaway')));
      await tester.pumpAndSettle();
      if (!reopened) await session.queue.again(session.queue.refused);
      await tester.pumpAndSettle();
      expect(find.text('4 ks'), findsNothing);
      expect(QueuedStep.fromJson(session.queue.steps.single.toJson())!.again, isTrue); // kept over a restart
      server.commandsDown = false;
      await session.flushQueue();
      await waitForQueue(tester);
      expect((session.queue.length, server.sent('putaway').length), (0, 1));
      expect(find.text('4 ks', skipOffstage: false), findsOneWidget, reason: 'reopened: $reopened');
      await tester.pumpWidget(const SizedBox());
    }
  });

  // review run 359: nothing reads the list again when no screen is open
  testWidgets('a move onto the ramp sent again with the screen closed drops the copy of the list without its new row',
      (tester) async {
    final (server, hub, session) = await openQueued(tester);
    server
      ..moveToPlaces = true
      ..loseNextRequest = true;
    await scan(tester, hub, 'TG0000000034');
    await scan(tester, hub, 'RAMPA');
    await tester.tap(find.byKey(const Key('put.confirm')));
    await tester.pumpAndSettle();
    await tester.binding.handlePopRoute();
    await tester.pumpAndSettle();
    expect(await session.setUnsentAside(), isTrue);
    await tester.tap(find.byKey(const Key('menu.putaway')));       // read again: not moved yet
    await tester.pumpAndSettle();
    await tester.binding.handlePopRoute();
    await tester.pumpAndSettle();
    expect(await session.kept.read('list:putaway'), isNotNull);
    await session.queue.again(session.queue.refused);
    await session.flushQueue();
    expect((session.queue.length, server.sent('putaway').length), (0, 1));
    expect(await session.kept.read('list:putaway'), isNull);
  });

  // review run 348: the row was taken while an earlier move of it was in "Not through" (or waiting); the form follows it
  String qtyShown(WidgetTester tester) =>
      tester.widget<TextField>(find.descendant(
          of: find.byKey(const Key('put.qty')), matching: find.byType(TextField), matchRoot: true)).controller!.text;

  testWidgets('a move sent again while the same goods are taken: the form offers only what is left', (tester) async {
    for (final typed in [null, '3', '8']) {
      final (server, hub, session) = await openQueued(tester);
      server.commandsDown = true;
      await scan(tester, hub, '8580000000001');
      await scan(tester, hub, 'a-01-02');
      await typeOnKeypad(tester, '4');
      await tester.tap(find.byKey(const Key('put.confirm')));
      await tester.pumpAndSettle();
      await session.queue.setAside(session.queue.steps.single);
      await tester.pumpAndSettle();
      await scan(tester, hub, '8580000000001');
      await scan(tester, hub, 'a-01-02');
      expect(qtyShown(tester), '10');
      if (typed != null) await typeOnKeypad(tester, typed);
      await session.queue.again(session.queue.refused);
      await tester.pumpAndSettle();
      expect(qtyShown(tester), typed ?? '6');                   // what the person typed stays
      await tester.tap(find.byKey(const Key('put.confirm')));
      await tester.pumpAndSettle();
      if (typed == '8') {
        expect(message(tester), 'Na mieste nie je dosť voľného tovaru');
        expect(session.queue.waiting, 1);
      } else {
        expect(session.queue.steps.map((q) => q.step.args['qty']), ['4', typed ?? '6']);
      }
      server.commandsDown = false;
      await waitForQueue(tester);
      expect(session.queue.refused, isEmpty);
      await tester.pumpWidget(const SizedBox());
    }
  });

  testWidgets('all of the goods sent again while they are taken: the form closes', (tester) async {
    final (server, hub, session) = await openQueued(tester);
    server.commandsDown = true;
    await scan(tester, hub, '8580000000001');
    await scan(tester, hub, 'a-01-02');
    await tester.tap(find.byKey(const Key('put.confirm')));     // all 10
    await tester.pumpAndSettle();
    await session.queue.setAside(session.queue.steps.single);
    await tester.pumpAndSettle();
    await scan(tester, hub, '8580000000001');
    expect(find.byKey(const Key('put.sku')), findsOneWidget);
    await session.queue.again(session.queue.refused);
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('put.sku')), findsNothing);
    expect(find.byKey(const Key('put.row.201'), skipOffstage: false), findsNothing);
    server.commandsDown = false;
    await waitForQueue(tester);
    expect(server.sent('putaway').map((s) => s['qty']), ['10']);
  });

  testWidgets('without network all of the goods sent again while they are taken: the form closes from the copy',
      (tester) async {
    final (server, hub, session) = await openQueued(tester);
    server.down = true;
    await scan(tester, hub, '8580000000001');
    await scan(tester, hub, 'a-01-02');
    await tester.tap(find.byKey(const Key('put.confirm')));     // all 10
    await tester.pumpAndSettle();
    await session.queue.setAside(session.queue.steps.single);
    await tester.pumpAndSettle();
    await scan(tester, hub, '8580000000001');
    expect(find.byKey(const Key('put.sku')), findsOneWidget);
    await session.queue.again(session.queue.refused);
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('put.sku')), findsNothing);
    expect(find.byKey(const Key('put.row.201'), skipOffstage: false), findsNothing);
    expect(find.byKey(const Key('work.error')), findsNothing);
    session.queue.close();
  });

  testWidgets('goods taken at a place whose list does not read back after "Send again": nothing is moved before it is read',
      (tester) async {
    final (server, hub, session) = await openQueued(tester);
    server
      ..putawayCodes = ['8580000000001', 'A-01-02', 'B-05-01']
      ..commandsDown = true;
    await scan(tester, hub, 'B-05-01');                         // 3 lie there, 1 of them reserved
    await scan(tester, hub, '8580000000001');
    await scan(tester, hub, 'a-01-02');
    await typeOnKeypad(tester, '1');
    await tester.tap(find.byKey(const Key('put.confirm')));
    await tester.pumpAndSettle();
    await session.queue.setAside(session.queue.steps.single);
    await tester.pumpAndSettle();
    await scan(tester, hub, '8580000000001');
    await scan(tester, hub, 'a-01-02');
    expect(qtyShown(tester), '2');
    server.down = true;
    await session.queue.again(session.queue.refused);
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('put.confirm')));     // what is left is not known: read first
    await tester.pumpAndSettle();
    expect(session.queue.waiting, 1);
    expect(find.byKey(const Key('work.retry')), findsOneWidget);
    server.down = false;
    await tester.tap(find.byKey(const Key('put.confirm')));     // 2 confirmed, 1 is left: said, not queued
    await tester.pumpAndSettle();
    expect(message(tester), 'Na mieste nie je dosť voľného tovaru');
    expect(session.queue.waiting, 1);
    await typeOnKeypad(tester, '1');
    await tester.tap(find.byKey(const Key('put.confirm')));
    await tester.pumpAndSettle();
    expect(session.queue.steps.map((q) => q.step.args['qty']), ['1', '1']);
    session.queue.close();
  });

  testWidgets('a move set aside while the same goods are taken: the form takes the goods given back', (tester) async {
    final (server, hub, session) = await openQueued(tester);
    server.commandsDown = true;
    await scan(tester, hub, '8580000000001');
    await scan(tester, hub, 'a-01-02');
    await typeOnKeypad(tester, '4');
    await tester.tap(find.byKey(const Key('put.confirm')));
    await tester.pumpAndSettle();
    await scan(tester, hub, '8580000000001');
    await scan(tester, hub, 'a-01-02');
    expect(qtyShown(tester), '6');
    await session.queue.setAside(session.queue.steps.single);
    await tester.pumpAndSettle();
    expect(qtyShown(tester), '10');
    await tester.tap(find.byKey(const Key('put.confirm')));
    await tester.pumpAndSettle();
    expect(session.queue.steps.where((q) => q.refused == null).map((q) => q.step.args['qty']), ['10']);
    session.queue.close();
  });

  testWidgets('putaway monkey: goods taken from the copy of the ramp follow the server once it answers again',
      (tester) async {
    for (final (takes, typed) in [(7, null), (7, '2'), (10, null)]) {
      final (server, hub, session) = await openQueued(tester);
      await tester.binding.handlePopRoute();
      await tester.pumpAndSettle();
      server.down = true;
      await tester.tap(find.byKey(const Key('menu.putaway')));  // the ramp from its copy on the device
      await tester.pumpAndSettle();
      await scan(tester, hub, '8580000000001');
      await scan(tester, hub, 'a-01-02');
      expect(qtyShown(tester), '10');
      if (typed != null) await typeOnKeypad(tester, typed);
      server
        ..colleagueTakes(201, takes, 'NEZARADENE')
        ..down = false;
      await tester.pump(const Duration(seconds: 6));            // the device asks the server again by itself
      await tester.pumpAndSettle();
      if (takes == 10) {
        expect(find.byKey(const Key('put.sku')), findsNothing);
        expect(message(tester), 'Na mieste nie je dosť voľného tovaru');
      } else {
        expect(qtyShown(tester), typed ?? '3');
        await tester.tap(find.byKey(const Key('put.confirm')));
        await tester.pumpAndSettle();
        await waitForQueue(tester);
        expect(server.sent('putaway').map((s) => s['qty']), [typed ?? '3']);
        expect(session.queue.refused, isEmpty);
      }
      session.queue.close();
      await tester.pumpWidget(const SizedBox());
    }
  });

  testWidgets('putaway monkey: "it is full" of goods a colleague took meanwhile shows what is left, or the form goes',
      (tester) async {
    for (final (takes, lost) in [(7, false), (10, false), (10, true)]) {
      final (server, hub, session) = await openQueued(tester, full: true);
      await scan(tester, hub, '8580000000001');
      server.colleagueTakes(201, takes, 'NEZARADENE');
      if (lost) server.down = true;                             // the answer comes only after "Retry" (seed 701525)
      await tester.tap(find.byKey(const Key('put.full')));
      await tester.pumpAndSettle();
      if (lost) {
        server.down = false;
        await tester.tap(find.byKey(const Key('work.retry')));
        await tester.pumpAndSettle();
      }
      expect(server.sent('mark_full'), hasLength(1));
      if (takes == 10) {
        expect(find.byKey(const Key('put.sku')), findsNothing);
        expect(find.byKey(const Key('put.row.201')), findsNothing);
        expect(message(tester), 'Na mieste nie je dosť voľného tovaru');
      } else {
        expect(message(tester), 'A-01-02 je plné — ďalší návrh');
        await scan(tester, hub, 'B-05-01');
        expect(qtyShown(tester), '3');
      }
      session.queue.close();
      await tester.pumpWidget(const SizedBox());
    }
  });

  testWidgets('a move set aside whose list does not read back keeps "Retry": its goods are missing there', (tester) async {
    final (server, hub, session) = await openQueued(tester);
    server.commandsDown = true;
    await scan(tester, hub, '8580000000001');
    await scan(tester, hub, 'a-01-02');
    await tester.tap(find.byKey(const Key('put.confirm')));     // all 10
    await tester.pumpAndSettle();
    expect(find.text('10 ks'), findsNothing);
    await session.kept.dropAll();                               // no copy on the device, as after "it is full"
    server.loseNextGet = '/v1/work/putaway';
    await session.queue.setAside(session.queue.steps.single);
    await tester.pumpAndSettle();
    expect(find.text('10 ks'), findsNothing);
    await tester.tap(find.byKey(const Key('work.retry')));
    await tester.pumpAndSettle();
    expect(find.text('10 ks'), findsOneWidget);
    session.queue.close();
  });

  testWidgets('putaway monkey: a kept move the server refuses reads the lists again and says so', (tester) async {
    final (server, hub, session) = await openQueued(tester);
    server.down = true;
    await scan(tester, hub, '8580000000001');
    await scan(tester, hub, 'a-01-02');
    await typeOnKeypad(tester, '4');
    await tester.tap(find.byKey(const Key('put.confirm')));
    await tester.pumpAndSettle();
    expect(session.queue.waiting, 1);
    expect(find.text('6 ks'), findsOneWidget);
    server.stock.firstWhere((s) => s['stock_id'] == 201)['qty'] = '2.000'; // another worker took 8 meanwhile
    server.down = false;
    await waitForQueue(tester);
    expect(session.queue.refused, hasLength(1));
    expect(find.text('2 ks'), findsOneWidget);                  // the server's ramp, the refused move not taken off
    expect(message(tester), startsWith('Neprešlo'));
  });

  // gate 24.12.2026, putaway monkey seed 33046: the ramp opened from its copy while the queue was writing the next move
  testWidgets('putaway monkey: a move written while the lists come from the device is not offered again',
      (tester) async {
    final (server, hub, session) = await openQueued(tester);
    server.stock.add(FakeServer.stockRow(206, 41, 'RAMPA', 'RAMPA', '6.000'));
    await tester.binding.handlePopRoute();
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('menu.putaway')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('put.row.206'), skipOffstage: false), findsOneWidget);
    server.down = true;
    for (final id in [201, 206]) {
      await tester.ensureVisible(find.byKey(Key('put.row.$id'), skipOffstage: false));
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(Key('put.row.$id')));
      await tester.pumpAndSettle();
      await scan(tester, hub, 'a-01-02');
      await tester.tap(find.byKey(const Key('put.confirm')));
      await tester.pumpAndSettle();
    }
    expect(session.queue.waiting, 2);
    server.stock.firstWhere((s) => s['stock_id'] == 201)['qty'] = '2.000'; // a colleague took 8: the first is refused
    server
      ..down = false
      ..loseNextGet = '/v1/work/putaway';                       // the lists read after the refusal are lost
    for (var i = 0; i < 400 && session.queue.waiting > 0; i++) {
      await tester.pump(const Duration(milliseconds: 100));
    }
    await tester.pump(const Duration(milliseconds: 100));       // before the lists are asked again in the background
    expect(session.queue.refused, hasLength(1));
    expect(server.loseNextGet, isNull);
    expect(find.byKey(const Key('put.row.201'), skipOffstage: false), findsOneWidget);
    expect(find.byKey(const Key('put.row.206'), skipOffstage: false), findsNothing);
    await tester.pump(const Duration(seconds: 6));
    await tester.pumpAndSettle();
    expect(find.text('2 ks'), findsOneWidget);                  // the server's ramp again
    expect(find.byKey(const Key('put.row.206'), skipOffstage: false), findsNothing);
  });

  // precheck 25.12.2026, putaway monkey seed 748774: the ramp did not load, a tag was moved without it into the queue
  testWidgets('putaway monkey: a move kept in the queue before the ramp has loaded reads the ramp, never an empty one',
      (tester) async {
    for (final readsBack in [true, false]) {
      final (server, hub, session) = await openQueued(tester);
      server.moveToPlaces = true;
      await tester.binding.handlePopRoute();
      await tester.pumpAndSettle();
      await session.kept.drop('list:putaway');                  // no copy on the device (a step without an answer drops it)
      server.loseNextGet = '/v1/work/putaway';
      await tester.tap(find.byKey(const Key('menu.putaway')));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('work.retry')), findsOneWidget);
      expect(find.byType(EmptyState), findsNothing);
      await scan(tester, hub, 'TG0000000034');
      await scan(tester, hub, 'a-01-02');
      server.commandsDown = true;
      if (!readsBack) server.unreachable.addAll(['/v1/work/putaway', '/v1/work/putaway-carts']);
      await tester.tap(find.byKey(const Key('put.confirm')));
      await tester.pumpAndSettle();
      expect(session.queue.waiting, 1);
      expect(find.byType(EmptyState), findsNothing, reason: 'the ramp is not empty, it is not read');
      if (!readsBack) {
        expect(find.byKey(const Key('work.retry')), findsOneWidget);
        server.unreachable.clear();
        await tester.tap(find.byKey(const Key('work.retry')));
        await tester.pumpAndSettle();
      } else {
        expect(message(tester), startsWith('Presunut'));
      }
      expect(find.byKey(const Key('put.row.201'), skipOffstage: false), findsOneWidget);
      expect(find.byKey(const Key('put.row.202'), skipOffstage: false), findsNothing); // the tag moved, not offered again
      server.commandsDown = false;
      await waitForQueue(tester);
      expect(session.queue.waiting, 0);
      expect(server.sent('putaway').map((s) => s['step_id']).toSet(), hasLength(1));
      await tester.pumpWidget(const SizedBox());
    }
  });
}
