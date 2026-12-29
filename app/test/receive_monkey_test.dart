import 'dart:math' show max;

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/screens/receive.dart';
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/widgets/stow_ui.dart' show CountOf;
import 'package:stowmesh_scanner/widgets/work_steps.dart' show formatQty;

import 'fake_server.dart';
import 'sim_operator.dart';
import 'zebra_screen.dart';

/// Simulated careless receiver of PR-7 (10 brake pads and 5 filters expected; 10 and 4 came, a third line is in
/// error): a random run of mistakes (other places, a tag as the place, unknown items, digits on the keypad, Enter and
/// a held Enter, ESC, backspace, a new tag and a tag of another item at the quantity, the expiry and FIFO date in
/// their modal window, "take back the last scan", changing the receiving place, closing with differences, answers,
/// a lost answer, a lost reload, a step lost on the way, a 500 page, slow Wi-Fi, impatient and overlapping presses,
/// Back), then a careful receiver takes over: receives what came and closes the receipt, confirming the difference.
///
/// After every move: no exception, a refusal says so in red, one action writes at most one receipt and one take
/// back, a scan in a modal window does not vanish, and what the server wrote is told to the person (the green "received
/// … together …" or "taken back") or waits for Retry — never written silently. At the end the lines have what came
/// (more only when the careless receiver received more and was told so), every take back took back exactly the last
/// receipt, and the receipt was closed once.
///
/// The careless run starts in a random state (place, item, quantity, a question, Retry) and its moves are weighted by
/// what the screen shows; with 100+ seeds every state must get 5 % of the moves. Environment: see [SimEnv]
/// (MONKEY_SEEDS, MONKEY_SEED_BASE, MONKEY_SCREEN=zebra, MONKEY_STATS=1).

/// Seeds that once found a fault; they run in every gate.
const _regressionSeeds = <int>[
  30, // 12.12.2026: S01 a scan while the date picker is open vanishes
  6, // 12.12.2026: S02 the receipt opened while its answer got lost: no lines, no Retry
  10, // 12.12.2026: S03 a receipt written while the reload after it is lost: only the network error
  739383, // 12.12.2026: S05 receiving into a receipt closed meanwhile: every receipt refused
  883029, // 16.12.2026: two loads on slow Wi-Fi, the first to end unblocked the screen; a late item answer switched
  //         the line under the next quantity (Zebra; WorkSteps.busy counts the work on the way)
  5196, // 18.12.2026 (Zebra): the simulator took the second tap of a double tap, sent after an answer, as a press while busy
  749360, // 25.12.2026 (Zebra): a late copy of a receipt written by Retry counted as a receipt of the next scan
];

/// Seeds of the run with Wi-Fi outages that once found a fault; they run with outages in every gate.
const _outageRegressionSeeds = <int>[
  749970, 750003, // 23.12.2026: a reload finding the receipt closed and the answer to "close" both popped: the list too
  561989, // 25.12.2026: a step written between the question what is written and the receipt: 6 pieces shown as 12
  179624, // 25.12.2026 (Zebra): a refused step stayed in the total of the next receipt of the item scanned before
];

/// Seeds of the runs with a step the server does not answer that once found a fault.
const _silentRegressionSeeds = <int>[
  194, 5020, 5337, 5414, 971838, // 26.12.2026: the simulator took a receipt written without an answer for the last one the person knows of
  243321, // 29.12.2026: a take back of the careless receiver, sent again from "Not through" by the careful one, counted as lost pieces
  33373, // 29.12.2026: a receipt set aside while it was on the way and written was missing in the copy of the receipt
];

/// What came in the delivery, by line: 10 brake pads (line 61), 4 filters of 5 (line 62).
const _came = {61: 10, 62: 4};
const _codeOf = {61: '8580000000001', 62: '8580000000099'};
const _skuOf = {61: 'BRZ-100', 62: 'FIL-200'};

final _states = StateTable('receive simulator', const ['place', 'item', 'qty', 'question', 'retry']);

/// B2 offline: the runs with Wi-Fi outages (the queue of the device on) have their own table.
final _outageStates = StateTable('receive simulator, Wi-Fi outages', const ['place', 'item', 'qty', 'offline']);

FakeServer _warehouse() => FakeServer()..userCommands = ['receive', 'correct_receipt', 'close_receipt'];

/// [outages]: a server with the queue of the device (B2) and the codes of the receipt, read without network.
Future<(FakeServer, ScanHub, Session)> _open(WidgetTester tester, {bool outages = false}) async {
  forgetReceivingPlace();
  final server = _warehouse();
  if (outages) {
    server
      ..offline = {'max_steps': 2000, 'max_hours': 8}
      ..inboundCodes = ['8580000000001', '8580000000099', 'RAMPA'];
  }
  final session = newSession(server);
  final hub = ScanHub();
  await session.start();
  await session.connect('http://10.0.0.5:8080', deviceToken);
  await session.login('jano', '1234');
  await tester.pumpWidget(StowmeshApp(session: session, scanner: hub));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(const Key('menu.receive')));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(const Key('recv.order.7')));
  await tester.pumpAndSettle();
  hub.startKeyboard();
  addTearDown(hub.dispose);
  return (server, hub, session);
}

class _Receiver extends Operator {
  _Receiver(super.tester, super.server, super.hub, super.seed, this.session, {this.outages = false, this.silent = false}) {
    session.queue.addListener(_noteQueued); // a step without an answer also without the queue (run 383)
  }

  final Session session;

  /// B2 offline: the Wi-Fi goes away and comes back during the careless run.
  final bool outages;

  /// The server gives no answer to one receipt while it answers the others (review v22 C4).
  final bool silent;
  static final used = <String, int>{}; // what the person did with the steps in "Not through", over all runs

  /// Steps that were in the queue of the device: the queue writes them later, without a word on the screen (the
  /// screen said "received" when it kept them).
  final queued = <String>{};
  void _noteQueued() => queued.addAll([for (final q in session.queue.steps) q.step.id]);
  @override
  Set<String> get keptSteps => queued;

  StateTable get table => outages ? _outageStates : _states;

  int _tag = 100;
  Map<int, num>? afterCareless; // what the lines had when the careful receiver took over
  bool closedCareless = false;
  Set<String> _takeBacksLeft = const {}; // take backs of the careless receiver not written yet at that moment

  /// The careful receiver takes over.
  void handOver() {
    closedCareless = !open;
    afterCareless = {for (final l in _came.keys) l: received(l)};
    _takeBacksLeft = {
      for (final s in [?session.unsent?.step, for (final q in session.queue.steps) q.step])
        if (s.command == 'correct_receipt' && !server.acceptedSteps.contains(s.id)) s.id,
    };
  }

  /// Pieces of the line taken back by those steps since (the careful receiver sent them again from "Not through").
  num _takenBackLater(int line) {
    final stocks = {
      for (final c in server.commands)
        if (c['command'] == 'receive' && c['inbound_line_id'] == line) server.stepResults[c['step_id']]?['stock_id'],
    };
    final back = <String, num>{
      for (final c in server.commands)
        if (_takeBacksLeft.contains(c['step_id']) && server.acceptedSteps.contains(c['step_id']) && stocks.contains(c['stock_id']))
          c['step_id'] as String: num.parse('${c['qty']}'),
    };
    return back.values.fold<num>(0, (s, q) => s + q);
  }

  bool get onOrder => find.byType(ReceiveOrderScreen).evaluate().isNotEmpty;
  bool get onList => !onOrder && find.byType(ReceiveListScreen).evaluate().isNotEmpty;
  bool get datePicker => find.byType(DatePickerDialog).evaluate().isNotEmpty;
  bool get open => server.inboundOrders.any((o) => o['order_id'] == 7);

  num received(int line) => num.parse('${server.inboundLines.firstWhere((l) => l['line_id'] == line)['qty_received']}');

  String get stage => switch (prompt) {
        'Naskenuj miesto príjmu (rampu) (napr. RAMPA)' || 'Naskenuj miesto príjmu (rampu)' => 'place',
        'Naskenuj artikel z príjemky' => 'item',
        'Spočítaj a zadaj počet (môžeš naskenovať aj nálepku)' => 'qty',
        final p => p,
      };

  /// The state of the screen, e.g. "qty+retry", "item+question", "date", "list".
  String get state {
    final where = !onOrder
        ? (onList ? 'list' : 'home')
        : datePicker
            ? 'date'
            : [stage, if (has('ask.yes')) 'question', if (has('work.retry')) 'retry'].join('+');
    return offline ? '$where+offline' : where;
  }

  /// B2 offline: the Wi-Fi goes away (or only the commands get no answer, or they are written and every answer is
  /// lost) and comes back; time passes, so the queue tries again.
  List<(int, Future<void> Function())> outageMoves() => [
        if (outages && !offline)
          (3, () async {
            switch (rnd.nextInt(3)) {
              case 0:
                log.add('the Wi-Fi is gone');
                server.down = true;
              case 1:
                log.add('the commands get no answer, the reads do');
                server.commandsDown = true;
              default:
                log.add('flaky Wi-Fi: the commands are written, their answers lost');
                server.answersLost = true;
            }
          })
        else if (outages)
          (3, () async {
            log.add('the Wi-Fi is back');
            server
              ..down = false
              ..commandsDown = false
              ..answersLost = false;
          }),
        // the Wi-Fi acts up: the person loads the receipt again (review run 256: a step written whose answer has not
        // come is in the server's total and in the queue at once)
        if (outages && onOrder) (2, () => tap('recv.refresh')),
        if (outages)
          (1, () async {
            log.add('time passes (40 s)');
            await tester.pump(const Duration(seconds: 40));
            await settle();
          }),
      ];

  /// B2 offline: a line on the screen has what the server has plus what still waits in the queue of the receipt (and
  /// the server has not written) — never a step twice, never one lost (review runs 254, 256). Not while a step waits
  /// for Retry (its result is not on the screen yet) or the screen works.
  void checkLines() {
    if (!outages || !onOrder || busy || has('work.retry') || datePicker || writtenUnknown(server, session)) return;
    for (final l in _came.keys) {
      final f = find.descendant(of: find.byKey(Key('recv.line.$l')), matching: find.byType(CountOf));
      final card = find.byKey(const Key('recv.so_far')); // the card of the item being counted (review run 346)
      final onCard = card.evaluate().isNotEmpty &&
          tester.widget<Text>(find.byKey(const Key('recv.sku'))).data == _skuOf[l];
      final waiting = [
        for (final q in session.queue.steps)
          if (q.isOf('receipt:7') && q.refused == null && q.step.command == 'receive' &&
              q.step.args['inbound_line_id'] == l && !server.acceptedSteps.contains(q.step.id))
            num.parse('${q.step.args['qty']}'),
      ].fold<num>(0, (s, q) => s + q);
      for (final (where, shown) in [
        if (f.evaluate().isNotEmpty) ('line', tester.widget<CountOf>(f.first).value),
        if (onCard) ('card of line', tester.widget<Text>(card).data!.split(' ')[1]), // "Prijaté 4 z 10 ks"
      ]) {
        if (num.parse(shown) != received(l) + waiting) {
          violation = '$where $l shows $shown, the server has ${received(l)} and $waiting waits in the queue '
              '(refused: ${[for (final q in session.queue.refused) '${q.step.command} ${q.step.args} ${q.refused}']})';
        }
      }
    }
  }

  String newTag() => 'TG${(_tag++).toString().padLeft(10, '0')}';
  String randomItem() => _codeOf[rnd.nextBool() ? 61 : 62]!;

  Future<void> tapText(String text) async {
    final f = find.text(text);
    if (f.evaluate().isEmpty) return;
    log.add('tap "$text"');
    await tester.tap(f.first, warnIfMissed: false);
    await settle();
  }

  List<(int, Future<void> Function())> moves() {
    if (!onOrder && !onList) return [(2, () => tap('menu.receive')), ...outageMoves()];
    if (!onOrder) {
      return [
        (4, () => tap('recv.order.7')),
        (1, () => scan(randomItem())),
        if (enabled('work.retry')) (2, () => tap('work.retry')),
        ...outageMoves(),
      ];
    }
    if (datePicker) {
      return [
        (3, () => scanWhileModal(randomItem(), 'the date picker')),
        (3, () => tapText('OK')),
        (2, () => tapText('Zrušiť')),
        (1, () => enter()),
        (1, () => key(LogicalKeyboardKey.escape)),
      ];
    }
    if (has('ask.yes')) {
      return [
        (2, () => tap('ask.yes')),
        (2, () => tap('ask.no')),
        (3, () => scanWhileModal(randomItem(), 'the question')),
        (1, () => key(LogicalKeyboardKey.escape)),
        (1, () => enter()),
        (1, back),
        (1, () => tap('work.retry')),
      ];
    }
    final common = <(int, Future<void> Function())>[
      ...networkMoves('/v1/inbound-orders/'),
      (1, back),
      ...outageMoves(),
      if (silent) ...[
        ...silentMoves(server, session, rnd, log, () async {
          await tester.pump(const Duration(seconds: 45));
          await settle();
        }),
        if (session.queue.refused.isNotEmpty || session.queue.stuck != null) (6, () => _notThrough()),
      ],
    ];
    final retry = [if (enabled('work.retry')) (5, () => tap('work.retry'))];
    switch (stage) {
      case 'place':
        return [
          ...retry, ...common,
          (5, () => scan('RAMPA')),
          (1, () => scan('rampa')),
          (1, () => scan('A-01-02')),                                // a shelf as the receiving place
          (1, () => scan('TG0000000026')),                           // a tag is not a place
          (1, () => scan('ZZ-99-99')),
          (1, () => scan(randomItem())),
          (1, () => type('${rnd.nextInt(10)}')),
          (1, () => enter()),
        ];
      case 'item':
        return [
          ...retry, ...common,
          (6, () => scan(randomItem())),
          (1, () => scan('8580000000555')),                          // an item not on the receipt
          (1, () => scan(' ]E0${randomItem()}\r')),                   // symbology prefix, CR
          (1, () => scan(newTag())),
          (7, () => tap('recv.undo')),                               // "take back the last scan?"
          (7, () => tap('recv.close')),                              // differences: "close anyway?"
          (3, () => tapText('Zmeniť')),                              // another receiving place
          (1, () => type('${rnd.nextInt(10)}')),
          (1, () => enter()),
          (1, () => key(LogicalKeyboardKey.escape)),
        ];
      case 'qty':
        final code = randomItem();
        return [
          ...retry, ...common,
          (5, () => type('${1 + rnd.nextInt(12)}')),
          (3, () => enter()),
          (1, () => enter(hold: true)),
          (3, () => tap('recv.confirm')),
          (2, () => tap('recv.cancel')),
          (2, () => scan(newTag())),                                 // receive into a new tag
          (1, () => scan(rnd.nextBool() ? 'TG0000000026' : 'TG0000000034')), // a tag of one of the items
          (2, () => tap('recv.best_before')),                        // the date picker
          (1, () => tap('recv.fifo')),
          (1, () => scan(code)),
          (1, () => key(LogicalKeyboardKey.backspace)),
          (1, () => key(LogicalKeyboardKey.escape)),
          (2, () => impatient('recv.confirm', code, 'receive')),
          (2, () => overlap([
                ('tap recv.confirm', () async {
                  if (has('recv.confirm')) await tester.tap(find.byKey(const Key('recv.confirm')), warnIfMissed: false);
                }),
                ('key Enter', () => tester.sendKeyEvent(LogicalKeyboardKey.enter)),
              ], [
                ('scan $code', () async => hub.add(Scan(code, ScanSource.device))),
                ('tap recv.cancel', () async {
                  if (has('recv.cancel')) await tester.tap(find.byKey(const Key('recv.cancel')), warnIfMissed: false);
                }),
                ('key 3', () => tester.sendKeyEvent(LogicalKeyboardKey.digit3)),
                ('tap recv.confirm', () async {
                  if (has('recv.confirm')) await tester.tap(find.byKey(const Key('recv.confirm')), warnIfMissed: false);
                }),
              ], 'receive')),
        ];
      default:
        return [...retry, ...common];
    }
  }

  /// Where the careless run starts.
  Future<void> startAt(int where) async {
    log.add('start at ${const ['place', 'item', 'qty', 'undo question', 'close question', 'retry'][where]}');
    if (where == 0) return;
    await scan('RAMPA');
    if (where == 1) return;
    if (where == 4) return tap('recv.close');
    await scan(randomItem());
    if (where == 2) return;
    await type('${1 + rnd.nextInt(5)}');
    if (where == 5) server.loseNextAnswer = true;
    await enter();
    if (where == 3) await tap('recv.undo');
  }

  Future<void> mistake() async {
    compound = false;
    table.add(state);
    await oneOf(moves());
  }

  /// "Not through" holds back the receipt: the person reads it (the goods stay on the ramp) and drops the steps; the
  /// steps of the receipt it held back go then.
  Future<bool> resolveRefused() async {
    if (session.queue.refused.isEmpty || datePicker || has('ask.yes') || !has('queue.badge')) return false;
    if (silent) return _notThrough(careful: true);
    await tap('queue.badge');
    for (var k = 0; k < 5 && has('queue.discard'); k++) {
      await tap('queue.discard');
      await tap('queue.discard.yes');
    }
    await back();
    return true;
  }

  Future<bool> _notThrough({bool careful = false}) =>
      useNotThrough(tester, session, rnd, used, has, tap, settle, careful: careful);

  /// The careful receiver: answers (take back: no; close with the difference: yes), retries, closes a date picker,
  /// receives on the ramp what came and is not received yet, then closes the receipt.
  Future<bool> finish() async {
    int? want;
    for (var i = 0; i < 120; i++) {
      if (await resolveRefused()) continue;
      if (datePicker) {
        await tapText('Zrušiť');
      } else if (has('ask.yes')) {
        final done = _came.keys.every((l) => received(l) >= _came[l]!);
        await tap(shows('sa líšia') && done ? 'ask.yes' : 'ask.no');
      } else if (has('work.retry')) {
        await tap('work.retry');
      } else if (!onOrder) {
        if (onList && !open) return true;
        await tap(onList ? 'recv.order.7' : 'menu.receive');
      } else if (stage == 'place') {
        await scan('RAMPA');
      } else if (stage == 'qty') {
        if (want == null) {
          await tap('recv.cancel');
          continue;
        }
        await type('${(_came[want]! - received(want)).round()}');
        await tap('recv.confirm');
        want = null;
      } else if (stage == 'item') {
        final missing = [for (final l in _came.keys) if (received(l) < _came[l]!) l];
        if (missing.isEmpty) {
          await tap('recv.close');
        } else {
          want = missing.first;
          await scan(_codeOf[want]!);
        }
      } else {
        log.add('?? prompt "$prompt"');
        return false;
      }
    }
    return false;
  }

  /// After a move: one action writes one receipt and one take back at most, and what the server wrote is told to
  /// the person or waits for Retry.
  void checkMove(int before) {
    // the queue may write several kept steps in one move (the Wi-Fi is back): they are not this move's
    // (a take back too: left without an answer and sent again from "Not through")
    final got = written('receive', before).difference(queued), undone = written('correct_receipt', before).difference(queued);
    if (got.length > 1 || undone.length > 1) {
      violation = 'one move wrote ${got.length} receipts and ${undone.length} take backs';
      return;
    }
    // after several actions the green total may be gone already (the next scan replaced it): one receipt is enough
    if (!onOrder || has('work.retry') || compound) return;
    final text = banner ?? '-';
    for (final step in got) {
      final c = server.commands.firstWhere((c) => c['step_id'] == step);
      final line = c['inbound_line_id'] as int;
      final total = formatQty('${server.stepResults[step]!['qty_received']}');
      if (!text.contains('Prijaté ${c['qty']} ks ${_skuOf[line]} — spolu $total ')) {
        violation = 'the server received ${c['qty']} ${_skuOf[line]} (together $total), the screen says "$text"';
      }
    }
    if (undone.isNotEmpty && !text.contains('Posledný sken je vrátený')) {
      violation = 'the server took back a receipt, the screen says "$text"';
    }
  }

  /// The lines have what came; every take back took back the receipt right before it; closed once.
  void checkWritten() {
    final seen = <String>{};
    final stack = <(int, String, String)>[]; // receipts written, in order: (stock id, qty, step)
    for (final c in server.commands) {
      final step = c['step_id'] as String;
      if (!server.acceptedSteps.contains(step) || !seen.add(step)) continue;
      if (c['command'] == 'receive') stack.add((server.stepResults[step]!['stock_id'] as int, '${c['qty']}', step));
      if (c['command'] == 'correct_receipt') {
        expect(stack, isNotEmpty, reason: 'a take back with no receipt before it\n$report');
        if (queued.contains(step)) {
          // left without an answer and sent again from "Not through", after newer receipts: it is of its own one
          expect(stack.map((x) => x.$1), contains(c['stock_id']), reason: 'a take back of nothing\n$report');
          stack.removeWhere((x) => x.$1 == c['stock_id']);
          continue;
        }
        // one written without an answer is not the last one the person knows of
        while (stack.length > 1 && stack.last.$1 != c['stock_id'] && server.everSilent.contains(stack.last.$3)) {
          stack.removeLast();
        }
        final (stock, qty, _) = stack.removeLast();
        expect((c['stock_id'], c['qty']), (stock, qty),
            reason: 'the take back did not take back the last receipt (stock $stock, $qty)\n$report');
      }
    }
    final closes = {
      for (final c in server.commands)
        if (c['command'] == 'close_receipt' && server.acceptedSteps.contains(c['step_id'])) c['step_id'],
    };
    expect(closes, hasLength(1), reason: 'the receipt closed ${closes.length} times\n$report');
    expect(open, isFalse, reason: 'the receipt is still open\n$report');
    if (closedCareless) return; // closed by the careless receiver: nothing more came in
    for (final l in _came.keys) {
      final got = received(l), before = afterCareless![l]! - _takenBackLater(l);
      expect(got == _came[l] || (got > _came[l]! && got == before), isTrue,
          reason: 'line $l received $got, came ${_came[l]} (careless left $before)\n$report');
    }
    expect(shows('Príjemka PR-7 je uzavretá'), isTrue, reason: 'the list does not say the receipt is closed\n$report');
  }
}

void main() {
  final env = SimEnv(_regressionSeeds);
  const steps = 25;
  if (env.zebra) setUpAll(loadRealFonts);
  tearDownAll(() {
    _states.report(env);
    _outageStates.report(env);
    // ignore: avoid_print
    if (env.stats) print('receipts without an answer: ${_Receiver.used}');
    if (env.count >= 200) {
      // about 8 of each come in 200 runs, 40 in 1000: a fixed 5 failed the 200 runs of CI by chance (4, seeds from 602942)
      for (final k in ['queue.set_aside', 'queue.again', 'queue.discard']) {
        expect(_Receiver.used[k] ?? 0, greaterThanOrEqualTo(env.count ~/ 200), reason: 'the simulator hardly used $k: ${_Receiver.used}');
      }
    }
  });

  const flowStates = ['place', 'item', 'qty', 'undo question', 'close question'];
  Future<bool> tapIf(_Receiver o, String key) async {
    if (!o.enabled(key)) return false;
    await o.tap(key);
    return true;
  }

  flowMatrix<_Receiver>(
    flow: 'receiving',
    zebra: env.zebra,
    states: flowStates,
    actions: {
      ...Operator.commonFlowActions('/v1/inbound-orders/'),
      ...Operator.codeMatrix(),
      'Cancel': (o) => tapIf(o, 'recv.cancel'),
      'Take back the last scan': (o) => tapIf(o, 'recv.undo'),
      'Close the receipt': (o) => tapIf(o, 'recv.close'),
      'best before, then ESC': (o) async {
        if (!await tapIf(o, 'recv.best_before')) return false;
        await o.key(LogicalKeyboardKey.escape);
        return true;
      },
      'answer yes': (o) => tapIf(o, 'ask.yes'),
      'answer no': (o) => tapIf(o, 'ask.no'),
      'scan while asked': (o) async {
        if (!o.has('ask.yes')) return false;
        await o.scanWhileModal(_codeOf[61]!, 'the question');
        return true;
      },
    },
    start: (tester) async {
      final (server, hub, session) = await _open(tester);
      return _Receiver(tester, server, hub, 0, session);
    },
    reach: (o, state) async {
      if (state == 'close question') {
        // closing asks about the difference once something came (with nothing received there is no Close)
        await o.startAt(1);
        await o.scan(_codeOf[61]!);
        await o.type('2');
        await o.enter();
        await o.tap('recv.close');
        return o.has('ask.yes');
      }
      await o.startAt(flowStates.indexOf(state));
      return o.state.split('+').contains(state.endsWith('question') ? 'question' : state);
    },
    finish: (o) async {
      // a step of the careless moment that waits for Retry is the operator's: sent first, as in the simulator
      for (var i = 0; i < 5 && o.has('work.retry'); i++) {
        await o.tap('work.retry');
      }
      o.handOver();
      return o.finish();
    },
    checkWritten: (o) => o.checkWritten(),
    checkMove: (o, before) => o.checkMove(before),
  );

  // B2 offline: [outages] = the queue of the device is on and the Wi-Fi goes away and comes back
  void careless(int seed, {bool outages = false, bool silent = false}) {
    testWidgets('careless receiver${outages ? ' with Wi-Fi outages' : ''}${silent ? ' and a step without an answer' : ''}, seed $seed${env.zebra ? ' (Zebra)' : ''}',
        (tester) async {
      if (env.zebra) useZebraScreen(tester, fontScale: 1.15);
      final (server, hub, session) = await _open(tester, outages: outages);
      final run = _Receiver(tester, server, hub, seed, session, outages: outages, silent: silent);
      server.silentCommands = {'receive', 'correct_receipt'};
      run.table.runs++;
      await run.startAt(const [0, 1, 2, 3, 3, 4, 4, 5][run.rnd.nextInt(8)]); // a question twice as often

      for (var i = 0; i < (silent ? 40 : steps); i++) {
        final refusedBefore = server.refused, before = server.commands.length, queuedBefore = run.queued.length;
        await run.mistake();
        final e = tester.takeException() ?? run.exception;
        expect(e, isNull, reason: 'exception $e\n${run.report}');
        run
          ..checkMove(before)
          ..checkLines();
        expect(run.violation, isNull, reason: run.report);
        // a step of the queue the server refuses goes to "Not through", not into a red message of the screen
        final fromQueue = session.queue.length > 0 || run.queued.length != queuedBefore;
        if (server.refused > refusedBefore && run.onOrder && !run.has('ask.yes') && !run.datePicker && !run.compound &&
            !fromQueue) {
          expect(find.byKey(const Key('work.error')), findsOneWidget,
              reason: 'the server refused a step (${server.lastRefusal}) without a red message\n${run.report}');
        }
      }
      server
        ..silenceNext = null
        ..silentSteps.clear();
      run
        ..calmNetwork()
        ..log.add('--- careful receiver');
      if (outages) {
        // the network is back: the queue writes what it kept (it tries again after its pause)
        for (var i = 0; i < 6 && session.queue.length > 0; i++) {
          if (session.queue.refused.isNotEmpty) {
            // the careful receiver answers a question or closes a date picker first, then reads "Not through"
            if (run.datePicker) await run.tapText('Zrušiť');
            if (run.has('ask.yes')) await run.tap('ask.no');
            await run.resolveRefused();
          }
          await tester.pump(const Duration(seconds: 31));
          await run.settle();
        }
        // only a step held back by a refused one of its receipt ("Not through") waits
        final held = {for (final q in session.queue.refused) q.doc};
        expect([for (final q in session.queue.steps) if (q.refused == null && !held.contains(q.doc)) q.step.command],
            isEmpty, reason: 'the queue did not empty when the network came back\n${run.report}');
        run.checkLines();
        expect(run.violation, isNull, reason: run.report);
      }
      // a step of the careless receiver that waits for Retry is theirs: the careful one sends it first
      for (var i = 0; i < 5 && run.has('work.retry'); i++) {
        await run.tap('work.retry');
      }
      run.handOver();

      expect(await run.finish(), isTrue, reason: 'stuck: "${run.prompt}" (${run.state})\n${run.report}');
      final e = tester.takeException() ?? run.exception;
      expect(e, isNull, reason: 'exception $e\n${run.report}');
      run.checkWritten();
      expect(session.queue.steps.map((q) => '${q.step.command} ${q.refused}'), isEmpty,
          reason: 'steps left in the queue\n${run.report}');
      run.table.met(seed, run.knownMet);
      await tester.pump(const Duration(seconds: 20)); // a slow answer still on the way
    });
  }

  for (final seed in env.seeds) {
    careless(seed);
  }
  for (final seed in {...env.seeds.take(max(1, env.count ~/ 2)), ..._outageRegressionSeeds}) {
    careless(seed, outages: true);
  }
  for (final seed in {...env.seeds.take(max(1, env.count ~/ 2)), ..._silentRegressionSeeds}) {
    careless(seed, outages: true, silent: true);
  }
}
