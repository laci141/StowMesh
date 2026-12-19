import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/screens/receive_free.dart';

import 'fake_server.dart';
import 'sim_operator.dart';
import 'zebra_screen.dart';

/// Simulated careless receiver without a document (a warehouse without an ERP, receive_free): a random run of
/// mistakes (a tag or an unknown code as the place, unknown items, a tag before the item, digits on the keypad, Enter
/// and a held Enter, ESC, backspace, a part of a piece for an item kept on tags, a tag of another item, another place,
/// removed lines, receiving with a question answered any way, a lost answer, a lost reload, a step lost on the way, a
/// 500 page, slow Wi-Fi, impatient and overlapping presses, Back), then a careful receiver takes over: removes what
/// the careless one left, receives 4 brake pads into one tag and 2 filters piece by piece on B-05-01.
///
/// After every move: no exception, a refusal says so in red, one action writes at most one receipt, and a receipt the
/// server wrote is told to the person (the green "Received — …", the lines gone) or waits for Retry — never written
/// silently, never left on the screen to be received again. At the end the last receipt is exactly what the careful
/// receiver received, and its new tags are shown for printing.
///
/// Environment: see [SimEnv] (MONKEY_SEEDS, MONKEY_SEED_BASE, MONKEY_SCREEN=zebra, MONKEY_STATS=1).

/// Seeds that once found a fault; they run in every gate.
const _regressionSeeds = <int>[
  9007, // 15.12.2026: S06 after typing the supplier, the keypad count of the next item went into the supplier field
  622499, // 15.12.2026: 112 610 114 pieces of a tagged item: the fake server made a tag for each (out of memory);
          // the real server refuses more than MAX_PIECES = 1000, the fake one now too
];

const _brakes = '8580000000001', _filters = '8580000000099';
const _careful = [
  {'item_id': 40, 'qty': '4', 'location_id': 102, 'tag_code': 'TG0000000026'},
  {'item_id': 41, 'qty': '2', 'location_id': 102},
];

final _states = StateTable('free receipt simulator', const ['place', 'item', 'qty', 'question', 'retry']);

Future<(FakeServer, ScanHub)> _open(WidgetTester tester) async {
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
  return (server, hub);
}

class _Receiver extends Operator {
  _Receiver(super.tester, super.server, super.hub, super.seed);

  int _tag = 100;

  bool get onScreen => find.byType(ReceiveFreeScreen).evaluate().isNotEmpty;

  String get stage => switch (prompt) {
        'Naskenuj miesto, kam tovar ukladáš' => 'place',
        'Naskenuj artikel' => 'item',
        'Koľko' => 'qty',
        final p => p,
      };

  String get state {
    if (!onScreen) return 'home';
    return [stage, if (has('ask.yes')) 'question', if (has('work.retry')) 'retry'].join('+');
  }

  String? get place {
    final f = find.byKey(const Key('rcf.place'));
    return f.evaluate().isEmpty ? null : tester.widget<Text>(f.first).data;
  }

  String? get sku {
    final f = find.byKey(const Key('rcf.sku'));
    return f.evaluate().isEmpty ? null : tester.widget<Text>(f.first).data;
  }

  /// Lines built by the list, also those scrolled out of sight (a small screen shows the count card above them).
  int get lines => find
      .byWidgetPredicate(
          (w) => w.key is ValueKey<String> && (w.key as ValueKey<String>).value.startsWith('rcf.line.'),
          skipOffstage: false)
      .evaluate()
      .length;

  /// A line on the screen; the list is scrolled to the top first (a long list builds only what is near the view).
  Future<bool> anyLine() async {
    final list = find.descendant(of: find.byType(ReceiveFreeScreen), matching: find.byType(ListView));
    if (list.evaluate().isEmpty) return false;
    await tester.drag(list.first, const Offset(0, 3000), warnIfMissed: false);
    await settle();
    return lines > 0;
  }

  /// The careful receipt was written since the command at index [since].
  bool carefulWritten(int since) => server.commands.skip(since).any((c) =>
      c['command'] == 'receive_free' &&
      server.acceptedSteps.contains(c['step_id']) &&
      jsonEncode(c['receipt_lines']) == jsonEncode(_careful));

  String newTag() => 'TG${(_tag++).toString().padLeft(10, '0')}';
  String randomItem() => rnd.nextBool() ? _brakes : _filters;

  Future<void> typeIn(String key, String text) async {
    final f = find.byKey(Key(key));
    if (f.evaluate().isEmpty) return;
    log.add('enter text "$text" into $key');
    await tester.enterText(f.first, text);
    await settle();
  }

  List<(int, Future<void> Function())> moves() {
    final st = state;
    if (st == 'home') return [(1, () => tap('menu.receive_free'))];
    if (has('ask.yes')) {
      return [
        (3, () => tap('ask.yes')),
        (2, () => tap('ask.no')),
        (3, () => scanWhileModal(randomItem(), 'the question')),
        (2, () => yesThenImpatient()),
        (1, () => key(LogicalKeyboardKey.escape)),
        (1, () => enter()),
        (1, back),
        (1, () => tap('work.retry')),
      ];
    }
    final common = <(int, Future<void> Function())>[
      ...networkMoves(rnd.nextBool() ? '/v1/items' : '/v1/locations'),
      (1, back),
      if (enabled('rcf.send')) (10, () => tap('rcf.send')),
      if (enabled('rcf.remove.0')) (1, () => tap('rcf.remove.0')),
    ];
    final retry = [if (enabled('work.retry')) (5, () => tap('work.retry'))];
    switch (stage) {
      case 'place':
        return [
          ...retry, ...common,
          (5, () => scan('B-05-01')),
          (1, () => scan('a-01-02')),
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
          (1, () => scan('8580000000555')),                          // an unknown item
          (1, () => scan(' ]E0${randomItem()}\r')),                   // symbology prefix, CR
          (1, () => scan(newTag())),                                 // a tag before the item
          (1, () => tap('rcf.other_place')),
          (1, () => typeIn('rcf.supplier', 'Würth')),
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
          (3, () => tap('rcf.add')),
          (2, () => scan(newTag())),                                 // the whole line into a new tag
          (1, () => scan(rnd.nextBool() ? 'TG0000000026' : 'TG0000000034')), // a tag of one of the items
          (1, () => typeIn('rcf.qty', '2.5')),                       // a part of a piece
          (1, () => scan(code)),
          (1, () => key(LogicalKeyboardKey.backspace)),
          (1, () => key(LogicalKeyboardKey.escape)),
          (1, () => overlap([
                ('tap rcf.add', () async {
                  if (has('rcf.add')) await tester.tap(find.byKey(const Key('rcf.add')), warnIfMissed: false);
                }),
                ('key Enter', () => tester.sendKeyEvent(LogicalKeyboardKey.enter)),
              ], [
                ('scan $code', () async => hub.add(Scan(code, ScanSource.device))),
                ('key 3', () => tester.sendKeyEvent(LogicalKeyboardKey.digit3)),
                ('tap rcf.send', () async {
                  if (has('rcf.send')) await tester.tap(find.byKey(const Key('rcf.send')), warnIfMissed: false);
                }),
              ], 'receive_free')),
        ];
      default:
        return [...retry, ...common];
    }
  }

  /// "Yes" on slow Wi-Fi, then while the receipt is on the way: the button again, Enter, a scan. One receipt.
  Future<void> yesThenImpatient() async {
    final latency = server.latency, before = server.commands.length;
    server.latency = const Duration(milliseconds: 2500);
    log.add('tap ask.yes (latency 2500 ms), then:');
    await tester.tap(find.byKey(const Key('ask.yes')).first, warnIfMissed: false);
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 300)); // the question is gone
    await impatient('rcf.send', randomItem(), 'receive_free');
    server.latency = latency;
    if (written('receive_free', before).length > 1) violation = 'yes and impatient presses wrote two receipts';
  }

  /// Where the careless run starts.
  Future<void> startAt(int where) async {
    log.add('start at ${const ['place', 'item', 'qty', 'question', 'retry'][where]}');
    if (where == 0) return;
    await scan('B-05-01');
    if (where == 1) return;
    await scan(randomItem());
    if (where == 2) return;
    await type('${1 + rnd.nextInt(5)}');
    await enter();
    await tap('rcf.send');
    if (where == 3) return;
    server.loseNextAnswer = true;
    await tap('ask.yes');
  }

  Future<void> mistake() async {
    compound = false;
    _states.add(state);
    await oneOf(moves());
  }

  /// The careful receiver: answers no to a question about lines it did not make, retries, removes the lines of the
  /// careless one, then receives [_careful] and says yes.
  Future<bool> finish() async {
    final before = server.commands.length;
    var added = 0;
    var fresh = false; // the wanted item was just scanned: its count is empty
    for (var i = 0; i < 80; i++) {
      if (carefulWritten(before) && !has('work.retry')) return true;
      if (has('ask.yes')) {
        await tap(added == _careful.length && shows('Prijať do skladu 2 riadky?') ? 'ask.yes' : 'ask.no');
      } else if (has('work.retry')) {
        await tap('work.retry');
      } else if (!onScreen) {
        await tap('menu.receive_free');
        added = 0; // Back left the lines behind
      } else if (added == 0 && await anyLine()) {
        await tester.ensureVisible(find.byKey(const Key('rcf.remove.0'), skipOffstage: false));
        await settle();
        await tap('rcf.remove.0');
      } else if (added == 0 && stage != 'place' && place != 'B-05-01') {
        await tap('rcf.other_place'); // the careless one left another place
      } else if (added == _careful.length) {
        await tap('rcf.send');
      } else if (stage == 'place') {
        await scan('B-05-01');
      } else {
        final want = _careful[added];
        final code = want['item_id'] == 40 ? _brakes : _filters;
        if (!fresh || stage != 'qty' || sku != (want['item_id'] == 40 ? 'BRZ-100' : 'FIL-200')) {
          await scan(code);
          fresh = true;
          continue;
        }
        await type('${want['qty']}');
        if (want['tag_code'] != null) await scan('${want['tag_code']}');
        await tap('rcf.add');
        fresh = false;
        added++;
      }
    }
    return false;
  }

  /// After a move: one receipt at most; a receipt written is told and its lines are gone, or it waits for Retry.
  void checkMove(int before) {
    final got = written('receive_free', before);
    if (got.length > 1) {
      violation = 'one move wrote ${got.length} receipts';
      return;
    }
    if (got.isEmpty || !onScreen || has('work.retry') || compound) return;
    final text = banner ?? '-';
    if (text != 'Prijaté — PR60') violation = 'the server wrote a receipt, the screen says "$text"';
    if (lines > 0 || has('rcf.send')) violation = 'the server wrote a receipt, its lines are still on the screen to be received again';
  }

  /// The last receipt written is what the careful receiver received; its new tags are on the screen.
  void checkWritten() {
    final steps = <String>[];
    for (final c in server.commands) {
      final step = c['step_id'] as String;
      if (c['command'] == 'receive_free' && server.acceptedSteps.contains(step) && !steps.contains(step)) steps.add(step);
    }
    final last = server.commands.lastWhere((c) => c['step_id'] == steps.last);
    expect(last['warehouse_id'], 1, reason: 'the warehouse of the last receipt\n$report');
    expect(last['receipt_lines'], _careful, reason: 'the last receipt\n$report');
    expect(tester.widget<SelectableText>(find.byKey(const Key('rcf.tags'))).data, 'TG0000000500  TG0000000501',
        reason: 'the new tags of the filters are not shown for printing\n$report');
  }
}

void main() {
  final env = SimEnv(_regressionSeeds);
  const steps = 25;
  if (env.zebra) setUpAll(loadRealFonts);
  tearDownAll(() => _states.report(env));

  for (final seed in env.seeds) {
    testWidgets('careless free receiver, seed $seed${env.zebra ? ' (Zebra)' : ''}', (tester) async {
      if (env.zebra) useZebraScreen(tester, fontScale: 1.15);
      final (server, hub) = await _open(tester);
      final run = _Receiver(tester, server, hub, seed);
      _states.runs++;
      await run.startAt(const [0, 1, 2, 3, 3, 3, 4, 4][run.rnd.nextInt(8)]);

      for (var i = 0; i < steps; i++) {
        final refusedBefore = server.refused, before = server.commands.length;
        await run.mistake();
        final e = tester.takeException() ?? run.exception;
        expect(e, isNull, reason: 'exception $e\n${run.report}');
        run.checkMove(before);
        expect(run.violation, isNull, reason: run.report);
        if (server.refused > refusedBefore && run.onScreen && !run.has('ask.yes') && !run.compound) {
          expect(find.byKey(const Key('work.error')), findsOneWidget,
              reason: 'the server refused a step (${server.lastRefusal}) without a red message\n${run.report}');
        }
      }
      run
        ..calmNetwork()
        ..log.add('--- careful receiver');
      for (var i = 0; i < 5 && run.has('work.retry'); i++) {
        await run.tap('work.retry');
      }
      expect(await run.finish(), isTrue, reason: 'stuck: "${run.prompt}" (${run.state})\n${run.report}');
      final e = tester.takeException() ?? run.exception;
      expect(e, isNull, reason: 'exception $e\n${run.report}');
      run.checkWritten();
      await tester.pump(const Duration(seconds: 20)); // a slow answer still on the way
    });
  }
}
