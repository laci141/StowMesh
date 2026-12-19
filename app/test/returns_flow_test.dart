import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/screens/returns.dart';
import 'package:stowmesh_scanner/widgets/scan_bar.dart';

import 'fake_server.dart';
import 'sim_operator.dart';
import 'zebra_screen.dart';

/// Systematic flow of a customer return announced by the ERP (DV-5, [flowMatrix]): every action in every state. The
/// careful storekeeper receives 2 pcs BRZ-100, sellable, wrong part, onto RAMPA — the server has exactly that one
/// step, never twice (lost answers, a 500 page, Enter), and no other item on the return.
class _Returner extends Operator {
  _Returner(super.tester, super.server, super.hub, super.seed);

  bool get onScreen => find.byType(ReturnOrderScreen).evaluate().isNotEmpty;
  ScanKind? get kind {
    final f = find.byType(ScanBar);
    return f.evaluate().isEmpty ? null : tester.widget<ScanBar>(f.first).kind;
  }

  String? get sku {
    final f = find.byKey(const Key('ret.sku'));
    return f.evaluate().isEmpty ? null : tester.widget<Text>(f.first).data;
  }

  String get qty {
    final f = find.descendant(of: find.byKey(const Key('ret.qty')), matching: find.byType(EditableText));
    return f.evaluate().isEmpty ? '' : tester.widget<EditableText>(f.first).controller.text;
  }

  List<Map<String, dynamic>> get received => [
        for (final c in server.commands)
          if (c['command'] == 'receive_return' && server.acceptedSteps.contains(c['step_id'])) c,
      ];

  bool get done => received.isNotEmpty;

  /// A tap on what may be below the fold on the Zebra: the person scrolls to it first.
  @override
  Future<void> tap(String key) async {
    final f = find.byKey(Key(key));
    if (f.evaluate().isNotEmpty) {
      await tester.ensureVisible(f.first);
      await tester.pumpAndSettle();
    }
    await super.tap(key);
  }

  Future<bool> finish() async {
    for (var i = 0; i < 30; i++) {
      if (has('work.retry')) {
        await tap('work.retry');
      } else if (done) {
        return true;
      } else if (!onScreen) {
        await tap(has('ret.order.5') ? 'ret.order.5' : 'menu.returns');
      } else if (kind == ScanKind.location) {
        await tap('ret.cond.sellable');
        await scan('RAMPA');
      } else if (sku != 'BRZ-100') {
        await scan('BRZ-100');
      } else {
        if (qty != '2') {
          log.add('enter 2');
          await tester.enterText(find.byKey(const Key('ret.qty')), '2');
          await settle();
        }
        await tap('ret.cond.sellable');
        await tap('ret.reason.WRONG_PART');
        await tap('ret.confirm');
      }
    }
    return false;
  }

  void checkWritten() {
    final steps = {for (final c in received) c['step_id']};
    expect(steps, hasLength(1), reason: 'the return was received ${steps.length}×\n$report');
    final c = received.first;
    expect((c['order_id'], c['item_id'], c['qty'], c['condition'], c['reason']), (5, 40, '2', 'sellable', 'WRONG_PART'),
        reason: report);
    // RAMPA, or the quarantine he scanned for it (sellable goods may be blocked there on purpose)
    expect(c['location_id'], anyOf(103, 106), reason: report);
  }
}

Future<_Returner> _open(WidgetTester tester) async {
  forgetReturnPlaces();
  final server = FakeServer()
    ..userCommands = ['receive_return', 'create_return', 'cancel_return', 'close_receipt', 'correct_receipt'];
  final session = newSession(server);
  final hub = ScanHub();
  await session.start();
  await session.connect('http://10.0.0.5:8080', deviceToken);
  await session.login('jano', '1234');
  await tester.pumpWidget(StowmeshApp(session: session, scanner: hub));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(const Key('menu.returns')));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(const Key('ret.order.5')));
  await tester.pumpAndSettle();
  hub.startKeyboard();
  addTearDown(hub.dispose);
  return _Returner(tester, server, hub, 0);
}

void main() {
  final env = SimEnv(const []);
  if (env.zebra) setUpAll(loadRealFonts);
  Future<bool> tapIf(_Returner o, String key) async {
    if (!o.enabled(key)) return false;
    await o.tap(key);
    return true;
  }

  Future<bool> scanIf(_Returner o, String code) async {
    if (!o.onScreen) return false;
    await o.scan(code);
    return true;
  }

  flowMatrix<_Returner>(
    flow: 'return',
    zebra: env.zebra,
    states: const ['item', 'details', 'chosen', 'place'],
    actions: {
      ...Operator.commonFlowActions('/v1/inbound-orders/5'),
      'Confirm': (o) => tapIf(o, 'ret.confirm'),
      'choose damaged': (o) => tapIf(o, 'ret.cond.damaged'),
      'type 0, Enter': (o) async {
        if (!o.has('ret.qty')) return false;
        await o.tester.enterText(find.byKey(const Key('ret.qty')), '0');
        await o.enter();
        return true;
      },
      'scan the item again': (o) => scanIf(o, 'BRZ-100'),
      'scan another item': (o) => scanIf(o, '8580000000099'),
      'scan the place': (o) => scanIf(o, 'RAMPA'),
      'scan the quarantine': (o) => scanIf(o, 'KARANTENA'),
      'scan an unknown code': (o) => scanIf(o, 'NIC-TAKE'),
      'scan a web link': (o) => scanIf(o, 'https://example.com/x'),
    },
    start: _open,
    reach: (o, state) async {
      if (state == 'item') return o.onScreen && o.sku == null;
      await o.scan('BRZ-100');
      if (state == 'details') return o.sku == 'BRZ-100';
      await o.tester.enterText(find.byKey(const Key('ret.qty')), '2');
      await o.settle();
      await o.tap('ret.cond.sellable');
      await o.tap('ret.reason.WRONG_PART');
      if (state == 'chosen') return o.qty == '2';
      await o.tap('ret.confirm');
      return o.kind == ScanKind.location;
    },
    finish: (o) => o.finish(),
    checkWritten: (o) => o.checkWritten(),
  );
}
