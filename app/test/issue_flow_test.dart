import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/screens/issue.dart';

import 'fake_server.dart';
import 'sim_operator.dart';
import 'zebra_screen.dart';

/// Systematic flow of the issue without a document ([flowMatrix]): every action in every state. The lines are
/// collected on the reader and sent in one step, so "nothing started is lost" means: lines on the screen are not
/// dropped by Back or ESC without asking, and they are issued once.
class _Issuer extends Operator {
  _Issuer(super.tester, super.server, super.hub, super.seed);

  /// Lines on the screen when the action came (what the person collected and must not lose silently).
  int linesBefore = 0;
  int linesAfterAction = 0;

  /// After the action: collected lines are gone only by "remove", by the issue, or after a question.
  void checkLines() {
    final removed = log.contains('--- Remove the line');
    final left = onIssue ? lines : 0;
    if (linesBefore > left && issued.isEmpty && !removed) {
      violation = '$linesBefore collected lines, $left left — dropped without asking';
    }
  }

  bool get onIssue => find.byType(IssueScreen).evaluate().isNotEmpty;

  /// From the list's children, not the built cards: on the Zebra screen the cards lie below the fold and are not built.
  int get lines {
    final list = find.descendant(of: find.byType(IssueScreen), matching: find.byType(ListView));
    if (list.evaluate().isEmpty) return 0;
    final children = (tester.widget<ListView>(list.first).childrenDelegate as SliverChildListDelegate).children;
    return children
        .where((w) => w.key is ValueKey<String> && RegExp(r'^iss\.line\.\d+$').hasMatch((w.key! as ValueKey<String>).value))
        .length;
  }

  Set<String> get issued => written('issue_stock', 0);

  String get stage => switch (prompt) {
        'Naskenuj miesto, odkiaľ tovar berieš' => 'place',
        'Naskenuj artikel' => 'item',
        'Koľko' => 'qty',
        final p => p,
      };

  String get state => !onIssue
      ? 'home'
      : [stage, if (lines > 0) 'lines', if (has('ask.yes')) 'question', if (has('work.retry')) 'retry'].join('+');

  bool get reasonChosen {
    final f = find.byKey(const Key('iss.reason.DAMAGED'));
    return f.evaluate().isNotEmpty && tester.widget<ChoiceChip>(f).selected;
  }

  /// The careful issuer: issues what is on the screen (or 2 brake pads from B-05-01 when nothing is), once.
  Future<bool> finish() async {
    for (var i = 0; i < 60; i++) {
      if (has('ask.yes')) {
        await tap('ask.yes');
      } else if (has('work.retry')) {
        await tap('work.retry');
      } else if (!onIssue) {
        if (issued.isNotEmpty) return true;
        await tap('menu.issue');
      } else if (issued.isNotEmpty && lines == 0) {
        return true;
      } else if (stage == 'qty') {
        await type('2');
        await tap('iss.add');
      } else if (lines > 0) {
        if (!reasonChosen) await tap('iss.reason.DAMAGED');
        await tap('iss.send');
      } else if (stage == 'item') {
        await scan('8580000000001');
      } else if (stage == 'place') {
        await scan('B-05-01');
      } else {
        log.add('?? prompt "$prompt"');
        return false;
      }
    }
    return false;
  }

  void checkWritten() {
    expect(issued, hasLength(1), reason: 'issued ${issued.length} times\n$report');
    final c = server.commands.firstWhere((c) => issued.contains(c['step_id']));
    final sent = (c['issue_lines'] as List).length;
    expect(sent, greaterThanOrEqualTo(linesAfterAction > 0 ? linesAfterAction : 1),
        reason: '$linesAfterAction lines were on the screen, $sent issued\n$report');
    expect(shows('Vydané — '), isTrue, reason: 'the screen does not say it was issued\n$report');
  }
}

Future<_Issuer> _open(WidgetTester tester) async {
  final server = FakeServer()..userCommands = ['issue_stock'];
  final session = newSession(server);
  final hub = ScanHub();
  await session.start();
  await session.connect('http://10.0.0.5:8080', deviceToken);
  await session.login('jano', '1234');
  await tester.pumpWidget(StowmeshApp(session: session, scanner: hub));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(const Key('menu.issue')));
  await tester.pumpAndSettle();
  hub.startKeyboard();
  addTearDown(hub.dispose);
  return _Issuer(tester, server, hub, 0);
}

void main() {
  final env = SimEnv(const []);
  if (env.zebra) setUpAll(loadRealFonts);
  const states = ['place', 'item', 'qty', 'lines', 'question'];
  Future<bool> tapIf(_Issuer o, String key) async {
    if (!o.enabled(key)) return false;
    await o.tap(key);
    return true;
  }

  flowMatrix<_Issuer>(
    flow: 'issue',
    zebra: env.zebra,
    states: states,
    actions: {
      ...Operator.commonFlowActions('/v1/issue-reasons'),
      ...Operator.codeMatrix(place: 'B-05-01'),
      'Other place': (o) => tapIf(o, 'iss.other_place'),
      'Remove the line': (o) => tapIf(o, 'iss.remove.0'),
      'Issue without a reason': (o) async {
        if (!o.enabled('iss.send') || o.reasonChosen) return false;
        await o.tap('iss.send');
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
      if (state == 'place') return o.stage == 'place';
      await o.scan('B-05-01');
      if (state == 'item') return o.stage == 'item';
      await o.scan('8580000000001');
      if (state == 'qty') return o.stage == 'qty';
      await o.type('2');
      await o.tap('iss.add');
      o.linesBefore = o.lines;
      if (state == 'lines') return o.lines == 1;
      await o.tap('iss.reason.DAMAGED');
      await o.tap('iss.send');
      return o.has('ask.yes');
    },
    checkMove: (o, _) => o.checkLines(),
    finish: (o) async {
      o.linesAfterAction = o.onIssue && !o.shows('Vydané — ') ? o.lines : 0;
      return o.finish();
    },
    checkWritten: (o) => o.checkWritten(),
  );
}
