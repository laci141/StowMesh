import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/screens/tag_store.dart';

import 'fake_server.dart';
import 'sim_operator.dart';
import 'zebra_screen.dart';

/// Simulated careless storekeeper storing tags on places (tag_store, the Dielna move from NEZARADENE): a random run
/// of mistakes (a tag before any place, unknown codes, a web link, an item barcode, places in lower case, the same tag
/// again, another place in the middle of a series, digits, Enter, ESC on the keypad, Back and opening the screen again,
/// a lost answer, a lost lookup, a step lost on the way, a 500 page, slow Wi-Fi, a scan before the answer came), then
/// a careful storekeeper takes over: retries, scans B-05-01 and all three tags.
///
/// After every move: no exception, a refusal says so in red, one move writes at most one move of a tag that was not
/// asked for, and every tag the screen lists on the current place really lies there on the server (unless a step
/// waits for Retry). At the end all three tags lie on B-05-01 and the screen says 3.
///
/// Environment: see [SimEnv] (MONKEY_SEEDS, MONKEY_SEED_BASE, MONKEY_SCREEN=zebra, MONKEY_STATS=1).

/// Seeds that once found a fault; they run in every gate.
const _regressionSeeds = <int>[];

const _tags = ['1127D1LD', '1127D1LE', 'TG0000000034'];
const _start = {'1127D1LD': 109, '1127D1LE': 109, 'TG0000000034': 103}; // NEZARADENE, RAMPA

final _states = StateTable('tag store simulator', const ['place', 'tags', 'retry']);

Future<(FakeServer, ScanHub)> _open(WidgetTester tester) async {
  final server = FakeServer()..userCommands = ['putaway', 'tag_move'];
  server.stock.add(FakeServer.stockRow(204, 40, '1127D1LD', 'NEZARADENE', '1.000'));
  server.stock.add(FakeServer.stockRow(205, 41, '1127D1LE', 'NEZARADENE', '2.000'));
  final session = newSession(server);
  final hub = ScanHub();
  await session.start();
  await session.connect('http://10.0.0.5:8080', deviceToken);
  await session.login('jano', '1234');
  await tester.pumpWidget(StowmeshApp(session: session, scanner: hub));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(const Key('menu.putaway'))); // one Presun tile, the series inside (21.12.)
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(const Key('put.batch')));
  await tester.pumpAndSettle();
  hub.startKeyboard();
  addTearDown(hub.dispose);
  return (server, hub);
}

String _codeOf(int id) => FakeServer.locations.entries.firstWhere((e) => e.value['location_id'] == id).key;

class _Storekeeper extends Operator {
  _Storekeeper(super.tester, super.server, super.hub, super.seed);

  bool get onScreen => find.byType(TagStoreScreen).evaluate().isNotEmpty;

  String? get place {
    final f = find.byKey(const Key('ts.place'));
    return f.evaluate().isEmpty ? null : tester.widget<Text>(f.first).data;
  }

  String get state {
    if (!onScreen) return 'home';
    return [place == null ? 'place' : 'tags', if (has('work.retry')) 'retry'].join('+');
  }

  /// Where the server has the tag now.
  String serverPlace(String tag) => _codeOf(server.tagParents[tag] ?? _start[tag]!);

  /// Tags the screen lists on the current place.
  List<String> get listed => [
        for (final e in find
            .byWidgetPredicate((w) => w.key is ValueKey<String> && (w.key as ValueKey<String>).value.startsWith('ts.tag.'),
                skipOffstage: false)
            .evaluate())
          (e.widget.key as ValueKey<String>).value.substring('ts.tag.'.length),
      ];

  String anyTag() => _tags[rnd.nextInt(_tags.length)];
  String anyPlace() => const ['A-01-02', 'B-05-01', 'NEZARADENE', 'A-01-03'][rnd.nextInt(4)];

  List<(int, Future<void> Function())> moves() {
    if (!onScreen) return [(1, () => tap(has('put.batch') ? 'put.batch' : 'menu.putaway'))];
    final retry = [
      if (enabled('work.retry')) (5, () => tap('work.retry')),
      if (has('ask.yes')) ...[(3, () => tap('ask.yes')), (3, () => tap('ask.no'))], // a question: either answer
    ];
    final common = <(int, Future<void> Function())>[
      ...networkMoves('/v1/locations'),
      (1, back),
      (1, () => scan('XYZ-${rnd.nextInt(99)}')),                       // unknown
      (1, () => scan('https://example.com/p')),                        // a web link
      (1, () => scan('8580000000001')),                                // an item barcode: the item goes there too
      (1, () => type('${rnd.nextInt(10)}')),
      (1, () => enter()),
      (1, () => key(LogicalKeyboardKey.escape)),
    ];
    if (place == null) {
      return [
        ...retry, ...common,
        (5, () { final p = anyPlace(); return scan(rnd.nextBool() ? p : p.toLowerCase()); }),
        (2, () => scan(anyTag())),                                     // a tag before the place
      ];
    }
    final tag = anyTag();
    return [
      ...retry, ...common,
      (8, () => scan(rnd.nextBool() ? tag : tag.toLowerCase())),
      (2, () => scan(anyPlace())),                                     // another place in the middle
      (2, () => overlap([('scan $tag', () async => hub.add(Scan(tag, ScanSource.device)))],
              [('scan ${anyTag()}', () async => hub.add(Scan(anyTag(), ScanSource.device))),
               ('scan ${anyPlace()}', () async => hub.add(Scan(anyPlace(), ScanSource.device)))], 'tag_move')),
    ];
  }

  Future<void> mistake() async {
    compound = false;
    _states.add(state);
    await oneOf(moves());
  }

  /// One move: the screen lists on its place only tags that lie there on the server.
  void checkMove() {
    final p = place;
    if (p == null || has('work.retry') || busy) return;
    for (final t in listed) {
      if (serverPlace(t) != p) violation = 'the screen lists $t on $p, the server has it on ${serverPlace(t)}';
    }
  }

  /// The careful storekeeper: retries, opens the screen, scans B-05-01 and every tag.
  Future<bool> finish() async {
    var next = 0;
    for (var i = 0; i < 40; i++) {
      if (next == _tags.length && !has('work.retry')) return true;
      if (has('work.retry')) {
        await tap('work.retry');
      } else if (!onScreen) {
        await tap(has('put.batch') ? 'put.batch' : 'menu.putaway');
      } else if (has('ask.no')) {
        await tap('ask.no'); // a question open (the Back question #2 A28): stay
      } else if (place != 'B-05-01') {
        await scan('B-05-01');
      } else {
        await scan(_tags[next++]);
      }
    }
    return false;
  }
}

void main() {
  final env = SimEnv(_regressionSeeds);
  const steps = 25;
  if (env.zebra) setUpAll(loadRealFonts);
  tearDownAll(() => _states.report(env));

  for (final seed in env.seeds) {
    testWidgets('careless tag storekeeper, seed $seed${env.zebra ? ' (Zebra)' : ''}', (tester) async {
      if (env.zebra) useZebraScreen(tester, fontScale: 1.15);
      final (server, hub) = await _open(tester);
      final run = _Storekeeper(tester, server, hub, seed);
      _states.runs++;
      for (var i = 0; i < steps; i++) {
        final refusedBefore = server.refused;
        await run.mistake();
        final e = tester.takeException() ?? run.exception;
        expect(e, isNull, reason: 'exception $e\n${run.report}');
        run.checkMove();
        expect(run.violation, isNull, reason: run.report);
        if (server.refused > refusedBefore && run.onScreen && !run.compound) {
          expect(find.byKey(const Key('work.error')), findsOneWidget,
              reason: 'the server refused a step (${server.lastRefusal}) without a red message\n${run.report}');
        }
      }
      run
        ..calmNetwork()
        ..log.add('--- careful storekeeper');
      expect(await run.finish(), isTrue, reason: 'stuck: "${run.prompt}" (${run.state})\n${run.report}');
      final e = tester.takeException() ?? run.exception;
      expect(e, isNull, reason: 'exception $e\n${run.report}');
      for (final t in _tags) {
        expect(run.serverPlace(t), 'B-05-01', reason: '$t at the end\n${run.report}');
      }
      // all three tags listed; an item barcode scanned on the way moved the item too (bulk move, 21.12.)
      expect(run.listed.toSet(), _tags.toSet(), reason: run.report);
      final items = find
          .byWidgetPredicate((w) => w.key is ValueKey<String> && (w.key as ValueKey<String>).value.startsWith('ts.item.'),
              skipOffstage: false)
          .evaluate()
          .length;
      final head = find.textContaining('Uložené na B-05-01:').evaluate().map((e) => (e.widget as Text).data).toList();
      expect(head, ['Uložené na B-05-01: ${3 + items}'], reason: run.report);
      await tester.pump(const Duration(seconds: 20)); // a slow answer still on the way
    });
  }
}
