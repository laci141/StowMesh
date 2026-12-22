import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/screens/tag_store.dart';

import 'fake_server.dart';
import 'sim_operator.dart';
import 'zebra_screen.dart';

/// Systematic flow of storing tags on places (Presun, [flowMatrix]): every action in every state, beside the random
/// simulator (tag_store_monkey_test). Each tag scanned on a place is one step, so the rules are: a move is written
/// once (lost answers, a 500 page, Enter), a tag found issued long ago is put back once or not at all, and after any
/// action the careful storekeeper gets the tag 1127D1LD onto B-05-01 — the server has it there, moved once.
class _Storekeeper extends Operator {
  _Storekeeper(super.tester, super.server, super.hub, super.seed);

  bool get onScreen => find.byType(TagStoreScreen).evaluate().isNotEmpty;
  String? get place {
    final f = find.byKey(const Key('ts.place'));
    return f.evaluate().isEmpty ? null : tester.widget<Text>(f.first).data;
  }

  bool get stored => server.tagParents['1127D1LD'] == 102;
  Iterable<Map<String, dynamic>> moves(String tag) => server.commands.where((c) =>
      c['command'] == 'tag_move' && c['tag_code'] == tag && server.acceptedSteps.contains(c['step_id']));

  Future<bool> finish() async {
    for (var i = 0; i < 30; i++) {
      if (has('work.retry')) {
        await tap('work.retry');
      } else if (stored && !has('ts.issued')) {
        return true;
      } else if (!onScreen) {
        await tap(has('put.batch') ? 'put.batch' : 'menu.putaway');
      } else if (has('ask.no')) {
        await tap('ask.no'); // the Back question (#2 A28): stay and finish the work
      } else if (has('ts.issued')) {
        await tap('ts.not_return');
      } else if (place != 'B-05-01') {
        await scan('B-05-01');
      } else {
        await scan('1127D1LD');
      }
    }
    return false;
  }

  void checkWritten() {
    expect(stored, isTrue, reason: 'the tag is not on B-05-01\n$report');
    expect({for (final c in moves('1127D1LD')) c['step_id']}, hasLength(1),
        reason: 'the tag was moved more than once\n$report');
    expect(written('tag_return', 0).length, lessThanOrEqualTo(1), reason: 'put back twice\n$report');
  }
}

Future<_Storekeeper> _open(WidgetTester tester) async {
  final server = FakeServer()..userCommands = ['putaway', 'tag_move', 'tag_return'];
  server.stock.add(FakeServer.stockRow(204, 40, '1127D1LD', 'NEZARADENE', '1.000'));
  final session = newSession(server);
  final hub = ScanHub();
  await session.start();
  await session.connect('http://10.0.0.5:8080', deviceToken);
  await session.login('jano', '1234');
  await tester.pumpWidget(StowmeshApp(session: session, scanner: hub));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(const Key('menu.putaway'))); // one Presun tile, the series inside (21.12.)
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(const Key('put.batch')));
  await tester.pumpAndSettle();
  hub.startKeyboard();
  addTearDown(hub.dispose);
  return _Storekeeper(tester, server, hub, 0);
}

void main() {
  final env = SimEnv(const []);
  if (env.zebra) setUpAll(loadRealFonts);
  Future<bool> tapIf(_Storekeeper o, String key) async {
    if (!o.enabled(key)) return false;
    await o.tap(key);
    return true;
  }

  Future<bool> scanIf(_Storekeeper o, String code) async {
    if (!o.onScreen) return false;
    await o.scan(code);
    return true;
  }

  flowMatrix<_Storekeeper>(
    flow: 'tag store',
    zebra: env.zebra,
    states: const ['place', 'tags', 'issued'],
    actions: {
      ...Operator.commonFlowActions('/v1/locations'),
      'Put back': (o) => tapIf(o, 'ts.return'),
      'Do not put back': (o) => tapIf(o, 'ts.not_return'),
      'type a smaller quantity, Enter': (o) async {
        if (!o.has('ts.issued')) return false;
        await o.key(LogicalKeyboardKey.backspace);
        await o.type('1');
        await o.enter();
        return true;
      },
      'scan the tag again': (o) => scanIf(o, '1127D1LD'),
      'scan another place': (o) => scanIf(o, 'A-01-02'),
      'scan an unknown code': (o) => scanIf(o, 'NIC-TAKE'),
      'scan a web link': (o) => scanIf(o, 'https://example.com/x'),
      'scan goods': (o) => scanIf(o, '8580000000001'),
      'scan a tag issued long ago': (o) => scanIf(o, '1B18FP0N'),
    },
    start: _open,
    reach: (o, state) async {
      if (state == 'place') return o.place == null;
      await o.scan('B-05-01');
      if (state == 'tags') return o.place == 'B-05-01';
      await o.scan('1C22C8AK');
      return o.has('ts.issued');
    },
    finish: (o) => o.finish(),
    checkWritten: (o) => o.checkWritten(),
  );
}
