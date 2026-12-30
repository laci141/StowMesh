import 'dart:io';
import 'dart:math';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/ui_log.dart';
import 'package:stowmesh_scanner/widgets/scan_bar.dart';
import 'package:stowmesh_scanner/widgets/stow_ui.dart';
import 'package:stowmesh_scanner/widgets/work_steps.dart';

import 'fake_server.dart';
import 'flow_skips.dart';
import 'zebra_screen.dart';

/// What the careless-operator simulators of counting and receiving share (count_monkey_test, receive_monkey_test;
/// picking has its own, operator_monkey_test): the environment, the actions of a person at a reader, the network
/// moves, the weighted choice of the next move and the table of screen states.
///
/// MONKEY_SEEDS runs this many seeds (default 60; the release gate runs 1000), MONKEY_SEED_BASE moves them (the gate
/// takes it from the commit), MONKEY_SCREEN=zebra runs on the Zebra MC3300x screen (320 × 533 dp, font ×1.15, real
/// fonts), MONKEY_STATS=1 prints the share of the moves made in each state of the screen.
class SimEnv {
  SimEnv(List<int> regressionSeeds) {
    final env = Platform.environment;
    count = int.tryParse(env['MONKEY_SEEDS'] ?? '') ?? 60;
    final base = int.tryParse(env['MONKEY_SEED_BASE'] ?? '') ?? 0;
    zebra = env['MONKEY_SCREEN'] == 'zebra';
    stats = env['MONKEY_STATS'] == '1';
    seeds = {for (var i = 1; i <= count; i++) base + i, ...regressionSeeds};
  }

  late final int count;
  late final bool zebra;
  late final bool stats;
  late final Set<int> seeds;
}

/// How many moves the careless operator made in each state of the screen. With 100+ seeds a required state with less
/// than [minShare] of the moves fails the run: a simulator that never gets somewhere tests nothing there.
class StateTable {
  StateTable(this.name, this.required, {this.minShare = 0.05});

  final String name;
  final List<String> required;
  final double minShare;
  final moves = <String, int>{};
  var total = 0;
  var runs = 0;
  final known = <String, List<int>>{}; // known finding -> seeds of the runs that met it

  /// The run [seed] met these known findings.
  void met(int seed, Set<String> findings) {
    for (final f in findings) {
      (known[f] ??= []).add(seed);
    }
  }

  /// One move made in [state] ("qty+retry" counts in "qty" and in "retry").
  void add(String state) {
    total++;
    for (final b in state.split('+')) {
      moves.update(b, (v) => v + 1, ifAbsent: () => 1);
    }
  }

  String share(String b) => '${(100 * (moves[b] ?? 0) / max(total, 1)).toStringAsFixed(1)} %';

  /// The table (MONKEY_STATS=1), and the check of the shares.
  void report(SimEnv env) {
    if (env.stats) {
      final names = [
        ...required,
        for (final k in moves.keys)
          if (!required.contains(k)) k,
      ];
      final w = names.fold(5, (m, n) => max(m, n.length));
      // ignore: avoid_print
      print(
        [
          '$name: $total moves of the careless operator, $runs runs${env.zebra ? ', Zebra' : ', phone'}',
          '${'state'.padRight(w)}  moves    share',
          for (final n in names)
            '${n.padRight(w)}  ${'${moves[n] ?? 0}'.padLeft(5)}  ${share(n).padLeft(7)}${required.contains(n) ? '' : '  (not required)'}',
          for (final MapEntry(:key, :value) in (known.entries.toList()..sort((a, b) => a.key.compareTo(b.key))))
            'known finding $key met in ${value.length} runs (first seed ${value.first})',
        ].join('\n'),
      );
    }
    if (runs < 100) return; // a few runs say little about the shares
    for (final b in required) {
      expect(
        (moves[b] ?? 0) / max(total, 1),
        greaterThanOrEqualTo(minShare),
        reason: '$name: the careless operator spent too few moves in the state "$b": ${share(b)}',
      );
    }
  }
}

/// A button of "Not through" under the edge of its list (a long refusal on the Zebra): the person scrolls to it. A tap
/// without that lands on OK under the list and closes the panel (free receipt seed 986009).
Future<void> scrollToQueueButton(WidgetTester tester, String key) async {
  if (!key.startsWith('queue.') || key == 'queue.badge') return;
  final f = find.byKey(Key(key)).first;
  if (f.hitTestable().evaluate().isNotEmpty) return;
  await tester.ensureVisible(f);
  await tester.pump();
  expect(f.hitTestable(), findsOneWidget, reason: '$key cannot be reached even after scrolling');
}

/// A person at the reader: scans, keys of the keypad, taps, Back; the Wi-Fi around them. Every action is logged,
/// so a failure prints the seed and what happened.
class Operator {
  Operator(this.tester, this.server, this.hub, this.seed) : rnd = Random(seed);

  final WidgetTester tester;
  final FakeServer server;
  final ScanHub hub;
  final int seed;
  final Random rnd;
  final log = <String>[];

  /// Broken rule of a single move (checked after every move), or a warehouse rule the server saw broken
  /// ([FakeServer.worldViolations]: nothing written into a closed document).
  String? get violation => _violation ?? server.worldViolations.firstOrNull;
  set violation(String? v) => _violation = v;
  String? _violation;

  /// The last move was several actions (a refusal may be followed by another message).
  bool compound = false;

  /// Known findings this run met (logged as "known finding Sxx").
  Set<String> get knownMet => {for (final l in log) ...RegExp(r'known finding (S\d+)').allMatches(l).map((m) => m[1]!)};

  String get report => 'seed $seed\n  ${log.join('\n  ')}';

  String get prompt {
    final f = find.byType(ScanBar);
    return f.evaluate().isEmpty ? '' : tester.widget<ScanBar>(f.first).prompt;
  }

  bool has(String key) => find.byKey(Key(key)).evaluate().isNotEmpty;
  bool shows(String text) => find.textContaining(text).evaluate().isNotEmpty;

  bool enabled(String key) {
    final f = find.byKey(Key(key));
    if (f.evaluate().isEmpty) return false;
    final w = tester.widget(f.first);
    return w is ButtonStyleButton ? w.onPressed != null : (w is ListCard ? w.onTap != null : true);
  }

  /// Text of the banner above what to scan (error, warning or success), or null.
  String? get banner {
    final f = find.byKey(const Key('work.message'));
    if (f.evaluate().isEmpty) return null;
    final w = tester.widget<Text>(f.first);
    return w.data ?? w.textSpan?.toPlainText();
  }

  bool get busy {
    final f = find.byType(WorkScaffold);
    return f.evaluate().isNotEmpty && tester.widget<WorkScaffold>(f.last).busy;
  }

  /// A question (or another panel) is on top of the work screen: scans and keys go to it.
  bool get covered {
    final f = find.byType(WorkScaffold);
    return f.evaluate().isNotEmpty && !(ModalRoute.of(tester.element(f.last))?.isCurrent ?? true);
  }

  /// The work screen on top shows the copy of its document kept on the device (the server did not answer, review run
  /// 263): it is the copy with the steps since, not what the server has now — the server is asked again in the
  /// background.
  bool get fromKept {
    final f = find.byType(WorkScaffold);
    if (f.evaluate().isEmpty) return false;
    final s = f.last.evaluate().single.findAncestorStateOfType<State>();
    return s is WorkSteps && s.fromKept != null;
  }

  /// The first fault of the app (an exception, an overflow) and the action after which it came.
  Object? exception;

  Future<void> settle() async {
    await tester.pump(const Duration(milliseconds: 150)); // keypad keys are held 80 ms
    await tester.pumpAndSettle();
    final e = tester.takeException();
    if (e != null) {
      exception ??= e;
      log.add('  !! $e');
    }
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

  /// A number typed on the keypad of the reader, keys 150 ms apart, no tap into the field.
  Future<void> type(String digits) async {
    log.add('type $digits');
    const keys = [
      LogicalKeyboardKey.digit0,
      LogicalKeyboardKey.digit1,
      LogicalKeyboardKey.digit2,
      LogicalKeyboardKey.digit3,
      LogicalKeyboardKey.digit4,
      LogicalKeyboardKey.digit5,
      LogicalKeyboardKey.digit6,
      LogicalKeyboardKey.digit7,
      LogicalKeyboardKey.digit8,
      LogicalKeyboardKey.digit9,
    ];
    for (final ch in digits.split('')) {
      await tester.sendKeyEvent(keys[int.parse(ch)]);
      await tester.pump(const Duration(milliseconds: 150));
    }
    await settle();
  }

  Future<void> tap(String key) async {
    if (!enabled(key)) return;
    log.add('tap $key');
    await scrollToQueueButton(tester, key);
    await tester.tap(find.byKey(Key(key)).first, warnIfMissed: false);
    await settle();
  }

  /// Enter, or Enter held down (15 repeats): it counts once.
  Future<void> enter({bool hold = false}) async {
    log.add(hold ? 'hold Enter' : 'key Enter');
    await tester.sendKeyDownEvent(LogicalKeyboardKey.enter);
    await tester.pump(const Duration(milliseconds: 400));
    for (var i = 0; hold && i < 15; i++) {
      await tester.sendKeyRepeatEvent(LogicalKeyboardKey.enter);
      await tester.pump(const Duration(milliseconds: 50));
    }
    await tester.sendKeyUpEvent(LogicalKeyboardKey.enter);
    await settle();
  }

  /// The system Back key.
  Future<void> back() async {
    log.add('back');
    await tester.binding.handlePopRoute();
    await settle();
  }

  /// A scan while a modal window is open (question, date picker) is not taken, but never without a sign: a buzz
  /// and a word in the window, or the record of the app use (msg busy_input) at the least (as a yes/no question does).
  Future<void> scanWhileModal(String code, String what) async {
    final before = server.commands.length, kept = {...keptSteps};
    uiLog.queue.clear();
    await scan(code);
    final noticed = uiLog.queue.any((e) => e['k'] == 'msg' && (e['d'] as Map)['level'] == 'busy_input');
    if (!noticed) violation = 'a scan while $what was open vanished without a sign';
    // B2: the queue of the device writes the steps it kept when the Wi-Fi is back — not the scan's (gate 3be4da9,
    // counting seed 803572; picking had the same, seeds 482434 482572)
    final own = [for (final c in server.commands.skip(before)) if (!kept.contains(c['step_id'])) c['command']];
    if (own.isNotEmpty) violation = 'a scan while $what was open sent $own';
  }

  /// Moves of the Wi-Fi and of the server: a lost answer (the step is written), a lost reload, a step lost on the
  /// way (never written), a 500 page, a slow answer.
  List<(int, Future<void> Function())> networkMoves(String reloadPath) => [
    (
      1,
      () async {
        log.add('network drop: the next answer is lost');
        server.loseNextAnswer = true;
      },
    ),
    (
      1,
      () async {
        log.add('the next reload ($reloadPath) is lost');
        server.loseNextGet = reloadPath;
      },
    ),
    (
      1,
      () async {
        log.add('the next step is lost on the way');
        server.loseNextRequest = true;
      },
    ),
    (
      1,
      () async {
        log.add('the next answer is a 500 page');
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
  ];

  /// B2 offline: no network, or only the commands get no answer, or they are written and every answer is lost.
  bool get offline => server.down || server.commandsDown || server.answersLost;

  /// B2 offline: the Wi-Fi goes away in one of the three ways of [offline] and comes back; time passes, so the queue
  /// of the device tries again.
  List<(int, Future<void> Function())> wifiOutages() => [
    if (!offline)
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
    else
      (3, () async {
        log.add('the Wi-Fi is back');
        server
          ..down = false
          ..commandsDown = false
          ..answersLost = false;
      }),
    (1, () async {
      log.add('time passes (40 s)');
      await tester.pump(const Duration(seconds: 40));
      await settle();
    }),
  ];

  /// The Wi-Fi is fine again for the careful operator.
  void calmNetwork() => server
    ..loseNextAnswer = false
    ..loseNextGet = null
    ..loseNextRequest = false
    ..failNext = null
    ..latency = Duration.zero
    ..down = false
    ..commandsDown = false
    ..answersLost = false;

  /// Does one of the weighted moves.
  Future<void> oneOf(List<(int, Future<void> Function())> moves) async {
    var r = rnd.nextInt(moves.fold(0, (s, m) => s + m.$1));
    for (final (w, move) in moves) {
      if (r < w) return move();
      r -= w;
    }
  }

  /// Step ids of [command] the server wrote since the command at index [since] (a step sent again is one step), not
  /// the steps the queue of the device [kept] before and writes now that the Wi-Fi is back (B2).
  Set<String> written(String command, int since, [Set<String> kept = const {}]) => {
    for (final c in server.commands.skip(since))
      if (c['command'] == command && server.acceptedSteps.contains(c['step_id']) && !kept.contains(c['step_id']))
        c['step_id'] as String,
  };

  /// B2 offline: the steps that have been in the queue of the device (a run with the queue on says which).
  Set<String> get keptSteps => const {};

  /// The impatient operator (pilot 12.12.2026, slow Wi-Fi): confirms, and while the answer is on the way taps the
  /// button again, presses Enter or scans [code] again. At most one step of [command] may be written, and a wait
  /// over 0.6 s must say "waiting for the server".
  Future<void> impatient(String confirmKey, String code, String command) async {
    compound = true;
    final before = server.commands.length, kept = {...keptSteps};
    final latency = server.latency;
    if (latency == Duration.zero) server.latency = Duration(milliseconds: const [800, 2000, 4000][rnd.nextInt(3)]);
    log.add('impatient (latency ${server.latency.inMilliseconds} ms)');
    Future<void> press(int what) async {
      final confirm = find.byKey(Key(confirmKey));
      switch (what) {
        case 0 when confirm.evaluate().isNotEmpty:
          log.add('  tap $confirmKey');
          await tester.tap(confirm.first, warnIfMissed: false);
        case 1 when confirm.evaluate().isNotEmpty:
          log.add('  double tap $confirmKey');
          await tester.tap(confirm.first, warnIfMissed: false);
          await tester.pump(const Duration(milliseconds: 60));
          if (confirm.evaluate().isNotEmpty) await tester.tap(confirm.first, warnIfMissed: false);
        case 2:
          log.add('  scan $code');
          hub.add(Scan(code, ScanSource.device));
        default:
          log.add('  key Enter');
          await tester.sendKeyEvent(LogicalKeyboardKey.enter);
      }
    }

    await press(rnd.nextInt(4));
    await tester.pump(); // the press arrives
    await tester.pump(); // the screen is busy from here
    // the person only waits; what counts is how long the screen has been busy without a break: a load the screen
    // starts by itself meanwhile is busy for less (picking seed 140756)
    var busyFor = busy ? 0 : -100; // ms, at the 100 ms frames
    for (var i = 0; i < 6; i++) {
      await tester.pump(const Duration(milliseconds: 100));
      busyFor = busy ? busyFor + 100 : -100;
    }
    if (busyFor >= 600 && !has('work.wait')) violation = 'busy for 0.6 s without "waiting for the server"';
    for (var i = 2 + rnd.nextInt(3); i > 0; i--) {
      // a question on top takes the press and says so itself; the screen under it may be loading (seed 938037)
      final wasBusy = busy && !covered, sent = server.calls.length;
      await press(rnd.nextInt(4));
      await tester.pump();
      await tester.pump();
      // the answer may come just before the press: then the press is a new step, not a press while busy; a request
      // is in [FakeServer.calls] as it is sent, a command in [FakeServer.commands] only after the slow Wi-Fi (gate
      // seed 5196 on the Zebra: the second tap of a double tap sent the receipt after the item lookup answered)
      final fresh = server.calls.length > sent;
      if (wasBusy && busy && !fresh && !has('work.wait')) violation = 'pressed while busy, no sign of waiting';
      await tester.pump(Duration(milliseconds: 100 + rnd.nextInt(400)));
    }
    await settle();
    server.latency = latency;
    final steps = written(command, before, kept);
    if (steps.length > 1) violation = 'impatient presses wrote ${steps.length} steps of $command';
  }

  /// The fast operator: does the next thing before the answer to the first one came. The Wi-Fi is fast, slow, or
  /// slower than the app waits (16 s > 15 s: the answer is lost, the step written later). One step of [command] at
  /// most. [ownWork]: the second action is work of its own (another tag of a series), so it may be written too when the
  /// first one was written (or kept in the queue of the device, seed 645056) and the screen was free again before it
  /// (tag store seed 562154).
  Future<void> overlap(
    List<(String, Future<void> Function())> first,
    List<(String, Future<void> Function())> second,
    String command, {
    bool ownWork = false,
  }) async {
    compound = true;
    final before = server.commands.length, kept = {...keptSteps};
    final latency = server.latency;
    server.latency = Duration(milliseconds: const [300, 800, 16000][rnd.nextInt(3)]);
    final (a, doA) = first[rnd.nextInt(first.length)];
    final (b, doB) = second[rnd.nextInt(second.length)];
    final gap = 50 + rnd.nextInt(300);
    log.add('overlap (latency ${server.latency.inMilliseconds} ms): $a, after $gap ms $b');
    await doA();
    await tester.pump();
    await tester.pump(Duration(milliseconds: gap));
    final through = ownWork && !busy && !has('work.retry')
        ? {...written(command, before, kept), ...keptSteps.difference(kept)}
        : const <String>{};
    await doB();
    await settle();
    server.latency = latency;
    final steps = written(command, before, {...kept, ...through});
    if (steps.length > 1) violation = 'overlapping actions wrote ${steps.length} steps of $command';
  }

  /// Actions every flow has (systematic flows, [flowMatrix]): the system Back, ESC of the Zebra, and the Wi-Fi
  /// failing on the next step the careful operator does (each of these is a one-shot fault of the fake server).
  static Map<String, Future<bool> Function(Operator)> commonFlowActions(String reloadPath) => {
    'system Back': (o) async {
      await o.back();
      return true;
    },
    'ESC': (o) async {
      await o.key(LogicalKeyboardKey.escape);
      return true;
    },
    'Enter': (o) async {
      await o.enter();
      return true;
    },
    'next answer lost': (o) async {
      o.log.add('network drop: the next answer is lost');
      o.server.loseNextAnswer = true;
      return true;
    },
    'next step lost on the way': (o) async {
      o.log.add('the next step is lost on the way');
      o.server.loseNextRequest = true;
      return true;
    },
    'next answer a 500 page': (o) async {
      o.log.add('the next answer is a 500 page');
      o.server.failNext = (500, '<html><body>Internal Server Error</body></html>');
      return true;
    },
    'Back, reload lost': (o) async {
      await o.back();
      o.log.add('the next reload ($reloadPath) is lost');
      o.server.loseNextGet = reloadPath;
      return true;
    },
  };

  /// T1 (review v19 H1): the matrix code × screen — every kind of code a reader meets, scanned in every state of a
  /// flow. [flowMatrix] checks that the screen asks GET /v1/scan once and never decides by itself. [place] = the
  /// place of the flow's own work (another place taken would be a different work, not the same one finished).
  static Map<String, Future<bool> Function(Operator)> codeMatrix({String? place}) => {
    for (final MapEntry(:key, :value) in scanMatrixCodes.entries)
      'code $key': (o) async {
        o.server.tagPatterns = const [kodPattern];
        await o.scan(key == 'place' ? place ?? value : value);
        return true;
      },
  };
}

/// The label of the workshop (Dielňa): date + tenths of a second; a valid EAN-8 may have the same shape (H2).
const kodPattern = r'[0-9A-V][1-9A-C](0[1-9]|[12][0-9]|3[01])[0-9A-Q][0-9A-V]{3}';

/// The codes of T1 in the fake world, one table for every screen (the server says what each one is).
const scanMatrixCodes = {
  'own tag': 'TG0000000026',
  'adopted KOD': '1127D1LD',
  'KOD not adopted': '1127D1LF',
  'EAN-13': '8580000000001',
  'EAN-8 of the KOD shape': '21011238',
  'SKU': 'BRZ-100',
  'place': 'A-01-02',
  'unknown code': 'ZZZ-1',
};

/// What a scan of a T1 code asked the server: once /v1/scan at most, no /v1/items or /v1/locations of the screen's
/// own (review v19 H1, M7). Null = right.
String? scanAskProblem(List<String> asked) {
  final own = asked.where((c) => c == 'GET /v1/items' || c == 'GET /v1/locations').toList();
  if (own.isNotEmpty) return 'the screen decided by itself what the code is: $own';
  final scans = asked.where((c) => c == 'GET /v1/scan').length;
  return scans > 1 ? 'one scan asked /v1/scan $scans times' : null;
}

/// Systematic flows (18.12.2026 after test #70: the random simulator found the lost order in 2 runs of 300,
/// the pickers at once): every action meets every state of a flow, each combination once. The flow is brought to
/// the state ([reach]), the action is done (false = not offered there: skipped), the rules of one move are checked
/// ([checkMove], an exception), and then the careful operator must finish the work ([finish]) — nothing started
/// may get lost — and what was written must match the warehouse ([checkWritten]).
void flowMatrix<T extends Operator>({
  required String flow,
  required bool zebra,
  required List<String> states,
  required Map<String, Future<bool> Function(T op)> actions,
  required Future<T> Function(WidgetTester tester) start,
  required Future<bool> Function(T op, String state) reach,
  required Future<bool> Function(T op) finish,
  required void Function(T op) checkWritten,
  void Function(T op, int before)? checkMove,
}) {
  for (final state in states) {
    for (final MapEntry(key: action, value: act) in actions.entries) {
      testWidgets('flow $flow: $action in "$state"${zebra ? ' (Zebra)' : ''}', (tester) async {
        if (zebra) useZebraScreen(tester, fontScale: 1.15);
        final op = await start(tester);
        expect(await reach(op, state), isTrue, reason: 'could not reach "$state"\n${op.report}');
        final before = op.server.commands.length, asked = op.server.calls.length;
        op.log.add('--- $action');
        if (!await act(op)) {
          flowNotOffered(flow, state, action, zebra);
          return;
        }
        flowOffered(flow, state, action, zebra);
        expect(tester.takeException() ?? op.exception, isNull, reason: op.report);
        if (action.startsWith('code ')) {
          expect(scanAskProblem(op.server.calls.sublist(asked)), isNull, reason: op.report);
        }
        checkMove?.call(op, before);
        expect(op.violation, isNull, reason: op.report);
        op.log.add('--- careful operator');
        expect(await finish(op), isTrue, reason: 'stuck: "${op.prompt}"\n${op.report}');
        expect(tester.takeException() ?? op.exception, isNull, reason: op.report);
        checkWritten(op);
        await tester.pump(const Duration(seconds: 20)); // a slow answer still on the way
      });
    }
  }
}

/// A step the server gives no answer to while it answers the others (review v21 A7, v22 C4): the moves of a careless person
/// about it - the server falls silent, half a minute passes and the step goes to "Not through", the server is repaired.
List<(int, Future<void> Function())> silentMoves(FakeServer server, Session session, Random rnd, List<String> log,
        Future<void> Function() wait) =>
    [
      if (server.silentSteps.isNotEmpty && session.queue.waiting > 0)
        (8, () async {
          log.add('time passes (45 s)');
          await wait();
        }),
      if (server.silenceNext == null)
        (6, () async {
          server.silenceNext = rnd.nextInt(3) == 0;
          log.add('the server will not answer the next step${server.silenceNext! ? ', but writes it' : ''}');
        }),
      if (server.silentSteps.isNotEmpty)
        (1, () async {
          log.add('the server is repaired');
          server.silentSteps.clear();
        }),
    ];

/// The server has a step the device still keeps as not through (or tells only now that it was dropped): the screen cannot
/// know of it until it goes again or its document is read.
bool writtenUnknown(FakeServer server, Session session) => session.queue.steps.any((q) =>
    (q.refused != null && server.acceptedSteps.contains(q.step.id)) || server.acceptedSteps.contains(q.step.args['dropped_step']));

/// "Not through" is open: its steps are dropped. A drop the server did not answer is there again and offers only
/// "Send again" (putaway simulator, seed 900099).
Future<void> dropRefused(bool Function(String key) has, Future<void> Function(String key) tap) async {
  for (var k = 0; k < 5; k++) {
    if (has('queue.discard')) {
      await tap('queue.discard');
      await tap('queue.discard.yes');
    } else if (has('queue.again')) {
      await tap('queue.again');
    } else {
      return;
    }
  }
}

/// "Not through" opened by its badge: one of the offered things done with one step (or with all). [careful]: one
/// after another, what got no answer goes again, what the server refused is dropped. false = nothing is there.
Future<bool> useNotThrough(WidgetTester tester, Session session, Random rnd, Map<String, int> used, bool Function(String key) has,
    Future<void> Function(String key) tap, Future<void> Function() settle, {bool careful = false}) async {
  if (!has('queue.badge') || has('ask.yes') || (session.queue.refused.isEmpty && session.queue.stuck == null)) return false;
  await tap('queue.badge');
  final offered = [for (final k in ['queue.set_aside', 'queue.again', 'queue.again_all', 'queue.discard']) if (has(k)) k];
  if (offered.isNotEmpty) {
    final again = has('queue.again_all') ? 'queue.again_all' : 'queue.again';
    final what = !careful
        ? offered[rnd.nextInt(offered.length)]
        : (session.queue.refused.firstOrNull?.isLocal ?? false ? again : 'queue.discard');
    if (!careful) used.update(what, (n) => n + 1, ifAbsent: () => 1);
    if (has(what)) {
      await tester.ensureVisible(find.byKey(Key(what)).first);
      await tap(what);
      if (what == 'queue.discard') await tap('queue.discard.yes');
    }
  }
  await tester.binding.handlePopRoute();
  await settle();
  return true;
}
