import 'dart:io';
import 'dart:math';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/screens/pick_list.dart' show PickListScreen;
import 'package:stowmesh_scanner/screens/pick_order.dart' show PickOrderScreen;
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/widgets/scan_bar.dart';
import 'package:stowmesh_scanner/widgets/stow_ui.dart';
import 'package:stowmesh_scanner/widgets/work_steps.dart' show WorkSteps;

import 'fake_server.dart';
import 'flow_skips.dart';
import 'pick_offline_test.dart' show openOffline;
import 'pick_test.dart' show openOrder;
import 'sim_operator.dart' show kodPattern, scanAskProblem, scanMatrixCodes, scrollToQueueButton, silentMoves, useNotThrough, writtenUnknown;
import 'zebra_screen.dart';

/// Simulated careless picker: a random run of mistakes (wrong place, wrong item, unknown codes, keypad keys,
/// "later", "not found", closing the parcel, a glove beside "+", scans and Back while a question is open, lost
/// network, lost reloads, a 500 page, replans, slow Wi-Fi, random answers, impatient taps / double taps / sliding
/// taps / scans / Enter while a step is on the way, a second action before the first one is answered), then a
/// careful picker takes over. Whatever happened before, the careful picker must finish the document — the app must
/// never get stuck, throw, or lose a refusal without a red message — and at the end every accepted pick came from
/// where the goods lie, into a parcel of this order, every question after a pick was answered once, and the screen
/// says the document is picked (review v16 T3). The runs "and a colleague" have a second person online on the same
/// order while the steps of this one wait in the queue (review v20 chapter C).
///
/// The run starts in a random step (parcel, place, item, quantity) and the moves are weighted by what the screen
/// shows, so every state gets its share of mistakes (review v16 T5: from the parcel step alone 72 % of the moves
/// were spent there); with 100+ seeds the run fails when a state gets less than [_minShare] of the moves.
///
/// MONKEY_SEEDS=1000 runs more seeds (release gate); the default keeps CI fast. MONKEY_SEED_BASE moves the seeds
/// (the gate takes it from the commit, so every version meets other runs — review v16 T9); the seeds in
/// [_regressionSeeds] (runs that once failed) always run too. MONKEY_SCREEN=zebra runs on the screen of the
/// Zebra MC3300x (320 × 533 dp, compact layout, font ×1.15, real fonts — review v16 T1).

/// Seeds that once found a fault; they run in every gate.
const _regressionSeeds = <int>[
  85, 148, // 18.12.2026 (test #70 R2): Back on the last item left the order with its parcel open, gone from the list
  228, // 18.12.2026: a typed "0" + Enter wrote "not found" without a question
  7113, 7117, 7134, 7291, 7383, // 12.12.2026: the document opened while the answer got lost — an empty screen, no Retry
  9824, // 12.12.2026: Retry of a lost "close parcel" left the closed parcel as the current one
  63432, // 12.12.2026 (Zebra): a "later" written after the app gave up (16 s) was blamed on the next Enter
  896103, // 12.12.2026: "+" right after a refused pick hid the red refusal
  209409, // 16.12.2026: "Later" right after a refused pick hid the red refusal
  32876, // 16.12.2026: the simulator took the second tap of a double tap, sent after the answer, as a press while busy
  739675, // 18.12.2026: "Not found" right after a refused pick hid the red refusal
  739712, // 18.12.2026: the simulator blamed on Enter the "not found" of a tap before, still loading the reasons
  739732, 739832, // 18.12.2026: a confirm while the reasons of "not found" loaded: the question of that pick got lost
  739983, // 18.12.2026: Back on a done order asked "close the parcel?" and the next Enter closed it
  405309, // 22.12.2026: "Close parcel" tapped again while the lost closing waited for Retry sent a new closing
  768457, // 27.12.2026 (Zebra): Confirm pressed on after a refused 5 wrote the 2 the server offered instead
];

/// Seeds of the run with Wi-Fi outages that once found a fault; they run with outages in every gate.
const _outageRegressionSeeds = <int>[
  775427, // 22.12.2026: the list read again while "save the count?" was open, then Yes wrote a pick without its place
  775444, // 22.12.2026: a new parcel closed the open one before the picks waiting in the queue for it were sent
  482434, 482572, // 22.12.2026: the simulator blamed on a scan under a question the steps the queue wrote meanwhile
  211720, // 23.12.2026: Retry of a failed load left the screen looking idle; a second Retry loaded twice, no wait card
  140756, // 23.12.2026: a load the screen started by itself during the wait was counted as busy since the press
  561894, // 25.12.2026: the careful picker did not read "Not through" when the run ended on the list, which has no badge
  85, // 24.12.2026: with a colleague: fails when the screen does not load the order again after a refused step
  578270, // 26.12.2026: a "not found" written late and then dropped in "Not through" was offered again
  938037, // 25.12.2026: with a colleague: Enter into an open question was taken as a press into the loading screen under it
  395677, // 27.12.2026: the simulator blamed on a scan under a question the replan of a step the queue wrote meanwhile
  474540, // 29.12.2026: with a colleague: the item scanned again after a refused 2 offered the 2 again, not the 1 left
];

/// Seeds of the runs with a step the server does not answer that once found a fault.
const _silentRegressionSeeds = <int>[
  133, 142, 971317, 971367, 971373, 971391, 971395, 1500378, // 26.12.2026: a task done again after its step was set aside, then both sent
  481983, // 27.12.2026: the simulator stopped on two steps in "Not through", each with its own button
];

/// … and with another label meanwhile.
const _labelRegressionSeeds = <int>[
  768403, // 27.12.2026: two readings of the screen held the queue at once and the step sent again was never sent
  836807, // 27.12.2026: closing refused for a pick without an answer said "wait for the network" though it was in "Not through"
];

const _barcode = {'BRZ-100': '8580000000001', 'FIL-200': '8580000000099'};
const _doneText = 'Doklad VY-001 je vychystaný';

/// The document: what each task wants, where the goods lie and which tag holds which item.
const _qtyOf = {7: 2, 8: 1}, _placeOf = {7: 101, 8: 102}, _itemOf = {7: 40, 8: 41};
// a sticker of another system is a tag like an own one (review v19 H1)
const _tagItem = {'TG0000000026': 40, 'TG0000000034': 41, '1127D1LD': 40, '1127D1LE': 41};

FakeServer _warehouse() => FakeServer()
  ..itemPlaces = {
    40: {101},
    41: {102},
  }
  ..pickRows = [
    {
      'task_id': 7,
      'order_id': 3,
      'erp_doc_no': 'VY-001',
      'item_id': 40,
      'sku': 'BRZ-100',
      'item_name': 'Brzdové platničky',
      'uom': 'ks',
      'location_id': 101,
      'place_code': 'A-01-02',
      'location_code': 'A-01-02',
      'qty_to_pick': '2.000',
      'later_at': null,
    },
    {
      'task_id': 8,
      'order_id': 3,
      'erp_doc_no': 'VY-001',
      'item_id': 41,
      'sku': 'FIL-200',
      'item_name': 'Olejový filter',
      'uom': 'ks',
      'location_id': 102,
      'place_code': 'B-05-01',
      'location_code': 'B-05-01',
      'qty_to_pick': '1.000',
      'later_at': null,
    },
  ];

/// States of the screen whose share of the moves is measured (one move can count in two: "qty" and "question").
const _buckets = ['parcel', 'place', 'item', 'qty', 'question', 'retry'];
const _minShare = 0.03;
final _moves = <String, int>{};
var _movesTotal = 0;

class _Run {
  _Run(this.tester, this.server, this.hub, this.seed, {this.session, this.outages = false, this.colleague = false, this.silent = false,
      this.labels = false})
    : rnd = Random(seed) {
    if (outages) session!.queue.addListener(_noteQueued);
  }

  /// B2 offline: the Wi-Fi goes away and comes back during the careless run (the queue of the device is on).
  final bool outages;
  final Session? session;

  /// The server gives no answer to one pick while it answers the others (review v22 C4).
  final bool silent;

  /// Back on the order the person takes another label than that of its open parcel (review run 386).
  final bool labels;
  static var labelsWhileUnsettled = 0; // ... while a pick of the order had no answer, over all runs
  static final used = <String, int>{}; // what the person did with the steps in "Not through", over all runs

  /// Steps that were in the queue of the device: the queue writes them later, without a word on the screen.
  final queued = <String>{};
  final notThrough = <String>{}; // steps the device listed as "Not through"
  final aside = <String>{}; // … without an answer: the task is offered again, and the step may be sent again later
  void _noteQueued() {
    queued.addAll([for (final q in session!.queue.steps) q.step.id]);
    for (final q in session!.queue.refused) {
      if (q.isLocal) aside.add(q.step.id);
      // the refusal tells the device that its list is old: from now on the screen has to know what he picked
      if (notThrough.add(q.step.id)) taken.update(q.step.args['task_id'] as int? ?? 0, (_) => -1, ifAbsent: () => -1);
    }
  }

  /// A colleague with the network helps on the same order (review v20 chapter C): the task on the screen or in the
  /// queue may be done or smaller on the server; such a pick is refused and told, never lost or written twice.
  final bool colleague;
  final taken = <int, int>{}; // task id -> lists of tasks delivered before he picked it (-1 = the device was told)
  bool stale(int task) => taken.containsKey(task) && (server.pickReads <= taken[task]! || fromKept);

  /// The screen shows the copy kept on the device (the reload got lost) and asks the server again in the background.
  bool get fromKept => onOrder && (tester.state(find.byType(PickOrderScreen)) as WorkSteps).fromKept != null;

  Future<void> colleaguePicks() async {
    if (server.pickRows.isEmpty) return;
    // mostly the task whose step waits in the queue: that is where the two meet
    final waiting = {for (final q in session!.queue.steps) if (q.refused == null) q.step.args['task_id']};
    final met = [for (final x in server.pickRows) if (waiting.contains(x['task_id'])) x];
    final from = met.isNotEmpty && rnd.nextInt(4) > 0 ? met : server.pickRows;
    final row = from[rnd.nextInt(from.length)];
    final task = row['task_id'] as int, qty = 1 + rnd.nextInt(num.parse('${row['qty_to_pick']}').toInt());
    log.add('a colleague picks $qty of task $task');
    server.colleaguePicks(task, qty);
    taken[task] = server.pickReads;
  }

  bool get offline => server.down || server.commandsDown || server.answersLost;

  final WidgetTester tester;
  final FakeServer server;
  final ScanHub hub;
  final int seed;
  final Random rnd;
  final log = <String>[];
  int _sscc = 200;
  bool compound = false; // the last move was several actions (a refusal may be followed by a green banner)
  bool leftOrder = false; // the picker left the document screen at least once
  int shortAsked = 0; // times the question "not found?" came up
  bool strictDone = false; // systematic flows: leaving a picked order with its parcel open fails at once

  String get prompt {
    final f = find.byType(ScanBar);
    return f.evaluate().isEmpty ? '' : tester.widget<ScanBar>(f).prompt;
  }

  String? get askedPlace => prompt.startsWith('Naskenuj miesto ') ? prompt.substring('Naskenuj miesto '.length) : null;

  String? get sku {
    final f = find.byKey(const Key('pick.sku'));
    if (f.evaluate().isEmpty) return null;
    final w = tester.widget<Text>(f);
    return (w.data ?? w.textSpan!.toPlainText()).trim().split(RegExp(r'\s+')).first;
  }

  bool has(String key) => find.byKey(Key(key)).evaluate().isNotEmpty;
  bool shows(String text) => find.textContaining(text).evaluate().isNotEmpty;
  bool get onOrder => find.byType(PickOrderScreen).evaluate().isNotEmpty;

  /// On the list of documents and it has loaded (not the first load, not "no connection" without rows).
  bool get onList =>
      find.byType(PickListScreen).evaluate().isNotEmpty &&
      find
          .descendant(of: find.byType(PickListScreen), matching: find.byType(LinearProgressIndicator))
          .evaluate()
          .isEmpty &&
      find.byIcon(Icons.wifi_off).evaluate().isEmpty;
  bool get openParcelLeft => server.parcels.values.any((p) => p['outbound_order_id'] == 3 && p['status'] == 'open');
  bool get askedShort => shows('niekto miesto prepočíta');
  bool get askedClose => shows('Ďalšie kusy pôjdu do nového balíka');

  bool enabled(String key) {
    final f = find.byKey(Key(key));
    if (f.evaluate().isEmpty) return false;
    final w = tester.widget(f.first); // "Not through" may hold more steps
    return w is ButtonStyleButton ? w.onPressed != null : true;
  }

  /// The state of the screen, e.g. "qty+question", "place+retry", "list".
  String get state {
    if (!onOrder) return 'list';
    final p = prompt;
    final stage = p.startsWith('Naskenuj miesto ')
        ? 'place'
        : p == 'Naskenuj artikel'
        ? 'item'
        : p == 'Skontroluj počet a potvrď'
        ? 'qty'
        : p == 'Naskenuj štítok balíka'
        ? 'parcel'
        : p.startsWith('Pokračuj do balíka ')
        ? 'parcel again'
        : p.isEmpty
        ? 'done'
        : p;
    return [stage, if (has('ask.yes')) 'question', if (has('work.retry')) 'retry', if (offline) 'offline'].join('+');
  }

  /// B2 offline: the Wi-Fi goes away (or only the commands get no answer, or they are written and every answer is
  /// lost) and comes back; time passes, so the queue tries again.
  List<(int, Future<void> Function())> outageMoves() => [
    if (outages && !offline)
      (5, () async {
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
      (2, () async {
        log.add('the Wi-Fi is back');
        server
          ..down = false
          ..commandsDown = false
          ..answersLost = false;
      }),
    if (outages)
      (3, () async {
        await back();
        if (!onOrder) await reopen();
      }),
    if (outages)
      (1, () async {
        log.add('time passes (40 s)');
        await tester.pump(const Duration(seconds: 40));
        await settle();
      }),
  ];

  /// B2 offline: the task the screen offers is open on the server with the steps still waiting in the queue of the
  /// order (and not written by the server) put over it, and its quantity to pick is the server's less the picks
  /// waiting — a task picked in the queue is never offered again, and one the queue did not write is not lost.
  /// Not while a step waits for Retry, the screen works or a question is open.
  void checkPicks() {
    if (!outages || !onOrder || busy || has('work.retry') || has('ask.yes') || !has('pick.qty_to_pick')) return;
    if (writtenUnknown(server, session!)) return;
    final task = const {'BRZ-100': 7, 'FIL-200': 8}[sku];
    if (task == null || stale(task)) return;
    final row = server.pickRows.where((x) => x['task_id'] == task).firstOrNull;
    num left = row == null ? 0 : num.parse('${row['qty_to_pick']}');
    for (final q in session!.queue.steps) {
      if (!q.isOf('pick:3') || q.refused != null || q.step.args['task_id'] != task ||
          server.acceptedSteps.contains(q.step.id)) {
        continue;
      }
      if (q.step.command == 'pick') left -= num.parse('${q.step.args['qty']}');
      if (q.step.command == 'pick_short') left = 0;
    }
    final w = tester.widget<Text>(find.byKey(const Key('pick.qty_to_pick')).first);
    final text = (w.data ?? w.textSpan!.toPlainText()).trim().split(RegExp(r'\s+')).first;
    final shown = num.tryParse(text.replaceAll(',', '.'));
    if (left <= 0.0005) {
      violation = 'task $task offered with $text to pick, the server with the queue has it done '
          '(server ${row ?? 'closed'})';
    } else if (shown == null || (shown - left).abs() > 0.0005) {
      violation = 'task $task shows $text to pick, the server with the queue has $left (server $row)';
    }
  }

  Future<bool> _notThrough({bool careful = false}) =>
      useNotThrough(tester, session!, rnd, used, has, tap, settle, careful: careful);

  /// "Not through" holds back the order: the person reads it and drops the steps; the steps it held back go then.
  Future<bool> resolveRefused() async {
    if (!outages || session!.queue.refused.isEmpty || has('ask.yes') || !has('queue.badge')) return false;
    if (silent) return _notThrough(careful: true);
    log.add('open "Not through" and drop its steps');
    await tap('queue.badge');
    for (var k = 0; k < 5 && has('queue.discard'); k++) {
      await tap('queue.discard');
      await tap('queue.discard.yes');
    }
    await tester.binding.handlePopRoute();
    await settle();
    return true;
  }

  Future<void> settle() async {
    await tester.pump(const Duration(milliseconds: 150)); // keypad keys are held 80 ms
    await tester.pumpAndSettle();
  }

  Future<void> scan(String code) async {
    log.add('scan ${code.replaceAll('\r', r'\r')}');
    hub.add(Scan(code, ScanSource.device));
    await settle();
  }

  Future<void> key(LogicalKeyboardKey k) async {
    log.add('key ${k.keyLabel}');
    await tester.sendKeyEvent(k);
    await settle();
  }

  Future<void> tap(String key) async {
    if (!enabled(key)) return;
    log.add('tap $key');
    await scrollToQueueButton(tester, key);
    await tester.tap(find.byKey(Key(key)).first, warnIfMissed: false); // "Not through" may hold more steps
    await settle();
  }

  /// A glove: the finger lands up to [spread] dp beside the centre of the button.
  Future<void> tapNear(String key, double spread) async {
    final f = find.byKey(Key(key));
    if (f.evaluate().isEmpty) return;
    final d = Offset((rnd.nextDouble() * 2 - 1) * spread, (rnd.nextDouble() * 2 - 1) * spread);
    log.add('glove tap $key ${d.dx.toStringAsFixed(0)},${d.dy.toStringAsFixed(0)}');
    await tester.tapAt(tester.getCenter(f.first) + d);
    await settle();
  }

  /// The system Back key: it never closes a question unanswered (review v16 A7); without a question it leaves
  /// the document for the list.
  Future<void> back() async {
    if (!onOrder) return;
    final asked = has('ask.yes');
    log.add('back${asked ? ' (question open)' : ''}');
    await tester.binding.handlePopRoute();
    await settle();
    if (asked && !has('ask.yes')) violation = 'Back closed the question unanswered';
    if (!onOrder) {
      leftOrder = true;
      log.add('  left the document');
    }
  }

  /// A scan while a yes/no question is open is not taken, and the question stays (review v16 A3).
  Future<void> scanWhileAsked() async {
    if (!has('ask.yes')) return;
    final before = server.commands.length, kept = {...queued};
    await scan(rnd.nextBool() ? 'A-01-02' : _barcode[sku] ?? '8580000000001');
    if (!has('ask.yes')) violation = 'a scan closed the question';
    // B2: the queue of the device writes the steps it kept when the Wi-Fi is back — not the scan's (seeds 482434,
    // 482572); a replan has an id of its own and belongs to the step that waits for it: a step of the scan would be
    // here itself (seed 395677)
    final own = [
      for (final c in server.commands.skip(before))
        if (!kept.contains(c['step_id']) && c['command'] != 'process_replan') c,
    ];
    if (own.isNotEmpty) violation = 'a scan while asked sent $own';
  }

  /// Back on the list: the picker opens the document again.
  Future<void> reopen() async {
    final row = find.byWidgetPredicate(
      (w) => w.key is ValueKey<String> && RegExp(r'^pick\.order\.\d+$').hasMatch((w.key! as ValueKey<String>).value),
    );
    if (row.evaluate().isEmpty) return;
    log.add('open the document again');
    await tester.tap(row.first, warnIfMissed: false);
    await settle();
  }

  /// Broken rule of a single move (checked after every move), or a warehouse rule broken on the server
  /// ([FakeServer.worldViolations]) or on the list ([_listViolation]).
  String? get violation => _violation ?? server.worldViolations.firstOrNull ?? _listViolation();
  set violation(String? v) => _violation = v;
  String? _violation;

  /// #241: the list of documents shows everything unfinished — an order with tasks left or a parcel open is on it
  /// whenever the picker is on the list.
  String? _listViolation() {
    if (onOrder || !onList || (server.pickRows.isEmpty && !openParcelLeft)) return null;
    if (find.byKey(const Key('pick.order.3')).evaluate().isNotEmpty) return null;
    return 'on the list without the order (${server.pickRows.length} tasks left'
        '${openParcelLeft ? ', a parcel open' : ''})';
  }

  /// Enter must never act as the button that happens to have the focus, and a held Enter counts once
  /// (pilot 11.12.2026: a held Enter sent "Later" 60 times in 40 s).
  Future<void> enter({required bool hold, String? focus}) async {
    if (focus != null) {
      if (!enabled(focus)) return;
      log.add('focus $focus');
      final label = find.descendant(of: find.byKey(Key(focus)), matching: find.byType(Text));
      if (label.evaluate().isEmpty) return;
      Focus.of(tester.element(label.first)).requestFocus();
      await tester.pump();
    }
    log.add(hold ? 'hold Enter' : 'key Enter');
    final before = server.commands.length;
    // a move before still waits for the server (e.g. "yes, not found" loading the reasons): the step it sends when
    // the answer comes is not the Enter's (gate seed 739712)
    final earlier = server.inFlight > 0, kept = {...queued};
    await tester.sendKeyDownEvent(LogicalKeyboardKey.enter);
    await tester.pump(const Duration(milliseconds: 400));
    for (var i = 0; hold && i < 15; i++) {
      await tester.sendKeyRepeatEvent(LogicalKeyboardKey.enter);
      await tester.pump(const Duration(milliseconds: 50));
    }
    await tester.sendKeyUpEvent(LogicalKeyboardKey.enter);
    await settle();
    // a replan (202) sends the same step again after process_replan: still one step
    // B2: the queue of the device writes the steps it kept when the Wi-Fi is back — not the Enter's
    final own = [
      for (final c in server.commands.skip(before))
        if (!kept.contains(c['step_id'])) c,
    ];
    final steps = {
      for (final c in own)
        if (c['command'] != 'process_replan') c['step_id']: c['command'],
    };
    final sent = [for (final c in own) c['command'] as String];
    if (steps.length > 1) violation = 'one Enter sent ${steps.length} steps: $sent';
    const never = {'pick_later', 'pick_short', 'open_parcel', 'close_parcel'};
    if (!earlier && sent.any(never.contains)) violation = 'Enter acted as a focused button: $sent';
  }

  String nextSscc() => (_sscc++).toString().padLeft(18, '0');

  /// The label of the document's open parcel (V-B2: asked for again after a return to the document).
  String? get openLabel =>
      server.parcels.values.where((x) => x['status'] == 'open').map((x) => x['sscc'] as String).lastOrNull;

  bool get busy {
    final f = find.byType(WorkScaffold);
    return f.evaluate().isNotEmpty && tester.widget<WorkScaffold>(f.first).busy;
  }

  /// A question (or another panel) is on top of the work screen: scans and keys go to it.
  bool get covered {
    final f = find.byType(WorkScaffold);
    return f.evaluate().isNotEmpty && !(ModalRoute.of(tester.element(f.first))?.isCurrent ?? true);
  }

  /// Picks sent since [before] (a step sent again — Retry, replan — is one pick), not the steps the queue of the
  /// device [kept] before and writes now that the Wi-Fi is back (B2). A pick after a refused one counts too: the
  /// presses meant the refused quantity, not the one offered in its place (seed 768457).
  int _picksSince(int before, Set<String> kept) => {
    for (final c in server.commands.skip(before))
      if (c['command'] == 'pick' && !kept.contains(c['step_id'])) c['step_id'],
  }.length;

  /// The impatient picker (pilot 12.12.2026, slow Wi-Fi): presses something, and while the answer is on the way
  /// taps the button again (also twice quickly or with a sliding finger), scans the same code again or presses
  /// Enter. Nothing done meanwhile may send a second pick, and a wait over 0.6 s must say "waiting for the server".
  Future<void> impatient() async {
    compound = true;
    final before = server.commands.length, kept = {...queued};
    final code = askedPlace ?? _barcode[sku] ?? '8580000000001';
    final latency = server.latency;
    if (latency == Duration.zero) server.latency = Duration(milliseconds: const [800, 2000, 4000][rnd.nextInt(3)]);
    log.add('impatient (latency ${server.latency.inMilliseconds} ms)');
    Future<void> press(int what) async {
      final confirm = find.byKey(const Key('pick.confirm'));
      switch (what) {
        case 0 when confirm.evaluate().isNotEmpty:
          log.add('  tap pick.confirm');
          await tester.tap(confirm, warnIfMissed: false);
        case 1 when confirm.evaluate().isNotEmpty:
          log.add('  slid tap pick.confirm');
          await tester.timedDragFrom(
            tester.getCenter(confirm),
            Offset(0, 6.0 + rnd.nextInt(10)),
            const Duration(milliseconds: 120),
          );
        case 2 when confirm.evaluate().isNotEmpty:
          log.add('  double tap pick.confirm');
          await tester.tap(confirm, warnIfMissed: false);
          await tester.pump(const Duration(milliseconds: 60));
          if (confirm.evaluate().isNotEmpty) await tester.tap(confirm, warnIfMissed: false);
        case 3:
          log.add('  scan $code');
          hub.add(Scan(code, ScanSource.device));
        default:
          log.add('  key Enter');
          await tester.sendKeyEvent(LogicalKeyboardKey.enter);
      }
    }

    await press(rnd.nextInt(5));
    await tester.pump(); // the press arrives
    await tester.pump(); // the screen is busy from here
    // the person only waits; what counts is how long the screen has been busy without a break: a load the screen
    // starts by itself meanwhile (the background re-ask after the Wi-Fi is back) is busy for less (seed 140756)
    var busyFor = busy ? 0 : -100; // ms, at the 100 ms frames
    for (var i = 0; i < 6; i++) {
      await tester.pump(const Duration(milliseconds: 100));
      busyFor = busy ? busyFor + 100 : -100;
    }
    if (busyFor >= 600 && !has('work.wait')) violation = 'busy for 0.6 s without "waiting for the server"';
    for (var i = 2 + rnd.nextInt(4); i > 0; i--) {
      // a question on top takes the press and says so itself; the screen under it may be loading (seed 938037)
      final wasBusy = busy && !covered, sent = server.calls.length;
      await press(rnd.nextInt(5));
      await tester.pump();
      await tester.pump();
      // the answer may come between the two taps of a double tap: the second one is a new step, not a press while
      // busy (seed 32876), as in sim_operator
      final fresh = server.calls.length > sent;
      if (wasBusy && busy && !fresh && !has('work.wait')) violation = 'pressed while busy, no sign of waiting';
      await tester.pump(Duration(milliseconds: 100 + rnd.nextInt(400)));
    }
    await settle();
    server.latency = latency;
    final picks = _picksSince(before, kept);
    if (picks > 1) violation = 'impatient presses sent $picks picks';
  }

  /// The fast picker (review v16 T4): does the next thing before the answer to the first one came — scans the
  /// place and at once the item, or confirms and at once taps "later", "+", "close" or a scan. The Wi-Fi is fast,
  /// slow, or slower than the app waits (16 s > 15 s: the answer is lost, the step written later).
  Future<void> overlap() async {
    compound = true;
    final before = server.commands.length, kept = {...queued};
    final latency = server.latency;
    server.latency = Duration(milliseconds: const [300, 800, 16000][rnd.nextInt(3)]);
    final place = askedPlace ?? 'A-01-02';
    final item = _barcode[sku] ?? '8580000000001';
    Future<void> tapIf(String key) async {
      if (has(key)) await tester.tap(find.byKey(Key(key)).first, warnIfMissed: false);
    }

    final first = <(String, Future<void> Function())>[
      ('scan $place', () async => hub.add(Scan(place, ScanSource.device))),
      ('tap pick.confirm', () => tapIf('pick.confirm')),
      ('key Enter', () => tester.sendKeyEvent(LogicalKeyboardKey.enter)),
    ];
    final second = <(String, Future<void> Function())>[
      ('scan $item', () async => hub.add(Scan(item, ScanSource.device))),
      ('tap pick.later', () => tapIf('pick.later')),
      ('tap pick.finish_later', () => tapIf('pick.finish_later')),
      ('tap pick.close_parcel_now', () => tapIf('pick.close_parcel_now')),
      ('tap pick.confirm', () => tapIf('pick.confirm')),
    ];
    final (a, doA) = first[rnd.nextInt(first.length)];
    final (b, doB) = second[rnd.nextInt(second.length)];
    final gap = 50 + rnd.nextInt(300);
    log.add('overlap (latency ${server.latency.inMilliseconds} ms): $a, after $gap ms $b');
    await doA();
    await tester.pump();
    await tester.pump(Duration(milliseconds: gap));
    await doB();
    await settle();
    // slower than the app waits: the server writes the steps after the app gave up — within this move, so the
    // next move is not blamed for them
    if (server.latency > const Duration(seconds: 15)) {
      await tester.pump(server.latency);
      await settle();
    }
    server.latency = latency;
    final picks = _picksSince(before, kept);
    if (picks > 1) violation = 'overlapping actions sent $picks picks';
  }

  /// The moves that make sense now, weighted: what the screen asks for and the buttons it shows are done more
  /// often than the rest (review v16 T5).
  List<(int, Future<void> Function())> moves() {
    final p = prompt;
    final place = askedPlace ?? 'A-01-02';
    return [
      if (p == 'Naskenuj štítok balíka') (6, () => scan(nextSscc())),
      if (p.startsWith('Pokračuj do balíka ') && openLabel != null) (6, () => scan(openLabel!)),
      if (askedPlace != null) (3, () => scan(place)),
      if (p == 'Naskenuj artikel') (3, () => scan(_barcode[sku] ?? '8580000000001')),
      for (final k in [
        'pick.confirm',
        'pick.later',
        'pick.short',
        'pick.finish_later',
        'pick.close_parcel_now',
        'pick.close_parcel',
        'work.retry',
        'ask.yes',
        'ask.no',
      ])
        if (enabled(k)) (3, () => tap(k)),
      if (has('pick.finish_later')) (2, () => tapNear('pick.finish_later', 15)),
      if (has('ask.yes')) (2, scanWhileAsked),
      (1, () => scan(place)),
      (1, () => scan('A-01-03')), // the shelf next to it
      (1, () => scan(place == 'A-01-02' ? 'B-05-01' : 'A-01-02')), // the place of the other row
      (1, () => scan('ZZ-99-99')), // unknown code
      (1, () => scan(' ]C0${place.toLowerCase()}\r')), // symbology prefix, lower case, CR
      (1, () => scan(_barcode[sku] ?? '8580000000001')),
      (1, () => scan('8580000000099')),
      (1, () => scan('8580000000555')), // an item not in the system
      (1, () => scan('TG0000000026')), // tag of the brake pads
      (1, () => scan('TG0000000034')), // tag of the filters on the ramp
      (1, () => scan(nextSscc())),
      (1, () => scan('12345')),
      (
        1,
        () => key(
          [
            LogicalKeyboardKey.digit0,
            LogicalKeyboardKey.digit1,
            LogicalKeyboardKey.digit5,
            LogicalKeyboardKey.digit9,
          ][rnd.nextInt(4)],
        ),
      ),
      (1, () => enter(hold: false)),
      (1, () => enter(hold: true)),
      (
        1,
        () => enter(
          hold: rnd.nextBool(),
          focus: ['pick.later', 'pick.short', 'pick.finish_later', 'pick.close_parcel_now'][rnd.nextInt(4)],
        ),
      ),
      (1, () => key(LogicalKeyboardKey.escape)),
      (1, () => key(LogicalKeyboardKey.backspace)),
      (1, back),
      (
        1,
        () async {
          log.add('network drop');
          server.loseNextAnswer = true;
        },
      ),
      (
        1,
        () async {
          log.add('lost reload');
          server.loseNextGet = '/v1/work/pick';
        },
      ),
      (
        1,
        () async {
          log.add('next answer is a 500 page');
          server.failNext = (500, '<html><body>Internal Server Error</body></html>');
        },
      ),
      (
        1,
        () async {
          server.latency = Duration(milliseconds: const [0, 0, 800, 2000, 4000][rnd.nextInt(5)]);
          log.add('wifi latency ${server.latency.inMilliseconds} ms');
        },
      ),
      (
        1,
        () async {
          log.add('the server asks how much is left');
          server.askAfterPick = {'question': 'remaining', 'qty': '3', 'location_id': 101, 'item_id': 40};
        },
      ),
      (
        1,
        () async {
          log.add('the next pick waits for a replan');
          server.replanFirstPick = true;
        },
      ),
      (2, impatient),
      (2, overlap),
      ...outageMoves(),
      if (silent) ...[
        ...silentMoves(server, session!, rnd, log, () async {
          await tester.pump(const Duration(seconds: 45));
          await settle();
        }),
        if (session!.queue.refused.isNotEmpty || session!.queue.stuck != null) (6, () => _notThrough()),
      ],
      if (colleague) (session!.queue.waiting > 0 ? 8 : 2, colleaguePicks),
      if (labels && (p == 'Naskenuj artikel' || askedPlace != null)) (12, otherLabel),
    ];
  }

  /// A pick out of a tag gets no answer, the app is started again and the person takes a new label (or that of a closed
  /// parcel) instead of the open one: "yes, that one is full".
  Future<void> otherLabel() async {
    await scan(sku == 'FIL-200' ? 'TG0000000034' : 'TG0000000026');
    if (!enabled('pick.confirm')) return;
    server.loseNextRequest = true;
    await tap('pick.confirm');
    server.loseNextRequest = false;
    if (session!.unsent?.step.command != 'pick') return;
    log.add('the app is started again');
    leftOrder = true;
    server.loseNextGet = null; // the list of orders loads
    await tester.pumpWidget(const SizedBox()); // the screen itself does not let the person leave now
    await tester.pumpWidget(StowmeshApp(session: session!, scanner: hub));
    await settle();
    if (rnd.nextBool()) await tap('home.notice_close');
    await tap('menu.pick');
    await reopen();
    if (!prompt.startsWith('Pokračuj do balíka ')) return;
    final apart = [?session!.unsent?.step, for (final q in session!.queue.refused) if (q.doc.startsWith('step:')) q.step];
    if (apart.any((x) => x.command == 'pick')) labelsWhileUnsettled++;
    final closed = [
      for (final p in server.parcels.values)
        if (p['outbound_order_id'] == 3 && p['status'] == 'closed') p['sscc'] as String,
    ];
    await scan(closed.isNotEmpty && rnd.nextBool() ? closed[rnd.nextInt(closed.length)] : nextSscc());
    await tester.pump(const Duration(seconds: 1));
    if (has('ask.yes')) await tap('ask.yes');
  }

  /// One random mistake (or a correct move — careless people also do things right).
  Future<void> mistake() async {
    compound = false;
    final st = state;
    _movesTotal++;
    for (final b in st.split('+')) {
      _moves.update(b, (v) => v + 1, ifAbsent: () => 1);
    }
    if (!onOrder) {
      if (server.pickRows.isNotEmpty || openParcelLeft) await reopen();
      return;
    }
    final all = moves();
    final asked = askedShort;
    var r = rnd.nextInt(all.fold(0, (s, m) => s + m.$1));
    for (final (w, move) in all) {
      if (r < w) {
        await move();
        break;
      }
      r -= w;
    }
    if (!asked && askedShort) shortAsked++;
  }

  /// Where the careless run starts: the parcel step, or further on (open parcel, place, item scanned).
  Future<void> startAt(int stage) async {
    log.add('start at step $stage');
    if (stage >= 1) await scan(nextSscc());
    if (stage >= 2 && askedPlace != null) await scan(askedPlace!);
    if (stage >= 3 && prompt == 'Naskenuj artikel') await scan(_barcode[sku]!);
  }

  /// The careful picker answers a question as it is: the place is empty, the rest is there, the goods were
  /// found, the parcel stays open.
  Future<void> answer() => tap(askedShort || askedClose ? 'ask.no' : 'ask.yes');

  /// The careful picker: answers, retries, scans what the screen asks for and confirms the proposed quantity.
  Future<bool> finish() async {
    for (var i = 0; i < 80; i++) {
      if (await resolveRefused()) continue; // a step the server refused or did not answer: read and dropped
      final p = prompt;
      if (!onOrder) {
        // done = nothing to pick AND no parcel left open: test #70 R2 left the screen with the parcel open, and the
        // simulator called that a success — the order was gone from the list, the parcel could not be closed
        if (server.pickRows.isEmpty && !openParcelLeft) return true;
        if (strictDone && server.pickRows.isEmpty) {
          // the careful picker never says "later" to closing: a picked order left with its parcel open is R2
          log.add('?? the order is picked and the app left it with its parcel open (test #70 R2)');
          return false;
        }
        await reopen();
        if (!onOrder) {
          log.add('?? cannot open the document again${openParcelLeft ? ' (its parcel is still open)' : ''}');
          return false;
        }
      } else if (has('ask.yes')) {
        await answer();
      } else if (has('work.retry')) {
        await tap('work.retry');
      } else if (p.isEmpty) {
        if (!shows(_doneText)) {
          log.add('?? no prompt and not "$_doneText" (server rows ${server.pickRows.length})');
          return false;
        }
        if (server.pickRows.isNotEmpty) {
          log.add('?? "$_doneText" while the server still has ${server.pickRows.length} rows');
          return false;
        }
        await tap(has('pick.close_parcel') ? 'pick.close_parcel' : 'pick.to_list');
        // a pick left without an answer on the screen before, its notice still open: closing puts it into "Not through"
        // and says so - it goes again from there, then the parcel is closed (seed 836807)
        if (onOrder && outages && session!.queue.refused.isNotEmpty && find.textContaining('otvor Neprešlo').evaluate().isNotEmpty) continue;
        if (onOrder) {
          log.add('?? the document screen stays after closing');
          return false;
        }
        return true;
      } else if (p == 'Naskenuj štítok balíka') {
        await scan(nextSscc());
      } else if (p.startsWith('Pokračuj do balíka ') && openLabel != null) {
        await scan(openLabel!); // V-B2: back on the document, its open parcel's label
      } else if (askedPlace != null) {
        await scan(askedPlace!);
      } else if (p == 'Naskenuj artikel' || p == 'Skontroluj počet a potvrď') {
        if (p == 'Naskenuj artikel' || rnd.nextBool()) {
          await scan(_barcode[sku]!); // again: the proposal replaces typed digits
        }
        if (prompt == 'Skontroluj počet a potvrď') await tap('pick.confirm');
      } else {
        log.add('?? prompt "$p"');
        return false;
      }
    }
    return false;
  }

  /// What the server wrote must match the warehouse (review v16 T3).
  void checkWritten() {
    // ignore: avoid_print
    // #241: nothing is sent into a closed task or parcel — every retry repeats its step, and nobody else closes the
    // order here, so such a refusal means the screen offered again what was already written (seed 7117)
    // (with a colleague: only a task he picked may be closed under the step; a step without an answer set aside: the
    // person does the task again and sends that one too - one of the two is written, the other refused)
    final taskOf = {for (final c in server.commands) c['step_id']: c['task_id']};
    final twice = {
      for (final c in server.commands)
        if (aside.contains(c['step_id'])) c['task_id'],
    };
    final closedRefusals = [
      for (final MapEntry(key: step, value: code) in server.refusedSteps.entries)
        if (code == 'bad_parcel' ||
            code == 'task_closed' && !server.colleaguePicked.containsKey(taskOf[step]) && !twice.contains(taskOf[step]))
          '$code ${taskOf[step]}',
    ];
    expect(closedRefusals, isEmpty, reason: 'a step sent into a closed task or parcel\n$report');
    final accepted = <String, Map<String, dynamic>>{
      for (final c in server.commands)
        if (server.acceptedSteps.contains(c['step_id'])) c['step_id'] as String: c,
    }.values;
    expect(
      {for (final s in server.refusedSteps.keys) if (queued.contains(s) && !server.acceptedSteps.contains(s)) s}
          .difference(notThrough),
      isEmpty,
      reason: 'a refused step of the queue was not in "Not through"\n$report',
    );
    // what was started is finished: no parcel of the order stays open (test #70 R2)
    expect(openParcelLeft, isFalse, reason: 'a parcel of the order stayed open\n$report');
    final shorted = {
      for (final c in accepted)
        if (c['command'] == 'pick_short') c['task_id'],
    };
    expect(shorted.length <= shortAsked, isTrue, reason: '"not found" written without its question\n$report');
    for (final t in _qtyOf.keys) {
      final q = (server.pickedQty[t] ?? 0) + (server.colleaguePicked[t] ?? 0);
      expect(
        shorted.contains(t) ? q <= _qtyOf[t]! : q == _qtyOf[t],
        isTrue,
        reason: 'task $t picked $q of ${_qtyOf[t]}${shorted.contains(t) ? ' (not found)' : ''}\n$report',
      );
    }
    var asked = 0;
    for (final c in accepted.where((c) => c['command'] == 'pick')) {
      final task = c['task_id'] as int;
      final tag = c['tag_code'] as String?;
      expect(
        tag == null ? c['location_id'] == _placeOf[task] : _tagItem[tag] == _itemOf[task],
        isTrue,
        reason: 'pick of task $task from ${c['location_id'] ?? tag}\n$report',
      );
      expect(
        server.parcels.values.any((p) => p['parcel_id'] == c['parcel_id'] && p['outbound_order_id'] == 3),
        isTrue,
        reason: 'pick of task $task into parcel ${c['parcel_id']}\n$report',
      );
      if (server.stepResults[c['step_id']]?['ask'] != null) asked++;
    }
    final answered = accepted.where((c) => c['command'] == 'answer_check').length;
    // leaving the document while the answer to a question is lost drops that answer (a check, not stock); a pick
    // the queue writes later gets its question when nobody looks (B2)
    expect(
      leftOrder || outages ? answered <= asked : answered == asked,
      isTrue,
      reason: '$asked questions after a pick, $answered answers written\n$report',
    );
  }

  String get report => 'seed $seed\n  ${log.join('\n  ')}';

  /// One move of the careful picker (what [finish] does in one turn), used right after a lost answer or a 500 page.
  Future<void> careful() async {
    final p = prompt;
    if (has('ask.yes')) {
      await answer();
    } else if (has('work.retry')) {
      await tap('work.retry');
    } else if (enabled('pick.confirm')) {
      await tap('pick.confirm');
    } else if (p == 'Naskenuj štítok balíka') {
      await scan(nextSscc());
    } else if (p.startsWith('Pokračuj do balíka ') && openLabel != null) {
      await scan(openLabel!);
    } else if (askedPlace != null) {
      await scan(askedPlace!);
    } else if (p == 'Naskenuj artikel') {
      await scan(_barcode[sku]!);
    }
  }
}

/// Systematic flow test (18.12. after test #70): the random picker found R2 only in 2 of 300 runs, the
/// pickers found it at once. Here every action meets every state of picking, each combination once: the order is
/// brought to the state, the action is done, and then the careful picker must finish the order — nothing started
/// may get lost (an open parcel always has its order on the list), no step is written twice (one parcel, unless the
/// action closed it), and what was written matches the warehouse ([_Run.checkWritten]).
const _flowStates = ['parcel', 'place', 'item', 'qty', 'question', 'last item', 'done'];

Future<bool> _reach(_Run run, String state) async {
  if (state == 'parcel') return run.prompt == 'Naskenuj štítok balíka';
  await run.startAt(const {'place': 1, 'item': 2}[state] ?? 3);
  if (state == 'place' || state == 'item' || state == 'qty') return run.state == state;
  await run.tap('pick.confirm');
  if (state == 'question') return run.state == 'qty+question' || run.state.endsWith('+question');
  if (run.has('ask.yes')) await run.answer();
  await run.scan(run.askedPlace!);
  await run.scan(_barcode[run.sku]!);
  if (state == 'last item') return run.state == 'qty';
  await run.tap('pick.confirm');
  if (run.has('ask.yes')) await run.answer();
  return run.state == 'done';
}

/// The actions: null = not possible in this state (the button is not there), else what was done.
final _flowActions = <String, Future<bool> Function(_Run)>{
  'system Back': (r) async {
    await r.back();
    return true;
  },
  'ESC': (r) async {
    await r.key(LogicalKeyboardKey.escape);
    return true;
  },
  'Finish later': (r) async {
    if (!r.enabled('pick.finish_later')) return false;
    await r.tap('pick.finish_later');
    return true;
  },
  'Later': (r) async {
    if (!r.enabled('pick.later')) return false;
    await r.tap('pick.later');
    return true;
  },
  'Not found → yes': (r) async {
    if (!r.enabled('pick.short')) return false;
    await r.tap('pick.short');
    if (r.askedShort) {
      r.shortAsked++;
      await r.tap('ask.yes');
    }
    return true;
  },
  'Not found → keep looking': (r) async {
    if (!r.enabled('pick.short')) return false;
    await r.tap('pick.short');
    if (r.askedShort) await r.tap('ask.no');
    return true;
  },
  'Close now → yes': (r) async {
    if (!r.enabled('pick.close_parcel_now')) return false;
    await r.tap('pick.close_parcel_now');
    await r.tap('ask.yes');
    return true;
  },
  'Close now → no': (r) async {
    if (!r.enabled('pick.close_parcel_now')) return false;
    await r.tap('pick.close_parcel_now');
    await r.tap('ask.no');
    return true;
  },
  'tap beside the question': (r) async {
    if (!r.has('ask.yes')) return false;
    r.log.add('tap beside the question');
    await r.tester.tapAt(const Offset(4, 4));
    await r.settle();
    if (!r.has('ask.yes')) r.violation = 'a tap beside closed the question unanswered';
    return true;
  },
  'scan while asked': (r) async {
    if (!r.has('ask.yes')) return false;
    await r.scanWhileAsked();
    return true;
  },
  'lost answer': (r) async {
    r.log.add('network drop');
    r.server.loseNextAnswer = true;
    await r.careful();
    return true;
  },
  '500 page': (r) async {
    r.log.add('next answer is a 500 page');
    r.server.failNext = (500, '<html><body>Internal Server Error</body></html>');
    await r.careful();
    return true;
  },
  'leave and open again': (r) async {
    await r.back();
    if (!r.onOrder) await r.reopen();
    return true;
  },
  'leave, reload lost': (r) async {
    await r.back();
    r.server.loseNextGet = '/v1/work/pick';
    if (!r.onOrder) await r.reopen();
    return true;
  },
  // T1 (review v19 H1): every kind of code in every state, the screen asks /v1/scan once (checked in _flowMatrix)
  for (final MapEntry(:key, :value) in scanMatrixCodes.entries)
    'code $key': (r) async {
      r.server.tagPatterns = const [kodPattern];
      await r.scan(value);
      return true;
    },
};

void _flowMatrix(bool zebra) {
  for (final state in _flowStates) {
    for (final MapEntry(key: action, value: act) in _flowActions.entries) {
      testWidgets('flow: $action in "$state"${zebra ? ' (Zebra)' : ''}', (tester) async {
        if (zebra) useZebraScreen(tester, fontScale: 1.15);
        final (server, hub) = await openOrder(tester, _warehouse());
        hub.startKeyboard();
        addTearDown(hub.dispose);
        final run = _Run(tester, server, hub, 0)..strictDone = true;
        expect(await _reach(run, state), isTrue, reason: 'could not reach "$state": ${run.state}\n${run.report}');
        final refusedBefore = server.refused, asked = server.calls.length;
        run.log.add('--- $action');
        if (!await act(run)) {
          flowNotOffered('picking', state, action, zebra);
          return;
        }
        flowOffered('picking', state, action, zebra);
        expect(tester.takeException(), isNull, reason: run.report);
        if (action.startsWith('code ')) {
          expect(scanAskProblem(server.calls.sublist(asked)), isNull, reason: run.report);
        }
        expect(run.violation, isNull, reason: run.report);
        if (!run.onOrder && run.openParcelLeft) {
          // test #70 R2: left with the parcel open — not when all is picked (the screen says close the parcel), and
          // otherwise the order stays on the list to come back to it
          expect(
            server.pickRows,
            isNotEmpty,
            reason: 'the order is picked and left with its parcel open\n${run.report}',
          );
          expect(
            find.byKey(const Key('pick.order.3')),
            findsOneWidget,
            reason: 'left with an open parcel and the order is not on the list\n${run.report}',
          );
        }
        if (server.refused > refusedBefore && run.onOrder && !action.contains('500') && !action.contains('lost')) {
          expect(
            find.byKey(const Key('work.error')),
            findsOneWidget,
            reason: 'the server refused (${server.lastRefusal}) without a red message\n${run.report}',
          );
        }
        server
          ..loseNextAnswer = false
          ..loseNextGet = null
          ..failNext = null;
        run.log.add('--- careful picker');
        expect(await run.finish(), isTrue, reason: 'stuck: "${run.prompt}" (${run.state})\n${run.report}');
        expect(tester.takeException(), isNull, reason: run.report);
        run.checkWritten();
        final opened = {
          for (final c in server.commands)
            if (c['command'] == 'open_parcel' && server.acceptedSteps.contains(c['step_id'])) c['step_id'],
        }.length;
        expect(
          opened,
          action == 'Close now → yes' ? lessThanOrEqualTo(2) : 1,
          reason: '$opened parcels opened for one order\n${run.report}',
        );
        await tester.pump(const Duration(seconds: 20));
      });
    }
  }
}

void main() {
  final env = Platform.environment;
  final count = int.tryParse(env['MONKEY_SEEDS'] ?? '') ?? 60;
  final base = int.tryParse(env['MONKEY_SEED_BASE'] ?? '') ?? 0;
  final zebra = env['MONKEY_SCREEN'] == 'zebra';
  final seeds = {for (var i = 1; i <= count; i++) base + i, ..._regressionSeeds};
  const steps = 25;
  if (zebra) setUpAll(loadRealFonts);
  tearDownAll(() {
    String share(String b) => '$b ${(100 * (_moves[b] ?? 0) / max(_movesTotal, 1)).toStringAsFixed(1)} %';
    // ignore: avoid_print
    print(
      'SIMULATOR STATES ($_movesTotal moves${zebra ? ', Zebra' : ''}): ${_buckets.map(share).join(' | ')}'
      ' | other: ${[for (final e in _moves.entries)
        if (!_buckets.contains(e.key)) '${e.key} ${e.value}'].join(', ')}',
    );
    // ignore: avoid_print
    if (env['MONKEY_STATS'] == '1') print('picks without an answer: ${_Run.used}, another label meanwhile: ${_Run.labelsWhileUnsettled}');
    if (count >= 200) {
      for (final k in ['queue.set_aside', 'queue.again', 'queue.discard']) {
        expect(_Run.used[k] ?? 0, greaterThanOrEqualTo(5), reason: 'the simulator hardly used $k: ${_Run.used}');
      }
      expect(_Run.labelsWhileUnsettled, greaterThanOrEqualTo(5), reason: 'hardly another label while a pick had no answer');
    }
    if (count < 100) return; // a few seeds say little about the shares
    for (final b in _buckets) {
      expect(
        (_moves[b] ?? 0) / _movesTotal,
        greaterThanOrEqualTo(_minShare),
        reason: 'the careless picker spent too few moves in the state "$b": ${share(b)}',
      );
    }
  });

  _flowMatrix(zebra);

  // B2 offline: [outages] = the queue of the device is on and the Wi-Fi goes away and comes back
  void careless(int seed, {bool outages = false, bool colleague = false, bool silent = false, bool labels = false}) {
    testWidgets('careless picker${outages ? ' with Wi-Fi outages' : ''}${colleague ? ' and a colleague' : ''}${silent ? ' and a step without an answer' : ''}${labels ? ' and another label' : ''}, seed $seed'
        '${zebra ? ' (Zebra)' : ''}',
        (tester) async {
      if (zebra) useZebraScreen(tester, fontScale: 1.15);
      final FakeServer server;
      final ScanHub hub;
      Session? session;
      if (outages) {
        (server, hub, session) = await openOffline(
          tester,
          _warehouse()..pickCodes = ['A-01-02', 'B-05-01', ..._barcode.values],
        );
      } else {
        (server, hub) = await openOrder(tester, _warehouse());
      }
      hub.startKeyboard();
      addTearDown(hub.dispose);
      final run = _Run(tester, server, hub, seed, session: session, outages: outages, colleague: colleague, silent: silent, labels: labels);
      server.silentCommands = {'pick', 'pick_short', 'pick_later'};
      await run.startAt(run.rnd.nextInt(4));

      for (var i = 0; i < (outages ? 40 : steps); i++) {
        final refusedBefore = server.refused, queuedBefore = run.queued.length;
        await run.mistake();
        final e = tester.takeException();
        expect(e, isNull, reason: 'exception $e\n${run.report}');
        run.checkPicks();
        expect(run.violation, isNull, reason: run.report);
        // a step of the queue the server refuses goes to "Not through", not into a red message of the screen
        final fromQueue = outages && (session!.queue.length > 0 || run.queued.length != queuedBefore);
        if (server.refused > refusedBefore && run.onOrder && !fromQueue) {
          // a refusal says so in red (review v16 T8); after several actions a later one may have replaced it
          expect(
            find.byKey(Key(run.compound ? 'work.message' : 'work.error')),
            findsOneWidget,
            reason: 'the server refused a step (${server.lastRefusal}) without a red message\n${run.report}',
          );
        }
      }
      server
        ..silenceNext = null
        ..silentSteps.clear()
        ..loseNextAnswer = false
        ..loseNextGet = null
        ..failNext = null
        ..latency = Duration.zero
        ..down = false
        ..commandsDown = false
        ..answersLost = false;
      run.log.add('--- careful picker');
      if (outages) {
        // the network is back: the queue writes what it kept (it tries again after its pause)
        for (var i = 0; i < 6 && session!.queue.length > 0; i++) {
          if (session.queue.refused.isNotEmpty) {
            if (run.has('ask.yes')) await run.answer();
            await run.resolveRefused();
          }
          await tester.pump(const Duration(seconds: 31));
          await run.settle();
        }
        final held = {for (final q in session!.queue.refused) q.doc};
        expect([for (final q in session.queue.steps) if (q.refused == null && !held.contains(q.doc)) q.step.command],
            isEmpty, reason: 'the queue did not empty when the network came back\n${run.report}');
        run.checkPicks();
        expect(run.violation, isNull, reason: run.report);
      }

      expect(await run.finish(), isTrue, reason: 'stuck: "${run.prompt}" (${run.state})\n${run.report}');
      expect(tester.takeException(), isNull, reason: run.report);
      run.checkWritten();
      if (outages) {
        expect(session!.queue.steps.map((q) => '${q.step.command} ${q.refused}'), isEmpty,
            reason: 'steps left in the queue\n${run.report}');
      }
      await tester.pump(const Duration(seconds: 20)); // a slow answer still on the way (list of documents)
    });
  }

  for (final seed in seeds) {
    careless(seed);
  }
  for (final seed in {...seeds.take(max(1, count ~/ 2)), ..._outageRegressionSeeds}) {
    careless(seed, outages: true);
    careless(seed, outages: true, colleague: true);
  }
  for (final seed in {...seeds.take(max(1, count ~/ 2)), ..._silentRegressionSeeds}) {
    careless(seed, outages: true, silent: true);
  }
  for (final seed in {...seeds.take(max(1, count ~/ 4)), ..._labelRegressionSeeds}) {
    careless(seed, outages: true, silent: true, labels: true);
  }
}
