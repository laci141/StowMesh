import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/screens/merge.dart';

import 'fake_server.dart';
import 'sim_operator.dart';
import 'zebra_screen.dart';

/// Systematic flow of the merge place ([flowMatrix]): place, order (VY-001 with both parts here, VY-005 still
/// waiting for a cart), parcel. The parcel scan is the one step, so the rules are: VY-001 is merged once into one
/// parcel (lost answers, a 500 page, Enter, Back), VY-005 is never merged, and after any action the careful
/// storekeeper merges VY-001.
class _Merger extends Operator {
  _Merger(super.tester, super.server, super.hub, super.seed);

  bool get onScreen => find.byType(MergeScreen).evaluate().isNotEmpty;
  bool get merged => !server.mergeOrders.any((o) => o['order_id'] == 3);

  Iterable<Map<String, dynamic>> merges(int order) => server.commands.where((c) =>
      c['command'] == 'merge_order' && c['order_id'] == order && server.acceptedSteps.contains(c['step_id']));

  Future<bool> finish() async {
    for (var i = 0; i < 30; i++) {
      if (has('work.retry')) {
        await tap('work.retry');
      } else if (merged) {
        return true;
      } else if (!onScreen) {
        await tap('menu.merge');
      } else if (has('merge.other')) {
        if (has('merge.order.5')) {
          await tap('merge.other'); // the waiting order is chosen: back to the list
        } else {
          await scan('000000000000000140');
        }
      } else if (has('merge.order.3')) {
        await scan('VY-001');
      } else {
        await scan('exped');
      }
    }
    return false;
  }

  void checkWritten() {
    expect(merged, isTrue, reason: 'VY-001 is not merged\n$report');
    expect({for (final c in merges(3)) c['step_id']}, hasLength(1), reason: 'VY-001 merged more than once\n$report');
    expect(merges(5), isEmpty, reason: 'VY-005 merged without its part\n$report');
    expect(written('open_parcel', 0).length, lessThanOrEqualTo(1), reason: 'a second parcel opened\n$report');
  }
}

Map<String, Object?> _order(int id, String doc, List<Map<String, Object?>> parts) => {
      'order_id': id, 'erp_doc_no': doc, 'customer_ref': 'K$id', 'shipment_id': null, 'merge_level': null,
      'merge_location_id': 107, 'merge_code': 'EXPED', 'parcels': [], 'parts': parts,
    };

Future<_Merger> _open(WidgetTester tester) async {
  final server = FakeServer()
    ..userCommands = ['open_parcel', 'merge_order']
    ..mergeOrders = [
      _order(3, 'VY-001', [
        {'run_id': 12, 'part_no': 1, 'status': 'done', 'cart_code': 'VOZ-01', 'ready': true},
        {'run_id': 13, 'part_no': 2, 'status': 'done', 'cart_code': 'VOZ-02', 'ready': true},
      ]),
      _order(5, 'VY-005', [
        {'run_id': 14, 'part_no': 1, 'status': 'done', 'cart_code': 'VOZ-03', 'ready': true},
        {'run_id': 15, 'part_no': 2, 'status': 'in_progress', 'cart_code': 'VOZ-04', 'ready': false},
      ]),
    ];
  final session = newSession(server);
  final hub = ScanHub();
  await session.start();
  await session.connect('http://10.0.0.5:8080', deviceToken);
  await session.login('jano', '1234');
  await tester.pumpWidget(StowmeshApp(session: session, scanner: hub));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(const Key('menu.merge')));
  await tester.pumpAndSettle();
  hub.startKeyboard();
  addTearDown(hub.dispose);
  return _Merger(tester, server, hub, 0);
}

void main() {
  final env = SimEnv(const []);
  if (env.zebra) setUpAll(loadRealFonts);
  Future<bool> tapIf(_Merger o, String key) async {
    if (!o.enabled(key)) return false;
    await o.tap(key);
    return true;
  }

  Future<bool> scanIf(_Merger o, String code) async {
    if (!o.onScreen) return false;
    await o.scan(code);
    return true;
  }

  flowMatrix<_Merger>(
    flow: 'merge',
    zebra: env.zebra,
    states: const ['place', 'order', 'parcel'],
    actions: {
      ...Operator.commonFlowActions('/v1/work/merge'),
      'Other order': (o) => tapIf(o, 'merge.other'),
      'tap the waiting order': (o) => tapIf(o, 'merge.order.5'),
      'scan the waiting order': (o) => scanIf(o, 'VY-005'),
      'scan the cart': (o) => scanIf(o, 'voz-01'),
      'scan the place again': (o) => scanIf(o, 'exped'),
      'scan another place': (o) => scanIf(o, 'B-05-01'),
      'scan an unknown code': (o) => scanIf(o, 'NIC-TAKE'),
      'scan a web link': (o) => scanIf(o, 'https://example.com/x'),
      'scan goods': (o) => scanIf(o, '8580000000001'),
      'scan a new label': (o) => scanIf(o, '000000000000000140'),
    },
    start: _open,
    reach: (o, state) async {
      if (state == 'place') return o.onScreen && !o.has('merge.order.3');
      await o.scan('exped');
      if (state == 'order') return o.has('merge.order.3') && !o.has('merge.other');
      await o.scan('VY-001');
      return o.has('merge.other') && !o.has('merge.order.5');
    },
    finish: (o) => o.finish(),
    checkWritten: (o) => o.checkWritten(),
  );
}
