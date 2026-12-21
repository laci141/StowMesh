import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/screens/shelf_check.dart';

import 'fake_server.dart';
import 'sim_operator.dart';
import 'zebra_screen.dart';

/// Systematic flow of the shelf check ([flowMatrix]): every action in every state. It only reads, so the rules
/// are: nothing is ever written, no action leaves the person stuck, and after any action the careful operator gets
/// the comparison of the shelf (a place, its codes, the result).
class _ShelfChecker extends Operator {
  _ShelfChecker(super.tester, super.server, super.hub, super.seed);

  bool get onShelf => find.byType(ShelfCheckScreen).evaluate().isNotEmpty;
  bool get placed => has('shelf.place');
  bool get compared => has('shelf.codes') || has('shelf.clean');

  Future<bool> finish() async {
    for (var i = 0; i < 30; i++) {
      if (has('ask.yes')) {
        await tap('ask.yes');
      } else if (has('work.retry')) {
        await tap('work.retry');
        if (has('work.retry')) await scan(placed ? '8580000000001' : 'B-05-01'); // the scan again is the retry here
      } else if (!onShelf) {
        await tap('menu.shelf');
      } else if (!placed) {
        await scan('B-05-01');
      } else if (!compared) {
        await scan('8580000000001');
      } else {
        return true;
      }
    }
    return false;
  }

  void checkWritten() {
    expect(server.commands, isEmpty, reason: 'the shelf check wrote something\n$report');
    expect(tester.widgetList<Text>(find.byKey(const Key('shelf.place'))).any((t) => t.data == 'B-05-01'), isTrue,
        reason: 'the result is not of B-05-01\n$report');
  }
}

Future<_ShelfChecker> _open(WidgetTester tester) async {
  final server = FakeServer()..userCommands = ['pick'];
  final session = newSession(server);
  final hub = ScanHub();
  await session.start();
  await session.connect('http://10.0.0.5:8080', deviceToken);
  await session.login('jano', '1234');
  await tester.pumpWidget(StowmeshApp(session: session, scanner: hub));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(const Key('menu.shelf')));
  await tester.pumpAndSettle();
  hub.startKeyboard();
  addTearDown(hub.dispose);
  return _ShelfChecker(tester, server, hub, 0);
}

void main() {
  final env = SimEnv(const []);
  if (env.zebra) setUpAll(loadRealFonts);
  Future<bool> tapIf(_ShelfChecker o, String key) async {
    if (!o.enabled(key)) return false;
    await o.tap(key);
    return true;
  }

  Future<bool> scanIf(_ShelfChecker o, String code, {bool needsPlace = false}) async {
    if (!o.onShelf || (needsPlace && !o.placed)) return false;
    await o.scan(code);
    return true;
  }

  flowMatrix<_ShelfChecker>(
    flow: 'shelf check',
    zebra: env.zebra,
    states: const ['place', 'codes', 'result'],
    actions: {
      ...Operator.commonFlowActions('/v1/stock'),
      ...Operator.codeMatrix(place: 'B-05-01'),
      'Clear': (o) => tapIf(o, 'shelf.clear'),
      'Other place': (o) => tapIf(o, 'shelf.other_place'),
      'scan an unknown code': (o) => scanIf(o, 'NIC-TAKE'),
      'scan another place': (o) => scanIf(o, 'A-01-02', needsPlace: true),
      'scan a tag': (o) => scanIf(o, 'TG0000000034', needsPlace: true),
      'scan goods recorded elsewhere': (o) => scanIf(o, '8580000000099', needsPlace: true),
    },
    start: _open,
    reach: (o, state) async {
      if (state == 'place') return !o.placed;
      await o.scan('B-05-01');
      if (state == 'codes') return o.placed && !o.compared;
      await o.scan('8580000000001');
      return o.compared;
    },
    finish: (o) => o.finish(),
    checkWritten: (o) => o.checkWritten(),
  );
}
