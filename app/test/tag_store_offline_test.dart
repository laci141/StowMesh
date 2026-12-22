import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';

import 'count_offline_test.dart' show waitForQueue;
import 'fake_server.dart';
import 'putaway_test.dart' show message, scan;

void main() {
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
}
