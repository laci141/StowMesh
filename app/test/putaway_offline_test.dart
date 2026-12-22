import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';

import 'count_offline_test.dart' show waitForQueue;
import 'fake_server.dart';
import 'putaway_test.dart' show scan;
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
}
