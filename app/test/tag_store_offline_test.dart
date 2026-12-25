import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/session.dart';

import 'count_offline_test.dart' show waitForQueue;
import 'fake_server.dart';
import 'putaway_test.dart' show message, scan;

/// The Presun series with the queue on; [codes]: the codes of the warehouse kept on the device.
Future<(FakeServer, ScanHub, Session)> _openSeries(WidgetTester tester, {List<String>? codes}) async {
  final server = FakeServer()..offline = {'max_steps': 2000, 'max_hours': 8};
  if (codes != null) {
    server
      ..warehouseIds = [1]
      ..syncCodes = codes;
  }
  server.stock.add(FakeServer.stockRow(204, 40, '1127D1LD', 'NEZARADENE', '1.000'));
  server.stock.add(FakeServer.stockRow(205, 41, '1127D1LE', 'NEZARADENE', '2.000'));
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
  await tester.tap(find.byKey(const Key('put.batch')));
  await tester.pumpAndSettle();
  return (server, hub, session);
}

void main() {
  testWidgets('B2: a tag moved again while its first move still waits in the queue goes behind it, never before — '
      'the tag ends where it was put last (tag store monkey with outages, seed 6)', (tester) async {
    final (server, hub, session) = await _openSeries(tester);
    await scan(tester, hub, 'A-01-02');
    server.commandsDown = true;
    await scan(tester, hub, '1127D1LD');                        // kept: to A-01-02
    expect(session.queue.waiting, 1);
    for (final s in [1, 2, 4, 8]) {
      await tester.pump(Duration(seconds: s));                  // the queue tries again: its pause grows to 15 s
    }
    server.commandsDown = false;                                // the network is back, the queue waits for its pause
    await scan(tester, hub, 'B-05-01');
    await scan(tester, hub, '1127D1LD');
    expect(message(tester), '1127D1LD (BRZ-100) uložená na B-05-01');
    await waitForQueue(tester);
    expect(server.tagParents['1127D1LD'], 102);                 // B-05-01, not A-01-02
  });

  testWidgets('B2: without network the codes of the warehouse do not say where a tag lies now — a tag moved since '
      'the sync is moved, not "already here" by the old codes (tag store monkey with outages, seed 35)', (tester) async {
    final (server, hub, session) = await _openSeries(tester, codes: ['NEZARADENE', 'B-05-01', '1127D1LD']);
    await scan(tester, hub, 'B-05-01');
    await scan(tester, hub, '1127D1LD');                        // written online: on B-05-01 now
    expect(server.tagParents['1127D1LD'], 102);
    server.down = true;
    await scan(tester, hub, 'NEZARADENE');                      // from the codes
    await scan(tester, hub, '1127D1LD');                        // the codes still say NEZARADENE
    expect(session.queue.waiting, 1);
    server.down = false;
    await waitForQueue(tester);
    expect(server.tagParents['1127D1LD'], 109);                 // back on NEZARADENE
  });

  testWidgets('B2: a tag moved in a series whose answer is lost goes into the queue and the series goes on; back '
      'online it is written once', (tester) async {
    final server = FakeServer()..offline = {'max_steps': 2000, 'max_hours': 8};
    server.stock.add(FakeServer.stockRow(204, 40, '1127D1LD', 'NEZARADENE', '1.000'));
    server.stock.add(FakeServer.stockRow(205, 41, '1127D1LE', 'NEZARADENE', '2.000'));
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
    await tester.tap(find.byKey(const Key('put.batch')));
    await tester.pumpAndSettle();

    await scan(tester, hub, 'b-05-01');
    server.commandsDown = true;                                // the tag is read, its move gets no answer
    await scan(tester, hub, '1127D1LD');
    expect(session.queue.waiting, 1);
    expect(find.byKey(const Key('work.retry')), findsNothing); // no "Retry": the series goes on
    expect(message(tester), '1127D1LD (BRZ-100) uložená na B-05-01');
    expect(find.byKey(const Key('ts.tag.1127D1LD')), findsOneWidget);

    server.commandsDown = false;
    await waitForQueue(tester);
    expect(session.queue.waiting, 0);
    expect(server.sent('tag_move'), hasLength(1));
    expect(server.stock.where((s) => s['place_code'] == 'B-05-01' && s['location_code'] == '1127D1LD'), hasLength(1));
  });

  testWidgets('A7: a tag whose move ended in "Not through" is not listed as stored here and the screen says so in red; '
      'sent again it is listed again, dropped it is not (tag store monkey, seeds 561826 and 562129)', (tester) async {
    final (server, hub, session) = await _openSeries(tester);
    final row = find.byKey(const Key('ts.tag.1127D1LD'));
    await scan(tester, hub, 'B-05-01');
    server.commandsDown = true;                                 // the lists answer, the moves do not
    await scan(tester, hub, '1127D1LD');
    expect(row, findsOneWidget);
    for (var i = 0; i < 8 && session.queue.refused.isEmpty; i++) {
      await tester.pump(const Duration(seconds: 31));
      await tester.pumpAndSettle();
    }
    expect(session.queue.refused.single.isLocal, isTrue);
    expect(row, findsNothing);
    expect(find.byKey(const Key('work.error')), findsOneWidget);
    expect(message(tester), startsWith('Neprešlo: 1127D1LD'));

    await session.queue.again(session.queue.refused);
    await tester.pumpAndSettle();
    expect(row, findsOneWidget);                                // on its way again
    expect(find.byKey(const Key('work.error')), findsNothing);

    await session.queue.setAside(session.queue.steps.single);
    await tester.pumpAndSettle();
    expect(row, findsNothing);
    await session.queue.discard(session.queue.refused.single);
    await tester.pumpAndSettle();
    expect(row, findsNothing);                                  // dropped: it stays on NEZARADENE
  });

  testWidgets('A7: a tag scanned again while its move waits ("already here") leaves the list too when the move ends in '
      '"Not through", and comes back sent again (tag store monkey, seed 363513)', (tester) async {
    final (server, hub, session) = await _openSeries(tester);
    final row = find.byKey(const Key('ts.tag.1127D1LD'));
    server.commandsDown = true;
    await scan(tester, hub, 'B-05-01');
    await scan(tester, hub, '1127D1LD');
    await scan(tester, hub, '1127D1LD');                        // already here: its move still waits
    expect((session.queue.waiting, row.evaluate().length), (1, 1));
    await session.queue.setAside(session.queue.steps.single);
    await tester.pumpAndSettle();
    expect(row, findsNothing);                                  // it lies on NEZARADENE
    await session.queue.again(session.queue.refused);
    await tester.pumpAndSettle();
    expect(row, findsOneWidget);
    server.commandsDown = false;
    await waitForQueue(tester);
    expect((server.tagParents['1127D1LD'], row.evaluate().length), (102, 1)); // B-05-01
  });

  testWidgets('A7: a tag put on another place behind its move from "Not through" keeps the later place in the list',
      (tester) async {
    final (server, hub, session) = await _openSeries(tester);
    server.commandsDown = true;
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '1127D1LD');
    await session.queue.setAside(session.queue.steps.single);
    await tester.pumpAndSettle();
    await scan(tester, hub, 'B-05-01');
    await scan(tester, hub, '1127D1LD');
    expect(find.byKey(const Key('ts.tag.1127D1LD')), findsOneWidget);

    await session.queue.again(session.queue.refused);           // it goes first, the later move after it
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('ts.tag.1127D1LD')), findsOneWidget);
    server.commandsDown = false;
    await waitForQueue(tester);
    expect(server.tagParents['1127D1LD'], 102);                 // B-05-01
    await scan(tester, hub, 'A-01-02');
    expect(find.byKey(const Key('ts.tag.1127D1LD')), findsNothing);
  });
}
