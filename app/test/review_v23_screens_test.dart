import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/screens/returns.dart';
import 'package:stowmesh_scanner/steps.dart';
import 'package:stowmesh_scanner/widgets/stow_ui.dart' show CountOf;

import 'fake_server.dart';
import 'review_helpers.dart' show typeOnKeypad;
import 'review_v22_queue_test.dart' show start, scan, tap, message, queueOn, againInSheet;

/// Review v23 (A6, A12, A13, A16): what the person sees after a step that waits, was set aside or was written with its
/// reading lost.
void main() {
  Map<String, Object?> task(int id, String qty, {int item = 40, String sku = 'BRZ-100', int loc = 101, String at = 'A-01-02'}) => {
        'task_id': id, 'order_id': 3, 'erp_doc_no': 'VY-001', 'item_id': item, 'sku': sku, 'item_name': sku, 'uom': 'ks',
        'location_id': loc, 'place_code': at, 'location_code': at, 'qty_to_pick': qty, 'later_at': null, 'slot_no': 1,
      };

  testWidgets('P1 two lots of the task at one place, a pick over both kept in the queue: only the rest is offered', (tester) async {
    final server = FakeServer()
      ..askAfterPick = null
      ..offline = queueOn
      ..pickCodes = ['A-01-02', '8580000000001']
      ..pickRows = [task(7, '5.000'), task(7, '5.000')];     // the server lists a row for each lot (allocation) of the task
    final (hub, s) = await start(tester, server);
    await tap(tester, 'menu.pick');
    await tester.tap(find.text('A-01-02').first);
    await tester.pumpAndSettle();
    await scan(tester, hub, '000000000000000123');
    server.commandsDown = true;
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    await tester.enterText(find.byKey(const Key('pick.qty')), '8');
    await tap(tester, 'pick.confirm');
    expect(s.queue.steps.single.step.args['qty'], '8');
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    final offered = tester.widget<TextField>(find.byKey(const Key('pick.qty'))).controller!.text;
    server.commandsDown = false;
    await s.flushQueue();
    await tester.pumpAndSettle();
    expect(offered, '2');
  });

  testWidgets('P2 a colleague took one of the two pieces: the item scanned again after the refusal offers the one left', (tester) async {
    final server = FakeServer()
      ..askAfterPick = null
      ..itemPlaces = {40: {101}}
      ..pickRows = [task(7, '2.000')];
    final (hub, _) = await start(tester, server);
    await tap(tester, 'menu.pick');
    await tester.tap(find.text('A-01-02').first);
    await tester.pumpAndSettle();
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    server.colleaguePicks(7, 1);
    Future<void> soon() async {
      for (var i = 0; i < 6; i++) {
        await tester.pump(const Duration(milliseconds: 50));
      }
    }

    await tester.tap(find.byKey(const Key('pick.confirm')));
    await soon();
    expect(message(tester), contains('najviac 1'));
    hub.add(const Scan('8580000000001', ScanSource.device));
    await soon();
    expect(tester.widget<TextField>(find.byKey(const Key('pick.qty'))).controller!.text, '1');
    expect(message(tester), contains('najviac 1'));           // scanned before it could be read: it stays
    await tester.pump(const Duration(seconds: 2));
    await tap(tester, 'pick.confirm');
    expect([for (final c in server.sent('pick')) '${c['qty']}'], ['2', '1']);
    expect(server.pickRows, isEmpty);
  });

  FakeServer cart() => FakeServer()
    ..batchRun = true
    ..offline = queueOn
    ..pickRows = [task(7, '2.000'), task(8, '1.000', item: 41, sku: 'FIL-200', loc: 102, at: 'B-05-01')];

  testWidgets('K1 a stop collected and written, the run read after it lost: it is not offered a second time', (tester) async {
    final server = cart();
    server.userCommands = [...server.userCommands, 'take_next_run', 'leave_run', 'start_run', 'collect_stop', 'sort_item'];
    final (hub, _) = await start(tester, server);
    await tap(tester, 'menu.run');
    await tap(tester, 'run.take');
    await tap(tester, 'run.cart_open');
    await scan(tester, hub, 'voz-01');
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    server.loseNextGet = '/v1/runs/';
    await tap(tester, 'cart.collect');
    expect(server.loseNextGet, isNull);
    expect(server.sent('collect_stop'), hasLength(1));
    final offered = find.byKey(const Key('cart.stop.101.40')).evaluate().isNotEmpty;
    final retry = find.byKey(const Key('work.retry')).evaluate().isNotEmpty;
    expect((offered, retry), isNot((true, false)), reason: 'said: ${message(tester)}');
    expect(offered, isFalse, reason: 'said: ${message(tester)}');
  });

  for (final code in ['over_pick', 'nothing_here']) {
    testWidgets('K2 a stop with less to collect than the run said ($code): the screen shows what is left', (tester) async {
      final server = cart();
      server.userCommands = [...server.userCommands, 'take_next_run', 'leave_run', 'start_run', 'collect_stop', 'sort_item'];
      final (hub, _) = await start(tester, server);
      await tap(tester, 'menu.run');
      await tap(tester, 'run.take');
      await tap(tester, 'run.cart_open');
      await scan(tester, hub, 'voz-01');
      await scan(tester, hub, 'A-01-02');
      await scan(tester, hub, '8580000000001');
      // an order of the run was cancelled meanwhile
      code == 'over_pick' ? server.pickRows.first['qty_to_pick'] = '1.000' : server.pickRows.removeAt(0);
      server.refuseNext = ('collect_stop', code, 'Zastávka má menej');
      await tap(tester, 'cart.collect');
      expect(message(tester), contains('Zastávka má menej'));
      final stop = find.byKey(const Key('cart.stop.101.40'));
      if (code == 'nothing_here') return expect(stop, findsNothing);
      expect([for (final x in tester.widgetList<Text>(find.byType(Text))) '${x.data ?? x.textSpan?.toPlainText()}'].join(' | '),
          isNot(contains('2 ks')));
    });
  }

  testWidgets('M1 an order merged and written, the list read after it lost: it is said merged and not offered again', (tester) async {
    Map<String, Object?> part(int no, String cart) => {'part_no': no, 'cart_code': cart, 'ready': true};
    final server = FakeServer()
      ..userCommands = ['open_parcel', 'merge_order']
      ..mergeOrders = [
        {'order_id': 3, 'erp_doc_no': 'VY-001', 'customer_ref': 'K3', 'shipment_id': null, 'merge_level': null,
         'merge_location_id': 107, 'merge_code': 'EXPED', 'parcels': <Object?>[], 'parts': [part(1, 'VOZ-01'), part(2, 'VOZ-02')]},
      ]
      ..parcels['000000000000000123'] = {'parcel_id': 50, 'sscc': '000000000000000123', 'outbound_order_id': 3, 'status': 'open'};
    final (hub, _) = await start(tester, server);
    await tap(tester, 'menu.merge');
    await scan(tester, hub, 'EXPED');
    await scan(tester, hub, 'VY-001');
    server.loseNextGet = '/v1/work/merge';
    await scan(tester, hub, '000000000000000123');
    expect(server.loseNextGet, isNull);
    expect(server.sent('merge_order'), hasLength(1));
    expect(find.byKey(const Key('merge.order.3')), findsNothing, reason: 'said: ${message(tester)}');
  });

  testWidgets('N1 pieces moved off the ramp by the series wait in the queue: the item scanned again does not offer them', (tester) async {
    final server = FakeServer()..offline = queueOn;
    final (hub, s) = await start(tester, server);
    await tap(tester, 'menu.putaway');
    await tap(tester, 'put.batch');
    await scan(tester, hub, 'B-05-01');
    server.commandsDown = true;                               // the lists answer, the moves do not
    await scan(tester, hub, '8580000000001');
    final was = find.byKey(const Key('ts.row_qty'));
    expect(was, findsOneWidget, reason: 'said: ${message(tester)}');
    final row = server.stock.firstWhere((x) => x['place_code'] == 'RAMPA' && x['item_id'] == 40);
    await typeOnKeypad(tester, '${num.parse('${row['qty']}').toInt()}');
    await tester.sendKeyEvent(LogicalKeyboardKey.enter);
    await tester.pumpAndSettle();
    expect(s.queue.waiting, 1);
    await scan(tester, hub, '8580000000001');
    final offered = find.byKey(const Key('ts.row')).evaluate().isNotEmpty, said = message(tester);
    server.commandsDown = false;
    await s.flushQueue();
    await tester.pumpAndSettle();
    expect(offered, isFalse, reason: 'said: $said');
  });

  testWidgets('L4 a loan returned and written, the list read after it lost: it is not offered as lent', (tester) async {
    final server = FakeServer()..userCommands = ['lend', 'return_loan'];
    final (hub, _) = await start(tester, server);
    await tap(tester, 'menu.loans');
    final card = find.byWidgetPredicate((w) => w.key is ValueKey<String> && (w.key! as ValueKey<String>).value.startsWith('loan.') && int.tryParse((w.key! as ValueKey<String>).value.substring(5)) != null);
    final key = (tester.widgetList(card).first.key! as ValueKey<String>).value;
    await tap(tester, key);
    await tester.enterText(find.byKey(const Key('loan.return_qty')), '1');
    server.loseNextGet = '/v1/loans';
    await scan(tester, hub, 'A-01-02');
    expect(server.sent('return_loan'), hasLength(1), reason: 'said: ${message(tester)}');
    expect(server.loseNextGet, isNull);
    final lent = server.loans.firstWhere((l) => 'loan.${l['loan_id']}' == key)['outstanding_qty'];
    final said = message(tester);
    if (card.evaluate().any((e) => e.widget.key == Key(key))) {
      final shown = tester.widget<CountOf>(find.descendant(of: find.byKey(Key(key)), matching: find.byType(CountOf))).value;
      expect(num.parse(shown), num.parse('$lent'), reason: 'said: $said');
    }
    expect(said, contains('Vrátené'));
  });

  testWidgets('L5 a loan returned, the list away for longer: nothing is said not lent, "Retry" shows what is left', (tester) async {
    final server = FakeServer()..userCommands = ['lend', 'return_loan'];
    final (hub, _) = await start(tester, server);
    await tap(tester, 'menu.loans');
    await tap(tester, 'loan.80');
    await tester.enterText(find.byKey(const Key('loan.return_qty')), '1');
    server.unreachable.add('/v1/loans');
    await scan(tester, hub, 'A-01-02');
    expect(server.sent('return_loan'), hasLength(1));
    expect(message(tester), contains('Vrátené'));
    expect(find.byKey(const Key('loan.80')), findsNothing);
    await scan(tester, hub, '8580000000099');
    expect(message(tester), isNot(contains('nie je požičané')));
    server.unreachable.clear();
    await tap(tester, 'work.retry');
    expect(find.byKey(const Key('work.error')), findsNothing);
    final shown = tester.widget<CountOf>(find.descendant(of: find.byKey(const Key('loan.80')), matching: find.byType(CountOf))).value;
    expect(num.parse(shown), 1);
    expect(message(tester), contains('Vrátené'));
  });

  testWidgets('R1 "Close" of a return held back by "Not through", the office closes it: the screen goes back to the list', (tester) async {
    forgetReturnPlaces();
    final server = FakeServer()
      ..offline = queueOn
      ..userCommands = ['receive_return', 'create_return', 'cancel_return', 'close_receipt', 'correct_receipt'];
    final (_, s) = await start(tester, server);
    await s.queue.keepAside(WorkStep('receive_return', {'order_id': 5, 'item_id': 40, 'qty': '2', 'location_id': 109,
        'reason': 'WRONG_PART', 'condition': 'sellable'}), of: 'return:5');
    await tap(tester, 'menu.returns');
    await tap(tester, 'ret.order.5');
    await tap(tester, 'ret.close');
    expect(server.sent('close_receipt'), isEmpty);
    server.returnOrders.firstWhere((o) => o['order_id'] == 5)['status'] = 'received';
    server.commandsDown = true;
    await againInSheet(tester);
    server.commandsDown = false;
    server.refuseNext = ('receive_return', 'bad_state', 'Vratka je uzavretá');
    await s.flushQueue();
    await tester.pumpAndSettle();
    expect(find.byType(ReturnOrderScreen), findsNothing, reason: 'said: ${message(tester)}');
  });
}
