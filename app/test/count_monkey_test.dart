import 'dart:math' show max, min;

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/screens/count.dart';
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/widgets/work_steps.dart' show formatQty;

import 'fake_server.dart';
import 'sim_operator.dart';
import 'zebra_screen.dart';

/// Simulated careless counter at the place A-01-02: a random run of mistakes (other places, unknown codes, items and
/// tags of the place and from elsewhere, digits on the keypad, Enter and a held Enter, ESC, backspace, the buttons
/// the screen shows, answers to "finish anyway?", a lost answer, a lost reload, a step lost on the way, a 500 page,
/// slow Wi-Fi, impatient and overlapping presses, a second reader entering meanwhile, the goods moved between two
/// entries, Back), then a careful counter takes over and counts the place as it is.
///
/// Counting is blind: what is wrong does not show on the shelf, only later in the stock. So after every move:
/// no exception, a refusal says so in red, one action writes at most one entry, and an entry the server wrote is
/// either told to the person (its total in the green message, or the recount warning) or waits for Retry — never
/// written silently. At the end the entries of the place are what the careful counter found, the place was
/// finished once per round, and the list says the place is counted. In the runs "and a colleague" a second person takes
/// goods from the place while counts wait in the queue.
///
/// The careless run starts in a random state (list, place, item, quantity, the question, Retry) and its moves are
/// weighted by what the screen shows; with 100+ seeds every state must get 5 % of the moves. Environment: see
/// [SimEnv] (MONKEY_SEEDS, MONKEY_SEED_BASE, MONKEY_SCREEN=zebra, MONKEY_STATS=1).

/// Odd seeds count with a check (Z81, count_check): "finish" first asks about the items nobody entered (not found /
/// skip for now), then every total that differs from the stock is counted once more; the careless counter also taps
/// those buttons and enters wrong check counts.
///
/// Seeds that once found a fault; they run in every gate.
const _regressionSeeds = <int>[
  994555, // 12.12.2026: S04 counting a round finished meanwhile: every entry refused
  686445, // 23.12.2026: the simulator tapped "finish" over items another reader entered, the screen still asking
];

/// Seeds of the run with Wi-Fi outages that once found a fault; they run with outages in every gate.
const _outageRegressionSeeds = <int>[
  743153, 743167, 743299, 743384, // 22.12.2026: the simulator wanted "to count" from a count whose answer was lost
  803572, // 23.12.2026: the simulator blamed on a scan under a question the step the queue wrote meanwhile
  803767, // 23.12.2026: "finish" on a place opened without network sent the finish without its entries
  869797, 869799, // 23.12.2026: on the Zebra the simulator read the rows below the edge of the screen as missing
  28681, // 23.12.2026: "count again" of an older queued count hid the later "not found" the server wrote
  589736, // 23.12.2026: a refused count stayed "counted" on the screen when the reload after the refusal was lost
  376277, // 26.12.2026: the simulator did not know a count added to one whose answer (count again) was lost
];

const _place = 'A-01-02', _locationId = 101;

/// What lies at A-01-02: 7 brake pads loose, 3 in their tag, and 2 filters nobody recorded there.
const _physical = {'i40': 7, 'TG0000000026': 3, 'i41': 2};
const _codeOf = {'i40': '8580000000001', 'i41': '8580000000099'};

String _keyOf(Map<String, Object?> e) => (e['tag_code'] as String?) ?? 'i${e['item_id']}';
String _code(String key) => _codeOf[key] ?? key;

final _states = StateTable('count simulator', const ['place', 'item', 'qty', 'question', 'retry']);

/// B2 offline: the runs with Wi-Fi outages (the queue of the device on) have their own table.
final _outageStates = StateTable('count simulator, Wi-Fi outages', const ['place', 'item', 'qty', 'offline']);

FakeServer _warehouse({bool check = false}) => FakeServer()
  ..countCheck = check
  ..userCommands = ['count_scan', 'finish_location']
  ..countRows = [
    {'count_location_id': 301, 'count_id': 9, 'location_id': _locationId, 'location_code': _place, 'scope': 'full',
     'status': 'pending', 'sku': null},
  ];

/// [outages]: a server with the queue of the device (B2) and the codes of the place, read without network.
Future<(FakeServer, ScanHub, Session)> _open(WidgetTester tester, {bool check = false, bool outages = false}) async {
  final server = _warehouse(check: check);
  if (outages) {
    server
      ..offline = {'max_steps': 2000, 'max_hours': 8}
      ..countCodes = [..._codeOf.values, 'TG0000000026'];
  }
  final session = newSession(server);
  final hub = ScanHub();
  await session.start();
  await session.connect('http://10.0.0.5:8080', deviceToken);
  await session.login('jano', '1234');
  await tester.pumpWidget(StowmeshApp(session: session, scanner: hub));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(const Key('menu.count')));
  await tester.pumpAndSettle();
  hub.startKeyboard();
  addTearDown(hub.dispose);
  return (server, hub, session);
}

class _Counter extends Operator {
  _Counter(super.tester, super.server, super.hub, super.seed, this.session, {this.check = false, this.outages = false,
      this.colleague = false}) {
    session.queue.addListener(_noteQueued); // a step without an answer also without the queue (run 383)
  }

  final bool check; // counting with a check (Z81)
  final Session session;

  /// B2 offline: the Wi-Fi goes away and comes back during the careless run.
  final bool outages;

  /// A colleague with the network takes goods from the place (review v20 chapter C): a count entered before it and sent
  /// later is late, the server wants it again and the screen says so.
  final bool colleague;
  Future<void> colleagueTakes() async {
    log.add('a colleague takes 1 brake pad from the place');
    server.colleagueTakes(204, 1, 'NEZARADENE');
  }

  /// Steps that were in the queue of the device: the queue writes them later, without a word on the screen (the
  /// screen said "entered" when it kept them).
  final queued = <String>{};
  void _noteQueued() => queued.addAll([for (final q in session.queue.steps) q.step.id]);
  @override
  Set<String> get keptSteps => queued;

  StateTable get table => outages ? _outageStates : _states;

  /// Entries another reader changed on the server since the place was last shown: the screen does not know them.
  final touched = <String>{};

  /// The careful counter asked to finish the place (tapped "counted" or said yes to "finish anyway?").
  bool carefulFinished = false;

  bool get onPlace => find.byType(CountPlaceScreen).evaluate().isNotEmpty;
  bool get onList => !onPlace && find.byType(CountListScreen).evaluate().isNotEmpty;

  /// The open round of the place on the server (a new one after "finish" with something not counted).
  Map<String, Object?>? get round => server.countRows.where((r) => r['location_id'] == _locationId).firstOrNull;

  String get stage => switch (prompt) {
        'Naskenuj miesto $_place' => 'place',
        'Naskenuj artikel alebo nálepku' => 'item',
        'Spočítaj a zadaj počet' => 'qty',
        final p => p,
      };

  /// The state of the screen, e.g. "qty+retry", "item+question", "list". With the check (Z81) the question
  /// "finish anyway?" does not exist: step 1 (not found / skip for each missing item) is the question at finish.
  String get state {
    final question = has('ask.yes') || rows('count.not_found.').isNotEmpty;
    final where = !onPlace
        ? (onList ? 'list' : 'home')
        : [stage, if (question) 'question', if (has('work.retry')) 'retry'].join('+');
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
        if (outages)
          (1, () async {
            log.add('time passes (40 s)');
            await tester.pump(const Duration(seconds: 40));
            await settle();
          }),
      ];

  /// B2 offline: an entry of the place on the screen is what the server has with the counts still waiting in the
  /// queue of the place (and not written by the server) put over it — never a count twice, never one lost, and an
  /// entry the server wants counted again (moved meanwhile, also after a late count, design 20 4.3) is "to count".
  /// Not while a step waits for Retry, the screen works or an entry was changed by another reader meanwhile.
  Future<void> checkLines() async {
    if (!onPlace) touched.clear(); // a place opened again reads its entries
    // the entries show once the place is scanned
    if (!outages || !onPlace || stage == 'place' || busy || has('work.retry') || has('ask.yes') || fromKept) return;
    final expected = <String, (bool, num)>{
      for (final e in server.entries)
        _keyOf(e): (e['entered'] == true && e['needs_recount'] != true, num.parse('${e['qty_counted'] ?? 0}')),
    };
    // a count the server wrote whose answer was lost (flaky Wi-Fi) is still in the queue: the device does not know yet
    // that the server wants the entry counted again (moved meanwhile) and may show the total it entered
    final unanswered = <String>{};
    final foretold = <String, num>{}; // the total of such an entry as the device counts on, also with later counts added
    for (final q in session.queue.steps) {
      final a = q.step.args;
      if (q.doc != 'count:${round?['count_location_id']}' || q.refused != null || q.step.command != 'count_scan' || a['qty'] == null) {
        continue;
      }
      final k = (a['tag_code'] as String?) ?? 'i${a['item_id']}';
      if (server.acceptedSteps.contains(q.step.id)) {
        unanswered.add(k);
        foretold[k] = expected[k]?.$2 ?? 0;
        continue;
      }
      final (entered, now) = expected[k] ?? (false, 0);
      final n = num.parse('${a['qty']}');
      if (foretold[k] case final f?) foretold[k] = a['mode'] == 'add' ? f + n : n;
      expected[k] = (true, a['mode'] == 'add' && entered ? now + n : n);
    }
    final shownRows = await allRows();
    if (shownRows.isEmpty) {
      // the place did not load (opened without network): the screen says so, it does not show an empty place
      if (expected.isNotEmpty && !has('work.error')) violation = 'the place shows no entries and no error';
      return;
    }
    for (final MapEntry(key: k, value: (entered, qty)) in expected.entries) {
      if (touched.contains(k)) continue;
      final rowKey = k.startsWith('i') ? k.substring(1) : k;
      if (!['todo', 'done', 'check'].any((s) => shownRows.containsKey('count.$s.$rowKey'))) {
        violation = 'entry $k has no row in the list (rows ${shownRows.keys.toList()})';
        return;
      }
      final late = !entered && unanswered.contains(k); // "to count" or the total the server wrote
      if (shownRows.containsKey('count.check.$rowKey')) {
        if (late) continue;
        // Z81 step 2: entered, counted once more blind (no total shown)
        if (entered) continue;
        violation = 'entry $k is to count once more, the server with the queue has it "to count"';
        return;
      }
      final shown = shownRows['count.done.$rowKey'];
      if (shown != null && shown == foretold[k]) continue;
      if (late ? shown != null && shown != qty : (entered ? shown != qty : shown != null)) {
        violation = 'entry $k shows ${shown ?? '"to count"'}, the server with the queue has ${entered ? qty : '"to count"'} '
            '(server ${[for (final e in server.entries) if (_keyOf(e) == k) e]}, refused: '
            '${[for (final q in session.queue.refused) '${q.step.args} ${q.refused}']}, queue: '
            '${[for (final q in session.queue.steps) '${q.step.args} accepted=${server.acceptedSteps.contains(q.step.id)}']})';
        return;
      }
    }
  }

  /// The rows built now, also those below the edge of the screen: row key -> the total it shows (null = none).
  Map<String, num?> get _builtRows => {
        for (final prefix in const ['count.todo.', 'count.done.', 'count.check.'])
          for (final key in rows(prefix, offstage: true))
            key: [
              if (prefix == 'count.done.')
                for (final t in tester.widgetList<Text>(find.descendant(of: find.byKey(Key(key), skipOffstage: false),
                    matching: find.byType(Text, skipOffstage: false), skipOffstage: false)))
                  if (RegExp(r'^\d').hasMatch(t.data ?? '')) num.parse(t.data!.split(' ').first),
            ].firstOrNull,
      };

  /// All rows of the place. A list longer than the screen (the small Zebra screen) builds only the rows near it: it is
  /// scrolled through and back, so a row missing below the edge is still a fault.
  Future<Map<String, num?>> allRows() async {
    final list = find.descendant(of: find.byType(CountPlaceScreen),
        matching: find.byType(ListView, skipOffstage: false), skipOffstage: false);
    if (list.evaluate().isEmpty) return _builtRows;
    final pos = tester.state<ScrollableState>(find.descendant(of: list.first,
        matching: find.byType(Scrollable, skipOffstage: false), skipOffstage: false).first).position;
    if (pos.maxScrollExtent <= 0) return _builtRows;
    final start = pos.pixels, all = <String, num?>{};
    pos.jumpTo(0);
    while (true) {
      await tester.pump();
      all.addAll(_builtRows);
      if (pos.pixels >= pos.maxScrollExtent) break;
      pos.jumpTo(min(pos.pixels + pos.viewportDimension / 2, pos.maxScrollExtent));
    }
    pos.jumpTo(start);
    await tester.pump();
    return all;
  }

  /// "Not through" holds back the place: the person reads it and drops the steps; the steps it held back go then.
  Future<bool> resolveRefused() async {
    if (session.queue.refused.isEmpty || has('ask.yes') || !has('queue.badge')) return false;
    await tap('queue.badge');
    for (var k = 0; k < 5 && has('queue.discard'); k++) {
      await tap('queue.discard');
      await tap('queue.discard.yes');
    }
    await back();
    return true;
  }

  /// Entries of the place the server still misses (not entered, to recount) — what "finish" would ask about.
  bool get serverTodo => server.entries.any((e) => e['entered'] != true || e['needs_recount'] == true);

  /// Keys of the rows "to count" / "counted" the screen shows.
  List<String> rows(String prefix, {bool offstage = false}) => [
        for (final e in find.byWidgetPredicate((w) => w.key is ValueKey<String> &&
                (w.key! as ValueKey<String>).value.startsWith(prefix), skipOffstage: !offstage).evaluate())
          (e.widget.key! as ValueKey<String>).value,
      ];

  String randomCode() => _code(const ['i40', 'TG0000000026', 'i41'][rnd.nextInt(3)]);

  Future<void> tapRow(String prefix) async {
    final keys = rows(prefix);
    if (keys.isNotEmpty) await tap(keys[rnd.nextInt(keys.length)]);
  }

  String get primary => has('count.recount_btn')
      ? 'count.recount_btn'
      : (has('count.check_btn') ? 'count.check_btn' : (has('count.add') ? 'count.add' : 'count.confirm'));

  /// The key of an item of the simulator for a row key, e.g. count.check.40 -> i40.
  String rowItem(String rowKey) {
    final k = rowKey.substring(rowKey.lastIndexOf('.') + 1);
    return k.startsWith('TG') ? k : 'i$k';
  }

  /// A colleague's reader enters the same item meanwhile (the next "add" sees another total: count_conflict).
  Future<void> secondReader() async {
    if (server.entries.isEmpty) return;
    final e = server.entries[rnd.nextInt(server.entries.length)];
    final q = 1 + rnd.nextInt(9);
    log.add('another reader enters ${_keyOf(e)} = $q');
    touched.add(_keyOf(e));
    e
      ..['qty_counted'] = '$q'
      ..['entered'] = true;
    server.countChecks.remove('${e['tag_code'] ?? e['item_id']}'); // a new entry clears the check (counting.py)
    server.countStarted = true;
  }

  List<(int, Future<void> Function())> moves() {
    final st = state;
    if (st.startsWith('home')) return [(1, () => tap('menu.count')), ...outageMoves()];
    if (st.startsWith('list')) {
      final id = round?['count_location_id'];
      return [
        if (id != null) (3, () => tap('count.row.$id')),
        (3, () => scan(_place)),
        (1, () => scan('B-05-01')),
        (1, () => scan('ZZ-99-99')),
        (1, () => scan(' ]C0${_place.toLowerCase()}\r')),
        if (outages && enabled('work.retry')) (2, () => tap('work.retry')),
        ...outageMoves(),
      ];
    }
    final common = <(int, Future<void> Function())>[
      ...operatorNetwork(),
      ...outageMoves(),
      (1, secondReader),
      if (colleague) (3, colleagueTakes),
      (1, () async {
        log.add('the goods move before the next entry');
        server.moveBetweenEntries = true;
      }),
      (1, back),
    ];
    if (has('ask.yes')) {
      return [
        (3, () => tap('ask.yes')),
        (3, () => tap('ask.no')),
        (3, () => scanWhileModal(randomCode(), 'the question')),
        (1, () => key(LogicalKeyboardKey.escape)),
        (1, () => enter()),
        (1, back),
        (1, () => tap('work.retry')),
      ];
    }
    final retry = [if (enabled('work.retry')) (5, () => tap('work.retry'))];
    switch (stage) {
      case 'place':
        return [
          ...retry, ...common,
          (5, () => scan(_place)),
          (1, () => scan('B-05-01')),
          (1, () => scan(randomCode())),
          (1, () => scan('ZZ-99-99')),
          (1, () => type('${rnd.nextInt(10)}')),
          (1, () => enter()),
        ];
      case 'item':
        return [
          ...retry, ...common,
          (6, () => scan(randomCode())),
          (1, () => scan('TG0000000034')),                           // a tag from the ramp found here
          (1, () => scan('8580000000555')),                          // an item not in the system
          (1, () => scan('TG0000009999')),                           // a tag not in the system
          (1, () => scan(_place)),
          (1, () => scan(' ]E0${_codeOf['i40']}\r')),                // symbology prefix, CR
          (2, () => tapRow('count.todo.')),
          (2, () => tapRow('count.done.')),
          if (serverTodo) (8, () => tap('count.finish')),            // the question "finish anyway?"
          if (check) ...[
            (3, () => tap('count.finish')),                            // step 1 or 2 of the check
            (3, () => tapRow('count.check.')),
            (2, () => tapRow('count.not_found.')),
            (2, () => tapRow('count.skip.')),
          ],
          (1, () => type('${rnd.nextInt(10)}')),
          (1, () => enter()),
          (1, () => key(LogicalKeyboardKey.escape)),
        ];
      case 'qty':
        final code = randomCode();
        return [
          ...retry, ...common,
          (5, () => type('${rnd.nextInt(12)}')),
          (3, () => enter()),
          (1, () => enter(hold: true)),
          (3, () => tap(primary)),
          (2, () => tap('count.set')),
          (2, () => tap('count.cancel')),
          (1, () => key(LogicalKeyboardKey.backspace)),
          (1, () => key(LogicalKeyboardKey.escape)),
          (2, () => scan(randomCode())),                             // the same item again: "add" next
          (2, () => impatient(primary, code, 'count_scan')),
          (2, () => overlap([
                ('tap $primary', () async {
                  if (has(primary)) await tester.tap(find.byKey(Key(primary)).first, warnIfMissed: false);
                }),
                ('key Enter', () => tester.sendKeyEvent(LogicalKeyboardKey.enter)),
              ], [
                ('scan $code', () async => hub.add(Scan(code, ScanSource.device))),
                ('tap count.cancel', () async {
                  if (has('count.cancel')) await tester.tap(find.byKey(const Key('count.cancel')), warnIfMissed: false);
                }),
                ('key 3', () => tester.sendKeyEvent(LogicalKeyboardKey.digit3)),
                ('tap $primary', () async {
                  if (has(primary)) await tester.tap(find.byKey(Key(primary)).first, warnIfMissed: false);
                }),
              ], 'count_scan')),
        ];
      default:
        return [...retry, ...common];
    }
  }

  List<(int, Future<void> Function())> operatorNetwork() => networkMoves('/v1/work/count/');

  /// Where the careless run starts.
  Future<void> startAt(int where) async {
    log.add('start at ${const ['list', 'place', 'item', 'qty', 'question', 'retry'][where]}');
    if (where == 0) return;
    if (where == 1) return tap('count.row.301');
    await scan(_place);
    if (where == 2) return;
    if (where == 4) return tap('count.finish');
    await scan(_code('i40'));
    if (where == 5) {
      await type('5');
      server.loseNextAnswer = true;
      await enter();
    }
  }

  /// One random mistake (or a correct move — careless people also do things right).
  Future<void> mistake() async {
    compound = false;
    table.add(state);
    await oneOf(moves());
  }

  /// What the careful counter still has to enter: every thing at the place and every entry the server has.
  List<String> remaining() {
    final byKey = {for (final e in server.entries) _keyOf(e): e};
    return [
      for (final k in {..._physical.keys, ...byKey.keys})
        if (byKey[k] == null || byKey[k]!['entered'] != true || byKey[k]!['needs_recount'] == true ||
            num.parse('${byKey[k]!['qty_counted']}') != (_physical[k] ?? 0) ||
            // a wrong check count of the careless one: entered again ("correct to" clears the check)
            (server.countChecks[k.startsWith('i') ? k.substring(1) : k] ?? (_physical[k] ?? 0)) != (_physical[k] ?? 0))
          k,
    ];
  }

  /// The careful counter: answers, retries, opens the place, enters every thing as it is ("set" over what is
  /// there, the whole item again when asked), then finishes the place.
  Future<bool> finish() async {
    String? want;
    for (var i = 0; i < 120; i++) {
      if (await resolveRefused()) continue;
      if (has('ask.yes')) {
        final yes = remaining().isEmpty;
        carefulFinished |= yes;
        await tap(yes ? 'ask.yes' : 'ask.no');
      } else if (has('work.retry')) {
        await tap('work.retry');
      } else if (!onPlace) {
        if (!onList) {
          await tap('menu.count');
          continue;
        }
        final r = round;
        if (r == null) return true;
        if (rnd.nextBool()) {
          await tap('count.row.${r['count_location_id']}');
        } else {
          await scan(_place);
        }
      } else if (stage == 'place') {
        await scan(_place);
      } else if (stage == 'qty') {
        if (want == null) {
          await tap('count.cancel');
          continue;
        }
        final button = has('count.recount_btn')
            ? 'count.recount_btn'
            : (has('count.check_btn') ? 'count.check_btn' : (has('count.set') ? 'count.set' : 'count.confirm'));
        await type('${_physical[want] ?? 0}');
        await tap(button);
        want = null;
      } else if (stage == 'item') {
        final r = remaining();
        final checks = rows('count.check.');
        // step 1 asks about items the screen has "to count": another reader entered them and the reload was lost, so
        // the server misses nothing but the screen does not know — the careful counter counts what the screen lists
        // (gate c4282ea, seed 686445: it tapped "finish" again and again)
        final asked = [for (final k in rows('count.not_found.', offstage: true)) rowItem(k)];
        if (r.isEmpty && checks.isNotEmpty) {                        // step 2: count once more what differs
          final k = checks[rnd.nextInt(checks.length)];
          want = rowItem(k);
          await tap(k);
        } else if (r.isEmpty && asked.isNotEmpty) {
          want = asked[rnd.nextInt(asked.length)];
          await scan(_code(want));
        } else if (r.isEmpty) {
          carefulFinished = true;
          await tap('count.finish');
        } else {
          want = r[rnd.nextInt(r.length)];
          await scan(_code(want));
        }
      } else {
        log.add('?? prompt "$prompt"');
        return false;
      }
    }
    return false;
  }

  /// After a move: one action writes one entry at most, and an entry the server wrote is told to the person or
  /// waits for Retry.
  void checkMove(int before) {
    // the queue may write several kept counts in one move (the Wi-Fi is back): they are not this move's
    final steps = written('count_scan', before).difference(queued);
    if (steps.length > 1) {
      violation = 'one move wrote ${steps.length} entries';
      return;
    }
    // after several actions the green total may be gone already (the next scan replaced it): one entry is enough
    if (steps.isEmpty || !onPlace || compound) return;
    final r = server.stepResults[steps.single]!;
    final total = formatQty('${r['qty_counted']}');
    final text = banner ?? '';
    final told = has('work.retry') || text.contains(': $total') || text.contains('sa medzitým pohol') ||
        // Z81: a check count or "not found" (no total), or the next step of the check right after it
        text.contains('kontrolný počet zadaný') || text.contains('nenašiel som') || text.startsWith('Počet nesedí') ||
        text.startsWith('Nespočítané artikle') ||
        // "not found" goes on to finish the place, and an older step of it has no answer (run 383, seed 385285)
        text.startsWith('Kroky tohto dokladu');
    if (!told) violation = 'the server wrote an entry (total $total), the screen says "${banner ?? '-'}"';
  }

  /// What the server has at the end must be the place as it is (the careful counter's entries), finished once.
  void checkWritten() {
    final finishes = <Object?, List<Map<String, dynamic>>>{};
    for (final c in server.commands.where((c) => c['command'] == 'finish_location')) {
      if (server.acceptedSteps.contains(c['step_id'])) (finishes[c['count_id']] ??= []).add(c);
    }
    for (final MapEntry(:key, :value) in finishes.entries) {
      expect({for (final c in value) c['step_id']}, hasLength(1), reason: 'round $key finished more than once\n$report');
    }
    final last = server.commands.lastWhere((c) => c['command'] == 'finish_location' &&
        server.acceptedSteps.contains(c['step_id']));
    expect(round, isNull, reason: 'the place is still to count\n$report');
    if (!carefulFinished) {
      // the careless counter said "finish anyway", its step waited for Retry and the careful one sent it: the place
      // is finished with what was entered then (also by another reader) — a person's decision, not a fault
      log.add('finished by the careless counter\'s step');
      return;
    }
    expect(server.stepResults[last['step_id']]!['status'], 'done', reason: 'the last finish is not "done"\n$report');
    final byKey = {for (final e in server.entries) _keyOf(e): e};
    for (final k in {..._physical.keys, ...byKey.keys}) {
      final e = byKey[k];
      expect(e?['entered'] == true && e?['needs_recount'] != true, isTrue, reason: '$k not entered\n$report');
      expect(num.parse('${e!['qty_counted']}'), _physical[k] ?? 0, reason: '$k counted\n$report');
    }
    expect(shows('Miesto $_place je spočítané'), isTrue, reason: 'the list does not say the place is counted\n$report');
  }
}

void main() {
  final env = SimEnv(_regressionSeeds);
  const steps = 25;
  if (env.zebra) setUpAll(loadRealFonts);
  tearDownAll(() {
    _states.report(env);
    _outageStates.report(env);
  });

  const flowStates = ['list', 'place', 'item', 'qty', 'question'];
  flowMatrix<_Counter>(
    flow: 'counting',
    zebra: env.zebra,
    states: flowStates,
    actions: {
      ...Operator.commonFlowActions('/v1/work/count/'),
      ...Operator.codeMatrix(),
      'Cancel': (o) async {
        if (!o.enabled('count.cancel')) return false;
        await o.tap('count.cancel');
        return true;
      },
      'Place counted': (o) async {
        if (!o.enabled('count.finish')) return false;
        await o.tap('count.finish');
        return true;
      },
      'answer yes': (o) async {
        if (!o.has('ask.yes')) return false;
        await o.tap('ask.yes');
        return true;
      },
      'answer no': (o) async {
        if (!o.has('ask.yes')) return false;
        await o.tap('ask.no');
        return true;
      },
      'scan while asked': (o) async {
        if (!o.has('ask.yes')) return false;
        await o.scanWhileModal(_code('i40'), 'the question');
        return true;
      },
    },
    start: (tester) async {
      final (server, hub, session) = await _open(tester);
      return _Counter(tester, server, hub, 0, session);
    },
    reach: (o, state) async {
      await o.startAt(flowStates.indexOf(state));
      return o.state.split('+').contains(state);
    },
    finish: (o) => o.finish(),
    checkWritten: (o) => o.checkWritten(),
    checkMove: (o, before) => o.checkMove(before),
  );

  // B2 offline: [outages] = the queue of the device is on and the Wi-Fi goes away and comes back
  void careless(int seed, {bool outages = false, bool colleague = false}) {
    final check = seed.isOdd;
    testWidgets('careless counter${outages ? ' with Wi-Fi outages' : ''}${colleague ? ' and a colleague' : ''}, '
        'seed $seed${check ? ' (check)' : ''}${env.zebra ? ' (Zebra)' : ''}', (tester) async {
      if (env.zebra) useZebraScreen(tester, fontScale: 1.15);
      final (server, hub, session) = await _open(tester, check: check, outages: outages);
      final run = _Counter(tester, server, hub, seed, session, check: check, outages: outages, colleague: colleague);
      if (colleague) server.stock.add(FakeServer.stockRow(204, 40, _place, _place, '50.000'));
      run.table.runs++;
      await run.startAt(run.rnd.nextInt(6));

      for (var i = 0; i < steps; i++) {
        final refusedBefore = server.refused, before = server.commands.length, queuedBefore = run.queued.length;
        await run.mistake();
        final e = tester.takeException() ?? run.exception;
        expect(e, isNull, reason: 'exception $e\n${run.report}');
        run.checkMove(before);
        await run.checkLines();
        expect(run.violation, isNull, reason: run.report);
        final guided = RegExp(r'^(Nespočítané artikle|Počet nesedí so stavom):').hasMatch(server.lastRefusal ?? ''); // orange
        // a step of the queue the server refuses goes to "Not through", not into a red message of the screen
        final fromQueue = session.queue.length > 0 || run.queued.length != queuedBefore;
        if (server.refused > refusedBefore && run.onPlace && !run.has('ask.yes') && !run.compound && !guided &&
            !fromQueue) {
          expect(find.byKey(const Key('work.error')), findsOneWidget,
              reason: 'the server refused a step (${server.lastRefusal}) without a red message\n${run.report}');
        }
      }
      run
        ..calmNetwork()
        ..log.add('--- careful counter');
      server.moveBetweenEntries = false;
      if (outages) {
        // the network is back: the queue writes what it kept (it tries again after its pause)
        for (var i = 0; i < 6 && session.queue.length > 0; i++) {
          if (session.queue.refused.isNotEmpty) {
            if (run.has('ask.yes')) await run.tap('ask.no');
            await run.resolveRefused();
          }
          await tester.pump(const Duration(seconds: 31));
          await run.settle();
        }
        final held = {for (final q in session.queue.refused) q.doc};
        expect([for (final q in session.queue.steps) if (q.refused == null && !held.contains(q.doc)) q.step.command],
            isEmpty, reason: 'the queue did not empty when the network came back\n${run.report}');
        await run.checkLines();
        expect(run.violation, isNull, reason: run.report);
      }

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
    careless(seed, outages: true, colleague: true);
  }
}
