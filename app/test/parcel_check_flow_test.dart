import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/screens/parcel_check.dart';

import 'fake_server.dart';
import 'sim_operator.dart';
import 'zebra_screen.dart';

const _sscc = '358000000000000100';

/// Systematic flow of the parcel check ([flowMatrix]): every action in every state. The goods are scanned on the
/// reader and sent in one step, so "nothing started is lost" means: scanned goods are not dropped by Back or ESC
/// without asking, and the check is written once.
class _Checker extends Operator {
  _Checker(super.tester, super.server, super.hub, super.seed);

  int linesBefore = 0;
  int linesAfterAction = 0;

  bool get onCheck => find.byType(ParcelCheckScreen).evaluate().isNotEmpty;
  bool get started => has('pcheck.sscc');
  bool get done => has('pcheck.next') || has('pcheck.clean');
  int get lines => find.byWidgetPredicate((w) => w.key is ValueKey<String> &&
      RegExp(r'^pcheck\.line\.\d+$').hasMatch((w.key! as ValueKey<String>).value)).evaluate().length;
  Set<String> get finished => written('finish_parcel_check', 0);

  String get state => !onCheck
      ? 'home'
      : [done ? 'result' : (started ? 'parcel' : 'label'), if (lines > 0) 'items', if (has('ask.yes')) 'question',
          if (has('work.retry')) 'retry'].join('+');

  /// After the action: scanned goods are gone only by "−"/remove, by the check, or after a question.
  void checkLines() {
    final removed = log.any((l) => l.startsWith('--- Remove') || l.startsWith('--- Minus'));
    final left = onCheck && started && !done ? lines : 0;
    if (linesBefore > left && finished.isEmpty && !removed) {
      violation = '$linesBefore scanned goods, $left left — dropped without asking';
    }
  }

  /// The careful checker: finishes the check of what is scanned (or scans the label and the brake pads), once.
  Future<bool> finish() async {
    for (var i = 0; i < 40; i++) {
      if (has('ask.yes')) {
        await tap('ask.yes');
      } else if (has('work.retry')) {
        await tap('work.retry');
      } else if (finished.isNotEmpty && (!onCheck || done || lines == 0)) {
        return true; // the check is written; a next parcel taken after it is not work in progress
      } else if (!onCheck) {
        await tap('menu.pcheck');
      } else if (!started) {
        await scan(_sscc);
      } else if (lines == 0) {
        await scan('8580000000001');
      } else {
        await tap('pcheck.finish');
      }
    }
    return false;
  }

  void checkWritten() {
    expect(finished, hasLength(1), reason: 'the check was written ${finished.length} times\n$report');
    final c = server.commands.firstWhere((c) => finished.contains(c['step_id']));
    expect((c['counts'] as List).length, greaterThanOrEqualTo(linesAfterAction),
        reason: '$linesAfterAction goods were scanned, ${(c['counts'] as List).length} sent\n$report');
    if (onCheck && started) expect(done, isTrue, reason: 'the screen does not show the result\n$report');
  }
}

Future<_Checker> _open(WidgetTester tester) async {
  final server = FakeServer()
    ..userCommands = ['pick', 'finish_parcel_check']
    ..parcels[_sscc] = {'parcel_id': 7, 'sscc': _sscc, 'status': 'closed', 'content': []}
    ..parcelStock[7] = {40: 3};
  final session = newSession(server);
  final hub = ScanHub();
  await session.start();
  await session.connect('http://10.0.0.5:8080', deviceToken);
  await session.login('jano', '1234');
  await tester.pumpWidget(StowmeshApp(session: session, scanner: hub));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(const Key('menu.pcheck')));
  await tester.pumpAndSettle();
  hub.startKeyboard();
  addTearDown(hub.dispose);
  return _Checker(tester, server, hub, 0);
}

void main() {
  final env = SimEnv(const []);
  if (env.zebra) setUpAll(loadRealFonts);
  Future<bool> tapIf(_Checker o, String key) async {
    if (!o.enabled(key)) return false;
    await o.tap(key);
    return true;
  }

  flowMatrix<_Checker>(
    flow: 'parcel check',
    zebra: env.zebra,
    states: const ['label', 'parcel', 'items', 'question', 'result'],
    actions: {
      ...Operator.commonFlowActions('/v1/work/parcel-checks'),
      'Finish': (o) => tapIf(o, 'pcheck.finish'),
      'Minus': (o) => tapIf(o, 'pcheck.minus.40'),
      'Remove the goods': (o) => tapIf(o, 'pcheck.remove.40'),
      'Another parcel': (o) => tapIf(o, 'pcheck.another'),
      'Next parcel': (o) => tapIf(o, 'pcheck.next'),
      'scan another parcel': (o) async {
        if (!o.onCheck) return false;
        await o.scan('358000000000000117');
        return true;
      },
      'scan an unknown code': (o) async {
        if (!o.onCheck || !o.started) return false;
        await o.scan('NIC-TAKE');
        return true;
      },
      'answer no': (o) => tapIf(o, 'ask.no'),
      'scan while asked': (o) async {
        if (!o.has('ask.yes')) return false;
        await o.scanWhileModal('8580000000099', 'the question');
        return true;
      },
    },
    start: _open,
    reach: (o, state) async {
      if (state == 'label') return !o.started;
      await o.scan(_sscc);
      if (state == 'parcel') return o.started && o.lines == 0;
      if (state == 'question') {
        await o.tap('pcheck.finish');
        return o.has('ask.yes');
      }
      await o.scan('8580000000001');
      o.linesBefore = o.lines;
      if (state == 'items') return o.lines == 1;
      await o.tap('pcheck.finish');
      return o.done;
    },
    checkMove: (o, _) => o.checkLines(),
    finish: (o) async {
      o.linesAfterAction = o.onCheck && o.started && !o.done ? o.lines : 0;
      return o.finish();
    },
    checkWritten: (o) => o.checkWritten(),
  );
}
