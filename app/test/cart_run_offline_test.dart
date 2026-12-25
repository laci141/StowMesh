import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/app_scope.dart';
import 'package:stowmesh_scanner/screens/cart_run.dart';

import 'count_offline_test.dart' show waitForQueue;
import 'fake_server.dart';
import 'pick_test.dart' show scan;
import 'run_test.dart' show openRun;

void main() {
  testWidgets('B2: without network a stop of a cart run is collected into the queue; the run opened again does not '
      'offer the stop a second time, back online it is written once', (tester) async {
    final fake = FakeServer()
      ..batchRun = true
      ..offline = {'max_steps': 2000, 'max_hours': 8}
      ..pickCodes = ['A-01-02', '8580000000001'];
    fake.pickRows = [
      {'task_id': 7, 'order_id': 3, 'erp_doc_no': 'VY-001', 'item_id': 40, 'sku': 'BRZ-100',
       'item_name': 'Brzdové platničky', 'uom': 'ks', 'location_id': 101, 'place_code': 'A-01-02',
       'qty_to_pick': '2.000', 'slot_no': 1},
    ];
    final (server, hub) = await openRun(tester, fake);
    server.userCommands = [...server.userCommands, 'start_run', 'collect_stop', 'sort_item'];
    hub.startKeyboard();
    addTearDown(hub.dispose);
    await tester.tap(find.byKey(const Key('run.take')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('run.cart_open')));
    await tester.pumpAndSettle();
    await scan(tester, hub, 'voz-01');                        // the cart: with network
    expect(server.sent('start_run'), hasLength(1));

    server.down = true;
    await scan(tester, hub, 'A-01-02');                       // codes of the run, recognised on the device
    await scan(tester, hub, '8580000000001');
    await tester.tap(find.byKey(const Key('cart.collect')));
    await tester.pumpAndSettle();
    expect(server.sent('collect_stop'), isEmpty);
    expect(find.byKey(const Key('cart.stop.101.40')), findsNothing);
    expect(find.byKey(const Key('cart.item.queued.101.40')), findsOneWidget); // on the cart, though the server has not got it

    // the lists come back, the commands do not: the run read again must not offer the stop again
    server.down = false;
    server.commandsDown = true;
    await tester.binding.handlePopRoute();
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('run.cart_open')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('cart.stop.101.40')), findsNothing);
    expect(find.byKey(const Key('cart.item.queued.101.40')), findsOneWidget);

    server.commandsDown = false;
    await waitForQueue(tester);
    expect(server.sent('collect_stop'), hasLength(1));
    expect(server.pickRows, isEmpty);
  });

  // review run 343: without the copy of the run kept on the device the lost load after a refusal has nothing to fall back
  // to, and the stop stayed on the cart (the screen loads after every step, so the copy is seldom missing here)
  testWidgets('a kept stop the server refuses while the load after it is lost keeps Retry, which offers the stop again',
      (tester) async {
    final fake = FakeServer()
      ..batchRun = true
      ..offline = {'max_steps': 2000, 'max_hours': 8}
      ..pickCodes = ['A-01-02', '8580000000001'];
    fake.pickRows = [
      {'task_id': 7, 'order_id': 3, 'erp_doc_no': 'VY-001', 'item_id': 40, 'sku': 'BRZ-100',
       'item_name': 'Brzdové platničky', 'uom': 'ks', 'location_id': 101, 'place_code': 'A-01-02',
       'qty_to_pick': '2.000', 'slot_no': 1},
    ];
    final (server, hub) = await openRun(tester, fake);
    server.userCommands = [...server.userCommands, 'start_run', 'collect_stop', 'sort_item'];
    hub.startKeyboard();
    addTearDown(hub.dispose);
    await tester.tap(find.byKey(const Key('run.take')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('run.cart_open')));
    await tester.pumpAndSettle();
    await scan(tester, hub, 'voz-01');                        // the cart: with network
    expect(server.sent('start_run'), hasLength(1));

    server.commandsDown = true;
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    await tester.tap(find.byKey(const Key('cart.collect')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('cart.stop.101.40')), findsNothing);
    final session = App.of(tester.element(find.byType(CartRunScreen))).session;
    await session.kept.drop(session.queue.steps.single.doc);

    server
      ..refuseNext = ('collect_stop', 'not_enough', 'Na mieste nie je dosť tovaru')
      ..loseNextGet = '/v1/runs/'
      ..commandsDown = false;
    await waitForQueue(tester);
    expect(server.refuseNext, isNull);
    expect(server.loseNextGet, isNull);                       // the load after the refusal was lost
    await tester.tap(find.byKey(const Key('work.retry')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('cart.stop.101.40')), findsOneWidget);
    expect(find.byKey(const Key('cart.item.queued.101.40')), findsNothing);
    expect(find.byKey(const Key('work.retry')), findsNothing);
  });

  // like review run 348 on putaway: the stop was chosen while its collecting stood in "Not through"
  testWidgets('a stop sent again from "Not through" while it is chosen is not offered for collecting a second time',
      (tester) async {
    final fake = FakeServer()
      ..batchRun = true
      ..offline = {'max_steps': 2000, 'max_hours': 8}
      ..pickCodes = ['A-01-02', '8580000000001'];
    fake.pickRows = [
      {'task_id': 7, 'order_id': 3, 'erp_doc_no': 'VY-001', 'item_id': 40, 'sku': 'BRZ-100',
       'item_name': 'Brzdové platničky', 'uom': 'ks', 'location_id': 101, 'place_code': 'A-01-02',
       'qty_to_pick': '2.000', 'slot_no': 1},
      {'task_id': 8, 'order_id': 3, 'erp_doc_no': 'VY-001', 'item_id': 41, 'sku': 'FIL-200',
       'item_name': 'Filter', 'uom': 'ks', 'location_id': 102, 'place_code': 'B-05-01',
       'qty_to_pick': '1.000', 'slot_no': 1},
    ];
    final (server, hub) = await openRun(tester, fake);
    server.userCommands = [...server.userCommands, 'start_run', 'collect_stop', 'sort_item'];
    hub.startKeyboard();
    addTearDown(hub.dispose);
    await tester.tap(find.byKey(const Key('run.take')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('run.cart_open')));
    await tester.pumpAndSettle();
    await scan(tester, hub, 'voz-01');
    final queue = App.of(tester.element(find.byType(CartRunScreen))).session.queue;

    server.commandsDown = true;
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    await tester.tap(find.byKey(const Key('cart.collect')));
    await tester.pumpAndSettle();
    await queue.setAside(queue.steps.single);
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('cart.stop.101.40')), findsOneWidget);
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    expect(find.byKey(const Key('cart.collect')), findsOneWidget);
    await queue.again(queue.refused);
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('cart.stop.101.40')), findsNothing);
    expect(find.byKey(const Key('cart.collect')), findsNothing);

    server.commandsDown = false;
    await waitForQueue(tester);
    expect(server.sent('collect_stop'), hasLength(1));
    expect(find.byKey(const Key('cart.stop.102.41')), findsOneWidget);
  });
}
