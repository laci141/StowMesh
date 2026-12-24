import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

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
}
