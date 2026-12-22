import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/screens/receive.dart';
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/widgets/stow_ui.dart' show CountOf;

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
}
