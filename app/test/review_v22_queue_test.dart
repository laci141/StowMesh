import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/screens/cart_run.dart';
import 'package:stowmesh_scanner/screens/receive.dart';
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/steps.dart';
import 'package:stowmesh_scanner/widgets/scan_bar.dart';
import 'package:stowmesh_scanner/widgets/stow_ui.dart' show CountOf;

import 'count_offline_test.dart' show waitForQueue;
import 'fake_server.dart';
import 'review_helpers.dart' show typeOnKeypad;

/// Review v22, area 4 and 5 (what the person sees after a step from "Not through"). 

Future<void> scan(WidgetTester tester, ScanHub hub, String code) async {
  hub.add(Scan(code, ScanSource.device));
  await tester.pumpAndSettle();
}

Future<void> tap(WidgetTester tester, String k) async {
  await tester.ensureVisible(find.byKey(Key(k)).first);
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(Key(k)).first);
  await tester.pumpAndSettle();
}

Future<void> back(WidgetTester tester) async {
  await tester.binding.handlePopRoute();
  await tester.pumpAndSettle();
}

String? message(WidgetTester tester) {
  final f = find.byKey(const Key('work.message'));
  return f.evaluate().isEmpty ? null : tester.widget<Text>(f.first).data;
}

String prompt(WidgetTester tester) {
  final f = find.byType(ScanBar);
  return f.evaluate().isEmpty ? '' : tester.widget<ScanBar>(f.first).prompt;
}

const queueOn = {'max_steps': 2000, 'max_hours': 8};

Future<(ScanHub, Session)> start(WidgetTester tester, FakeServer server, [Store? store]) async {
  final session = newSession(server, store);
  final hub = ScanHub()..startKeyboard();
  addTearDown(hub.dispose);
  await session.start();
  if (session.stage != Stage.loggedIn) {
    await session.connect('http://10.0.0.5:8080', deviceToken);
    await session.login('jano', '1234');
  }
  await tester.pumpWidget(StowmeshApp(session: session, scanner: hub));
  await tester.pumpAndSettle();
  return (hub, session);
}

/// "Send again" of [i]-th step of "Not through" through the badge of the open screen.
Future<void> again(WidgetTester tester) => againInSheet(tester);

Future<void> againInSheet(WidgetTester tester) async {
  await tap(tester, 'queue.badge');
  await tap(tester, 'queue.again');
  await back(tester);
}

/// The person sees another quantity than the one sent and corrects the only step of "Not through"; where the app does
/// not offer that, they send the step again as it is.
Future<void> correct(WidgetTester tester, String qty) async {
  await tap(tester, 'queue.badge');
  if (find.byKey(const Key('queue.resend')).evaluate().isEmpty) {
    await tap(tester, 'queue.again');
    return back(tester);
  }
  await tap(tester, 'queue.resend');
  await tester.enterText(find.byType(TextField).last, qty);
  await tester.testTextInput.receiveAction(TextInputAction.done);
  await tester.pumpAndSettle();
  final dialog = find.byType(AlertDialog);
  if (dialog.evaluate().isNotEmpty) {
    await tester.tap(find.descendant(of: dialog, matching: find.byType(FilledButton)).last);
    await tester.pumpAndSettle();
  }
  final action = find.byKey(const Key('queue.refused.action'));
  expect(action.evaluate().isEmpty ? '' : tester.widget<Text>(action).data,
      isNot(anyOf(contains('ostáva na rampe'), contains('Vráť tovar')))); // the server has the goods moved
  await back(tester);
}

void main() {
  // ---------------------------------------------------------------- T1 labels (tag_store) and the copy of the ramp
  for (final restarted in [false, true]) {
    testWidgets('T1 a tag moved by the series of labels is not offered by the copy of the ramp'
        '${restarted ? ' after a restart' : ''}', (tester) async {
      final server = FakeServer()
        ..userCommands = ['putaway', 'tag_move']
        ..offline = queueOn;
      final store = MemoryStore();
      final session = newSession(server)..queue; // clears the documents of an older test
      session.dispose();
      final (hub, s) = await start(tester, server, store);
      await tap(tester, 'menu.putaway');                       // the ramp is read and kept: 10 pcs and the tag
      expect(find.byKey(const Key('put.row.202'), skipOffstage: false), findsOneWidget);
      await tap(tester, 'put.batch');
      await scan(tester, hub, 'A-01-02');
      server.unreachable.add('/v1/work/putaway');              // the Wi-Fi goes right after the move
      server.unreachable.add('/v1/work/putaway-carts');
      await scan(tester, hub, 'TG0000000034');
      expect(server.tagParents['TG0000000034'], 101);          // written by the server: the ramp has it no more
      expect(s.queue.length, 0);
      server.down = true;
      if (restarted) {
        s.queue.close();
        await tester.pumpWidget(const SizedBox());
        await start(tester, server, store);
        await tap(tester, 'menu.putaway');
      } else {
        await back(tester);
        await back(tester);
        await tap(tester, 'menu.putaway');
      }
      expect(message(tester), contains('v zariadení'));        // opened from the copy
      expect(find.byKey(const Key('put.row.202'), skipOffstage: false), findsNothing);
    });
  }

  // ---------------------------------------------------------------- T2 another quantity of a step written late
  Future<(FakeServer, ScanHub, Session)> receiving(WidgetTester tester) async {
    forgetReceivingPlace();
    final server = FakeServer()
      ..userCommands = ['receive', 'correct_receipt', 'close_receipt']
      ..offline = queueOn
      ..tagPatterns = [r'[0-9A-Z]{8}']
      ..inboundCodes = ['8580000000001', '8580000000099', 'RAMPA'];
    final (hub, s) = await start(tester, server);
    await tap(tester, 'menu.receive');
    return (server, hub, s);
  }

  String shown(WidgetTester tester, [int line = 61]) => tester.widget<CountOf>(
      find.descendant(of: find.byKey(Key('recv.line.$line')), matching: find.byType(CountOf))).value;

  testWidgets('T2 a step written late and sent with another quantity: the person is not told that the goods are not received, '
      'the copy does not offer them', (tester) async {
    final (server, hub, s) = await receiving(tester);
    await tap(tester, 'recv.order.7');
    await scan(tester, hub, 'rampa');
    await scan(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '4');
    server
      ..nextCommandLate = true
      ..lateHeld = true
      ..commandsDown = true;
    await tap(tester, 'recv.confirm');
    await s.queue.setAside(s.queue.steps.single);
    await tester.pumpAndSettle();
    expect(shown(tester), '0');
    await back(tester);
    await server.lateArrives();                                // written now: 4 of 10
    server.commandsDown = false;
    await correct(tester, '3');
    expect('${server.inboundLines.firstWhere((l) => l['line_id'] == 61)['qty_received']}', startsWith('4'));
    expect(s.queue.length, 0);
    server.down = true;
    await tap(tester, 'recv.order.7');
    expect(message(tester), contains('v zariadení'));
    expect(shown(tester), '4');                                // the server has 4: not offered a second time
  });

  testWidgets('T2b a pick written late and sent with another quantity: not told to put the goods back', (tester) async {
    final server = FakeServer()
      ..askAfterPick = null
      ..itemPlaces = {40: {101}}
      ..offline = queueOn
      ..pickCodes = ['A-01-02', '8580000000001'];
    final (hub, s) = await start(tester, server);
    await tap(tester, 'menu.pick');
    await tester.tap(find.text('A-01-02'));
    await tester.pumpAndSettle();
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    server
      ..nextCommandLate = true
      ..lateHeld = true
      ..commandsDown = true;
    await tap(tester, 'pick.confirm');
    await s.queue.setAside(s.queue.steps.single);
    await tester.pumpAndSettle();
    await server.lateArrives();
    expect(server.pickedQty[7], 2);
    server.commandsDown = false;
    await correct(tester, '1');
    expect((server.pickedQty[7], s.queue.length), (2, 0));
  });

  // ---------------------------------------------------------------- T3, T4 the cart
  FakeServer cart() => FakeServer()
    ..batchRun = true
    ..offline = queueOn
    ..pickCodes = ['A-01-02', 'B-05-01', '8580000000001', '8580000000099']
    ..pickRows = [
      {'task_id': 7, 'order_id': 3, 'erp_doc_no': 'VY-001', 'item_id': 40, 'sku': 'BRZ-100',
       'item_name': 'Brzdové platničky', 'uom': 'ks', 'location_id': 101, 'place_code': 'A-01-02',
       'qty_to_pick': '2.000', 'slot_no': 1},
      {'task_id': 8, 'order_id': 3, 'erp_doc_no': 'VY-001', 'item_id': 41, 'sku': 'FIL-200',
       'item_name': 'Filter', 'uom': 'ks', 'location_id': 102, 'place_code': 'B-05-01',
       'qty_to_pick': '1.000', 'slot_no': 1},
    ];

  Future<(ScanHub, Session)> openCart(WidgetTester tester, FakeServer server) async {
    server.userCommands = [...server.userCommands, 'take_next_run', 'leave_run', 'start_run', 'collect_stop', 'sort_item'];
    final (hub, s) = await start(tester, server);
    await tap(tester, 'menu.run');
    await tap(tester, 'run.take');
    await tap(tester, 'run.cart_open');
    await scan(tester, hub, 'voz-01');
    return (hub, s);
  }

  testWidgets('T3 a stop whose place is scanned, collected by "Send again": the next stop can be scanned', (tester) async {
    final server = cart();
    final (hub, s) = await openCart(tester, server);
    server.commandsDown = true;
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    await tap(tester, 'cart.collect');
    await s.queue.setAside(s.queue.steps.single);
    await tester.pumpAndSettle();
    await scan(tester, hub, 'A-01-02');                        // back at the stop, its place scanned, the item not yet
    server.commandsDown = false;
    await againInSheet(tester);
    expect((s.queue.length, server.sent('collect_stop').length), (0, 1));
    expect(find.byKey(const Key('cart.stop.101.40')), findsNothing);
    await scan(tester, hub, 'B-05-01');                        // the next stop
    expect(find.byKey(const Key('work.error')), findsNothing);
    await scan(tester, hub, '8580000000099');
    expect(find.byKey(const Key('cart.collect')), findsOneWidget);
  });

  testWidgets('T4 goods of the cart sorted by "Send again" while they are chosen are not offered for sorting again',
      (tester) async {
    final server = cart();
    final (hub, s) = await openCart(tester, server);
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    await tap(tester, 'cart.collect');
    await scan(tester, hub, 'B-05-01');
    await scan(tester, hub, '8580000000099');
    await tap(tester, 'cart.collect');
    server.parcels['000000000000000123'] = {'parcel_id': 50, 'sscc': '000000000000000123', 'outbound_order_id': 3, 'status': 'open'};
    await scan(tester, hub, '8580000000099');
    server.loseNextRequest = true;
    await scan(tester, hub, '000000000000000123');
    expect(find.byKey(const Key('work.retry')), findsOneWidget);
    await back(tester);
    await back(tester);
    expect(await s.setUnsentAside(), isTrue);
    await tap(tester, 'menu.run');
    await tap(tester, 'run.cart_open');
    await scan(tester, hub, '8580000000099');                  // chosen: it asks for the parcel
    expect(find.byKey(const Key('cart.target.3')), findsOneWidget);
    await againInSheet(tester);
    expect((s.queue.length, server.sent('sort_item').length), (0, 1));
    expect(server.onCart.map((x) => x['item_id']), [40]);        // only the other goods are left
    expect(find.byType(CartRunScreen), findsOneWidget);
    expect(find.byKey(const Key('cart.target.3')), findsNothing);
  });

  // ---------------------------------------------------------------- T5, T6 a step kept apart and its document
  /// A line received onto a new label (needs the server): lost on the way, its screen left, its notice closed.
  Future<void> adoptLost(WidgetTester tester, FakeServer server, ScanHub hub, Session s) async {
    await tap(tester, 'recv.order.7');
    await scan(tester, hub, 'rampa');
    await scan(tester, hub, '8580000000001');
    await scan(tester, hub, '6C21K9B1');
    await tester.pump(const Duration(seconds: 1));             // a careful question: too early is not taken
    await tap(tester, 'ask.yes');
    await tester.enterText(find.descendant(of: find.byKey(const Key('recv.qty')), matching: find.byType(EditableText)), '10');
    await tester.pumpAndSettle();
    server.loseNextRequest = true;
    tester.widget<FilledButton>(find.byKey(const Key('recv.confirm'))).onPressed!(); // below the small test screen
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('work.retry')), findsOneWidget);
    await tester.pumpWidget(const SizedBox());                 // left with the step unanswered
    await tester.pumpWidget(StowmeshApp(session: s, scanner: hub));
    await tester.pumpAndSettle();
    expect(await s.setUnsentAside(), isTrue);
    expect(s.queue.refused, hasLength(1));
    await tap(tester, 'menu.receive');
  }

  testWidgets('T5 goods received onto a new label, sent again from "Not through" and waiting for the network, are not '
      'offered for receiving again', (tester) async {
    final (server, hub, s) = await receiving(tester);
    await adoptLost(tester, server, hub, s);
    await tap(tester, 'recv.order.7');                         // read (and kept): the server has nothing
    expect(shown(tester), '0');
    server.down = true;
    await againInSheet(tester);
    expect(s.queue.waiting, 1);
    await back(tester);
    await tap(tester, 'recv.order.7');
    final offered = shown(tester);
    // the person receives what the screen offers
    await scan(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '10');
    await tap(tester, 'recv.confirm');
    server.down = false;
    await waitForQueue(tester);
    expect(offered, '10');
  });

  testWidgets('T6 a receipt is not closed while its line waits in "Not through"', (tester) async {
    final (server, hub, s) = await receiving(tester);
    await adoptLost(tester, server, hub, s);
    await tap(tester, 'recv.order.7');
    await scan(tester, hub, 'rampa');
    await scan(tester, hub, '8580000000099');                  // another line came: the receipt is being received
    await tester.enterText(find.descendant(of: find.byKey(const Key('recv.qty')), matching: find.byType(EditableText)), '1');
    await tester.pumpAndSettle();
    tester.widget<FilledButton>(find.byKey(const Key('recv.confirm'))).onPressed!();
    await tester.pumpAndSettle();
    await tap(tester, 'recv.close');
    final sent = server.sent('close_receipt').length;
    await tester.pump(const Duration(seconds: 1));
    if (find.byKey(const Key('ask.yes')).evaluate().isNotEmpty) await tap(tester, 'ask.yes');
    await s.queue.again(s.queue.refused);
    await s.flushQueue();
    await tester.pumpAndSettle();
    expect(sent, 0);
  });

  // ---------------------------------------------------------------- T7 one notice for two things
  testWidgets('T7 "dropped but written" does not take away "Send again" of the step without an answer', (tester) async {
    final server = FakeServer()
      ..userCommands = ['issue_stock', 'tag_move']
      ..offline = queueOn;
    final (_, s) = await start(tester, server);
    server
      ..nextCommandLate = true
      ..lateHeld = true
      ..commandsDown = true;
    final move = WorkStep('tag_move', {'tag_code': 'TG0000000034', 'to_location_id': 102});
    await s.queue.add(move, 'tag:TG0000000034', label: 'TG0000000034 → B-05-01');
    await s.flushQueue();
    await s.queue.setAside(s.queue.steps.single);
    await server.lateArrives();
    await s.queue.discard(s.queue.refused.single);
    // meanwhile an issue got no answer and its screen was left
    s.unsent = UnsentStep(WorkStep('issue_stock', {'warehouse_id': 1, 'reason': 'DAMAGED',
        'issue_lines': [{'item_id': 11, 'qty': '2', 'location_id': 102}]}), 5, '2 ks · BRZ-100');
    s.keptOnLeave();
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('home.notice_retry')), findsOneWidget);
    server.commandsDown = false;
    await s.flushQueue();
    await tester.pumpAndSettle();
    expect(s.notice?.$1, 'drop_written');
    await tap(tester, 'home.notice_close');
    expect(s.unsent, isNotNull);
    expect(find.byKey(const Key('home.notice_retry')), findsOneWidget);
  });

  // ---------------------------------------------------------------- T9 labels: set aside while on the way
  testWidgets('T9 a tag whose move was set aside while on the way and then answered is in the list of the stored ones',
      (tester) async {
    final server = FakeServer()
      ..userCommands = ['putaway', 'tag_move']
      ..offline = queueOn;
    final (hub, s) = await start(tester, server);
    await tap(tester, 'menu.putaway');
    await tap(tester, 'put.batch');
    final row = find.byKey(const Key('ts.tag.TG0000000034'));
    server.commandsDown = true;
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, 'TG0000000034');
    expect(row, findsOneWidget);
    server
      ..commandsDown = false
      ..commandAnswerDelay = const Duration(seconds: 5);
    final flush = s.flushQueue();
    await tester.pump(const Duration(seconds: 1));             // written, the answer on its way
    await s.queue.setAside(s.queue.steps.single);
    await tester.pump();
    expect(row, findsNothing);
    await tester.pump(const Duration(seconds: 6));
    await tester.pumpAndSettle();
    await flush;
    expect((s.queue.length, server.tagParents['TG0000000034']), (0, 101));
    expect(row, findsOneWidget);
  });

  testWidgets('T9b a tag whose dropped move the server has written is in the list of the stored ones', (tester) async {
    final server = FakeServer()
      ..userCommands = ['putaway', 'tag_move']
      ..offline = queueOn;
    final (hub, s) = await start(tester, server);
    await tap(tester, 'menu.putaway');
    await tap(tester, 'put.batch');
    final row = find.byKey(const Key('ts.tag.TG0000000034'));
    await scan(tester, hub, 'A-01-02');
    server
      ..nextCommandLate = true
      ..lateHeld = true
      ..commandsDown = true;
    await scan(tester, hub, 'TG0000000034');
    await s.queue.setAside(s.queue.steps.single);
    await tester.pumpAndSettle();
    await server.lateArrives();
    await s.queue.discard(s.queue.refused.single);
    server.commandsDown = false;
    await s.flushQueue();
    await tester.pumpAndSettle();
    expect(server.tagParents['TG0000000034'], 101);
    expect(row, findsOneWidget);
  });

  // ---------------------------------------------------------------- T15 a load while a step is on the way directly
  testWidgets('T15 a move answered late and lost, the ramp read meanwhile: it is taken off once', (tester) async {
    final server = FakeServer()
      ..userCommands = ['putaway', 'tag_move']
      ..offline = queueOn
      ..putawayCodes = ['8580000000001', 'A-01-02', 'TG0000000034'];
    final (hub, s) = await start(tester, server);
    await tap(tester, 'menu.putaway');
    // another move waits in "Not through"
    server.commandsDown = true;
    await scan(tester, hub, 'TG0000000034');
    await scan(tester, hub, 'A-01-02');
    await tap(tester, 'put.confirm');
    await s.queue.setAside(s.queue.steps.single);
    await tester.pumpAndSettle();
    server.commandsDown = false;
    s.queue.online = true;
    await scan(tester, hub, '8580000000001');
    await scan(tester, hub, 'A-01-02');
    await typeOnKeypad(tester, '4');
    server.commandAnswerDelay = const Duration(seconds: 12);   // written at once, the answer is slow
    await tester.tap(find.byKey(const Key('put.confirm')));
    await tester.pump(const Duration(seconds: 1));
    expect(server.sent('putaway'), hasLength(1));
    expect(s.queue.waiting, 0);                                // sent directly
    server.commandAnswerDelay = Duration.zero;
    await tester.tap(find.byKey(const Key('queue.badge')));    // meanwhile the person sends the other one again
    for (var i = 0; i < 10; i++) {
      await tester.pump(const Duration(milliseconds: 100));
    }
    await tester.tap(find.byKey(const Key('queue.again')));
    for (var i = 0; i < 10; i++) {
      await tester.pump(const Duration(milliseconds: 100));
    }
    server.answersLost = true;                                 // and the slow answer never comes
    await tester.pump(const Duration(seconds: 12));
    await tester.pump(const Duration(seconds: 1));
    server.answersLost = false;
    await tester.binding.handlePopRoute();
    await waitForQueue(tester);
    expect(s.queue.length, 0);
    expect('${server.stock.firstWhere((x) => x['stock_id'] == 201)['qty']}', startsWith('6'));
    expect(find.text('6 ks', skipOffstage: false), findsOneWidget);
  });

  testWidgets('T16 a pick answered late and lost, the order read meanwhile: the other goods stay to pick', (tester) async {
    Map<String, Object?> row(int task, int item, String sku, int loc, String place, String qty) => {
          'task_id': task, 'order_id': 3, 'erp_doc_no': 'VY-001', 'item_id': item, 'sku': sku, 'item_name': sku,
          'uom': 'ks', 'location_id': loc, 'place_code': place, 'location_code': place, 'qty_to_pick': qty, 'later_at': null,
        };
    final server = FakeServer()
      ..askAfterPick = null
      ..offline = queueOn
      ..pickCodes = ['A-01-02', 'B-05-01', '8580000000001', '8580000000099']
      ..pickRows = [
        row(7, 40, 'BRZ-100', 101, 'A-01-02', '2.000'),
        row(8, 41, 'FIL-200', 102, 'B-05-01', '1.000'),
        row(9, 42, 'SVI-300', 103, 'RAMPA', '1.000'),
      ];
    final (hub, s) = await start(tester, server);
    Future<void> openOrder() async {
      await tap(tester, 'menu.pick');
      await tester.tap(find.text('A-01-02'));
      await tester.pumpAndSettle();
      await scan(tester, hub, '000000000000000123');
    }

    await openOrder();
    await scan(tester, hub, 'TG0000000026');                   // out of a label: needs the server
    server.loseNextRequest = true;
    await tap(tester, 'pick.confirm');
    expect(find.byKey(const Key('work.retry')), findsOneWidget);
    await tester.pumpWidget(const SizedBox());                 // left with the step unanswered
    await tester.pumpWidget(StowmeshApp(session: s, scanner: hub));
    await tester.pumpAndSettle();
    expect(await s.setUnsentAside(), isTrue);
    await openOrder();
    await scan(tester, hub, 'B-05-01');
    await scan(tester, hub, '8580000000099');
    server.commandAnswerDelay = const Duration(seconds: 12);
    await tester.tap(find.byKey(const Key('pick.confirm')));
    await tester.pump(const Duration(seconds: 1));
    expect(server.pickedQty[8], 1);
    server.commandAnswerDelay = Duration.zero;
    await tester.tap(find.byKey(const Key('queue.badge')));
    for (var i = 0; i < 10; i++) {
      await tester.pump(const Duration(milliseconds: 100));
    }
    await tester.tap(find.byKey(const Key('queue.again')));
    for (var i = 0; i < 10; i++) {
      await tester.pump(const Duration(milliseconds: 100));
    }
    expect(server.pickedQty[7], 2);
    server.answersLost = true;
    await tester.pump(const Duration(seconds: 12));
    await tester.pump(const Duration(seconds: 1));
    server.answersLost = false;
    await tester.binding.handlePopRoute();
    await waitForQueue(tester);
    expect(s.queue.length, 0);
    expect(server.pickRows.map((r) => r['task_id']), [9]);     // the server still has the third row to pick
    expect(find.text('Doklad VY-001 je vychystaný'), findsNothing);
    expect(find.text('RAMPA', skipOffstage: false), findsWidgets);
  });

  testWidgets('T17 the parts of one order do not share the copy kept on the device', (tester) async {
    Map<String, Object?> row(int task, String area, int item, String sku, int loc, String place) => {
          'task_id': task, 'order_id': 3, 'erp_doc_no': 'VY-001', 'item_id': item, 'sku': sku, 'item_name': sku,
          'uom': 'ks', 'location_id': loc, 'place_code': place, 'location_code': place, 'qty_to_pick': '1.000',
          'later_at': null, 'pick_area': area,
        };
    Map<String, Object?> part(String area, String first) => {
          'order_id': 3, 'erp_doc_no': 'VY-001', 'customer': 'K1', 'priority': 0, 'places': 1, 'later': 0, 'mine': true,
          'units': [{'uom': 'ks', 'qty': '1'}], 'split': true, 'pick_area': area, 'help': false, 'pickers': ['Ján'],
          'first_place': first, 'place_code': first,
        };
    final server = FakeServer()
      ..strictFilters = true
      ..askAfterPick = null
      ..offline = queueOn
      ..pickRows = [row(7, 'A', 40, 'BRZ-100', 101, 'A-01-02'), row(8, 'B', 41, 'FIL-200', 102, 'B-05-01')]
      ..orderRows = [part('A', 'A-01-02'), part('B', 'B-05-01')];
    final (hub, s) = await start(tester, server);
    await tap(tester, 'menu.pick');
    final cards = find.textContaining('K1');
    await tester.tap(cards.at(0));
    await tester.pumpAndSettle();
    await scan(tester, hub, '000000000000000123');
    await back(tester);
    await tester.tap(find.textContaining('K1').at(1));
    await tester.pumpAndSettle();
    await scan(tester, hub, '000000000000000130');
    await back(tester);
    for (final both in [false, true]) {
      server.down = false;
      for (final i in [0, if (both) 1]) {                      // part A alone (the control), then also part B
        await tester.tap(find.textContaining('K1').at(i));
        await tester.pumpAndSettle();
        await back(tester);
      }
      server.down = true;
      await tester.tap(find.textContaining('K1').at(0));
      await tester.pumpAndSettle();
      await scan(tester, hub, '000000000000000123');           // the open parcel of part A
      expect(find.textContaining('A-01-02'), findsWidgets, reason: 'part B opened: $both');
      await back(tester);
    }
  });

  testWidgets('T18 goods received, the answer slow and lost, the receipt read meanwhile: they are in its total once', (tester) async {
    final (server, hub, s) = await receiving(tester);
    await tap(tester, 'recv.order.7');
    await scan(tester, hub, 'rampa');
    server.commandsDown = true;
    await scan(tester, hub, '8580000000099');
    await typeOnKeypad(tester, '1');
    await tap(tester, 'recv.confirm');
    await s.queue.setAside(s.queue.steps.single);              // another line waits in "Not through" ...
    await tester.pumpAndSettle();
    server.commandsDown = false;
    s.queue.online = true;
    await s.queue.discard(s.queue.refused.single);             // ... and is dropped; its telling waits
    await s.flushQueue();
    await tester.pumpAndSettle();
    await scan(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '4');
    server.commandAnswerDelay = const Duration(seconds: 12);   // written at once, the answer is slow
    await tester.tap(find.byKey(const Key('recv.confirm')));
    await tester.pump(const Duration(seconds: 1));
    expect((server.sent('receive').length, s.queue.waiting), (1, 0));
    server.commandAnswerDelay = Duration.zero;
    await s.queue.keepAside(WorkStep('receive', {'inbound_line_id': 62, 'qty': '1', 'location_id': 103}));
    await s.queue.again(s.queue.refused);                      // a step of another screen sent again: the receipt is read
    unawaited(s.flushQueue());
    for (var i = 0; i < 10; i++) {
      await tester.pump(const Duration(milliseconds: 100));
    }
    expect(server.sent('receive'), hasLength(2));
    server.answersLost = true;
    await tester.pump(const Duration(seconds: 12));
    await tester.pump(const Duration(seconds: 1));
    server.answersLost = false;
    await waitForQueue(tester);
    expect(s.queue.length, 0);
    expect(shown(tester), '4');
  });
}
