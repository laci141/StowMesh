import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/screens/pick_order.dart';
import 'package:stowmesh_scanner/screens/receive.dart';
import 'package:stowmesh_scanner/screens/receive_free.dart';
import 'package:stowmesh_scanner/screens/returns.dart';
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/steps.dart';
import 'package:stowmesh_scanner/widgets/stow_ui.dart' show CountOf;

import 'count_offline_test.dart' show waitForQueue;
import 'fake_server.dart';
import 'review_helpers.dart' show typeOnKeypad;
import 'review_v22_queue_test.dart' show start, scan, tap, message, queueOn;

/// Review v23 (A2, A5): the screen is left while its step is on the way and the same work is opened again.
void main() {
  Future<(SlowServer, ScanHub, Session)> open(WidgetTester tester, List<String> commands, String tile, [String? doc]) async {
    forgetReceivingPlace();
    forgetReturnPlaces();
    final server = SlowServer()
      ..offline = queueOn
      ..askAfterPick = null
      ..userCommands = commands;
    final (hub, s) = await start(tester, server);
    await tap(tester, tile);
    if (doc != null) await tap(tester, doc);
    return (server, hub, s);
  }

  const receive = ['receive', 'correct_receipt', 'close_receipt'];

  Future<void> four(WidgetTester tester, ScanHub hub) async {
    await scan(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '4');
    await tester.tap(find.byKey(const Key('recv.confirm')));
    await settle(tester);
  }

  Future<void> reopen(WidgetTester tester, String doc) async {
    await tester.binding.handlePopRoute();
    await settle(tester);
    await tester.tap(find.byKey(Key(doc)));
    await settle(tester);
  }

  testWidgets('W1 the line on the way, the receipt opened again: the person who believes the screen does not receive it twice',
      (tester) async {
    final (server, hub, _) = await open(tester, receive, 'menu.receive', 'recv.order.7');
    await scan(tester, hub, 'rampa');
    final gate = server.gate = Completer<void>();
    await four(tester, hub);
    await reopen(tester, 'recv.order.7');
    gate.complete();
    server.gate = null;
    await tester.pumpAndSettle();
    final shown = tester.widget<CountOf>(find.descendant(of: find.byKey(const Key('recv.line.61')), matching: find.byType(CountOf))).value;
    if (shown == '0') await four(tester, hub);                // it says nothing was received
    await tester.pumpAndSettle();
    expect('${server.inboundLines.firstWhere((l) => l['line_id'] == 61)['qty_received']}', startsWith('4'));
  });

  testWidgets('W2 the answer of the line lost after the receipt was opened again: it waits in the queue and is in the total',
      (tester) async {
    final (server, hub, s) = await open(tester, receive, 'menu.receive', 'recv.order.7');
    await scan(tester, hub, 'rampa');
    final gate = server.gate = Completer<void>();
    await four(tester, hub);
    await reopen(tester, 'recv.order.7');
    server.commandsDown = true;
    gate.complete();
    server.gate = null;
    await settle(tester);
    expect(s.queue.waiting, 1);
    final shown = tester.widget<CountOf>(find.descendant(of: find.byKey(const Key('recv.line.61')), matching: find.byType(CountOf))).value;
    server.commandsDown = false;
    await s.flushQueue();
    await tester.pumpAndSettle();
    expect(shown, '4');
  });

  for (final again in [false, true]) {
    testWidgets('W3 a line refused after its receipt was left${again ? ' and opened again' : ''}: the person learns it', (tester) async {
      final (server, hub, s) = await open(tester, receive, 'menu.receive', 'recv.order.7');
      await scan(tester, hub, 'rampa');
      final gate = server.gate = Completer<void>();
      await four(tester, hub);
      if (again) {
        await reopen(tester, 'recv.order.7');
      } else {
        await tester.binding.handlePopRoute();
        await settle(tester);
      }
      server.refuseNext = ('receive', 'over_receipt', 'Prijaté nad objednané');
      gate.complete();
      server.gate = null;
      await tester.pumpAndSettle();
      expect(server.inboundLines.firstWhere((l) => l['line_id'] == 61)['qty_received'], anyOf('0', '0.000'));
      expect(s.queue.refused, hasLength(1), reason: 'notice: ${s.notice}, unsent: ${s.unsent?.step.command}, said: ${message(tester)}');
    });
  }

  testWidgets('W4 the move on the way, Move opened again: the goods are not offered a second time', (tester) async {
    final (server, hub, s) = await open(tester, ['putaway', 'tag_move'], 'menu.putaway');
    await tap(tester, 'put.row.202');
    await scan(tester, hub, 'B-05-01');
    final gate = server.gate = Completer<void>();
    await tester.tap(find.byKey(const Key('put.confirm')));
    await settle(tester);
    expect(server.held, ['putaway']);
    await tester.binding.handlePopRoute();
    await settle(tester);
    await tester.tap(find.byKey(const Key('menu.putaway')));
    await settle(tester);
    gate.complete();
    server.gate = null;
    await tester.pumpAndSettle();
    expect(server.sent('putaway'), hasLength(1));
    expect(find.byKey(const Key('put.row.202'), skipOffstage: false), findsNothing, reason: 'said: ${message(tester)}');
    expect((s.unsent, s.notice), (null, null));
  });

  // ---------------------------------------------------------------- the screen left while its step is on the way
  Future<(SlowServer, ScanHub, Session)> onTheWay(WidgetTester tester, String tile, String doc, List<String> commands,
      Future<void> Function(ScanHub hub) work, String command) async {
    forgetReceivingPlace();
    forgetReturnPlaces();
    final server = SlowServer()
      ..offline = queueOn
      ..userCommands = commands;
    final (hub, s) = await start(tester, server);
    await tap(tester, tile);
    await tap(tester, doc);
    final gate = server.gate = Completer<void>();
    await work(hub);
    expect(server.held, [command]);
    await tester.binding.handlePopRoute();                    // back to the list and into the document again
    await settle(tester);
    expect(find.byKey(Key(doc)), findsOneWidget);
    await tester.tap(find.byKey(Key(doc)));
    await settle(tester);
    gate.complete();                                          // only now the step comes to the server
    server.gate = null;
    await tester.pumpAndSettle();
    expect(server.sent(command), hasLength(1));
    return (server, hub, s);
  }

  testWidgets('L1 a receipt left and opened again while its line is on the way: the line is in its total', (tester) async {
    final (server, _, s) = await onTheWay(tester, 'menu.receive', 'recv.order.7', ['receive', 'correct_receipt', 'close_receipt'],
        (hub) async {
      await scan(tester, hub, 'rampa');
      await scan(tester, hub, '8580000000001');
      await typeOnKeypad(tester, '4');
      await tester.tap(find.byKey(const Key('recv.confirm')));
      await settle(tester);
    }, 'receive');
    expect('${server.inboundLines.firstWhere((l) => l['line_id'] == 61)['qty_received']}', startsWith('4'));
    final line = find.byKey(const Key('recv.line.61'));
    expect(line, findsOneWidget);
    expect(tester.widget<CountOf>(find.descendant(of: line, matching: find.byType(CountOf))).value, '4',
        reason: 'said: ${message(tester)}');
    expect((s.unsent, s.notice), (null, null));
  });

  testWidgets('L2 a return left and opened again while its goods are on the way: they are in its total', (tester) async {
    final (server, _, s) = await onTheWay(tester, 'menu.returns', 'ret.order.5',
        ['receive_return', 'create_return', 'cancel_return', 'close_receipt', 'correct_receipt'], (hub) async {
      await scan(tester, hub, '8580000000001');
      await typeOnKeypad(tester, '2');
      await tap(tester, 'ret.cond.sellable');
      await tap(tester, 'ret.reason.WRONG_PART');
      await tap(tester, 'ret.confirm');
      hub.add(Scan('RAMPA', ScanSource.device));
      await settle(tester);
    }, 'receive_return');
    final got = server.returnLines[5]!.firstWhere((l) => l['item_id'] == 40);
    expect('${got['qty_received']}', startsWith('2'));
    expect(find.textContaining('2 / 2'), findsWidgets, reason: [
      'said: ${message(tester)}',
      for (final x in tester.widgetList<Text>(find.byType(Text))) '${x.data}',
    ].join(' | '));
    expect((s.unsent, s.notice), (null, null));
  });

  testWidgets('L3 a screen left while its step is on the way, the step written: the home screen does not call it unknown', (tester) async {
    forgetReceivingPlace();
    final server = SlowServer()
      ..offline = queueOn
      ..userCommands = ['receive', 'correct_receipt', 'close_receipt'];
    final (hub, s) = await start(tester, server);
    await tap(tester, 'menu.receive');
    await tap(tester, 'recv.order.7');
    await scan(tester, hub, 'rampa');
    await scan(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '4');
    final gate = server.gate = Completer<void>();
    await tester.tap(find.byKey(const Key('recv.confirm')));
    await settle(tester);
    await tester.binding.handlePopRoute();
    await settle(tester);
    await tester.binding.handlePopRoute();
    await settle(tester);
    gate.complete();
    await tester.pumpAndSettle();
    expect(server.sent('receive'), hasLength(1));
    expect((s.unsent, s.notice), (null, null));
  });

  // ---------------------------------------------------------------- the other screens (review v23, part C)
  Future<void> goneFromOutside(WidgetTester tester, ScanHub hub, Session s) async {
    await tester.pumpWidget(const SizedBox());
    await tester.pumpWidget(StowmeshApp(session: s, scanner: hub));
    await settle(tester);
  }

  Future<void> leaveAndOpen(WidgetTester tester, String tile) async {
    await tester.binding.handlePopRoute();
    await settle(tester);
    await tester.tap(find.byKey(Key(tile)).first);
    await settle(tester);
  }

  for (final refuse in [false, true]) {
    final how = refuse ? 'refused: it is in "Not through"' : 'written: it is counted';
    testWidgets('C1 a count on the way, its place opened again, $how', (tester) async {
      final (server, hub, s) = await open(tester, ['count_scan', 'finish_location'], 'menu.count');
      server.countCodes = ['8580000000001'];
      await scan(tester, hub, 'A-01-02');
      await scan(tester, hub, '8580000000001');
      await typeOnKeypad(tester, '5');
      final gate = server.gate = Completer<void>();
      await tester.tap(find.byKey(const Key('count.confirm')));
      await settle(tester);
      expect(server.held, ['count_scan']);
      await tester.binding.handlePopRoute();
      await settle(tester);
      if (find.byKey(const Key('menu.count')).evaluate().isNotEmpty) await tester.tap(find.byKey(const Key('menu.count')));
      await settle(tester);
      hub.add(const Scan('A-01-02', ScanSource.device));
      await settle(tester);
      if (refuse) server.refuseNext = ('count_scan', 'bad_state', 'Miesto je uzavreté');
      gate.complete();
      server.gate = null;
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('count.done.40')), refuse ? findsNothing : findsOneWidget, reason: 'said: ${message(tester)}');
      expect(s.queue.refused.map((q) => q.refused!['code']), refuse ? ['bad_state'] : isEmpty);
      expect((s.unsent, s.notice), (null, null));
    });

    testWidgets('C2 a pick on the way, the order opened again, ${refuse ? how : 'written: not offered again'}', (tester) async {
      final (server, hub, s) = await open(tester, FakeServer().userCommands, 'menu.pick');
      server.pickCodes = ['A-01-02', '8580000000001'];
      await tester.tap(find.text('A-01-02').first);
      await tester.pumpAndSettle();
      await scan(tester, hub, '000000000000000123');
      await scan(tester, hub, 'A-01-02');
      await scan(tester, hub, '8580000000001');
      final gate = server.gate = Completer<void>();
      await tester.tap(find.byKey(const Key('pick.confirm')));
      await settle(tester);
      expect(server.held, ['pick']);
      await tester.binding.handlePopRoute();
      await settle(tester);
      expect(find.byType(PickOrderScreen), findsOneWidget);    // Back waits for the answer, the screen goes only from outside
      await goneFromOutside(tester, hub, s);
      await tester.tap(find.byKey(const Key('menu.pick')));
      await settle(tester);
      await tester.tap(find.text('A-01-02').first);
      await settle(tester);
      if (refuse) server.refuseNext = ('pick', 'task_closed', 'Úloha je už uzavretá');
      gate.complete();
      server.gate = null;
      await tester.pumpAndSettle();
      expect(server.pickedQty[7], refuse ? null : 2);
      expect(find.text('Doklad VY-001 je vychystaný'), refuse ? findsNothing : findsWidgets, reason: 'said: ${message(tester)}');
      expect(s.queue.refused.map((q) => q.refused!['code']), refuse ? ['task_closed'] : isEmpty);
      expect((s.unsent, s.notice), (null, null));
    });

    testWidgets('C3 a receipt without a document on the way, its screen left, $how', (tester) async {
      final (server, hub, s) = await open(tester, ['receive_free'], 'menu.receive_free');
      await scan(tester, hub, 'B-05-01');
      await scan(tester, hub, '8580000000001');
      await typeOnKeypad(tester, '5');
      await tap(tester, 'rcf.add');
      await tap(tester, 'rcf.send');
      final gate = server.gate = Completer<void>();
      await tester.pump(const Duration(seconds: 1));
      await tester.tap(find.byKey(const Key('ask.yes')));
      await settle(tester);
      expect(server.held, ['receive_free']);
      await tester.binding.handlePopRoute();
      await settle(tester);
      expect(find.byType(ReceiveFreeScreen), findsOneWidget);
      await goneFromOutside(tester, hub, s);
      if (refuse) server.refuseNext = ('receive_free', 'bad_state', 'Miesto je zablokované');
      gate.complete();
      server.gate = null;
      await tester.pumpAndSettle();
      expect(server.sent('receive_free'), hasLength(refuse ? 0 : 1));
      expect(s.queue.refused.map((q) => q.refused!['code']), refuse ? ['bad_state'] : isEmpty);
      expect((s.unsent, s.notice), (null, null));
    });

    testWidgets('C4 a label moved by the series on the way, the series opened again, $how', (tester) async {
      final (server, hub, s) = await open(tester, ['putaway', 'tag_move'], 'menu.putaway');
      await tap(tester, 'put.batch');
      await scan(tester, hub, 'A-01-02');
      final gate = server.gate = Completer<void>();
      hub.add(const Scan('TG0000000034', ScanSource.device));
      await settle(tester);
      expect(server.held, ['tag_move']);
      await leaveAndOpen(tester, 'put.batch');
      if (refuse) server.refuseNext = ('tag_move', 'bad_state', 'Miesto je zablokované');
      gate.complete();
      server.gate = null;
      await tester.pumpAndSettle();
      expect(server.tagParents['TG0000000034'] == 101, !refuse);
      expect(s.queue.refused.map((q) => q.refused!['code']), refuse ? ['bad_state'] : isEmpty);
      expect((s.unsent, s.notice), (null, null));
      await tester.binding.handlePopRoute();                   // the ramp under it does not offer the moved label
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('put.row.202'), skipOffstage: false), refuse ? findsOneWidget : findsNothing);
    });

    testWidgets('W5 a line on the way set aside by the next one, ${refuse ? 'refused: "Not through" says why' : 'written: it waits nowhere'}',
        (tester) async {
      final (server, hub, s) = await open(tester, receive, 'menu.receive', 'recv.order.7');
      await scan(tester, hub, 'rampa');
      final gate = server.gate = Completer<void>();
      await four(tester, hub);
      server.gate = null;                                      // only the first one is slow
      await reopen(tester, 'recv.order.7');
      hub.add(const Scan('8580000000099', ScanSource.device));
      await settle(tester);
      await typeOnKeypad(tester, '1');
      await tester.tap(find.byKey(const Key('recv.confirm')));
      await settle(tester);
      expect(s.queue.refused.single.refused!['code'], 'set_aside');
      if (refuse) server.refuseNext = ('receive', 'over_receipt', 'Prijaté nad objednané');
      gate.complete();
      await tester.pumpAndSettle();
      expect(s.queue.refused.map((q) => q.refused!['code']), refuse ? ['over_receipt'] : isEmpty);
      final shown = tester.widget<CountOf>(find.descendant(of: find.byKey(const Key('recv.line.61')), matching: find.byType(CountOf))).value;
      expect(shown, refuse ? '0' : '4');
      expect((s.unsent, s.notice), (null, null));
    });
  }

  /// Five are counted, three more are added and stay on the way; the place is opened again (capability review 448), loose
  /// or in a label (450).
  for (final (how, code, key) in [
    for (final how in ['on the way', 'its answer lost', 'written while the same three are typed'])
      for (final (code, key) in [('8580000000001', '40'), ('TG0000000026', 'TG0000000026')]) (how, code, key),
  ]) {
    testWidgets('C22 pieces of $key added to a count, the place left and opened again, the first addition $how: they are added once', (tester) async {
      final (server, hub, s) = await open(tester, ['count_scan', 'finish_location'], 'menu.count');
      server.countCodes = [code];
      Set<Object?> ids() => {for (final c in server.sent('count_scan')) c['step_id']};
      Future<void> three() async {
        hub.add(Scan(code, ScanSource.device));
        await settle(tester);
        await typeOnKeypad(tester, '3');
      }

      Future<void> add() async {
        if (find.byKey(const Key('count.add')).evaluate().isEmpty) return;
        await tester.tap(find.byKey(const Key('count.add')));
        await settle(tester);
      }

      await scan(tester, hub, 'A-01-02');
      await scan(tester, hub, code);
      await typeOnKeypad(tester, '5');
      await tap(tester, 'count.confirm');
      expect(ids(), hasLength(1));
      await three();
      final gate = server.gate = Completer<void>();
      await add();
      expect(server.held, ['count_scan']);
      await tester.binding.handlePopRoute();
      await settle(tester);
      if (find.byKey(const Key('menu.count')).evaluate().isNotEmpty) await tester.tap(find.byKey(const Key('menu.count')));
      await settle(tester);
      hub.add(const Scan('A-01-02', ScanSource.device));
      await settle(tester);
      await three();                                           // the person still sees 5
      String? held;
      if (how == 'on the way') {
        await add();
        held = message(tester);
      }
      server.answersLost = how == 'its answer lost';
      gate.complete();
      server.gate = null;
      await settle(tester);
      server.answersLost = false;
      await waitForQueue(tester);
      await tester.pumpAndSettle();
      final said = message(tester);
      await add();                                             // one more press, nothing scanned or typed
      await tester.pumpAndSettle();
      expect(ids(), hasLength(2), reason: 'said: $held, then $said; counted ${[for (final e in server.entries) '${e['tag_code'] ?? e['item_id']}: ${e['qty_counted']}']}');
      expect(held ?? message(tester), startsWith(held == null ? 'Neodoslané. Starší krok už prešiel: 3 ' : 'Neodoslané. Najprv musí prejsť starší krok'));
      expect(find.byKey(const Key('count.add')), findsNothing);
      expect(find.descendant(of: find.byKey(Key('count.done.$key')), matching: find.textContaining('8 ')), findsOneWidget);
      expect((s.unsent, s.notice), (null, null));
      await three();                                           // really three more: chosen again, the new total is seen
      await add();
      await tester.pumpAndSettle();
      expect(ids(), hasLength(3));
    });
  }

  /// The older addition may come to the server only after it was asked about, or a colleague adds: the total is 8, the
  /// screen shows 5 (capability review 450).
  for (final (code, key) in [('8580000000001', '40'), ('TG0000000026', 'TG0000000026')]) {
    testWidgets('C23 pieces of $key added to a total changed meanwhile: refused, and one more press does not add them', (tester) async {
      final (server, hub, _) = await open(tester, ['count_scan', 'finish_location'], 'menu.count');
      await scan(tester, hub, 'A-01-02');
      await scan(tester, hub, code);
      await typeOnKeypad(tester, '5');
      await tap(tester, 'count.confirm');
      await scan(tester, hub, code);
      await typeOnKeypad(tester, '3');
      final entry = server.entries.firstWhere((e) => '${e['tag_code'] ?? e['item_id']}' == key)..['qty_counted'] = '8';
      await tap(tester, 'count.add');
      expect(message(tester), startsWith('Medzitým zadal niekto iný'));
      if (find.byKey(const Key('count.add')).evaluate().isNotEmpty) await tap(tester, 'count.add');
      expect(num.parse('${entry['qty_counted']}'), 8);
      expect(find.byKey(const Key('count.add')), findsNothing);
      expect(find.descendant(of: find.byKey(Key('count.done.$key')), matching: find.textContaining('8 ')), findsOneWidget);
    });
  }

  String lent(WidgetTester tester) => tester
      .widget<CountOf>(find.descendant(of: find.byKey(const Key('loan.80')), matching: find.byType(CountOf)))
      .value;

  /// One of the two lent pieces goes back, its step stays on the way and the person presses Back.
  Future<(SlowServer, ScanHub, Session, Completer<void>)> loanOnTheWay(WidgetTester tester) async {
    final (server, hub, s) = await open(tester, ['lend', 'return_loan'], 'menu.loans', 'loan.80');
    await tester.enterText(find.byKey(const Key('loan.return_qty')), '1');
    final gate = server.gate = Completer<void>();
    hub.add(const Scan('A-01-02', ScanSource.device));        // [scan] would wait until the step times out
    await settle(tester);
    expect(server.held, ['return_loan']);
    await tester.binding.handlePopRoute();
    await settle(tester);
    expect(find.byKey(const Key('loan.return_qty')), findsNothing);
    expect(lent(tester), '2');
    return (server, hub, s, gate);
  }

  testWidgets('C6 a loan returned in part, its screen left while the step is on the way: the list shows what is left',
      (tester) async {
    final (server, _, s, gate) = await loanOnTheWay(tester);
    gate.complete();
    server.gate = null;
    await tester.pumpAndSettle();
    expect(server.sent('return_loan'), hasLength(1));
    expect(num.parse('${server.loans.single['outstanding_qty']}'), 1);
    expect(lent(tester), '1', reason: 'said: ${message(tester)}');
    expect((s.unsent, s.notice), (null, null));
  });

  testWidgets('C7 the same, the list read after the step lost: nothing is offered as lent until "Retry" reads it', (tester) async {
    final (server, _, _, gate) = await loanOnTheWay(tester);
    server.unreachable.add('/v1/loans');
    gate.complete();
    server.gate = null;
    await settle(tester);
    expect(server.sent('return_loan'), hasLength(1));
    expect(find.byKey(const Key('loan.80')), findsNothing, reason: 'said: ${message(tester)}');
    server.unreachable.clear();
    await tap(tester, 'work.retry');
    expect(lent(tester), '1');
  });

  for (final all in [false, true]) {
    testWidgets('C8 a loan returned ${all ? 'whole' : 'in part'}, opened again while the step is on the way: it says what is left',
        (tester) async {
      final (server, hub, s, gate) = await loanOnTheWay(tester);
      if (all) server.loans.single['outstanding_qty'] = '1';   // the step on the way returns the last piece
      await tester.tap(find.byKey(const Key('loan.80')));
      await settle(tester);
      expect(lent(tester), '2');
      gate.complete();
      server.gate = null;
      await settle(tester);
      expect(server.sent('return_loan'), hasLength(1));
      expect(lent(tester), all ? '0' : '1', reason: 'said: ${message(tester)}');
      expect(tester.widget<TextField>(find.byKey(const Key('loan.return_qty'))).controller!.text, all ? '0' : '1');
      if (all) {
        await scan(tester, hub, 'A-01-02');
        expect(server.sent('return_loan'), hasLength(1));
      }
      expect((s.unsent, s.notice), (null, null));
    });
  }

  // ------------------------------------------- the screen left, the answer lost for good (capability review 425)
  Future<void> returnOne(WidgetTester tester, ScanHub hub) async {
    if (find.byKey(const Key('loan.80')).evaluate().isEmpty || lent(tester) != '2') return; // the person sees it is back
    if (find.byKey(const Key('loan.return_qty')).evaluate().isEmpty) {
      await tester.tap(find.byKey(const Key('loan.80')));
      await settle(tester);
    }
    if (find.byKey(const Key('loan.return_qty')).evaluate().isEmpty) return;
    await tester.enterText(find.byKey(const Key('loan.return_qty')), '1');
    hub.add(const Scan('A-01-02', ScanSource.device));
    await settle(tester);
  }

  for (final again in [false, true]) {
    testWidgets('C9 a loan returned in part, its screen left${again ? ' and opened again' : ''}, the answer lost: one piece goes back once',
        (tester) async {
      final (server, hub, _, gate) = await loanOnTheWay(tester);
      if (again) {
        await tester.tap(find.byKey(const Key('loan.80')));
        await settle(tester);
      }
      server.answersLost = true;
      gate.complete();
      server.gate = null;
      await settle(tester);
      server.answersLost = false;
      expect(server.sent('return_loan'), hasLength(1));
      expect(num.parse('${server.loans.single['outstanding_qty']}'), 1);
      await returnOne(tester, hub);
      await tester.pumpAndSettle();
      expect(server.sent('return_loan'), hasLength(1), reason: 'said: ${message(tester)}');
      expect(num.parse('${server.loans.single['outstanding_qty']}'), 1);
    });
  }

  /// Held back, the typed quantity stays: the place scanned once more must not return a second piece without a question
  /// that names the older step (capability review 446); really one more piece goes after "Yes".
  Future<void> onceMore(WidgetTester tester, SlowServer server, ScanHub hub) async {
    Set<Object?> ids() => {for (final c in server.sent('return_loan')) c['step_id']};
    expect(find.byKey(const Key('loan.return_qty')), findsOneWidget);
    for (final yes in [false, true]) {
      hub.add(const Scan('A-01-02', ScanSource.device));
      await settle(tester);
      expect(ids(), hasLength(1), reason: 'the place scanned again');
      expect(num.parse('${server.loans.single['outstanding_qty']}'), 1);
      expect(tester.widget<Text>(find.byKey(const Key('ask.detail'))).data, startsWith('Neodoslané.'));
      await tester.pump(const Duration(seconds: 1));
      await tester.tap(find.byKey(Key(yes ? 'ask.yes' : 'ask.no')));
      await settle(tester);
    }
    await tester.pumpAndSettle();
    expect(ids(), hasLength(2));
    expect(server.loans, isEmpty);                           // both pieces are back, the loan is closed
  }

  for (final arrives in [true, false]) {
    testWidgets('C10 the return lost on the way ${arrives ? 'comes to the server after the list was read' : 'never comes'}: one piece goes back once',
        (tester) async {
      final (server, hub, s, gate) = await loanOnTheWay(tester);
      server
        ..nextCommandLate = true
        ..lateHeld = true;
      gate.complete();
      server.gate = null;
      await settle(tester);
      expect(server.sent('return_loan'), isEmpty);
      expect(lent(tester), '2');
      if (arrives) await server.lateArrives();
      await returnOne(tester, hub);
      final said = message(tester);
      await tester.pumpAndSettle();
      expect(num.parse('${server.loans.single['outstanding_qty']}'), 1, reason: 'said: $said');
      expect(lent(tester), '1');
      if (arrives) expect(said, startsWith('Neodoslané. Starší krok už prešiel: 1 '));
      expect(s.queue.refused.map((q) => q.refused!['code']), arrives ? isEmpty : ['set_aside']);
      expect(s.unsent, null);
      if (arrives) await onceMore(tester, server, hub);
    });
  }

  testWidgets('C11 the return still on the way, the same piece returned again: it is not sent before the first one is known',
      (tester) async {
    final (server, hub, s, gate) = await loanOnTheWay(tester);
    await returnOne(tester, hub);
    expect(server.held, ['return_loan']);
    expect(message(tester), startsWith('Neodoslané. Najprv musí prejsť starší krok'));
    gate.complete();
    server.gate = null;
    await tester.pumpAndSettle();
    expect(server.sent('return_loan'), hasLength(1));
    expect(lent(tester), '1');
    expect((s.unsent, s.notice), (null, null));
    await onceMore(tester, server, hub);
  });

  testWidgets('C14 a loss written off, its screen left, the answer late: the same piece written off again asks with the older step',
      (tester) async {
    final (server, _, _) = await open(tester, ['lend', 'return_loan', 'lose_loan'], 'menu.loans', 'loan.80');
    Set<Object?> ids() => {for (final c in server.sent('lose_loan')) c['step_id']};
    Future<void> press(String key) async {
      await tester.ensureVisible(find.byKey(Key(key)));
      await tester.tap(find.byKey(Key(key)));
      await settle(tester);
    }

    Future<void> lose() async {
      await press('loan.lose');
      await tester.pump(const Duration(seconds: 1));
    }

    Future<void> one() async {
      await tester.enterText(find.byKey(const Key('loan.return_qty')), '1');
      await press('loan.cond.lost');
      await press('loan.reason.DAMAGED');
      await lose();
      expect(find.byKey(const Key('ask.detail')), findsNothing);
      await press('ask.yes');
    }

    final gate = server.gate = Completer<void>();
    await one();
    expect(server.held, ['lose_loan']);
    await tester.binding.handlePopRoute();
    await settle(tester);
    await press('loan.80');
    await one();
    expect(message(tester), startsWith('Neodoslané. Najprv musí prejsť starší krok'));
    gate.complete();
    server.gate = null;
    await tester.pumpAndSettle();
    expect(ids(), hasLength(1));
    await lose();
    expect(tester.widget<Text>(find.byKey(const Key('ask.detail'))).data, startsWith('Neodoslané.'));
    await press('ask.no');
    expect(ids(), hasLength(1));
    expect(num.parse('${server.loans.single['outstanding_qty']}'), 1);
  });

  test('C13 a whole tag moved elsewhere after a move without an answer is not the same work again, a quantity is', () {
    expect(WorkStep('tag_move', {'tag_code': 'TG0000000034', 'location_id': 102}).goodsKey, null); // tag store seed 425002
    expect(WorkStep('return_loan', {'loan_id': 80, 'qty': '1', 'location_id': 101}).goodsKey, 'loan_id:80');
  });

  testWidgets('C12 the answer lost and the server does not say whether it has the return: the next one is not sent', (tester) async {
    final (server, hub, _, gate) = await loanOnTheWay(tester);
    server
      ..answersLost = true
      ..unreachable.addAll(['/v1/sync/steps', '/v1/loans']);
    gate.complete();
    server.gate = null;
    await settle(tester);
    server
      ..answersLost = false
      ..unreachable.remove('/v1/loans');
    expect(find.byKey(const Key('loan.80')), findsNothing);   // the reading after it is lost too: nothing is offered
    await tap(tester, 'work.retry');
    expect(lent(tester), '1');
    await tester.tap(find.byKey(const Key('loan.80')));
    await settle(tester);
    hub.add(const Scan('A-01-02', ScanSource.device));
    await settle(tester);
    expect(server.sent('return_loan'), hasLength(1));
    expect(message(tester), startsWith('Neodoslané. Najprv musí prejsť starší krok'));
  });

  for (final late in [false, true]) {
    testWidgets('L4 the goods of a customer return on the way, opened again, the answer lost${late ? ', written after the reading' : ''}: they are received once',
        (tester) async {
      final (server, hub, _) = await open(tester, ['receive_return', 'create_return', 'cancel_return', 'close_receipt', 'correct_receipt'],
          'menu.returns', 'ret.order.5');
      Future<void> one() async {
        hub.add(const Scan('8580000000001', ScanSource.device));
        await settle(tester);
        await typeOnKeypad(tester, '1');
        for (final k in ['ret.cond.sellable', 'ret.reason.WRONG_PART', 'ret.confirm']) {
          await tester.ensureVisible(find.byKey(Key(k)));
          await tester.tap(find.byKey(Key(k)));
          await settle(tester);
        }
      }

      await one();
      final gate = server.gate = Completer<void>();
      hub.add(const Scan('RAMPA', ScanSource.device));
      await settle(tester);
      expect(server.held, ['receive_return']);
      await reopen(tester, 'ret.order.5');
      server
        ..answersLost = !late
        ..nextCommandLate = late
        ..lateHeld = late;
      gate.complete();
      server.gate = null;
      await settle(tester);
      server.answersLost = false;
      if (late) {
        expect(find.textContaining('1 / 2'), findsNothing);
        await server.lateArrives();
        await one();                                          // the screen says nothing was received
        expect(message(tester), startsWith('Neodoslané. Starší krok už prešiel: 1 '));
      }
      await settle(tester);
      expect(server.sent('receive_return'), hasLength(1));
      expect('${server.returnLines[5]!.firstWhere((l) => l['item_id'] == 40)['qty_received']}', startsWith('1'));
      expect(find.textContaining('1 / 2', skipOffstage: false), findsWidgets, reason: [
        'said: ${message(tester)}',
        for (final x in tester.widgetList<Text>(find.byType(Text))) '${x.data}',
      ].join(' | '));
    });
  }

  // ------------------------------- opened again from the copy on the device, the step on the way (capability review 426)
  String received(WidgetTester tester, int line) => tester
      .widget<CountOf>(find.descendant(of: find.byKey(Key('recv.line.$line')), matching: find.byType(CountOf)))
      .value;

  /// Four pieces stay on the way, the person presses Back and the receipt opens from its copy: the reading is lost.
  Future<(SlowServer, ScanHub, Session, Completer<void>)> copyOnTheWay(WidgetTester tester) async {
    final (server, hub, s) = await open(tester, receive, 'menu.receive', 'recv.order.7');
    await scan(tester, hub, 'rampa');
    final gate = server.gate = Completer<void>();
    await four(tester, hub);
    expect(server.held, ['receive']);
    server.gate = null;                                        // only the first one is slow
    server.unreachable.add('/v1/inbound-orders/7');
    await reopen(tester, 'recv.order.7');
    expect(message(tester), contains('v zariadení'));
    expect(received(tester, 61), '0');
    return (server, hub, s, gate);
  }

  for (final (end, lost, readable) in [('written', false, true), ('written, the readings still lost', false, false), ('its answer lost', true, true)]) {
    testWidgets('C14 a receipt opened from its copy, its line on the way and then $end: the same goods are received once',
        (tester) async {
      final (server, hub, s, gate) = await copyOnTheWay(tester);
      await four(tester, hub);
      final said = message(tester);
      if (readable) server.unreachable.clear();
      server.answersLost = lost;
      gate.complete();
      await settle(tester);
      server.answersLost = false;
      await waitForQueue(tester);
      await settle(tester);
      expect('${server.inboundLines.firstWhere((l) => l['line_id'] == 61)['qty_received']}', startsWith('4'), reason: 'said: $said');
      expect(received(tester, 61), '4', reason: 'said: ${message(tester)}');
      server.unreachable.clear();
      await tester.pumpAndSettle();
      expect({for (final c in server.sent('receive')) c['step_id']}, hasLength(1));
      expect(received(tester, 61), '4');
      expect(said, startsWith('Neodoslané. Najprv musí prejsť starší krok'));
      expect((s.unsent, s.notice), (null, null));
    });
  }

  for (final before in [false, true]) {
    testWidgets('C16 the receipt read again while its line is on the way${before ? ' and written already' : ''}, the reading after its answer lost: the line is in the total once',
        (tester) async {
      final (server, hub, s) = await open(tester, receive, 'menu.receive', 'recv.order.7');
      await scan(tester, hub, 'rampa');
      final gate = Completer<void>();
      if (before) {
        server.commandAnswerDelay = const Duration(seconds: 8); // written at once, the answer is slow
      } else {
        server.gate = gate;
      }
      await four(tester, hub);
      server
        ..commandAnswerDelay = Duration.zero
        ..gate = null;
      await reopen(tester, 'recv.order.7');
      expect(received(tester, 61), before ? '4' : '0');
      server.unreachable.add('/v1/inbound-orders/7');
      gate.complete();
      await tester.pump(const Duration(seconds: 8));
      await settle(tester);
      expect(s.unsent, null);
      expect(received(tester, 61), '4', reason: 'said: ${message(tester)}');
      server.unreachable.clear();
      await waitForQueue(tester);
      expect(received(tester, 61), '4');
      expect(server.sent('receive'), hasLength(1));
    });
  }

  testWidgets('C15 a receipt opened from its copy, its line on the way: other goods go on into the queue', (tester) async {
    final (server, hub, s, gate) = await copyOnTheWay(tester);
    server.commandsDown = true;
    hub.add(const Scan('8580000000099', ScanSource.device));
    await settle(tester);
    await typeOnKeypad(tester, '1');
    await tester.tap(find.byKey(const Key('recv.confirm')));
    await settle(tester);
    expect(s.queue.waiting, 1, reason: 'said: ${message(tester)}');
    expect(received(tester, 62), '1');
    server
      ..commandsDown = false
      ..unreachable.clear();
    gate.complete();
    await waitForQueue(tester);
    await tester.pumpAndSettle();
    expect(server.sent('receive'), hasLength(2));
    expect((received(tester, 61), received(tester, 62)), ('4', '1'));
  });

  // ------------------------------- goods not on the receipt: it has no line that would show them (capability review 427)
  Future<void> chooseOff(WidgetTester tester, ScanHub hub) async {
    hub.add(const Scan('8580000000099', ScanSource.device));
    await settle(tester);
    if (find.byKey(const Key('ask.yes')).evaluate().isEmpty) return;
    await tester.tap(find.byKey(const Key('ask.yes')));
    await settle(tester);
  }

  Future<void> twoOff(WidgetTester tester, ScanHub hub) async {
    await chooseOff(tester, hub);
    if (find.byKey(const Key('recv.confirm')).evaluate().isEmpty) return;
    await typeOnKeypad(tester, '2');
    await tester.tap(find.byKey(const Key('recv.confirm')));
    await settle(tester);
  }

  /// Two pieces the receipt does not have stay on the way and the person presses Back.
  Future<(SlowServer, ScanHub, Session, Completer<void>)> offOnTheWay(WidgetTester tester) async {
    final (server, hub, s) = await open(tester, [...receive, 'receive_unexpected'], 'menu.receive');
    server.inboundLines.removeWhere((l) => l['line_id'] == 62);
    await tap(tester, 'recv.order.7');
    await scan(tester, hub, 'rampa');
    final gate = server.gate = Completer<void>();
    await twoOff(tester, hub);
    expect(server.held, ['receive_unexpected']);
    server.gate = null;                                        // only the first one is slow
    await tester.binding.handlePopRoute();
    await settle(tester);
    return (server, hub, s, gate);
  }

  Future<void> openAgain(WidgetTester tester) async {
    await tester.tap(find.byKey(const Key('recv.order.7')));
    await settle(tester);
  }

  void once(SlowServer server, Session s) {
    expect(server.newGoods, hasLength(1));
    expect({for (final c in server.sent('receive_unexpected')) c['step_id']}, hasLength(1));
    expect((s.unsent, s.notice, s.queue.length), (null, null, 0));
  }

  const wrote = '2 × FIL-200 zapísané mimo príjemky';

  testWidgets('C17 goods not on the receipt on the way, entered again: held back, then the person learns they are written', (tester) async {
    final (server, hub, s, gate) = await offOnTheWay(tester);
    await openAgain(tester);
    await twoOff(tester, hub);
    expect(message(tester), startsWith('Neodoslané. Najprv musí prejsť starší krok'));
    gate.complete();
    await settle(tester);
    expect(message(tester), startsWith(wrote));
    expect(find.byKey(const Key('recv.confirm')), findsNothing); // the same goods are not offered for one more press
    once(server, s);
  });

  for (final listed in [true, false]) {
    testWidgets('C18 goods not on the receipt written ${listed ? 'before' : 'after'} the receipt was opened again: it says so', (tester) async {
      final (server, _, s, gate) = await offOnTheWay(tester);
      if (!listed) await openAgain(tester);
      gate.complete();
      await settle(tester);
      if (listed) await openAgain(tester);
      expect(message(tester), startsWith(wrote));
      once(server, s);
    });
  }

  testWidgets('C19 written while the question about the same goods is open: they are not chosen, the person reads why', (tester) async {
    final (server, hub, s, gate) = await offOnTheWay(tester);
    await openAgain(tester);
    hub.add(const Scan('8580000000099', ScanSource.device));
    await settle(tester);
    gate.complete();
    await settle(tester);
    await tester.tap(find.byKey(const Key('ask.yes')));
    await settle(tester);
    expect(find.byKey(const Key('recv.confirm')), findsNothing);
    expect(message(tester), startsWith(wrote));
    once(server, s);
  });

  testWidgets('C20 written, the reading after it lost: the same goods confirmed are held back', (tester) async {
    final (server, hub, s, gate) = await offOnTheWay(tester);
    await openAgain(tester);
    await chooseOff(tester, hub);
    await typeOnKeypad(tester, '2');
    server.unreachable.add('/v1/inbound-orders/7');
    gate.complete();
    await tester.pump();
    await tester.pump();
    if (find.byKey(const Key('recv.confirm')).evaluate().isNotEmpty) {
      await tester.tap(find.byKey(const Key('recv.confirm')), warnIfMissed: false);
    }
    await settle(tester);
    server.unreachable.clear();
    once(server, s);
    if (find.byKey(const Key('work.retry')).evaluate().isNotEmpty) await tap(tester, 'work.retry');
    await twoOff(tester, hub);                                 // told: now it is on purpose
    expect(server.newGoods, hasLength(2));
  });

  testWidgets('C21 goods not on the receipt, the answer lost: entered again they are held back once', (tester) async {
    final (server, hub, s, gate) = await offOnTheWay(tester);
    await openAgain(tester);
    server.answersLost = true;
    gate.complete();
    await settle(tester);
    server.answersLost = false;
    await twoOff(tester, hub);
    expect(message(tester), startsWith('Neodoslané. Starší krok už prešiel: 2 '));
    once(server, s);
  });

  testWidgets('C5 the receipt read while its line is on the way, the answer and the network lost: its copy has the line once',
      (tester) async {
    final (server, hub, s) = await open(tester, receive, 'menu.receive', 'recv.order.7');
    await scan(tester, hub, 'rampa');
    await scan(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '4');
    server.commandAnswerDelay = const Duration(seconds: 12);   // written at once, the answer is slow
    await tester.tap(find.byKey(const Key('recv.confirm')));
    await tester.pump(const Duration(seconds: 1));
    expect(server.sent('receive'), hasLength(1));
    server.commandAnswerDelay = Duration.zero;
    await s.queue.keepAside(WorkStep('receive', {'inbound_line_id': 62, 'qty': '1', 'location_id': 103}));
    await s.queue.again(s.queue.refused);                      // a step of another screen sent again: the receipt is read
    unawaited(s.flushQueue());
    await settle(tester);
    expect(server.sent('receive'), hasLength(2));
    server
      ..answersLost = true
      ..down = true;
    await tester.pump(const Duration(seconds: 12));
    await settle(tester);
    expect(s.queue.waiting, 1);
    await reopen(tester, 'recv.order.7');
    expect(message(tester), contains('v zariadení'));
    final shown = tester.widget<CountOf>(find.descendant(of: find.byKey(const Key('recv.line.61')), matching: find.byType(CountOf))).value;
    server
      ..answersLost = false
      ..down = false;
    await waitForQueue(tester);
    expect(s.queue.length, 0);
    expect('${server.inboundLines.firstWhere((l) => l['line_id'] == 61)['qty_received']}', startsWith('4'));
    expect(shown, '4');
  });
}

Future<void> settle(WidgetTester tester) async {
  for (var i = 0; i < 10; i++) {
    await tester.pump(const Duration(milliseconds: 100));
  }
}

/// The commands wait on the way until [gate] opens (slow Wi-Fi), the lists answer.
class SlowServer extends FakeServer {
  Completer<void>? gate;
  final held = <String>[];

  @override
  Future<http.Response> handle(http.Request r) async {
    final wait = gate;
    if (wait != null && r.url.path.startsWith('/v1/commands/')) {
      held.add(r.url.path.split('/').last);
      await wait.future;
    }
    return super.handle(r);
  }
}
