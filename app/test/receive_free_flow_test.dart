import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/screens/receive_free.dart';
import 'package:stowmesh_scanner/widgets/scan_bar.dart';

import 'fake_server.dart';
import 'sim_operator.dart';
import 'zebra_screen.dart';

/// Systematic flow of receiving without a document ([flowMatrix]): every action in every state. The lines are
/// collected on the reader and received in one step, so "nothing started is lost" means: lines on the screen are not
/// dropped by Back or ESC without asking, and they are received once.
class _Receiver extends Operator {
  _Receiver(super.tester, super.server, super.hub, super.seed);

  int linesBefore = 0;
  int linesAfterAction = 0;

  bool get onScreen => find.byType(ReceiveFreeScreen).evaluate().isNotEmpty;

  /// From the list's children, not the built cards: on the Zebra screen the cards lie below the fold.
  int get lines {
    final list = find.descendant(of: find.byType(ReceiveFreeScreen), matching: find.byType(ListView));
    if (list.evaluate().isEmpty) return 0;
    final children = (tester.widget<ListView>(list.first).childrenDelegate as SliverChildListDelegate).children;
    return children
        .where((w) => w.key is ValueKey<String> && RegExp(r'^rcf\.line\.\d+$').hasMatch((w.key! as ValueKey<String>).value))
        .length;
  }

  String get stage {
    final f = find.byType(ScanBar);
    if (f.evaluate().isEmpty) return '';
    return switch (tester.widget<ScanBar>(f.first).kind) {
      ScanKind.location => 'place',
      ScanKind.article => 'item',
      ScanKind.count => 'qty',
      _ => '?',
    };
  }

  Set<String> get received => written('receive_free', 0);
  bool get receivedShown => shows('Prijaté — ');

  @override
  Future<void> tap(String key) async {
    final f = find.byKey(Key(key));
    if (f.evaluate().isNotEmpty) {
      await tester.ensureVisible(f.first);
      await tester.pumpAndSettle();
    }
    await super.tap(key);
  }

  /// After the action: collected lines are gone only by "remove", by receiving, or after a question.
  void checkLines() {
    final removed = log.contains('--- Remove the line') || log.contains('--- answer yes');
    final left = onScreen ? lines : 0;
    if (linesBefore > left && received.isEmpty && !removed) {
      violation = '$linesBefore collected lines, $left left — dropped without asking';
    }
  }

  /// The careful receiver: receives what is on the screen (or 5 brake pads onto B-05-01 when nothing is), once.
  Future<bool> finish() async {
    for (var i = 0; i < 60; i++) {
      if (has('ask.no') && !log.last.startsWith('tap rcf.send')) {
        await tap('ask.no'); // a question about leaving: stay, the lines are kept
      } else if (has('ask.yes')) {
        await tap('ask.yes'); // the question "receive N lines?"
      } else if (has('work.retry')) {
        await tap('work.retry');
      } else if (!onScreen) {
        if (received.isNotEmpty) return true;
        await tap('menu.receive_free');
      } else if (received.isNotEmpty && lines == 0) {
        return true;
      } else if (stage == 'qty') {
        await type('5');
        await tap('rcf.add');
      } else if (lines > 0) {
        await tap('rcf.send');
      } else if (stage == 'item') {
        await scan('8580000000001');
      } else if (stage == 'place') {
        await scan('B-05-01');
      } else {
        log.add('?? stage "$stage"');
        return false;
      }
    }
    return false;
  }

  void checkWritten() {
    expect(received, hasLength(1), reason: 'received ${received.length} times\n$report');
    final c = server.commands.firstWhere((c) => received.contains(c['step_id']));
    final sent = (c['receipt_lines'] as List).length;
    expect(sent, greaterThanOrEqualTo(linesAfterAction > 0 ? linesAfterAction : 1),
        reason: '$linesAfterAction lines were on the screen, $sent received\n$report');
    expect(receivedShown, isTrue, reason: 'the screen does not say it was received\n$report');
  }
}

Future<_Receiver> _open(WidgetTester tester) async {
  final server = FakeServer()..userCommands = ['receive_free'];
  final session = newSession(server);
  final hub = ScanHub();
  await session.start();
  await session.connect('http://10.0.0.5:8080', deviceToken);
  await session.login('jano', '1234');
  await tester.pumpWidget(StowmeshApp(session: session, scanner: hub));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(const Key('menu.receive_free')));
  await tester.pumpAndSettle();
  hub.startKeyboard();
  addTearDown(hub.dispose);
  return _Receiver(tester, server, hub, 0);
}

void main() {
  final env = SimEnv(const []);
  if (env.zebra) setUpAll(loadRealFonts);
  Future<bool> tapIf(_Receiver o, String key) async {
    if (!o.enabled(key) || (o.has('ask.yes') && !key.startsWith('ask.'))) return false;
    await o.tap(key);
    return true;
  }

  Future<bool> scanIf(_Receiver o, String code) async {
    if (!o.onScreen || o.has('ask.yes')) return false;
    await o.scan(code);
    return true;
  }

  flowMatrix<_Receiver>(
    flow: 'receive without a document',
    zebra: env.zebra,
    states: const ['place', 'item', 'qty', 'lines', 'question'],
    actions: {
      ...Operator.commonFlowActions('/v1/locations'),
      ...Operator.codeMatrix(),
      'Other place': (o) => tapIf(o, 'rcf.other_place'),
      'Add': (o) => tapIf(o, 'rcf.add'),
      'Remove the line': (o) => tapIf(o, 'rcf.remove.0'),
      'Receive': (o) => tapIf(o, 'rcf.send'),
      'hold Enter': (o) async {
        await o.enter(hold: true);
        return true;
      },
      'answer yes': (o) => tapIf(o, 'ask.yes'),
      'answer no': (o) => tapIf(o, 'ask.no'),
      'scan while asked': (o) async {
        if (!o.has('ask.yes')) return false;
        await o.scanWhileModal('8580000000099', 'the question');
        return true;
      },
      'scan a tag': (o) => scanIf(o, 'TG0000000026'),
      'scan another item': (o) => scanIf(o, '8580000000099'),
      'scan another place': (o) => scanIf(o, 'A-01-02'),
      'scan an unknown code': (o) => scanIf(o, 'NIC-TAKE'),
      'scan a web link': (o) => scanIf(o, 'https://example.com/x'),
    },
    start: _open,
    reach: (o, state) async {
      if (state == 'place') return o.stage == 'place';
      await o.scan('B-05-01');
      if (state == 'item') return o.stage == 'item';
      await o.scan('8580000000001');
      if (state == 'qty') return o.stage == 'qty';
      await o.type('5');
      await o.tap('rcf.add');
      o.linesBefore = o.lines;
      if (state == 'lines') return o.lines == 1;
      await o.tap('rcf.send');
      return o.has('ask.yes');
    },
    checkMove: (o, _) => o.checkLines(),
    finish: (o) async {
      o.linesAfterAction = o.onScreen && !o.receivedShown ? o.lines : 0;
      return o.finish();
    },
    checkWritten: (o) => o.checkWritten(),
  );
}
