import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/screens/receive.dart';
import 'package:stowmesh_scanner/screens/returns.dart';
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/widgets/stow_ui.dart' show CountOf;

import 'fake_server.dart';
import 'review_helpers.dart' show typeOnKeypad;
import 'review_v22_queue_test.dart' show start, message, queueOn;
import 'review_v23_away_test.dart' show SlowServer, settle;

/// Review v24, area 3: the screen is left while its step is on the way and the same work is opened again.
Future<void> say(WidgetTester tester, ScanHub hub, String code) async {
  hub.add(Scan(code, ScanSource.device));
  await settle(tester);
}

Future<void> press(WidgetTester tester, String k) async {
  await tester.ensureVisible(find.byKey(Key(k)).first);
  await tester.pump();
  await tester.tap(find.byKey(Key(k)).first, warnIfMissed: false);
  await settle(tester);
}

bool has(String k) => find.byKey(Key(k)).evaluate().isNotEmpty;

Future<void> leave(WidgetTester tester) async {
  await tester.binding.handlePopRoute();
  await settle(tester);
}

Future<void> openAgain(WidgetTester tester, String doc) async {
  await leave(tester);
  await press(tester, doc);
}

String count(WidgetTester tester, String row) => tester
    .widget<CountOf>(find.descendant(of: find.byKey(Key(row)), matching: find.byType(CountOf)))
    .value;

Future<(SlowServer, ScanHub, Session)> open(WidgetTester tester, List<String> commands, String tile,
    {String? doc, Map<String, int>? offline = queueOn}) async {
  forgetReceivingPlace();
  forgetReturnPlaces();
  final server = SlowServer()
    ..offline = offline
    ..askAfterPick = null
    ..userCommands = commands;
  final (hub, s) = await start(tester, server);
  await press(tester, tile);
  if (doc != null) await press(tester, doc);
  return (server, hub, s);
}

num got(FakeServer server, int line) => num.parse('${server.inboundLines.firstWhere((l) => l['line_id'] == line)['qty_received']}');

void main() {
  const receive = ['receive', 'correct_receipt', 'close_receipt'];
  const returns = ['receive_return', 'create_return', 'cancel_return', 'close_receipt', 'correct_receipt'];

  Future<void> four(WidgetTester tester, ScanHub hub) async {
    await say(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '4');
    await press(tester, 'recv.confirm');
  }

  // A1: the answer comes, the reading after it is lost and the device has no copy (a warehouse without the queue, or
  // the copy went with a step nothing foretells): the receipt still says 0 and takes the same goods again
  for (final how in ['a warehouse without the queue', 'the copy dropped by a take back']) {
    testWidgets('A1 a line written after its receipt was opened again, the reading lost, $how: received once', (tester) async {
      final (server, hub, s) = await open(tester, receive, 'menu.receive',
          doc: 'recv.order.7', offline: how.startsWith('a ware') ? const {'max_steps': 0, 'max_hours': 8} : queueOn);
      await say(tester, hub, 'rampa');
      if (!how.startsWith('a ware')) {
        await four(tester, hub);
        await press(tester, 'recv.undo');
        await press(tester, 'ask.yes');
        expect(got(server, 61), 0);
      }
      final gate = server.gate = Completer<void>();
      await four(tester, hub);
      server.gate = null;
      await openAgain(tester, 'recv.order.7');
      server.unreachable.add('/v1/inbound-orders/7');
      gate.complete();
      await settle(tester);
      server.unreachable.clear();                              // one lost answer, the network is fine again
      final said = message(tester), shown = count(tester, 'recv.line.61');
      if (num.parse(shown) == 0) await four(tester, hub);      // the screen says nothing was received
      await tester.pumpAndSettle();
      expect(got(server, 61), 4, reason: 'shown: $shown, said: $said, then: ${message(tester)}');
      expect(s.unsent, null);
    });
  }

  Future<void> oneBack(WidgetTester tester, ScanHub hub) async {
    await say(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '1');
    for (final k in ['ret.cond.sellable', 'ret.reason.WRONG_PART', 'ret.confirm']) {
      await press(tester, k);
    }
  }

  testWidgets('A2 goods of a return written after it was opened again, the reading lost: received once', (tester) async {
    final (server, hub, s) = await open(tester, returns, 'menu.returns', doc: 'ret.order.5');
    await oneBack(tester, hub);
    final gate = server.gate = Completer<void>();
    await say(tester, hub, 'RAMPA');
    expect(server.held, ['receive_return']);
    server.gate = null;
    await openAgain(tester, 'ret.order.5');
    server.unreachable.add('/v1/inbound-orders/5');
    gate.complete();
    await settle(tester);
    server.unreachable.clear();
    final said = message(tester);
    if (find.textContaining('1 / 2', skipOffstage: false).evaluate().isEmpty) await oneBack(tester, hub);
    await tester.pumpAndSettle();
    expect(num.parse('${server.returnLines[5]!.firstWhere((l) => l['item_id'] == 40)['qty_received']}'), 1,
        reason: 'said: $said, then: ${message(tester)}');
    expect(s.unsent, null);
  });

  // A3: held back once, the quantity stays in the field: one more press of Confirm (a glove, slow Wi-Fi) sends it
  testWidgets('A3 the same line held back, Confirm pressed again without a new scan: received once', (tester) async {
    final (server, hub, _) = await open(tester, receive, 'menu.receive', doc: 'recv.order.7');
    await say(tester, hub, 'rampa');
    final gate = server.gate = Completer<void>();
    await four(tester, hub);
    server.gate = null;
    await openAgain(tester, 'recv.order.7');
    await four(tester, hub);                                   // the receipt says 0: entered again, held back
    expect(message(tester), startsWith('Neodoslané'));
    gate.complete();
    await tester.pump(const Duration(milliseconds: 300));
    final shown = count(tester, 'recv.line.61');
    if (has('recv.confirm')) await press(tester, 'recv.confirm');
    await tester.pumpAndSettle();
    expect(got(server, 61), 4, reason: 'shown: $shown, said: ${message(tester)}');
  });

  // A4: lent and left; the lending screen opened again has nothing that shows the loan of the screen left
  testWidgets('A4 a loan written after its screen was left and opened again: the person learns it, one piece is lent once', (tester) async {
    final (server, hub, s) = await open(tester, ['lend', 'return_loan'], 'menu.loans');
    final before = server.sent('lend').length;
    Future<void> lend() async {
      if (!has('loan.lend')) return;
      await press(tester, 'loan.lend');
      await say(tester, hub, 'OS-42');
      await say(tester, hub, 'A-01-02');
      await say(tester, hub, '8580000000001');
    }

    await lend();
    final gate = server.gate = Completer<void>();
    await press(tester, 'loan.confirm');
    expect(server.held, ['lend'], reason: 'said: ${message(tester)}');
    server.gate = null;
    await leave(tester);
    await lend();
    gate.complete();
    await settle(tester);
    final said = message(tester);
    if (said == null || !said.contains('BRZ')) await press(tester, 'loan.confirm');
    await tester.pumpAndSettle();
    expect(server.sent('lend').length - before, 1, reason: 'said: $said, then: ${message(tester)}, ${s.notice}');
  });

  // the answer never came: the older loan is found written at the first Confirm, a second press must not lend again
  testWidgets('a loan whose answer was lost, its screen left and the same entered again: Confirm twice lends once', (tester) async {
    final (server, hub, s) = await open(tester, ['lend', 'return_loan'], 'menu.loans');
    Set<Object?> steps() => {for (final b in server.sent('lend')) b['step_id']};
    Future<void> lend() async {
      await press(tester, 'loan.lend');
      await say(tester, hub, 'OS-42');
      await say(tester, hub, 'A-01-02');
      await say(tester, hub, '8580000000001');
      await press(tester, 'loan.confirm');
    }

    server.loseNextAnswer = true;
    await lend();
    expect(s.unsent?.step.command, 'lend', reason: 'said: ${message(tester)}');
    await leave(tester);
    await lend();
    final said = message(tester);
    expect(said, startsWith('Neodoslané'));
    expect(steps().length, 1);
    if (has('loan.confirm')) await press(tester, 'loan.confirm');
    await tester.pumpAndSettle();
    expect(steps().length, 1, reason: 'said: $said, then: ${message(tester)}');
  });

  // away simulator, seed 191808: the goods chosen while the screen did not count the step of the screen left, its answer
  // comes under the typed quantity: that was meant for what the screen said before
  Future<void> line(WidgetTester tester, ScanHub hub) async {
    await say(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '4');
  }

  Future<void> back(WidgetTester tester, ScanHub hub) async {
    await say(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '1');
    for (final k in ['ret.cond.sellable', 'ret.reason.WRONG_PART']) {
      await press(tester, k);
    }
  }

  Future<void> move(WidgetTester tester, ScanHub hub) async {
    await press(tester, 'put.row.201');
    await say(tester, hub, 'B-05-01');
    await typeOnKeypad(tester, '4');
  }

  for (final (command, tile, doc, commands, choose, confirm, pieces) in [
    ('receive', 'menu.receive', 'recv.order.7', receive, line, 'recv.confirm', 4),
    ('receive_return', 'menu.returns', 'ret.order.5', returns, back, 'ret.confirm', 1),
    ('putaway', 'menu.putaway', null, const ['putaway', 'tag_move'], move, 'put.confirm', 4),
  ]) {
    for (final lost in [false, true]) {
      testWidgets('A5 $command: the answer of the screen left ${lost ? 'is lost' : 'comes'} under the quantity typed again: written once', (tester) async {
        final (server, hub, s) = await open(tester, commands, tile, doc: doc);
        num booked() => switch (command) {
              'receive' => got(server, 61),
              'receive_return' => num.parse('${server.returnLines[5]!.firstWhere((l) => l['item_id'] == 40)['qty_received']}'),
              _ => 10 - num.parse('${server.stock.firstWhere((x) => x['stock_id'] == 201)['qty']}'),
            };
        if (command == 'receive') await say(tester, hub, 'rampa');
        final gate = server.gate = Completer<void>();
        await choose(tester, hub);
        await press(tester, confirm);
        if (command == 'receive_return') await say(tester, hub, 'RAMPA');
        expect(server.held, [command], reason: 'said: ${message(tester)}');
        server.gate = null;
        await openAgain(tester, doc ?? tile);
        await choose(tester, hub);
        expect(has(confirm), true);
        server.answersLost = lost;
        gate.complete();
        await settle(tester);
        final said = message(tester);
        server.answersLost = false;
        if (has(confirm)) await press(tester, confirm);
        await settle(tester);
        await tester.pump(const Duration(seconds: 31));          // the queue sends the lost one again
        await tester.pumpAndSettle();
        expect(booked(), pieces, reason: 'said: $said, then: ${message(tester)}, queue ${s.queue.length}');
        expect(said, startsWith('Neodoslané. ${lost ? 'Najprv musí prejsť starší krok' : 'Starší krok už prešiel'}'));
        expect(said, contains('$pieces '));
      });
    }
  }

  testWidgets('A6 a return: the answer of the screen left comes while the place is being read: received once', (tester) async {
    final (server, hub, _) = await open(tester, returns, 'menu.returns', doc: 'ret.order.5');
    await back(tester, hub);
    await press(tester, 'ret.confirm');
    final gate = server.gate = Completer<void>();
    await say(tester, hub, 'RAMPA');
    server.gate = null;
    await openAgain(tester, 'ret.order.5');
    forgetReturnPlaces();
    await back(tester, hub);
    await press(tester, 'ret.confirm');                        // asks for the place
    hub.add(Scan('RAMPA', ScanSource.device));
    gate.complete();
    await settle(tester);
    final said = message(tester);
    await tester.pumpAndSettle();
    expect(num.parse('${server.returnLines[5]!.firstWhere((l) => l['item_id'] == 40)['qty_received']}'), 1, reason: 'said: $said');
    expect(said, startsWith('Neodoslané. Starší krok už prešiel'));
  });

  // the same in Batch move: a counted row of the ramp stayed with its quantity after it was held back, or was read before
  // the older move was written
  for (final early in [true, false]) {
    testWidgets('pieces moved in a batch, the screen left before the answer and the same entered again, '
        '${early ? 'written before MOVE' : 'MOVE pressed twice'}: moved once', (tester) async {
      final (server, hub, _) = await open(tester, ['putaway', 'tag_move'], 'menu.putaway');
      server.moveToPlaces = true;
      Set<Object?> steps() => {for (final b in server.sent('putaway')) b['step_id']};
      Future<void> count() async {
        await press(tester, 'put.batch');
        await say(tester, hub, 'A-01-02');
        await say(tester, hub, '8580000000001');
        await tester.enterText(find.byKey(const Key('ts.row_qty')), '4');
        await tester.pump();
      }

      final gate = server.gate = Completer<void>();
      await count();
      await press(tester, 'ts.move');
      expect(server.held, ['putaway'], reason: 'said: ${message(tester)}');
      server.gate = null;
      await leave(tester);
      await count();
      if (!early) await press(tester, 'ts.move');
      final first = message(tester);
      gate.complete();
      await settle(tester);
      final said = early ? message(tester) : first;
      if (has('ts.move')) await press(tester, 'ts.move');
      await tester.pumpAndSettle();
      expect(steps().length, 1, reason: 'said: $said, then: ${message(tester)}');
      expect(said, startsWith('Neodoslané'));
    });
  }
}
