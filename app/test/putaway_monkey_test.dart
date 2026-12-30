import 'dart:math' show max, min;

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/screens/putaway.dart';
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/widgets/stow_ui.dart';
import 'package:stowmesh_scanner/widgets/work_steps.dart' show WorkSteps;

import 'fake_server.dart';
import 'sim_operator.dart';
import 'zebra_screen.dart';

/// Simulated careless storekeeper putting goods away from the ramp (Presun, PutawayScreen): a random run of mistakes
/// (rows tapped, item barcodes, the tag on the ramp, a place as the source, another place as the target, the same
/// place, a tag of the item as the target, "it is full", Cancel, a quantity typed over what lies there, Enter, ESC,
/// Back and opening the screen again, a lost answer, a lost reload, a step lost on the way, a 500 page, slow Wi-Fi,
/// impatient presses, a scan before the answer came), then a careful storekeeper takes over and puts all of the ramp
/// away onto A-01-03.
///
/// After every move: no exception, every piece of goods is still somewhere on the server (a move takes what it puts),
/// and the ramp the screen lists is the server's ramp less the moves still waiting in the queue of the device (B2).
/// A move the queue kept is never refused for want of stock: the screen knew what lies on the row. At the end the
/// ramp is empty on the server and on the screen.
///
/// Environment: see [SimEnv] (MONKEY_SEEDS, MONKEY_SEED_BASE, MONKEY_SCREEN=zebra, MONKEY_STATS=1).

/// Seeds that once found a fault; they run in every gate.
const _regressionSeeds = <int>[
  750001, // 26.12.2026: a move without an answer left on the screen vanished with the next move (review run 353)
  777884, // 26.12.2026: the same move sent again from "Not through" was offered a second time
  996172, // 30.12.2026: the simulator: it kept sending again the refused step instead of the one without an answer
];

/// Seeds of the runs with Wi-Fi outages (alone and with a colleague) that once found a fault; they run with outages in
/// every gate.
const _outageRegressionSeeds = <int>[
  33046, // 24.12.2026: with a colleague: a step written while the list opened from its copy was offered again
  // 26.12.2026: with a colleague: the form of a row taken from the copy kept its quantity when the server answered again
  376147, 376297, 376324, 376327, 376473, 376477, 376573, 376597,
  701525, // 26.12.2026: with a colleague: "it is full" kept the form of goods he had taken whole
  900099, // 30.12.2026: the simulator: a drop without an answer offers only "Send again", it never tapped it
];

/// Seeds of the runs with a step the server does not answer that once found a fault.
const _silentRegressionSeeds = <int>[
  44, 51, 5029, // 25.12.2026: a move sent again from "Not through" was offered a second time; its list lost
  748774, // 25.12.2026: a move kept in the queue before the ramp had loaded showed an empty ramp without Retry
  720004, 720012, 720027, // 25.12.2026: the form of a row taken kept its quantity after a move was set aside or sent again
  701140, // 26.12.2026: the simulator: a move set aside was written after the ramp had been read again
  578001, // 26.12.2026: a move onto the ramp sent again from "Not through": its new row was not on the list
  653585, // 30.12.2026: Move left while the ramp was read after a move sent again from "Not through": an exception
];

/// What of each item lies in the warehouse at the start: brake pads 10 on the ramp + 3 at B-05-01, filters 4 in the
/// tag TG0000000034 on the ramp + 6 loose on the ramp.
const _total = {40: 13, 41: 10};

const _places = ['A-01-02', 'B-05-01', 'A-01-03', 'NEZARADENE', 'VOZ-01', 'RAMPA'];
const _barcodes = ['8580000000001', '8580000000099', 'BRZ-100'];

final _states = StateTable('putaway simulator', const ['source', 'target', 'qty', 'retry']);

/// B2 offline: the runs with Wi-Fi outages (the queue of the device on) have their own table.
final _outageStates = StateTable('putaway simulator, Wi-Fi outages', const ['source', 'target', 'qty', 'offline']);

/// [outages]: a server with the queue of the device (B2) and the codes of the warehouse kept on the device, so the
/// scans are read without network.
Future<(FakeServer, Session)> _open(WidgetTester tester, ScanHub hub, {bool outages = false}) async {
  final server = FakeServer()
    ..userCommands = ['putaway', 'tag_move', 'mark_full']
    ..moveToPlaces = true;
  if (outages) {
    server
      ..offline = {'max_steps': 2000, 'max_hours': 8}
      ..warehouseIds = [1]
      ..syncCodes = [..._places, 'TG0000000034', 'TG0000000026', '8580000000001', '8580000000099', 'BRZ-100'];
  }
  server.stock.add(FakeServer.stockRow(206, 41, 'RAMPA', 'RAMPA', '6.000'));
  final session = newSession(server);
  await session.start();
  await session.connect('http://10.0.0.5:8080', deviceToken);
  await session.login('jano', '1234');
  await tester.pumpWidget(StowmeshApp(session: session, scanner: hub));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(const Key('menu.putaway')));
  await tester.pumpAndSettle();
  hub.startKeyboard();
  return (server, session);
}

num _num(Object? q) => num.tryParse('$q'.replaceAll(',', '.')) ?? 0;

class _Storekeeper extends Operator {
  _Storekeeper(super.tester, super.server, super.hub, super.seed, this.session,
      {this.outages = false, this.colleague = false, this.silent = false}) {
    session.queue.addListener(_noteQueued);
  }

  final Session session;

  /// B2 offline: the Wi-Fi goes away and comes back during the careless run.
  final bool outages;

  /// The server gives no answer to one move while it answers the others (review v21 A7): the person sets it aside, sends
  /// it again or drops it, one or all at once (A9), also while it is written and only the answer is missing.
  final bool silent;

  /// A colleague with the network takes goods from the same ramp (review v20 chapter C): the list on the screen is then
  /// old until it is read again, and a move of goods he took is refused and told, never lost or written twice.
  final bool colleague;
  final taken = <int, int>{}; // stock id -> lists of the ramp delivered before he took from it
  bool stale(int id) =>
      (taken.containsKey(id) && server.ramps.length <= taken[id]!) ||
      asideSteps.entries.any((e) => e.value == id && server.ramps.length <= (server.writtenAfter[e.key] ?? -1)) ||
      _unanswered(server.rowsMade[id]);

  /// A row made on the ramp by a move that is written but not answered: nobody told the device of it (seed 578001).
  bool _unanswered(String? step) =>
      step != null &&
      server.ramps.length <= (server.writtenAfter[step] ?? -1) &&
      session.queue.steps.any((q) => q.step.id == step || q.step.args['dropped_step'] == step);

  /// Moves set aside without an answer -> their stock row. A request the device stopped waiting for may come to the
  /// server after the ramp was read again: the list is then old until the next reading, like after a colleague
  /// (seed 701140); a second move of the goods is refused there and nothing is lost.
  final asideSteps = <String, int>{};

  /// He takes only what really lies there: what the server has less what this person carried away without the network.
  Future<void> colleagueTakes() async {
    final there = rampWithQueue.entries.where((e) => e.value >= 1).toList();
    if (there.isEmpty) return;
    final MapEntry(key: id, value: free) = there[rnd.nextInt(there.length)];
    final tag = server.stock.firstWhere((s) => s['stock_id'] == id)['location_kind'] == 'tag';
    final qty = tag ? free : 1 + rnd.nextInt(free.floor());
    log.add('a colleague takes $qty of row $id');
    server.colleagueTakes(id, qty, 'NEZARADENE');
    taken[id] = server.ramps.length;
  }

  /// Steps that were in the queue of the device: the queue writes them later, without a word on the screen.
  final queued = <String>{};
  void _noteQueued() {
    queued.addAll([for (final q in session.queue.steps) q.step.id]);
    for (final q in session.queue.refused.where((q) => q.isLocal)) {
      final a = q.step.args;
      aside.add(a['stock_id']);
      final id = a['stock_id'] ??
          server.stock.where((s) => s['location_kind'] == 'tag' && s['location_code'] == a['tag_code']).firstOrNull?['stock_id'];
      if (id is int) asideSteps[q.step.id] = id;
    }
  }

  /// Stock rows with a move that waited in "Not through" without an answer: the goods were offered again though the
  /// server may have written it, so it or the next one may find nothing to move.
  final aside = <Object?>{};
  @override
  Set<String> get keptSteps => queued;

  StateTable get table => outages ? _outageStates : _states;

  bool get onScreen => find.byType(PutawayScreen).evaluate().isNotEmpty;

  @override
  bool get fromKept => onScreen && (tester.state(find.byType(PutawayScreen)) as WorkSteps).fromKept != null;

  /// The stage of the screen: a row taken (target, qty), a place as the source (item), or the ramp (source).
  String get stage => has('put.confirm')
      ? 'qty'
      : has('put.sku')
          ? 'target'
          : has('put.back')
              ? 'item'
              : 'source';

  String get state {
    if (!onScreen) return 'home';
    return [stage, if (has('work.retry')) 'retry', if (offline) 'offline'].join('+');
  }

  /// The rows the screen lists: stock id → the quantity shown.
  Map<int, num> get listed => {
        for (final e in find
            .byWidgetPredicate((w) => w is ListCard && w.key is ValueKey<String> &&
                (w.key as ValueKey<String>).value.startsWith('put.row.'), skipOffstage: false)
            .evaluate())
          int.parse((e.widget.key as ValueKey<String>).value.substring('put.row.'.length)): _num(tester
              .widget<QtyHero>(find
                  .descendant(
                      of: find.byWidget(e.widget, skipOffstage: false),
                      matching: find.byType(QtyHero, skipOffstage: false),
                      skipOffstage: false)
                  .first)
              .qty),
      };

  /// All rows of the list, also those a list longer than the screen (the small Zebra screen) has not built: the list
  /// is scrolled through and back, so a row missing below the edge is still a fault.
  Future<Map<int, num>> allListed() async {
    final list = find.descendant(of: find.byType(PutawayScreen),
        matching: find.byType(ListView, skipOffstage: false), skipOffstage: false);
    if (list.evaluate().isEmpty) return listed;
    final pos = tester.state<ScrollableState>(find.descendant(of: list.first,
        matching: find.byType(Scrollable, skipOffstage: false), skipOffstage: false).first).position;
    if (pos.maxScrollExtent <= 0) return listed;
    final start = pos.pixels, rows = <int, num>{};
    pos.jumpTo(0);
    while (true) {
      await tester.pump();
      rows.addAll(listed);
      if (pos.pixels >= pos.maxScrollExtent) break;
      pos.jumpTo(min(pos.pixels + pos.viewportDimension / 2, pos.maxScrollExtent));
    }
    pos.jumpTo(start);
    await tester.pump();
    return rows;
  }

  /// Takes a row as the storekeeper does on a small screen: scrolls it into sight, then taps it.
  Future<void> takeRow(int id) async {
    final f = find.byKey(Key('put.row.$id'), skipOffstage: false);
    if (f.evaluate().isEmpty) return;
    await tester.ensureVisible(f.first);
    await settle();
    await tap('put.row.$id');
  }

  /// The ramp on the server (free = on hand less reserved), less the moves still waiting in the queue of the device
  /// and not written by the server (B2), as the screen should list it.
  Map<int, num> get rampWithQueue {
    final moved = <int, num>{}, tags = <String>{};
    for (final q in session.queue.steps) {
      if (q.refused != null || server.acceptedSteps.contains(q.step.id)) continue;
      if (q.step.command == 'putaway') {
        moved.update(q.step.args['stock_id'] as int, (v) => v + _num(q.step.args['qty']), ifAbsent: () => _num(q.step.args['qty']));
      } else if (q.step.command == 'tag_move') {
        tags.add('${q.step.args['tag_code']}');
      }
    }
    return {
      for (final s in server.stock)
        if (s['place_code'] == 'RAMPA' && !(s['location_kind'] == 'tag' && tags.contains(s['location_code'])))
          if (_num(s['qty']) - _num(s['allocated_qty']) - (moved[s['stock_id']] ?? 0) > 0.0005)
            s['stock_id'] as int: _num(s['qty']) - _num(s['allocated_qty']) - (moved[s['stock_id']] ?? 0),
    };
  }

  /// What lies on the server's ramp.
  num get rampOnServer => server.stock.where((s) => s['place_code'] == 'RAMPA').fold<num>(0, (a, s) => a + _num(s['qty']));

  /// "Not through" holds back a move: the person reads it and drops the steps.
  Future<bool> resolveRefused({bool careful = false}) async {
    // without the queue of the device: a step left without an answer on a screen before (review run 353)
    if ((silent || !outages) && has('queue.badge') && !has('ask.yes') && (session.queue.refused.isNotEmpty || session.queue.stuck != null)) {
      final offered = <String>[];
      await tap('queue.badge');
      for (final k in ['queue.set_aside', 'queue.again', 'queue.again_all', 'queue.discard']) {
        if (has(k)) offered.add(k);
      }
      if (offered.isEmpty && !careful) { // it went through just now
        await tester.binding.handlePopRoute();
        await settle();
        return true;
      }
      // the careful one goes card by card: sends again what got no answer and drops what the server refused
      final what = careful
          ? (session.queue.refused.firstOrNull?.isLocal ?? false ? 'queue.again' : 'queue.discard')
          : offered[rnd.nextInt(offered.length)];
      if (!careful) used.update(what, (n) => n + 1, ifAbsent: () => 1);
      if (careful && what == 'queue.again') {
        await tap(has('queue.again_all') ? 'queue.again_all' : 'queue.again');
      } else if (has(what)) {
        await tester.ensureVisible(find.byKey(Key(what)).first);
        await tap(what);
        if (what == 'queue.discard') await tap('queue.discard.yes');
      }
      await tester.binding.handlePopRoute();
      await settle();
      return true;
    }
    if (session.queue.refused.isEmpty || has('ask.yes') || !has('queue.badge')) return false;
    log.add('open "Not through" and drop its steps');
    await tap('queue.badge');
    await dropRefused(has, tap);
    await tester.binding.handlePopRoute();
    await settle();
    return true;
  }

  /// What the person did with the steps in "Not through", over all runs.
  static final used = <String, int>{};

  Future<void> tapRow() async {
    final rows = listed.keys.toList();
    if (rows.isEmpty) return;
    await takeRow(rows[rnd.nextInt(rows.length)]);
  }

  String anyPlace() {
    final p = _places[rnd.nextInt(_places.length)];
    return rnd.nextInt(4) == 0 ? p.toLowerCase() : p;
  }

  String anyBarcode() => _barcodes[rnd.nextInt(_barcodes.length)];

  List<(int, Future<void> Function())> moves() {
    final outage = outages ? wifiOutages() : const <(int, Future<void> Function())>[];
    if (!onScreen) return [(1, () => tap('menu.putaway')), ...outage];
    final retry = [
      if (enabled('work.retry')) (5, () => tap('work.retry')),
      if (has('ask.yes')) ...[(3, () => tap('ask.yes')), (3, () => tap('ask.no'))], // a question: either answer
      if (session.queue.refused.isNotEmpty || (silent && session.queue.stuck != null)) (silent ? 4 : 2, resolveRefused),
      if (silent && server.silentSteps.isNotEmpty && session.queue.waiting > 0) (8, () async {
        log.add('time passes (45 s)'); // the server is asked about the step after half a minute, given up after two more
        await tester.pump(const Duration(seconds: 45));
        await settle();
      }),
      if (silent && server.silenceNext == null) (8, () async {
        server.silenceNext = rnd.nextInt(3) == 0;
        log.add('the server will not answer the next move${server.silenceNext! ? ', but writes it' : ''}');
      }),
      if (silent && server.silentSteps.isNotEmpty) (1, () async {
        log.add('the server is repaired');
        server.silentSteps.clear();
      }),
    ];
    final common = <(int, Future<void> Function())>[
      ...networkMoves('/v1/work/putaway'),
      (1, back),
      (1, () => scan('XYZ-${rnd.nextInt(99)}')),                       // unknown
      (1, () => scan('https://example.com/p')),                        // a web link
      (1, () => type('${rnd.nextInt(10)}')),
      (1, () => enter()),
      (1, () => key(LogicalKeyboardKey.escape)),
      if (colleague) (3, colleagueTakes),
      ...outage,
    ];
    switch (stage) {
      case 'source':
        return [
          ...retry, ...common,
          (5, tapRow),
          (4, () => scan(anyBarcode())),
          (2, () => scan('TG0000000034')),                             // the tag on the ramp
          (2, () => scan(anyPlace())),                                 // a place (or the cart) as the source
          if (has('put.cart.112')) (1, () => tap('put.cart.112')),
        ];
      case 'item':
        return [
          ...retry, ...common,
          (3, tapRow),
          (3, () => scan(anyBarcode())),
          (1, () => scan('TG0000000034')),
          (2, () => tap('put.back')),
          (1, () => scan(anyPlace())),
        ];
      case 'target':
        return [
          ...retry, ...common,
          (6, () => scan(anyPlace())),
          (1, () => scan('TG0000000026')),                             // a tag of the brake pads at A-01-02
          (1, () => scan(anyBarcode())),                               // the item again
          (1, () => tap('put.full')),
          (1, () => tap('put.cancel')),
        ];
      default: // qty
        final code = anyPlace();
        return [
          ...retry, ...common,
          (5, () => tap('put.confirm')),
          (2, () => type('${1 + rnd.nextInt(rnd.nextBool() ? 9 : 20)}')), // maybe more than lies there
          (1, () => tap('put.whole_tag')),
          (1, () => tap('put.cancel')),
          (1, () => scan(code)),                                       // another target
          (2, () => overlap([('tap put.confirm', () async => tester.tap(find.byKey(const Key('put.confirm')).first,
                  warnIfMissed: false))],
              [('tap put.confirm', () async {
                 final f = find.byKey(const Key('put.confirm'));
                 if (f.evaluate().isNotEmpty) await tester.tap(f.first, warnIfMissed: false);
               }),
               ('key Enter', () => tester.sendKeyEvent(LogicalKeyboardKey.enter)),
               ('scan $code', () async => scan(code))], 'putaway')),
          (1, () => impatient('put.confirm', code, 'putaway')),
        ];
    }
  }

  Future<void> mistake() async {
    compound = false;
    table.add(state);
    await oneOf(moves());
  }

  /// One move: nothing lost or made on the server, the ramp listed = the server's ramp less the queue, and no move
  /// of the queue refused for want of stock.
  Future<void> checkMove() async {
    for (final MapEntry(key: item, value: total) in _total.entries) {
      final now = server.stock.where((s) => s['item_id'] == item).fold<num>(0, (a, s) => a + _num(s['qty']));
      if ((now - total).abs() > 0.0005) violation = 'item $item: $now in the warehouse, $total at the start';
    }
    for (final q in session.queue.refused) {
      if (q.refused?['code'] == 'insufficient_stock' && !aside.contains(q.step.args['stock_id']) && !taken.containsKey(q.step.args['stock_id'])) {
        violation = 'the queue kept a move of more than lies there: ${q.label} (${q.step.args})';
      }
    }
    if (!onScreen || has('work.retry') || busy || has('ask.yes')) return;
    if (stage == 'target' || stage == 'qty') {
      // the form of a row taken offers what is left of it, also after a move of it was set aside or sent again (run 348)
      final row = (tester.state(find.byType(PutawayScreen)) as dynamic).taken as PutRow, id = row.stockId;
      if (row.placeCode != 'RAMPA' || stale(id) || (fromKept && aside.contains(id))) return;
      final left = rampWithQueue[id] ?? 0;
      if ((_num(row.qty) - left).abs() > 0.0005) {
        violation = 'the form of row $id offers ${row.qty}, $left is left (queue: '
            '${[for (final q in session.queue.steps) '${q.step.command} ${q.step.args} ${q.refused ?? ''}']})';
      }
      return;
    }
    if (stage != 'source') return;
    final shown = await allListed(), want = rampWithQueue;
    final bad = {
      for (final id in {...shown.keys, ...want.keys})
        if (!stale(id) && !(fromKept && aside.contains(id)) && ((shown[id] ?? 0) - (want[id] ?? 0)).abs() > 0.0005) id: '${shown[id]} shown, ${want[id]} expected',
    };
    if (bad.isNotEmpty) {
      violation = 'the ramp listed is not the server${outages ? ' less the queue' : ''}: $bad'
          '${outages ? ' (queue: ${[for (final q in session.queue.steps) '${q.step.command} ${q.step.args} '
              '${q.refused ?? ''}${server.acceptedSteps.contains(q.step.id) ? ' written' : ''}']})' : ''}';
    }
  }

  /// The careful storekeeper: answers, retries, cancels a row half done, then puts each ramp row whole onto A-01-03.
  Future<bool> finish() async {
    for (var i = 0; i < 60; i++) {
      if (await resolveRefused(careful: true)) continue; // a move of goods the colleague took: read and dropped
      if (has('ask.no')) {
        await tap('ask.no'); // a question open (the Back question #2 A28, a new label): stay
      } else if (has('work.retry')) {
        await tap('work.retry');
      } else if (!onScreen) {
        await tap('menu.putaway');
      } else if (has('put.sku')) {
        await tap('put.cancel');
      } else if (has('put.back')) {
        await tap('put.back');
      } else if ((await allListed()).isNotEmpty) {
        await takeRow((await allListed()).keys.first);
        if (has('put.sku')) await scan('A-01-03');
        if (has('put.confirm')) await tap('put.confirm');
      } else if (rampOnServer > 0 || session.queue.length > 0) {
        await back(); // the list read before the queue emptied: read it again
        await tester.pump(const Duration(seconds: 31));
        await settle();
      } else {
        return true;
      }
    }
    return false;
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
    if (env.stats) print('steps without an answer: ${_Storekeeper.used}');
    if (env.count >= 200) {
      for (final k in ['queue.set_aside', 'queue.again', 'queue.discard']) { // all at once: review_v21_test A9
        expect(_Storekeeper.used[k] ?? 0, greaterThanOrEqualTo(5), reason: 'the simulator hardly used $k: ${_Storekeeper.used}');
      }
    }
  });

  // B2 offline: [outages] = the queue of the device is on and the Wi-Fi goes away and comes back
  void careless(int seed, {bool outages = false, bool colleague = false, bool silent = false}) {
    testWidgets('careless putaway storekeeper${outages ? ' with Wi-Fi outages' : ''}'
        '${colleague ? ' and a colleague' : ''}${silent ? ' and a step without an answer' : ''}, seed $seed'
        '${env.zebra ? ' (Zebra)' : ''}', (tester) async {
      if (env.zebra) useZebraScreen(tester, fontScale: 1.15);
      final hub = ScanHub();
      addTearDown(hub.dispose);
      final (server, session) = await _open(tester, hub, outages: outages);
      final run = _Storekeeper(tester, server, hub, seed, session, outages: outages, colleague: colleague, silent: silent);
      run.table.runs++;
      for (var i = 0; i < (silent ? 40 : steps); i++) {
        final refusedBefore = server.refusalCodes.length, queuedBefore = run.queued.length;
        await run.mistake();
        if (run.onScreen) run.log.add('  -> ${run.state} ${run.listed} ${run.banner ?? ''}');
        final e = tester.takeException() ?? run.exception;
        expect(e, isNull, reason: 'exception $e\n${run.report}');
        await run.checkMove();
        expect(run.violation, isNull, reason: run.report);
        // a refused step of the screen says so in red; one of the queue goes to "Not through"
        final fromQueue = session.queue.length > 0 || run.queued.length != queuedBefore;
        if (server.refusalCodes.length > refusedBefore && run.onScreen && !run.compound && !fromQueue) {
          expect(find.byKey(const Key('work.error')), findsOneWidget,
              reason: 'the server refused a step (${server.lastRefusal}) without a red message\n${run.report}');
        }
      }
      server
        ..silenceNext = null
        ..silentSteps.clear();
      run
        ..calmNetwork()
        ..log.add('--- careful storekeeper');
      if (outages) {
        // the network is back: the queue writes what it kept (it tries again after its pause)
        for (var i = 0; i < 6 && session.queue.length > 0; i++) {
          if (session.queue.refused.isNotEmpty) {
            if (run.has('ask.no')) await run.tap('ask.no');
            await run.resolveRefused(careful: true);
          }
          await tester.pump(const Duration(seconds: 31));
          await run.settle();
        }
        expect(session.queue.steps.map((q) => '${q.step.command} ${q.refused}'), isEmpty,
            reason: 'the queue did not empty when the network came back\n${run.report}');
        await run.checkMove();
        expect(run.violation, isNull, reason: run.report);
      }
      expect(await run.finish(), isTrue, reason: 'stuck: "${run.prompt}" (${run.state})\n${run.report}');
      final e = tester.takeException() ?? run.exception;
      expect(e, isNull, reason: 'exception $e\n${run.report}');
      await run.checkMove();
      expect(run.violation, isNull, reason: run.report);
      expect(run.rampOnServer, 0, reason: 'goods left on the ramp\n${run.report}');
      expect(await run.allListed(), isEmpty, reason: run.report);
      await tester.pump(const Duration(seconds: 20)); // a slow answer still on the way
    });
  }

  for (final seed in env.seeds) {
    careless(seed);
  }
  for (final seed in {...env.seeds.take(max(1, env.count ~/ 2)), ..._outageRegressionSeeds}) {
    careless(seed, outages: true);
    careless(seed, outages: true, colleague: true);
  }
  for (final seed in {...env.seeds.take(max(1, env.count ~/ 2)), ..._silentRegressionSeeds}) {
    careless(seed, outages: true, silent: true);
  }
}
