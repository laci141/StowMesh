import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/screens/cart_run.dart';

import 'fake_server.dart';
import 'run_test.dart' show openRun;
import 'sim_operator.dart';
import 'zebra_screen.dart';

/// Systematic flow of a batch run on a cart ([flowMatrix]): cart, stop, item, take, then sorting into the parcel of
/// each order. Every scan or button is one step on the server, so the rules are: the stop is collected once, each
/// order's row is sorted once (lost answers, a 500 page, Enter, Back), and after any action the careful picker
/// finishes the run — nothing left on the shelf or on the cart.
class _Picker extends Operator {
  _Picker(super.tester, super.server, super.hub, super.seed);

  bool get onScreen => find.byType(CartRunScreen).evaluate().isNotEmpty;
  bool get done => server.pickRows.isEmpty && server.onCart.isEmpty;

  Future<bool> finish() async {
    for (var i = 0; i < 30; i++) {
      if (has('work.retry')) {
        await tap('work.retry');
      } else if (done) {
        return true;
      } else if (!onScreen) {
        if (has('run.cart_open')) {
          await tap('run.cart_open');
        } else if (has('run.take')) {
          await tap('run.take');
        } else {
          await tap('menu.run');
        }
      } else if (server.cartCode == null) {
        await scan('voz-01');
      } else if (server.pickRows.isNotEmpty) {
        if (enabled('cart.collect')) {
          await tap('cart.collect');
        } else {
          await scan('A-01-02'); // the stop (or, with the stop taken, a wrong item: refused, nothing written)
          await scan('8580000000001');
        }
      } else {
        await scan('8580000000001'); // the item (or, with the item taken, not a label: refused)
        await scan(server.onCart.any((r) => r['order_id'] == 3) ? '000000000000000123' : '000000000000000130');
      }
    }
    return false;
  }

  void checkWritten() {
    expect(done, isTrue, reason: 'the run is not finished\n$report');
    expect(written('collect_stop', 0), hasLength(1), reason: 'the stop collected more than once\n$report');
    expect(written('sort_item', 0), hasLength(2), reason: 'two rows, not sorted exactly twice\n$report');
    expect(written('start_run', 0), hasLength(1), reason: 'the cart started more than once\n$report');
    expect(written('open_parcel', 0).length, lessThanOrEqualTo(1), reason: 'a second parcel opened\n$report');
    expect(server.parcels['000000000000000123']!['units'], 2, reason: 'order 3 did not get its 2 pieces\n$report');
  }
}

Future<_Picker> _open(WidgetTester tester) async {
  final fake = FakeServer()..batchRun = true;
  fake.pickRows = [
    {'task_id': 7, 'order_id': 3, 'erp_doc_no': 'VY-001', 'item_id': 40, 'sku': 'BRZ-100',
     'item_name': 'Brzdové platničky', 'uom': 'ks', 'location_id': 101, 'place_code': 'A-01-02',
     'qty_to_pick': '2.000', 'slot_no': 1},
    {'task_id': 9, 'order_id': 4, 'erp_doc_no': 'VY-002', 'item_id': 40, 'sku': 'BRZ-100',
     'item_name': 'Brzdové platničky', 'uom': 'ks', 'location_id': 101, 'place_code': 'A-01-02',
     'qty_to_pick': '1.000', 'slot_no': 2},
  ];
  fake.parcels['000000000000000123'] = {'parcel_id': 50, 'sscc': '000000000000000123', 'outbound_order_id': 3,
                                        'status': 'open'};
  final (server, hub) = await openRun(tester, fake);
  server.userCommands = [...server.userCommands, 'start_run', 'collect_stop', 'sort_item'];
  await tester.tap(find.byKey(const Key('run.take')));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(const Key('run.cart_open')));
  await tester.pumpAndSettle();
  hub.startKeyboard();
  addTearDown(hub.dispose);
  return _Picker(tester, server, hub, 0);
}

void main() {
  final env = SimEnv(const []);
  if (env.zebra) setUpAll(loadRealFonts);
  Future<bool> scanIf(_Picker o, String code) async {
    if (!o.onScreen) return false;
    await o.scan(code);
    return true;
  }

  flowMatrix<_Picker>(
    flow: 'cart run',
    zebra: env.zebra,
    states: const ['cart', 'stop', 'item', 'take', 'sort item', 'parcel'],
    actions: {
      ...Operator.commonFlowActions('/v1/runs/12'),
      'Take': (o) async {
        if (!o.enabled('cart.collect')) return false;
        await o.tap('cart.collect');
        return true;
      },
      'scan the cart again': (o) => scanIf(o, 'voz-01'),
      'scan another place': (o) => scanIf(o, 'B-05-01'),
      'scan the stop again': (o) => scanIf(o, 'A-01-02'),
      'scan the item again': (o) => scanIf(o, '8580000000001'),
      'scan an unknown code': (o) => scanIf(o, 'NIC-TAKE'),
      'scan a web link': (o) => scanIf(o, 'https://example.com/x'),
      'scan the parcel of order 3': (o) => scanIf(o, '000000000000000123'),
      'scan a new label': (o) => scanIf(o, '000000000000000130'),
    },
    start: _open,
    reach: (o, state) async {
      if (state == 'cart') return o.server.cartCode == null && o.onScreen;
      await o.scan('voz-01');
      if (state == 'stop') return o.server.cartCode == 'VOZ-01';
      await o.scan('A-01-02');
      if (state == 'item') return !o.has('cart.collect');
      await o.scan('8580000000001');
      if (state == 'take') return o.has('cart.collect');
      await o.tap('cart.collect');
      if (state == 'sort item') return o.server.onCart.length == 2;
      await o.scan('8580000000001');
      return o.has('cart.target.3');
    },
    finish: (o) => o.finish(),
    checkWritten: (o) => o.checkWritten(),
  );
}
