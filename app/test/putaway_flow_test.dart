import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/screens/putaway.dart';

import 'fake_server.dart';
import 'sim_operator.dart';
import 'zebra_screen.dart';

/// Systematic flow of putting away and moving ([flowMatrix]): every action in every state. One step writes the
/// move, so the rules are: it is written once (lost answers, a 500 page, Enter, a second tap), a choice dropped by
/// Back or "Cancel" writes nothing, and after any action the careful operator puts the brake pads from the ramp to
/// A-01-02 — the stock moves once.
class _Storer extends Operator {
  _Storer(super.tester, super.server, super.hub, super.seed);

  bool get onPutaway => find.byType(PutawayScreen).evaluate().isNotEmpty;
  Set<String> get moved => {...written('putaway', 0), ...written('tag_move', 0)};

  String get stage => switch (prompt) {
        'Naskenuj, kam to ide' => 'target',
        final p when p.startsWith('Naskenuj artikel z rampy') => 'source',
        final p when p.startsWith('Naskenuj artikel na') || p.startsWith('Naskenuj artikel alebo') => 'item',
        '' => 'none',
        _ => has('put.confirm') ? 'qty' : prompt,
      };

  Future<bool> finish() async {
    for (var i = 0; i < 40; i++) {
      if (has('ask.yes')) {
        await tap('ask.yes');
      } else if (has('work.retry')) {
        await tap('work.retry');
      } else if (moved.isNotEmpty && (!onPutaway || stage == 'source' || stage == 'item')) {
        return true;
      } else if (!onPutaway) {
        await tap('menu.putaway');
      } else if (stage == 'source') {
        await scan('8580000000001');
      } else if (stage == 'item') {
        await tap('put.back');
      } else if (stage == 'target') {
        await scan('A-01-02');
      } else if (has('put.confirm')) {
        await tap('put.confirm');
        if (moved.isEmpty && banner != null) {
          log.add('  banner: $banner'); // a quantity the person mistyped: corrected to 2
          await tester.enterText(find.byKey(const Key('put.qty')), '2');
          await settle();
        }
      } else {
        log.add('?? prompt "$prompt"');
        return false;
      }
    }
    return false;
  }

  void checkWritten(int before) {
    expect(moved, hasLength(1), reason: 'the move was written ${moved.length} times\n$report');
    expect(written('putaway', before).length + written('tag_move', before).length, lessThanOrEqualTo(1),
        reason: report);
  }
}

Future<_Storer> _open(WidgetTester tester) async {
  final server = FakeServer();
  final session = newSession(server);
  final hub = ScanHub();
  await session.start();
  await session.connect('http://10.0.0.5:8080', deviceToken);
  await session.login('jano', '1234');
  await tester.pumpWidget(StowmeshApp(session: session, scanner: hub));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(const Key('menu.putaway')));
  await tester.pumpAndSettle();
  hub.startKeyboard();
  addTearDown(hub.dispose);
  return _Storer(tester, server, hub, 0);
}

void main() {
  final env = SimEnv(const []);
  if (env.zebra) setUpAll(loadRealFonts);
  Future<bool> tapIf(_Storer o, String key) async {
    if (!o.enabled(key)) return false;
    await o.tap(key);
    return true;
  }

  Future<bool> scanIf(_Storer o, String code, Set<String> stages) async {
    if (!o.onPutaway || !stages.contains(o.stage)) return false;
    await o.scan(code);
    return true;
  }

  flowMatrix<_Storer>(
    flow: 'putaway',
    zebra: env.zebra,
    states: const ['source', 'target', 'qty', 'place', 'tag'],
    actions: {
      ...Operator.commonFlowActions('/v1/work/putaway'),
      ...Operator.codeMatrix(),
      'Cancel': (o) => tapIf(o, 'put.cancel'),
      'Confirm': (o) => tapIf(o, 'put.confirm'),
      'Close the place': (o) => tapIf(o, 'put.back'),
      'Whole tag': (o) => tapIf(o, 'put.whole_tag'),
      'type a smaller quantity, Enter': (o) async {
        if (!o.has('put.confirm')) return false;
        await o.key(LogicalKeyboardKey.backspace);
        await o.type('1');
        await o.enter();
        return true;
      },
      'scan the same place as the source': (o) => scanIf(o, 'RAMPA', {'target', 'qty'}),
      'scan an unknown code': (o) => scanIf(o, 'NIC-TAKE', {'source', 'target', 'qty', 'item'}),
      'scan a new tag before the place': (o) => scanIf(o, 'TG0000000091', {'target'}),
      'scan a tag of another item': (o) => scanIf(o, 'TG0000000026', {'target', 'qty'}),
      'scan goods not on the ramp': (o) => scanIf(o, '8580000000099', {'source'}),
    },
    start: _open,
    reach: (o, state) async {
      if (state == 'source') return o.stage == 'source';
      if (state == 'place') {
        await o.scan('B-05-01');
        return o.stage == 'item';
      }
      if (state == 'tag') {
        await o.scan('TG0000000034');
        await o.scan('A-01-02');
        return o.has('put.whole_tag');
      }
      await o.scan('8580000000001');
      if (state == 'target') return o.stage == 'target';
      await o.scan('A-01-02');
      return o.has('put.confirm');
    },
    finish: (o) => o.finish(),
    checkWritten: (o) => o.checkWritten(0),
  );
}
