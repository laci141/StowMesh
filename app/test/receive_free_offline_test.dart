import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/session.dart';

import 'count_offline_test.dart' show waitForQueue;
import 'fake_server.dart';
import 'loans_test.dart' show scan, tap, message;
import 'review_helpers.dart' show typeOnKeypad;

/// B2 offline (design 20, 4.1): a receipt without a document and a known item received without a receipt are
/// foretold — without network they go into the queue of the device and the work goes on; a piece-tracked item (new
/// tags to print) and new goods with photos need the server.
Future<(FakeServer, ScanHub, Session)> _open(WidgetTester tester, List<String> commands, String tile) async {
  final server = FakeServer()
    ..userCommands = commands
    ..offline = {'max_steps': 2000, 'max_hours': 8}
    ..warehouseIds = [1]
    ..syncCodes = ['B-05-01', 'A-01-02', '8580000000001', '8580000000099', 'TG0000000026'];
  final session = newSession(server);
  final hub = ScanHub()..startKeyboard();
  addTearDown(hub.dispose);
  await session.start();
  await session.connect('http://10.0.0.5:8080', deviceToken);
  await session.login('jano', '1234');
  await tester.pumpWidget(StowmeshApp(session: session, scanner: hub));
  await tester.pumpAndSettle();
  await tap(tester, tile);
  return (server, hub, session);
}

void main() {
  testWidgets('a free receipt of known goods without network goes into the queue, the next one starts; back online it '
      'is written once', (tester) async {
    final (server, hub, session) = await _open(tester, ['receive_free'], 'menu.receive_free');
    server.down = true;
    await scan(tester, hub, 'B-05-01');
    await scan(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '5');
    await scan(tester, hub, 'TG0000000026');                               // a printed tag the warehouse knows
    await tap(tester, 'rcf.add');
    await tester.enterText(find.byKey(const Key('rcf.supplier')), 'Würth');
    await tap(tester, 'rcf.send');
    await tap(tester, 'ask.yes');
    expect(session.queue.waiting, 1);
    expect(server.sent('receive_free'), isEmpty);
    expect(message(tester), 'Uložené bez siete — 1 riadok, doklad príde so sieťou');
    expect(find.byKey(const Key('rcf.line.0')), findsNothing);             // ready for the next receipt
    expect(find.byKey(const Key('work.retry')), findsNothing);

    server.down = false;
    await waitForQueue(tester);
    expect(session.queue.length, 0);
    final sent = server.sent('receive_free').single;
    expect(sent['supplier'], 'Würth');
    expect(sent['receipt_lines'], [
      {'item_id': 40, 'qty': '5', 'location_id': 102, 'tag_code': 'TG0000000026'},
    ]);
  });

  testWidgets('a piece-tracked item needs the server (its new tags are printed): without network it waits for Retry',
      (tester) async {
    final (server, hub, session) = await _open(tester, ['receive_free'], 'menu.receive_free');
    server.down = true;
    await scan(tester, hub, 'B-05-01');
    await scan(tester, hub, '8580000000099');                              // filters, received piece by piece
    await typeOnKeypad(tester, '2');
    await tap(tester, 'rcf.add');
    await tap(tester, 'rcf.send');
    await tap(tester, 'ask.yes');
    expect(session.queue.length, 0);
    expect(find.byKey(const Key('work.retry')), findsOneWidget);
    server.down = false;
    await tap(tester, 'work.retry');
    expect(server.sent('receive_free'), hasLength(1));
    expect(find.byKey(const Key('rcf.tags')), findsOneWidget);             // the new tags to print
  });

  testWidgets('a known item without a receipt goes into the queue without network; back online it is written once',
      (tester) async {
    final (server, hub, session) = await _open(tester, ['capture_new_goods', 'receive_unexpected'], 'menu.new_goods');
    server.down = true;
    await scan(tester, hub, '8580000000001');
    await tap(tester, 'ask.yes');
    await scan(tester, hub, 'B-05-01');
    await typeOnKeypad(tester, '3');
    await tap(tester, 'ng.save');
    expect(session.queue.waiting, 1);
    expect(server.sent('receive_unexpected'), isEmpty);
    expect(message(tester), '3 × BRZ-100 uložené bez siete na B-05-01 — zapíše sa so sieťou');
    expect(find.byKey(const Key('ng.item')), findsNothing);               // ready for the next goods

    server.down = false;
    await waitForQueue(tester);
    expect(session.queue.length, 0, reason: '${session.queue.steps.map((q) => q.refused)}');
    expect(server.commands.map((c) => c['command']), contains('receive_unexpected'), reason: '${server.commands}');
    final sent = server.sent('receive_unexpected').single;
    expect((sent['item_id'], sent['qty'], sent['location_id']), (40, '3', 102));
  });
}
