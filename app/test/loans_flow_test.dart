import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/screens/loans.dart';
import 'package:stowmesh_scanner/widgets/scan_bar.dart';

import 'fake_server.dart';
import 'sim_operator.dart';
import 'zebra_screen.dart';

/// Systematic flow of lending ([flowMatrix]): every action in every state. The careful storekeeper lends 1 pc of
/// BRZ-100 to the person whose card he scanned (OS-42, or a new borrower named on the reader) — the server has
/// exactly one loan of it, never two (lost answers, a 500 page, Enter held), and never a loan of another thing.
class _Lender extends Operator {
  _Lender(super.tester, super.server, super.hub, super.seed);

  bool get onScreen => find.byType(LendScreen).evaluate().isNotEmpty;
  ScanKind? get kind {
    final f = find.byType(ScanBar);
    return f.evaluate().isEmpty ? null : tester.widget<ScanBar>(f.first).kind;
  }

  String? get sku {
    final f = find.byKey(const Key('loan.sku'));
    return f.evaluate().isEmpty ? null : tester.widget<Text>(f.first).data;
  }

  String get qty {
    final f = find.descendant(of: find.byKey(const Key('loan.qty')), matching: find.byType(EditableText));
    return f.evaluate().isEmpty ? '' : tester.widget<EditableText>(f.first).controller.text;
  }

  List<Map<String, dynamic>> get lent => [
        for (final c in server.commands)
          if (c['command'] == 'lend' && server.acceptedSteps.contains(c['step_id'])) c,
      ];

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
      } else if (lent.isNotEmpty) {
        return true;
      } else if (has('loan.name')) {
        log.add('name Technik Ext');
        await tester.enterText(find.byKey(const Key('loan.name')), 'Technik Ext');
        await tap('loan.continue');
      } else if (!onScreen) {
        await tap(has('loan.lend') ? 'loan.lend' : 'menu.loans');
      } else if (!has('loan.who')) {
        await scan('OS-42');
      } else if (kind == ScanKind.location) {
        await scan('A-01-02');
      } else if (kind == ScanKind.article || sku != 'BRZ-100') {
        await scan('8580000000001');
      } else {
        if (qty != '1') {
          log.add('enter 1');
          await tester.enterText(find.byKey(const Key('loan.qty')), '1');
          await settle();
        }
        await tap('loan.confirm');
      }
    }
    return false;
  }

  void checkWritten() {
    final steps = {for (final c in lent) c['step_id']};
    expect(steps, hasLength(1), reason: 'lent ${steps.length}×\n$report');
    expect((lent.first['item_id'], lent.first['qty']), (40, '1'), reason: report);
  }
}

Future<_Lender> _open(WidgetTester tester) async {
  final server = FakeServer()..userCommands = ['lend', 'return_loan'];
  final session = newSession(server);
  final hub = ScanHub();
  await session.start();
  await session.connect('http://10.0.0.5:8080', deviceToken);
  await session.login('jano', '1234');
  await tester.pumpWidget(StowmeshApp(session: session, scanner: hub));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(const Key('menu.loans')));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(const Key('loan.lend')));
  await tester.pumpAndSettle();
  hub.startKeyboard();
  addTearDown(hub.dispose);
  return _Lender(tester, server, hub, 0);
}

void main() {
  final env = SimEnv(const []);
  if (env.zebra) setUpAll(loadRealFonts);
  Future<bool> tapIf(_Lender o, String key) async {
    if (!o.enabled(key)) return false;
    await o.tap(key);
    return true;
  }

  Future<bool> scanIf(_Lender o, String code) async {
    if (!o.onScreen) return false;
    await o.scan(code);
    return true;
  }

  flowMatrix<_Lender>(
    flow: 'lend',
    zebra: env.zebra,
    states: const ['borrower', 'name', 'place', 'item', 'qty'],
    actions: {
      ...Operator.commonFlowActions('/v1/loans'),
      ...Operator.codeMatrix(),
      'Lend': (o) => tapIf(o, 'loan.confirm'),
      'Done': (o) => tapIf(o, 'loan.done'),
      'Other place': (o) => tapIf(o, 'loan.other_place'),
      'hold Enter': (o) async {
        await o.enter(hold: true);
        return true;
      },
      'type 0, Enter': (o) async {
        if (!o.has('loan.qty')) return false;
        await o.tester.enterText(find.byKey(const Key('loan.qty')), '0');
        await o.enter();
        return true;
      },
      'scan the card again': (o) => scanIf(o, 'OS-42'),
      'scan an unknown card': (o) => scanIf(o, 'EXT-9'),
      'scan the place': (o) => scanIf(o, 'A-01-02'),
      'scan another place': (o) => scanIf(o, 'B-05-01'),
      'scan the item': (o) => scanIf(o, '8580000000001'),
      'scan another item': (o) => scanIf(o, '8580000000099'),
      'scan an unknown code': (o) => scanIf(o, 'NIC-TAKE'),
      'scan a web link': (o) => scanIf(o, 'https://example.com/x'),
    },
    start: _open,
    reach: (o, state) async {
      if (state == 'borrower') return o.onScreen && !o.has('loan.who');
      if (state == 'name') {
        await o.scan('EXT-9');
        return o.has('loan.name');
      }
      await o.scan('OS-42');
      if (state == 'place') return o.kind == ScanKind.location;
      await o.scan('A-01-02');
      if (state == 'item') return o.kind == ScanKind.article;
      await o.scan('8580000000001');
      return o.sku == 'BRZ-100';
    },
    finish: (o) => o.finish(),
    checkWritten: (o) => o.checkWritten(),
  );
}
