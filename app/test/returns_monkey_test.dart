import 'dart:math' show max;

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/screens/returns.dart';
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/widgets/stow_ui.dart' show CountOf, ListCard;

import 'fake_server.dart';
import 'sim_operator.dart';
import 'zebra_screen.dart';

/// Simulated careless storekeeper at customer returns (review v22 C4): DV-5 announced by the ERP (2 brake pads) and
/// returns started on the reader. A random run of mistakes (another item over the one being counted, no condition or
/// reason, damaged goods to the ramp, a tag or an unknown code as the place, digits on the keypad, Enter and a held
/// Enter, ESC, backspace, the expiry date in its modal window, "take back the last scan", closing with differences,
/// cancelling a return, a lost answer, a lost reload, a step lost on the way, a 500 page, slow Wi-Fi, impatient and
/// overlapping presses, Back), then a careful one takes over: receives on DV-5 what came and closes it.
///
/// After every move: no exception, a refusal says so in red, one action writes at most one step of a kind, what the
/// server wrote is told to the person or waits for Retry, and the lines on the screen have what the server has plus what
/// waits in the queue of the device. At the end DV-5 has what came (more only when the careless one received more and
/// was told so), every take back took back the last receipt, and DV-5 was closed once.
///
/// Environment: see [SimEnv] (MONKEY_SEEDS, MONKEY_SEED_BASE, MONKEY_SCREEN=zebra, MONKEY_STATS=1).

/// Seeds that once found a fault; they run in every gate.
const _regressionSeeds = <int>[383201, 383304, 383476, 384109];

/// Seeds of the runs with Wi-Fi outages and with a step without an answer that once found a fault.
const _outageRegressionSeeds = <int>[];
const _silentRegressionSeeds = <int>[383004, 383015, 383037, 383039, 383144];

/// What came with DV-5: 2 sellable brake pads and a damaged filter the ERP did not announce.
const _came = [
  (item: 40, code: '8580000000001', qty: 2, condition: 'sellable', reason: 'WRONG_PART', place: 'RAMPA'),
  (item: 41, code: '8580000000099', qty: 1, condition: 'damaged', reason: 'TRANSPORT', place: 'KARANTENA'),
];
const _skuOf = {40: 'BRZ-100', 41: 'FIL-200'};
const _commands = ['receive_return', 'correct_receipt', 'close_receipt', 'cancel_return', 'create_return'];

final _states = StateTable('returns simulator', const ['item', 'details', 'place', 'question', 'retry']);
final _outageStates = StateTable('returns simulator, Wi-Fi outages', const ['item', 'details', 'offline']);

/// [outages]: a server with the queue of the device (B2) and the codes of the warehouse, read without network.
Future<(FakeServer, ScanHub, Session)> _open(WidgetTester tester, {bool outages = false}) async {
  forgetReturnPlaces();
  final server = FakeServer()..userCommands = [..._commands];
  if (outages) {
    server
      ..offline = {'max_steps': 2000, 'max_hours': 8}
      ..warehouseIds = [1]
      ..syncCodes = ['RAMPA', 'KARANTENA', 'A-01-02', for (final x in _came) x.code];
  }
  final session = newSession(server);
  final hub = ScanHub();
  await session.start();
  await session.connect('http://10.0.0.5:8080', deviceToken);
  await session.login('jano', '1234');
  await tester.pumpWidget(StowmeshApp(session: session, scanner: hub));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(const Key('menu.returns')));
  await tester.pumpAndSettle();
  hub.startKeyboard();
  addTearDown(hub.dispose);
  return (server, hub, session);
}

class _Returner extends Operator {
  _Returner(super.tester, super.server, super.hub, super.seed, this.session, {this.outages = false, this.silent = false}) {
    session.queue.addListener(_noteQueued);
  }

  final Session session;

  /// B2 offline: the Wi-Fi goes away and comes back during the careless run.
  final bool outages;

  /// The server gives no answer to one step while it answers the others.
  final bool silent;
  static final used = <String, int>{}; // what the person did with the steps in "Not through", over all runs

  /// Steps that were in the queue of the device: they go from there, without a word on the screen.
  final queued = <String>{};
  void _noteQueued() => queued.addAll([for (final q in session.queue.steps) q.step.id]);
  @override
  Set<String> get keptSteps => queued;

  StateTable get table => outages ? _outageStates : _states;

  Map<String, num> afterCareless = const {}; // what DV-5 had when the careful one took over
  Set<String> carelessCloses = const {}; // closes of DV-5 the careless one made, also those still unanswered

  bool get onReturn => find.byType(ReturnOrderScreen).evaluate().isNotEmpty;
  bool get onList => !onReturn && find.byType(ReturnsListScreen).evaluate().isNotEmpty;
  int get orderId => tester.widget<ReturnOrderScreen>(find.byType(ReturnOrderScreen).first).orderId;
  bool get datePicker => find.byType(DatePickerDialog).evaluate().isNotEmpty;
  bool get open => server.returnOrders.any((o) => o['order_id'] == 5);

  num receivedAs(int item, String condition, String reason) => server.returnLines[5]!
      .where((l) => l['item_id'] == item && l['return_condition'] == condition && l['return_reason'] == reason)
      .fold<num>(0, (s, l) => s + num.parse('${l['qty_received']}'));
  Map<String, num> get received => {for (final x in _came) x.code: receivedAs(x.item, x.condition, x.reason)};
  bool get allCame => _came.every((x) => received[x.code]! >= x.qty);

  String get stage => switch (prompt) {
        'Naskenuj vrátený artikel' => 'item',
        'Spočítaj, vyber stav a dôvod' => 'details',
        'Naskenuj miesto pre predajný tovar' || 'Naskenuj miesto karantény' => 'place',
        final p => p,
      };

  String get state {
    final where = !onReturn
        ? (has('ret.create') ? 'new' : (onList ? 'list' : 'home'))
        : (datePicker ? 'date' : [stage, if (has('ask.yes')) 'question'].join('+'));
    return [where, if (has('work.retry')) 'retry', if (offline) 'offline'].join('+');
  }

  String randomItem() => _came[rnd.nextInt(_came.length)].code;

  /// A tap on what may be below the fold on the Zebra: the person scrolls to it first.
  @override
  Future<void> tap(String key) async {
    final f = find.byKey(Key(key));
    if (key.startsWith('ret.') && f.evaluate().isNotEmpty) {
      await tester.ensureVisible(f.first);
      await tester.pump();
    }
    await super.tap(key);
  }

  /// A button of the date picker; "Zrušiť" is also a button of the screen under it.
  Future<void> tapText(String text) async {
    final f = find.descendant(of: find.byType(DatePickerDialog), matching: find.text(text));
    if (f.evaluate().isEmpty) return;
    log.add('tap "$text"');
    await tester.tap(f.last, warnIfMissed: false);
    await settle();
  }

  /// The quantity, the condition and the reason of the scanned item, some of them left out now and then.
  Future<void> fill() async {
    if (rnd.nextInt(8) > 0) await type('${1 + rnd.nextInt(3)}');
    if (rnd.nextInt(8) > 0) await tap(rnd.nextInt(3) > 0 ? 'ret.cond.sellable' : 'ret.cond.damaged');
    if (rnd.nextInt(8) > 0) await tap(rnd.nextInt(3) > 0 ? 'ret.reason.WRONG_PART' : 'ret.reason.TRANSPORT');
  }

  /// Leaves with a step without an answer and closes its notice on the home screen: the step goes to "Not through". Or
  /// does not mind the notice, opens the same return again and closes or cancels it (review run 383).
  Future<void> leaveIt() async {
    final order = onReturn ? orderId : null;
    for (var i = 0; i < 4 && (onReturn || onList); i++) {
      await back();
    }
    if (order != null && rnd.nextInt(3) == 0) {
      await tap('menu.returns');
      await tap('ret.order.$order');
      await tap(has('ret.close') ? 'ret.close' : 'ret.cancel');
      if (has('ask.yes')) {
        await tester.pump(const Duration(seconds: 1));
        await tap('ask.yes');
      }
      return;
    }
    await tap('home.notice_close');
    if (rnd.nextBool()) await tap('menu.returns');
  }

  Future<bool> notThrough({bool careful = false}) =>
      useNotThrough(tester, session, rnd, used, has, tap, settle, careful: careful);

  List<(int, Future<void> Function())> moves() {
    final around = <(int, Future<void> Function())>[
      if (outages) ...wifiOutages(),
      if (silent) ...[
        ...silentMoves(server, session, rnd, log, () async {
          await tester.pump(const Duration(seconds: 45));
          await settle();
        }),
        if (session.queue.refused.isNotEmpty || session.queue.stuck != null) (6, () => notThrough()),
        if (has('work.retry') && !has('ask.yes') && !datePicker) (8, leaveIt),
      ],
    ];
    if (!onReturn) {
      if (has('ret.create')) return [(3, () => tap('ret.create')), (1, back)];
      if (!onList) {
        return [
          (4, () => tap('menu.returns')),
          if (has('home.notice_close')) (3, () => tap('home.notice_close')),
          ...around,
        ];
      }
      final own = server.returnOrders.where((o) => o['order_id'] != 5).lastOrNull?['order_id'];
      return [
        (6, () => tap('ret.order.5')),
        if (own != null) (2, () => tap('ret.order.$own')),
        (own == null ? 2 : 1, () => tap('ret.new')),
        if (enabled('work.retry')) (3, () => tap('work.retry')),
        if (rnd.nextInt(4) == 0) (1, back),
        ...networkMoves('/v1/inbound-orders'),
        ...around,
      ];
    }
    if (datePicker) {
      return [
        (3, () => scanWhileModal(randomItem(), 'the date picker')),
        (3, () => tapText('OK')),
        (2, () => tapText('Zrušiť')),
        (1, () => key(LogicalKeyboardKey.escape)),
      ];
    }
    if (has('ask.yes')) {
      return [
        (3, () => tap('ask.yes')),
        (3, () => tap('ask.no')),
        (3, () => scanWhileModal(randomItem(), 'the question')),
        (1, () => key(LogicalKeyboardKey.escape)),
        (1, () => enter()),
        (1, back),
      ];
    }
    final common = <(int, Future<void> Function())>[
      if (enabled('work.retry')) (6, () => tap('work.retry')),
      ...networkMoves('/v1/inbound-orders/'),
      (1, back),
      ...around,
    ];
    final code = randomItem();
    switch (stage) {
      case 'item':
        return [
          ...common,
          (9, () => scan(code)),
          (1, () => scan('BRZ-100')),
          (1, () => scan('8580000000555')),                          // an unknown item
          (1, () => scan('RAMPA')),                                  // the place before the item
          (1, () => scan('https://example.com/x')),
          (6, () => tap('ret.undo')),
          (4, () => tap('ret.close')),
          (3, () => tap('ret.cancel')),
          (1, () => tap('ret.change_places')),
          (1, () => type('${rnd.nextInt(10)}')),
          (1, () => enter()),
          (1, () => key(LogicalKeyboardKey.escape)),
        ];
      case 'details':
        return [
          ...common,
          (10, fill),
          (8, () => tap('ret.confirm')),
          (3, () => enter()),
          (1, () => enter(hold: true)),
          (1, () => type('${rnd.nextInt(10)}')),
          (1, () => tap('ret.cond.damaged')),
          (1, () => tap('ret.cond.sellable')),
          (1, () => tap('ret.reason.TRANSPORT')),
          (1, () => tap('ret.cancel')),
          (1, () => tap('ret.best_before')),
          (1, () => tap('ret.change_places')),
          (1, () => scan(code)),                                     // another item (or the same) over this one
          (1, () => scan('RAMPA')),
          (1, () => key(LogicalKeyboardKey.backspace)),
          (1, () => key(LogicalKeyboardKey.escape)),
          (2, () async {
            await fill();
            await impatient('ret.confirm', code, 'receive_return');
          }),
          (2, () async {
            await fill();
            await overlap([
              ('tap ret.confirm', () => _press('ret.confirm')),
              ('key Enter', () => tester.sendKeyEvent(LogicalKeyboardKey.enter)),
            ], [
              ('scan $code', () async => hub.add(Scan(code, ScanSource.device))),
              ('tap ret.cancel', () => _press('ret.cancel')),
              ('key 3', () => tester.sendKeyEvent(LogicalKeyboardKey.digit3)),
              ('tap ret.confirm', () => _press('ret.confirm')),
            ], 'receive_return');
          }),
        ];
      case 'place':
        return [
          ...common,
          (6, () => scan('RAMPA')),
          (6, () => scan('KARANTENA')),
          (1, () => scan('a-01-02')),
          (1, () => scan('TG0000000026')),                           // a tag is not a place
          (1, () => scan('ZZ-99-99')),
          (1, () => scan(code)),
          (1, () => type('${rnd.nextInt(10)}')),
          (1, () => enter()),
          (1, () => tap('ret.cancel')),
          (2, () => overlap([
                ('scan RAMPA', () async => hub.add(const Scan('RAMPA', ScanSource.device))),
                ('scan KARANTENA', () async => hub.add(const Scan('KARANTENA', ScanSource.device))),
              ], [
                ('scan RAMPA', () async => hub.add(const Scan('RAMPA', ScanSource.device))),
                ('scan $code', () async => hub.add(Scan(code, ScanSource.device))),
                ('tap ret.cancel', () => _press('ret.cancel')),
              ], 'receive_return')),
        ];
      default:
        return common;
    }
  }

  Future<void> _press(String key) async {
    if (has(key)) await tester.tap(find.byKey(Key(key)).first, warnIfMissed: false);
  }

  /// Where the careless run starts.
  Future<void> startAt(int where) async {
    log.add('start at ${const ['list', 'item', 'details', 'place', 'undo question', 'close question', 'retry', 'own return'][where]}');
    if (where == 0) return;
    if (where == 7) {
      await tap('ret.new');
      return tap('ret.create');
    }
    await tap('ret.order.5');
    if (where == 1) return;
    await scan(randomItem());
    if (where == 2) return;
    await type('${1 + rnd.nextInt(3)}');
    await tap('ret.cond.sellable');
    await tap('ret.reason.WRONG_PART');
    await tap('ret.confirm');
    if (where == 3) return;
    if (where == 6) server.loseNextAnswer = true;
    await scan('RAMPA');
    if (where == 4) await tap('ret.undo');
    if (where == 5) await tap('ret.close');
  }

  Future<void> mistake() async {
    compound = false;
    table.add(state);
    await oneOf(moves());
  }

  /// The careful storekeeper: reads "Not through" first, sends what waits for Retry, leaves returns that are not theirs,
  /// receives on DV-5 what came and is not received yet and closes it, confirming the difference.
  Future<bool> finish() async {
    var placesChosen = false, fresh = false;
    for (var i = 0; i < 120; i++) {
      final missing = _came.where((x) => received[x.code]! < x.qty).firstOrNull;
      if (!datePicker && session.queue.refused.isNotEmpty && await notThrough(careful: true)) continue;
      if (datePicker) {
        await tapText('Zrušiť');
      } else if (has('ask.yes')) {
        await tap(shows('sa líšia') && missing == null && orderId == 5 ? 'ask.yes' : 'ask.no');
      } else if (has('work.retry')) {
        await tap('work.retry');
      } else if (has('ret.create')) {
        await back();
      } else if (!onReturn) {
        if (onList && !open) return true;
        await tap(onList ? 'ret.order.5' : 'menu.returns');
      } else if (orderId != 5) {
        await back();
      } else if (stage == 'item') {
        if (!placesChosen && has('ret.change_places')) await tap('ret.change_places'); // the careless one's
        placesChosen = true;
        fresh = missing != null;
        await (missing == null ? tap('ret.close') : scan(missing.code));
      } else if (missing == null || !fresh) {
        await tap('ret.cancel'); // begun by the careless one
      } else if (stage == 'details') {
        await type('${(missing.qty - received[missing.code]!).round()}');
        await tap('ret.cond.${missing.condition}');
        await tap('ret.reason.${missing.reason}');
        await tap('ret.confirm');
      } else if (stage == 'place') {
        await scan(missing.place);
      } else {
        log.add('?? prompt "$prompt"');
        return false;
      }
    }
    return false;
  }

  /// After a move: one step of a kind at most, and what the server wrote is told to the person or waits for Retry.
  void checkMove(int before) {
    final got = {for (final c in _commands) c: written(c, before, queued)};
    for (final MapEntry(:key, :value) in got.entries) {
      if (value.length > 1) violation = 'one move wrote ${value.length} steps of $key';
    }
    Map<String, dynamic> sent(String step) => server.commands.firstWhere((c) => c['step_id'] == step);
    // closing or cancelling a return is not even sent while goods received on it have no answer (review run 383)
    for (final c in server.commands.skip(before)) {
      if (c['command'] != 'close_receipt' && c['command'] != 'cancel_return') continue;
      final order = c['order_id'];
      final lost = [?session.unsent?.step, for (final q in session.queue.steps) q.step].where((s) =>
          s.command == 'receive_return' && s.args['order_id'] == order && !server.acceptedSteps.contains(s.id));
      if (lost.isNotEmpty) {
        violation = '${c['command']} of return $order was sent while ${lost.first.args['qty']} ${_skuOf[lost.first.args['item_id']]} '
            'received on it had no answer';
      }
    }
    if (has('work.retry') || compound || (!onReturn && !onList)) return;
    final text = banner ?? '-';
    if (onReturn) {
      for (final step in got['receive_return']!) {
        final c = sent(step);
        if (!text.contains('Prijaté ${c['qty']} ks ${_skuOf[c['item_id']]} — ')) {
          violation = 'the server received ${c['qty']} ${_skuOf[c['item_id']]}, the screen says "$text"';
        }
      }
      if (got['correct_receipt']!.isNotEmpty && !text.contains('Posledný sken je vrátený')) {
        violation = 'the server took back a receipt, the screen says "$text"';
      }
      if (got['close_receipt']!.isNotEmpty || got['cancel_return']!.isNotEmpty) {
        violation = 'the return was closed or cancelled, its screen is still open';
      }
    }
  }

  /// The lines on the screen have what the server has, plus what waits in the queue and is not written: never a step
  /// twice, never one missing.
  void checkLines() {
    if (!onReturn || busy || datePicker || has('work.retry') || writtenUnknown(server, session)) return;
    // a take back waiting in the queue is not foretold; written without an answer, the screen reads it once it comes (seed 383037)
    if (session.queue.steps.any((q) => q.step.command == 'correct_receipt' && server.acceptedSteps.contains(q.step.id))) return;
    final list = find.descendant(of: find.byType(ReturnOrderScreen), matching: find.byType(ListView));
    if (list.evaluate().isEmpty) return;
    final cards = (tester.widget<ListView>(list.first).childrenDelegate as SliverChildListDelegate).children;
    final shown = cards.whereType<ListCard>().fold<num>(0, (s, l) => s + num.parse((l.trailing! as CountOf).value));
    final has_ = server.returnLines[orderId]!.fold<num>(0, (s, l) => s + num.parse('${l['qty_received']}'));
    final waiting = [
      for (final q in session.queue.steps)
        if (q.isOf('return:$orderId') && q.refused == null && q.step.command == 'receive_return' &&
            !server.acceptedSteps.contains(q.step.id))
          num.parse('${q.step.args['qty']}'),
    ].fold<num>(0, (s, q) => s + q);
    if (shown != has_ + waiting) {
      violation = 'the lines of return $orderId show $shown pieces, the server has $has_ and $waiting wait in the queue '
          '(the screen says "${banner ?? '-'}")';
    }
  }

  void takeOver() {
    log.add('--- careful storekeeper');
    // a take back of theirs still without an answer goes from "Not through" later (seed 383015)
    final takenBack = [?session.unsent?.step, for (final q in session.queue.steps) q.step]
        .where((s) => s.command == 'correct_receipt' && !server.acceptedSteps.contains(s.id));
    num later(int item, String condition, String reason) => takenBack.where((s) {
          final line = server.returnLines[5]!.where((l) => l['line_id'] == server.receipts[s.args['stock_id']]?.$1).firstOrNull;
          return line?['item_id'] == item && line?['return_condition'] == condition && line?['return_reason'] == reason;
        }).fold<num>(0, (n, s) => n + num.parse('${s.args['qty']}'));
    afterCareless = {for (final x in _came) x.code: received[x.code]! - later(x.item, x.condition, x.reason)};
    carelessCloses = {
      for (final c in server.commands) if (c['command'] == 'close_receipt' && c['order_id'] == 5) c['step_id'] as String,
      for (final q in session.queue.steps) if (q.step.command == 'close_receipt') q.step.id,
      if (session.unsent case final u? when u.step.command == 'close_receipt') u.step.id,
    };
  }

  /// DV-5 has what came and was closed once; every take back took back the receipt the person knew as the last one.
  void checkWritten() {
    final seen = <String>{};
    final stack = <(int, String, String)>[]; // receipts written, in order: (stock id, qty, step)
    for (final c in server.commands) {
      final step = c['step_id'] as String;
      if (!server.acceptedSteps.contains(step) || !seen.add(step)) continue;
      if (c['command'] == 'receive_return') stack.add((server.stepResults[step]!['stock_id'] as int, '${c['qty']}', step));
      if (c['command'] != 'correct_receipt') continue;
      expect(stack.map((x) => x.$1), contains(c['stock_id']), reason: 'a take back of nothing\n$report');
      final last = stack.lastWhere((x) => x.$1 == c['stock_id']);
      // one written without the screen of the return knowing (sent again from "Not through") is not its last one
      final newer = stack.skip(stack.indexOf(last) + 1).where((x) => !queued.contains(x.$3) && !server.everSilent.contains(x.$3));
      if (!queued.contains(step)) expect(newer, isEmpty, reason: 'the take back did not take back the last receipt\n$report');
      expect(c['qty'], last.$2, reason: 'the take back took back another quantity\n$report');
      stack.remove(last);
    }
    final closes = {
      for (final c in server.commands)
        if (c['command'] == 'close_receipt' && c['order_id'] == 5 && server.acceptedSteps.contains(c['step_id'])) c['step_id'],
    };
    expect(closes, hasLength(1), reason: 'DV-5 closed ${closes.length} times\n$report');
    if (carelessCloses.contains(closes.single)) return; // closed by the careless one: nothing more came in
    for (final x in _came) {
      final got = received[x.code]!, before = afterCareless[x.code]!;
      expect(got == x.qty || (got > x.qty && got >= before), isTrue,
          reason: '${x.code}: $got received, ${x.qty} came (careless left $before)\n$report');
    }
    expect(shows('Vratka DV-5 je uzavretá'), isTrue, reason: 'the list does not say the return is closed\n$report');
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
    if (env.stats) print('returned goods without an answer: ${_Returner.used}');
    if (env.count >= 200) {
      for (final k in ['queue.again', 'queue.discard']) {
        expect(_Returner.used[k] ?? 0, greaterThanOrEqualTo(5), reason: 'the simulator hardly used $k: ${_Returner.used}');
      }
    }
  });

  void careless(int seed, {bool outages = false, bool silent = false}) {
    testWidgets('careless returns${outages ? ' with Wi-Fi outages' : ''}${silent ? ' and a step without an answer' : ''}, seed $seed'
        '${env.zebra ? ' (Zebra)' : ''}', (tester) async {
      if (env.zebra) useZebraScreen(tester, fontScale: 1.15);
      final (server, hub, session) = await _open(tester, outages: outages);
      final run = _Returner(tester, server, hub, seed, session, outages: outages, silent: silent);
      server.silentCommands = {..._commands};
      run.table.runs++;
      await run.startAt(const [0, 1, 2, 3, 4, 4, 5, 5, 6, 7][run.rnd.nextInt(10)]);

      for (var i = 0; i < (silent ? 40 : steps); i++) {
        final refusedBefore = server.refused, before = server.commands.length, queuedBefore = {...run.queued};
        await run.mistake();
        final e = tester.takeException() ?? run.exception;
        expect(e, isNull, reason: 'exception $e\n${run.report}');
        run
          ..checkMove(before)
          ..checkLines();
        expect(run.violation, isNull, reason: run.report);
        final fromQueue = session.queue.length > 0 || run.queued.length != queuedBefore.length;
        if (server.refused > refusedBefore && run.onReturn && !run.has('ask.yes') && !run.datePicker && !run.compound &&
            !fromQueue) {
          expect(find.byKey(const Key('work.error')), findsOneWidget,
              reason: 'the server refused a step (${server.lastRefusal}) without a red message\n${run.report}');
        }
      }
      server
        ..silenceNext = null
        ..silentSteps.clear();
      run.calmNetwork();
      await tester.pump(const Duration(seconds: 31)); // the queue tries again after its pause
      await run.settle();
      // a step of the careless one that waits for Retry is theirs: it goes first
      for (var i = 0; i < 5 && run.has('work.retry'); i++) {
        await run.tap('work.retry');
      }
      run.takeOver();

      expect(await run.finish(), isTrue, reason: 'stuck: "${run.prompt}" (${run.state})\n${run.report}');
      final e = tester.takeException() ?? run.exception;
      expect(e, isNull, reason: 'exception $e\n${run.report}');
      expect(run.violation, isNull, reason: run.report);
      run.checkWritten();
      expect(session.queue.steps.map((q) => '${q.step.command} ${q.refused}'), isEmpty,
          reason: 'steps left in the queue\n${run.report}');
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
