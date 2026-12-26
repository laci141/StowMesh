import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/screens/receive.dart';
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/widgets/stow_ui.dart' show CountOf, WorkScaffold;
import 'package:stowmesh_scanner/widgets/work_steps.dart' show WorkSteps;

import 'count_offline_test.dart' show waitForQueue;
import 'fake_server.dart';
import 'receive_test.dart' show message, scan, tap;
import 'review_helpers.dart' show typeOnKeypad;

/// B2 offline (design 20, chapter 4) on receiving: a server with the queue (GET /v1/auth/me → offline).
Future<(FakeServer, ScanHub, Session)> openReceiving(WidgetTester tester) async {
  forgetReceivingPlace();
  final server = FakeServer()
    ..userCommands = ['receive', 'correct_receipt', 'close_receipt']
    ..offline = {'max_steps': 2000, 'max_hours': 8}
    ..inboundCodes = ['8580000000001', '8580000000099', 'RAMPA'];
  final session = newSession(server);
  final scanner = ScanHub();
  scanner.startKeyboard();
  addTearDown(scanner.dispose);
  await session.start();
  await session.connect('http://10.0.0.5:8080', deviceToken);
  await session.login('jano', '1234');
  await tester.pumpWidget(StowmeshApp(session: session, scanner: scanner));
  await tester.pumpAndSettle();
  await tap(tester, 'menu.receive');
  return (server, scanner, session);
}

void main() {
  testWidgets('without network received lines go into the queue with their new total; the receipt closes only after '
      'they are written, once and in order', (tester) async {
    final (server, hub, session) = await openReceiving(tester);
    await tap(tester, 'recv.order.7');
    await scan(tester, hub, 'rampa');
    server.down = true;

    await scan(tester, hub, '8580000000001');           // read from the codes of the receipt, no call
    await typeOnKeypad(tester, '4');
    await tap(tester, 'recv.confirm');
    expect(message(tester), contains('spolu 4 z 10'));
    expect(find.byKey(const Key('recv.undo')), findsNothing); // no stock row before the server has it
    await scan(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '3');
    await tap(tester, 'recv.confirm');
    expect(message(tester), contains('spolu 7 z 10'));
    expect(session.queue.waiting, 2);
    expect(server.sent('receive'), isEmpty);

    await tap(tester, 'recv.close');                    // closing never goes offline: the lines go first
    expect(message(tester), contains('(2)'));
    expect(server.sent('close_receipt'), isEmpty);

    server.down = false;
    await waitForQueue(tester);
    expect(session.queue.length, 0);
    final sent = server.sent('receive').toList();
    expect([for (final s in sent) (s['inbound_line_id'], s['qty'], s['location_id'])], [(61, '4', 103), (61, '3', 103)]);
    expect({for (final s in sent) s['step_id']}.length, 2);

    await tap(tester, 'recv.close');
    expect(server.sent('close_receipt'), isNotEmpty);
  });

  testWidgets('a line set aside is off the total, sent again it is in it (review v21 A7, A9)', (tester) async {
    final (server, hub, session) = await openReceiving(tester);
    String shown() => tester.widget<CountOf>(
        find.descendant(of: find.byKey(const Key('recv.line.61')), matching: find.byType(CountOf))).value;
    await tap(tester, 'recv.order.7');
    await scan(tester, hub, 'rampa');
    server.commandsDown = true;
    await scan(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '4');
    await tap(tester, 'recv.confirm');
    expect(shown(), '4');
    await session.queue.setAside(session.queue.steps.single);
    await tester.pumpAndSettle();
    expect(shown(), '0');
    await session.queue.again(session.queue.refused);
    await tester.pumpAndSettle();
    expect(shown(), '4');
    expect(find.byKey(const Key('work.error')), findsNothing);
    server.commandsDown = false;
    await waitForQueue(tester);
    expect(server.sent('receive').map((s) => s['qty']), ['4']);
  });

  // review run 361: the receipt was read again after the late write, its copy holds the step already
  for (final offline in [false, true]) {
    testWidgets('a line set aside, written late and sent again${offline ? ' without network' : ''} is once in the copy of '
        'the receipt', (tester) async {
      final (server, hub, session) = await openReceiving(tester);
      String shown() => tester.widget<CountOf>(
          find.descendant(of: find.byKey(const Key('recv.line.61')), matching: find.byType(CountOf))).value;
      await tap(tester, 'recv.order.7');
      await scan(tester, hub, 'rampa');
      await scan(tester, hub, '8580000000001');
      await typeOnKeypad(tester, '4');
      server
        ..nextCommandLate = true
        ..lateHeld = true
        ..commandsDown = true;
      await tap(tester, 'recv.confirm');
      await session.queue.setAside(session.queue.steps.single);
      await tester.pumpAndSettle();
      await server.lateArrives();
      expect(server.sent('receive'), hasLength(1));
      await tap(tester, 'recv.refresh');
      expect(shown(), '4');
      await tester.binding.handlePopRoute();
      await tester.pumpAndSettle();
      if (offline) server.down = true;
      server.commandsDown = false;
      await session.queue.again(session.queue.refused);
      await session.flushQueue();
      await tester.pumpAndSettle();
      expect(session.queue.length, offline ? 1 : 0);
      server.down = true;
      await tap(tester, 'recv.order.7');
      expect(message(tester), contains('v zariadení'));
      expect(shown(), '4');                               // not 8: the 4 of the copy and the same 4 sent again
      server.down = false;
      await waitForQueue(tester);
      expect(session.queue.length, 0);
      expect(num.parse('${server.inboundLines.firstWhere((l) => l['line_id'] == 61)['qty_received']}'), 4);
    });
  }

  // 26.12.2026, as putaway monkey seed 777884: a server without the queue of the device
  testWidgets('a line left without an answer and sent again from "Not through" is in the total', (tester) async {
    forgetReceivingPlace();
    final server = FakeServer()..userCommands = ['receive', 'correct_receipt', 'close_receipt'];
    final session = newSession(server), hub = ScanHub()..startKeyboard();
    addTearDown(hub.dispose);
    await session.start();
    await session.connect('http://10.0.0.5:8080', deviceToken);
    await session.login('jano', '1234');
    await tester.pumpWidget(StowmeshApp(session: session, scanner: hub));
    await tester.pumpAndSettle();
    String shown() => tester.widget<CountOf>(
        find.descendant(of: find.byKey(const Key('recv.line.61')), matching: find.byType(CountOf))).value;
    await tap(tester, 'menu.receive');
    await tap(tester, 'recv.order.7');
    await scan(tester, hub, 'rampa');
    await scan(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '4');
    server.loseNextRequest = true;
    await tap(tester, 'recv.confirm');
    expect(find.byKey(const Key('work.retry')), findsOneWidget);
    while (find.byKey(const Key('menu.receive')).evaluate().isEmpty) {
      await tester.binding.handlePopRoute();
      await tester.pumpAndSettle();
    }
    expect(await session.setUnsentAside(), isTrue);     // its notice closed
    await tester.pumpAndSettle();
    await tap(tester, 'menu.receive');
    await tap(tester, 'recv.order.7');
    expect(shown(), '0');
    await tap(tester, 'queue.badge');
    await tap(tester, 'queue.again');
    await tester.binding.handlePopRoute();
    await tester.pumpAndSettle();
    expect(session.queue.length, 0);
    expect(server.sent('receive').map((s) => s['qty']), ['4']);
    expect(shown(), '4');                               // not to be received a second time
  });

  // review run 254: the totals of the receipt come from the server; what waits in the queue of the device must be in
  // them after a reopen and a restart, or the same goods are received twice
  testWidgets('a receipt opened again (and after a restart) counts the lines still in the queue; back online they are '
      'written once, not twice', (tester) async {
    final (server, hub, session) = await openReceiving(tester);
    String shown() => tester.widget<CountOf>(
        find.descendant(of: find.byKey(const Key('recv.line.61')), matching: find.byType(CountOf))).value;
    await tap(tester, 'recv.order.7');
    await scan(tester, hub, 'rampa');
    server.commandsDown = true;                           // the receipt loads, the commands get no answer
    for (final q in ['4', '3']) {
      await scan(tester, hub, '8580000000001');
      await typeOnKeypad(tester, q);
      await tap(tester, 'recv.confirm');
    }
    expect(session.queue.waiting, 2);
    expect(shown(), '7');

    await tester.tap(find.byType(BackButton));            // leave, the server still has 0 of 10
    await tester.pumpAndSettle();
    await tap(tester, 'recv.order.7');
    expect(shown(), '7');                                 // not 0: the goods are not offered again

    // the app restarts with the steps waiting (the same store of the device)
    session.queue.close();                                // the old process is gone, with its timer
    final again = newSession(server, session.store as MemoryStore);
    final hub2 = ScanHub()..startKeyboard();
    addTearDown(hub2.dispose);
    await tester.pumpWidget(const SizedBox());
    await again.start();
    if (again.user == null) await again.login('jano', '1234');
    await tester.pumpWidget(StowmeshApp(session: again, scanner: hub2));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('queue.state.offline')), findsOneWidget); // the header fits the Zebra with it
    expect(again.queue.waiting, 2);
    await tap(tester, 'menu.receive');
    await tap(tester, 'recv.order.7');
    expect(shown(), '7');

    server.commandsDown = false;                          // back online: opening the receipt sends them first
    await tester.tap(find.byType(BackButton));
    await tester.pumpAndSettle();
    await tap(tester, 'recv.order.7');
    expect(again.queue.length, 0);
    expect(server.sent('receive').map((s) => s['qty']), ['4', '3']);
    expect(shown(), '7');                                 // the server's 7, nothing added twice
  });

  // review run 260: the Zebra restarts (or Android kills the app) while the Wi-Fi is down — the person stays logged
  // in from what the device kept, the queue opens, and the scans go on into it
  testWidgets('a restart with no network at all keeps the person logged in and the queue open; the scans go on and '
      'are written once when the network is back', (tester) async {
    final (server, hub, session) = await openReceiving(tester);
    await tap(tester, 'recv.order.7');
    await scan(tester, hub, 'rampa');
    server.commandsDown = true;
    for (final q in ['4', '3']) {
      await scan(tester, hub, '8580000000001');
      await typeOnKeypad(tester, q);
      await tap(tester, 'recv.confirm');
    }
    expect(session.queue.waiting, 2);

    session.queue.close();
    server.down = true;                                   // nothing answers, not even GET /v1/auth/me
    final again = newSession(server, session.store as MemoryStore);
    final hub2 = ScanHub()..startKeyboard();
    addTearDown(hub2.dispose);
    await tester.pumpWidget(const SizedBox());
    await again.start();
    expect(again.stage, Stage.loggedIn);
    expect(again.user?.login, 'jano');
    expect(again.queue.isOpen, isTrue);
    expect(again.queue.waiting, 2);
    expect(again.can('receive'), isTrue);
    await tester.pumpWidget(StowmeshApp(session: again, scanner: hub2));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('queue.state.offline')), findsOneWidget);
    expect(find.byKey(const Key('menu.receive')), findsOneWidget);

    server.down = false;                                  // the Wi-Fi flickers: the reads load, the commands do not
    server.commandsDown = true;
    await tap(tester, 'menu.receive');
    await tap(tester, 'recv.order.7');
    await scan(tester, hub2, 'rampa');
    await scan(tester, hub2, '8580000000001');
    await typeOnKeypad(tester, '2');
    await tap(tester, 'recv.confirm');
    expect(again.queue.waiting, 3);

    server.commandsDown = false;
    await waitForQueue(tester);
    expect(again.queue.length, 0);
    expect(server.sent('receive').map((s) => s['qty']), ['4', '3', '2']);
    expect({for (final s in server.sent('receive')) s['step_id']}.length, 3);
  });

  // review run 263: the outage goes on after the restart — the list and the receipt open from the copies kept on the
  // device (with what still waits in the queue) and the scans go on into the queue, with no request answered
  testWidgets('a restart while the outage goes on opens the receipt from the device and the scans go on into the queue',
      (tester) async {
    final (server, hub, session) = await openReceiving(tester);
    String shown() => tester.widget<CountOf>(
        find.descendant(of: find.byKey(const Key('recv.line.61')), matching: find.byType(CountOf))).value;
    await tap(tester, 'recv.order.7');
    await scan(tester, hub, 'rampa');
    server.commandsDown = true;
    for (final q in ['4', '3']) {
      await scan(tester, hub, '8580000000001');
      await typeOnKeypad(tester, q);
      await tap(tester, 'recv.confirm');
    }
    expect(session.queue.waiting, 2);

    session.queue.close();
    server.down = true;                                   // nothing answers from here on
    final again = newSession(server, session.store as MemoryStore);
    final hub2 = ScanHub()..startKeyboard();
    addTearDown(hub2.dispose);
    await tester.pumpWidget(const SizedBox());
    forgetReceivingPlace();                               // a new process: the ramp chosen before is gone
    await again.start();
    expect(again.stage, Stage.loggedIn);
    await tester.pumpWidget(StowmeshApp(session: again, scanner: hub2));
    await tester.pumpAndSettle();
    await tap(tester, 'menu.receive');
    expect(find.byKey(const Key('recv.order.7')), findsOneWidget);
    await tap(tester, 'recv.order.7');
    expect(shown(), '7');                                 // the kept 0 of 10 and the 4 + 3 waiting
    expect(message(tester), contains('v zariadení'));
    await scan(tester, hub2, 'RAMPA');                    // the label of the ramp, read from the kept codes
    await scan(tester, hub2, '8580000000001');
    await typeOnKeypad(tester, '2');
    await tap(tester, 'recv.confirm');
    expect(message(tester), contains('spolu 9 z 10'));
    expect(again.queue.waiting, 3);
    expect(server.sent('receive'), isEmpty);

    server.down = false;
    server.commandsDown = false;
    await waitForQueue(tester);
    expect(again.queue.length, 0);
    expect(server.sent('receive').map((s) => s['qty']), ['4', '3', '2']);
    expect({for (final s in server.sent('receive')) s['step_id']}.length, 3);
    final state = find.byType(WorkScaffold).last.evaluate().single.findAncestorStateOfType<State>()! as WorkSteps;
    expect(state.fromKept, isNull);                       // the server answered again: its receipt, not the copy
    expect(shown(), '9');
  });

  // review run 263: steps written online after the copy was kept are in it after a restart, not received again
  testWidgets('a receipt kept on the device counts the steps written after it was kept, once', (tester) async {
    final (server, hub, session) = await openReceiving(tester);
    String shown() => tester.widget<CountOf>(
        find.descendant(of: find.byKey(const Key('recv.line.61')), matching: find.byType(CountOf))).value;
    await tap(tester, 'recv.order.7');
    await scan(tester, hub, 'rampa');
    await scan(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '4');
    await tap(tester, 'recv.confirm');                    // online: written, the receipt is not loaded again
    expect(server.sent('receive').map((s) => s['qty']), ['4']);
    server.commandsDown = true;
    await scan(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '3');
    await tap(tester, 'recv.confirm');                    // kept in the queue
    server.commandsDown = false;
    await waitForQueue(tester);                           // written from the queue
    expect(session.queue.length, 0);

    session.queue.close();
    server.down = true;
    final again = newSession(server, session.store as MemoryStore);
    await tester.pumpWidget(const SizedBox());
    await again.start();
    final hub2 = ScanHub();
    addTearDown(hub2.dispose);
    await tester.pumpWidget(StowmeshApp(session: again, scanner: hub2));
    await tester.pumpAndSettle();
    await tap(tester, 'menu.receive');
    await tap(tester, 'recv.order.7');
    expect(shown(), '7');                                 // kept 0 + written 4 + written 3, not 0 and not 14
  });

  // receive simulator with Wi-Fi outages, seed 29: the server wrote a step of the queue (it said so) whose answer was
  // lost, then the receipt did not load and opened from its copy — kept before that step, so the step is not in it
  testWidgets('a receipt opened from its copy counts a waiting step the server wrote after the copy was kept',
      (tester) async {
    final (server, hub, session) = await openReceiving(tester);
    String shown() => tester.widget<CountOf>(
        find.descendant(of: find.byKey(const Key('recv.line.61')), matching: find.byType(CountOf))).value;
    await tap(tester, 'recv.order.7');                    // the copy: 0 of 10
    await scan(tester, hub, 'rampa');
    server.answersLost = true;                            // written, every answer lost: the step stays in the queue
    await scan(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '4');
    await tap(tester, 'recv.confirm');
    expect(session.queue.waiting, 1);
    await tester.binding.handlePopRoute();
    await tester.pumpAndSettle();
    server.loseNextGet = '/v1/inbound-orders/7';          // the server says the step is written, the receipt is lost
    await tap(tester, 'recv.order.7');
    expect(message(tester), contains('v zariadení'));
    expect(shown(), '4');                                 // not the 0 of the copy
    server.answersLost = false;
    await waitForQueue(tester);
    expect(session.queue.length, 0);
    expect({for (final s in server.sent('receive')) s['step_id']}.length, 1); // sent again, written once
    expect(shown(), '4');
  });

  // receive simulator with Wi-Fi outages, seed 11: a kept step the server refuses later (the tag holds another item)
  // was still on the screen as received
  testWidgets('a kept receipt the server refuses comes off the line at once, says so, and waits in Not through',
      (tester) async {
    final (server, hub, session) = await openReceiving(tester);
    String shown(int line) => tester.widget<CountOf>(
        find.descendant(of: find.byKey(Key('recv.line.$line')), matching: find.byType(CountOf))).value;
    await tap(tester, 'recv.order.7');
    await scan(tester, hub, 'rampa');
    server.commandsDown = true;
    await scan(tester, hub, '8580000000099');
    await scan(tester, hub, 'TG0000000026');              // the tag of the brake pads, not of the filter
    await typeOnKeypad(tester, '3');
    await tap(tester, 'recv.confirm');
    expect(shown(62), '3');                               // foretold
    expect(session.queue.waiting, 1);

    server.commandsDown = false;
    await waitForQueue(tester);
    expect(session.queue.refused, hasLength(1));
    expect(shown(62), '0');                               // the server has none
    expect(find.byKey(const Key('work.error')), findsOneWidget);
    expect(message(tester), contains('Neprešlo'));

    await tap(tester, 'queue.badge');
    await tap(tester, 'queue.discard');
    await tap(tester, 'queue.discard.yes');
    expect(session.queue.length, 0);
  });

  // the same as count seed 589736: the load after the refusal is lost too — the refused receipt is not kept on the line
  testWidgets('a kept receipt the server refuses comes off the line also when the load after the refusal is lost',
      (tester) async {
    final (server, hub, session) = await openReceiving(tester);
    String shown(int line) => tester.widget<CountOf>(
        find.descendant(of: find.byKey(Key('recv.line.$line')), matching: find.byType(CountOf))).value;
    await tap(tester, 'recv.order.7');
    await scan(tester, hub, 'rampa');
    server.commandsDown = true;
    await scan(tester, hub, '8580000000099');
    await scan(tester, hub, 'TG0000000026');
    await typeOnKeypad(tester, '3');
    await tap(tester, 'recv.confirm');
    expect(shown(62), '3');

    server.loseNextGet = '/v1/inbound-orders/7';
    server.commandsDown = false;
    await waitForQueue(tester);
    expect(session.queue.refused, hasLength(1));
    expect(server.loseNextGet, isNull);                   // the load after the refusal was lost
    expect(shown(62), '0');
    expect(message(tester), contains('Neprešlo'));
  });

  // review run 343: "take back" drops the copy of the receipt kept on the device, so the lost load after a refusal had
  // nothing to fall back to and the refused goods stayed on the line as received
  testWidgets('after a take back a refused receipt whose load is lost too keeps Retry, which takes it off the line',
      (tester) async {
    final (server, hub, session) = await openReceiving(tester);
    String shown(int line) => tester.widget<CountOf>(
        find.descendant(of: find.byKey(Key('recv.line.$line')), matching: find.byType(CountOf))).value;
    await tap(tester, 'recv.order.7');
    await scan(tester, hub, 'rampa');
    await scan(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '1');
    await tap(tester, 'recv.confirm');
    await tap(tester, 'recv.undo');
    await tap(tester, 'ask.yes');
    expect(server.sent('correct_receipt'), hasLength(1));
    server.commandsDown = true;
    await scan(tester, hub, '8580000000099');
    await scan(tester, hub, 'TG0000000026');
    await typeOnKeypad(tester, '3');
    await tap(tester, 'recv.confirm');
    expect(shown(62), '3');

    server.loseNextGet = '/v1/inbound-orders/7';
    server.commandsDown = false;
    await waitForQueue(tester);
    expect(session.queue.refused, hasLength(1));
    expect(server.loseNextGet, isNull);
    expect(message(tester), contains('Neprešlo'));
    await tap(tester, 'work.retry');                      // what the line shows is not read from the server: Retry
    expect(shown(62), '0');
    expect(find.byKey(const Key('work.retry')), findsNothing);
  });

  // receive simulator with Wi-Fi outages, seed 179624: the item was scanned again before the server refused what waited
  testWidgets('a receipt refused while the same item is being counted is not in the total of the next one',
      (tester) async {
    final (server, hub, session) = await openReceiving(tester);
    String shown() => tester.widget<CountOf>(
        find.descendant(of: find.byKey(const Key('recv.line.61')), matching: find.byType(CountOf))).value;
    await tap(tester, 'recv.order.7');
    await scan(tester, hub, 'rampa');
    server.commandsDown = true;
    await scan(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '4');
    await tap(tester, 'recv.confirm');
    await scan(tester, hub, '8580000000001');             // the next piece of the same item is being counted
    expect(find.text('Prijaté 4 z 10 ks'), findsOneWidget);
    await session.queue.setAside(session.queue.steps.single);
    await tester.pumpAndSettle();
    expect(shown(), '0');
    expect(find.text('Prijaté 0 z 10 ks'), findsOneWidget); // the card read while counting too (review run 346)
    await typeOnKeypad(tester, '3');
    await tap(tester, 'recv.confirm');
    expect(message(tester), contains('spolu 3 z 10'));    // not the refused 4 and 3
    expect(shown(), '3');
  });

  testWidgets('a line the server writes between the question what is written and the receipt is counted once '
      '(receive monkey with outages, seed 561989)', (tester) async {
    final (server, hub, session) = await openReceiving(tester);
    String shown() => tester.widget<CountOf>(
        find.descendant(of: find.byKey(const Key('recv.line.61')), matching: find.byType(CountOf))).value;
    await tap(tester, 'recv.order.7');
    await scan(tester, hub, 'rampa');
    await scan(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '6');
    server
      ..nextCommandLate = true                            // the device stopped waiting, the request is still on its way
      ..commandsDown = true;                              // its repeat does not come through
    await tap(tester, 'recv.confirm');
    expect(session.queue.waiting, 1);
    expect(server.sent('receive'), isEmpty);
    await tap(tester, 'recv.refresh');
    expect(server.sent('receive'), hasLength(1));         // written meanwhile
    expect(shown(), '6');                                 // not 6 of the server and 6 of the queue
    server.commandsDown = false;
    await waitForQueue(tester);
    await tap(tester, 'recv.refresh');
    expect(shown(), '6');
  });

  // review run 256: a step the server has written but whose answer has not come (slow, or lost) is both in the
  // server's total and in the queue — a reload must count it once
  for (final lost in [false, true]) {
    testWidgets('a receipt reloaded while a written step ${lost ? 'lost its answer' : 'waits for a slow answer'} '
        'counts it once', (tester) async {
      final (server, hub, session) = await openReceiving(tester);
      String shown() => tester.widget<CountOf>(
          find.descendant(of: find.byKey(const Key('recv.line.61')), matching: find.byType(CountOf))).value;
      await tap(tester, 'recv.order.7');
      await scan(tester, hub, 'rampa');
      server.commandsDown = true;
      for (final q in ['4', '3']) {
        await scan(tester, hub, '8580000000001');
        await typeOnKeypad(tester, q);
        await tap(tester, 'recv.confirm');
      }
      expect(session.queue.waiting, 2);
      await tester.tap(find.byType(BackButton));
      await tester.pumpAndSettle();

      server.commandsDown = false;
      if (lost) {
        server.loseNextAnswer = true;                     // the 4 is written, its answer is lost
        await session.flushQueue();                       // the queue tries it, then pauses
        await tester.pump();
        expect(server.sent('receive').map((s) => s['qty']), ['4']);
        expect(session.queue.waiting, 2);
        server.commandsDown = true;                       // its repeat gets no answer either, the reads do
      } else {
        server.commandAnswerDelay = const Duration(seconds: 7); // longer than the 5 s wait, shorter than 15 s
      }
      final seen = <String>[];
      bool open() => find.byKey(const Key('recv.line.61')).evaluate().isNotEmpty;
      await tester.tap(find.byKey(const Key('recv.order.7')));
      for (var i = 0; i < 400 && (!open() || (!lost && session.queue.length > 0)); i++) {
        await tester.pump(const Duration(milliseconds: 100));
        if (open()) seen.add(shown());
      }
      await tester.pumpAndSettle();
      seen.add(shown());
      if (lost) {
        expect(session.queue.waiting, 1);                 // the 4 got its answer with the question (v21 A7), the 3 waits
        expect(seen.last, '7');                           // the server's 4 and the waiting 3, not 4 + 4 + 3
        server.commandsDown = false;
        await waitForQueue(tester);
        await tester.tap(find.byType(BackButton));
        await tester.pumpAndSettle();
        await tap(tester, 'recv.order.7');
        seen.add(shown());
      }
      expect(session.queue.length, 0);
      expect(server.sent('receive').map((s) => s['qty']).toSet(), {'4', '3'});
      expect({for (final s in server.sent('receive')) s['step_id']}.length, 2);
      expect(num.parse('${server.inboundLines.firstWhere((l) => l['line_id'] == 61)['qty_received']}'), 7);
      expect(seen.where((v) => num.parse(v) > 7), isEmpty, reason: 'shown: $seen');
      expect(seen.last, '7');
    });
  }
}
