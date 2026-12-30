import 'dart:math';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/screens/receive.dart';
import 'package:stowmesh_scanner/screens/returns.dart';
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/strings.dart';
import 'package:stowmesh_scanner/widgets/stow_ui.dart' show CountOf, QtyHero;

import 'review_helpers.dart' show typeOnKeypad;
import 'review_v22_queue_test.dart' show start, queueOn;
import 'review_v23_away_test.dart' show SlowServer;
import 'sim_operator.dart' show SimEnv;
import 'zebra_screen.dart';

/// Review v24: a storekeeper who does not wait. He leaves the document at any moment - also with a step on the way -
/// and opens it again, the network answers slowly, late or not at all, the reading after a step is lost, the reader is
/// switched off. He believes the screen: what it does not count, he enters again; what it counts, he does not.
/// At the end, with the network back and "Not through" settled as the cards say, the system has what lies on the floor.
/// Each seed runs one of the six cases (receiving, returns, putaway; with and without the queue of the device).
/// Environment: see [SimEnv] (MONKEY_SEEDS, MONKEY_SEED_BASE, MONKEY_SCREEN=zebra).
///
/// Always all six cases: 19 = putaway with the queue booked 10 pieces for 8 on 8f1cc84 (review v24 A6, A10); 191808 =
/// receiving with the queue booked 12 for 10 on fed04cd, the answer of the screen left came under the typed quantity.
const _regressionSeeds = {19, 191808};

enum Job { receive, returns, putaway }

class Storekeeper {
  Storekeeper(this.tester, this.server, this.hub, this.session, this.store, this.rnd, this.job);

  final WidgetTester tester;
  final SlowServer server;
  ScanHub hub;
  Session session;
  final MemoryStore store;
  final Random rnd;
  final Job job;
  final log = <String>[];
  int floor = 0; // pieces really taken in hand

  int get max => job == Job.returns ? 2 : 10;
  bool has(String k) => find.byKey(Key(k)).evaluate().isNotEmpty;

  Future<void> wait(int ms) async {
    for (var i = 0; i < ms; i += 100) {
      await tester.pump(const Duration(milliseconds: 100));
    }
  }

  Future<void> tap(String k) async {
    if (!has(k)) return log.add('  (no $k)');
    log.add('tap $k');
    await tester.ensureVisible(find.byKey(Key(k)).first);
    await tester.pump();
    await tester.tap(find.byKey(Key(k)).first, warnIfMissed: false);
    await wait(400);
  }

  Future<void> scan(String code) async {
    log.add('scan $code');
    hub.add(Scan(code, ScanSource.device));
    await wait(500);
  }

  String? get said => find.byKey(const Key('work.message')).evaluate().isEmpty
      ? null
      : tester.widget<Text>(find.byKey(const Key('work.message')).first).data;

  /// What the screen counts as done; null = it does not say.
  int? get shown {
    switch (job) {
      case Job.receive:
        final f = find.descendant(of: find.byKey(const Key('recv.line.61')), matching: find.byType(CountOf));
        return f.evaluate().isEmpty ? null : num.parse(tester.widget<CountOf>(f.first).value).round();
      case Job.returns:
        final id = server.returnLines[5]!.firstWhere((l) => l['item_id'] == 40)['line_id'];
        final f = find.descendant(of: find.byKey(Key('ret.line.$id')), matching: find.byType(CountOf));
        return f.evaluate().isEmpty ? null : num.parse(tester.widget<CountOf>(f.first).value).round();
      case Job.putaway:
        final row = find.byKey(const Key('put.row.201'));
        if (row.evaluate().isEmpty) return has('put.confirm') || has('work.retry') || !_open ? null : (floor == max ? max : null);
        return max - num.parse(tester.widget<QtyHero>(find.descendant(of: row, matching: find.byType(QtyHero)).first).qty).round();
    }
  }

  num get booked => switch (job) {
        Job.receive => num.parse('${server.inboundLines.firstWhere((l) => l['line_id'] == 61)['qty_received']}'),
        Job.returns => num.parse('${server.returnLines[5]!.firstWhere((l) => l['item_id'] == 40)['qty_received']}'),
        Job.putaway => 10 - num.parse('${server.stock.firstWhere((x) => x['stock_id'] == 201)['qty']}'),
      };

  String get tile => 'menu.${job.name}';
  String? get doc => switch (job) { Job.receive => 'recv.order.7', Job.returns => 'ret.order.5', Job.putaway => null };
  bool get _home => has(tile);
  bool get _open => !_home && (doc == null || !has(doc!));

  Future<void> goHome() async {
    for (var i = 0; i < 6 && !_home; i++) {
      if (has('ask.yes')) await tap('ask.yes');
      await tester.binding.handlePopRoute();
      await wait(400);
    }
  }

  /// The small Zebra leaves the home page scrolled down to the tile: its header and notice are seen again after a scroll up.
  Future<void> lookUp() async {
    await wait(600); // the screen left is gone, with a badge of its own
    if (!_home) return;
    tester.state<ScrollableState>(find.ancestor(of: find.byKey(Key(tile)), matching: find.byType(Scrollable)).first).position.jumpTo(0);
    await tester.pump();
  }

  Future<void> open() async {
    if (_home) await tap(tile);
    if (doc != null && has(doc!)) {
      await tap(doc!);
      for (var i = 0; i < 10 && has(doc!); i++) {
        await wait(100); // the list is still seen under the document coming in
      }
    }
    if (has('recv.place_hint')) await scan('RAMPA'); // the screen asks for the ramp
  }

  /// Enters [n] pieces.
  Future<void> enter(int n) async {
    log.add('--- enter $n (floor $floor, shown $shown, booked $booked)');
    switch (job) {
      case Job.receive:
        await scan('8580000000001');
        if (!has('recv.confirm')) return;
        await typeOnKeypad(tester, '$n');
        await tap('recv.confirm');
      case Job.returns:
        await scan('8580000000001');
        if (!has('ret.cond.sellable')) return;
        await typeOnKeypad(tester, '$n');
        for (final k in ['ret.cond.sellable', 'ret.reason.WRONG_PART', 'ret.confirm']) {
          await tap(k);
        }
        await scan('RAMPA');
      case Job.putaway:
        await tap('put.row.201');
        if (find.byKey(const Key('put.sku')).evaluate().isEmpty) return;
        await scan('B-05-01');
        await typeOnKeypad(tester, '$n');
        await tap('put.confirm');
    }
    log.add('    said: $said');
  }

  void calm() {
    server
      ..commandAnswerDelay = Duration.zero
      ..answersLost = false
      ..commandsDown = false
      ..down = false
      ..unreachable.clear();
  }

  void network() {
    calm();
    final x = rnd.nextInt(10);
    switch (x) {
      case 0 || 1 || 2:
        server.commandAnswerDelay = Duration(milliseconds: const [900, 2500, 6000][rnd.nextInt(3)]);
      case 3:
        server.loseNextRequest = true;
      case 4:
        server.answersLost = true;
      case 5:
        server.commandsDown = true;
      case 6:
        server.down = true;
      case 7:
        server.unreachable.addAll(['/v1/inbound-orders/7', '/v1/inbound-orders/5', '/v1/work/putaway']);
    }
    log.add('network $x ${server.commandAnswerDelay.inMilliseconds}');
  }

  Future<void> off() async {
    log.add('switched off');
    final kept = MemoryStore()..values.addAll(store.values);
    await tester.pumpWidget(const SizedBox());
    await wait(7000); // what was on the way comes to the server or not; its answer has nobody to come to
    store.values
      ..clear()
      ..addAll(kept.values);
    calm();
    forgetReceivingPlace();
    forgetReturnPlaces();
    final (h, s) = await start(tester, server, store);
    hub = h;
    session = s;
  }

  Future<void> work() async {
    for (var k = 0; k < 9 && floor < max + 1; k++) {
      await open();
      if (!_open) {
        calm();
        await wait(3000);
        continue;
      }
      final s = shown;
      if (rnd.nextInt(3) != 0) network();
      if (s == null) {
        if (has('work.retry')) await tap('work.retry');
      } else if (s < floor) {
        await enter(floor - s); // it is not there: entered again
      } else if (floor < max) {
        final n = 1 + rnd.nextInt(min(3, max - floor));
        final before = said;
        floor += n;
        await enter(n);
        // "not sent": the pieces are in hand all the same, the next look at the screen decides
        if (said != null && said != before) log.add('    $said');
      } else {
        break;
      }
      switch (rnd.nextInt(6)) {
        case 0 || 1:
          log.add('leaves at once');
          await goHome();
          if (session.onTheWay.isNotEmpty && rnd.nextInt(3) > 0) {
            await open(); // back before the answer; the reading after it is lost, then all is fine again
            final again = rnd.nextBool() && (shown ?? max) < floor;
            if (again) await enter(floor - shown!);
            log.add('reading lost once');
            server.unreachable.addAll(['/v1/inbound-orders/7', '/v1/inbound-orders/5', '/v1/work/putaway', '/v1/work/putaway-carts']);
            for (var i = 0; i < 90 && session.onTheWay.isNotEmpty; i++) {
              await tester.pump(const Duration(milliseconds: 100));
            }
            await wait(300);
            server.unreachable.clear();
            log.add('    shown $shown, said $said');
            final confirm = switch (job) { Job.receive => 'recv.confirm', Job.returns => 'ret.confirm', Job.putaway => 'put.confirm' };
            if (again && has(confirm)) await tap(confirm); // held back, pressed once more
          }
        case 2:
          await wait(1000 * (1 + rnd.nextInt(8)));
        case 3:
          if (has('work.retry')) await tap('work.retry');
        case 4 when k > 0 && rnd.nextInt(3) == 0:
          await off();
        default:
          if (rnd.nextBool()) await goHome();
      }
      if (rnd.nextInt(2) == 0) calm();
      if (rnd.nextInt(3) == 0) await wait(1000 * rnd.nextInt(9));
    }
  }

  /// The network is back: what waits goes, "Not through" is settled, and what the screen does not count is entered.
  Future<void> finish() async {
    calm();
    server.loseNextRequest = false;
    log.add('=== the end: network fine');
    await wait(20000);
    await goHome();
    for (var k = 0; k < 6; k++) {
      await lookUp(); // only with the screen left gone the home page says that its step got no answer
      if (has('home.notice_retry')) await tap('home.notice_retry');
      await wait(2000);
      if (session.queue.refused.isNotEmpty) {
        // a careful one looks at the document first: counted already = the older step is not sent again
        await open();
        await wait(2000);
        final s = shown;
        await goHome();
        await lookUp();
        await tap('queue.badge');
        await wait(1500);
        final card = session.queue.refused.first;
        final says = has('queue.refused.action') ? tester.widget<Text>(find.byKey(const Key('queue.refused.action')).first).data : null;
        log.add('  card: ${card.label} ${card.refused}, shown $s, says: $says');
        // "you entered the same goods again, look at the document": sent again only when so many pieces are missing there;
        // of any other card he does what it says
        final tooMuch = says == T('sk')('offline.act_repeated') && (s == null || s + num.parse('${card.step.args['qty']}') > floor);
        if ((s != null && s >= floor) || tooMuch) {
          await tap('queue.discard');
          await tap('queue.discard.yes');
        } else {
          await tap('queue.again');
        }
        await wait(2000);
        await tester.binding.handlePopRoute();
        await wait(500);
      } else {
        await open();
        await wait(2000);
        if (has('work.retry')) await tap('work.retry');
        final s = shown;
        if (s != null && s < floor) await enter(floor - s);
        await wait(2000);
        await goHome();
        if (s == floor) break;
      }
    }
  }
}

void main() {
  final env = SimEnv(const []);
  if (env.zebra) setUpAll(loadRealFonts);

  void away(int seed, Job job, bool copies) {
    testWidgets('leaves at once: ${job.name}, ${copies ? 'with' : 'without'} the queue of the device, seed $seed'
        '${env.zebra ? ' (Zebra)' : ''}', (tester) async {
      if (env.zebra) useZebraScreen(tester, fontScale: 1.15);
      forgetReceivingPlace();
      forgetReturnPlaces();
      final server = SlowServer()
        ..offline = copies ? queueOn : const {'max_steps': 0, 'max_hours': 8}
        ..askAfterPick = null
        ..userCommands = const ['receive', 'correct_receipt', 'close_receipt', 'receive_return', 'create_return', 'cancel_return', 'putaway', 'tag_move'];
      final store = MemoryStore();
      final (hub, s) = await start(tester, server, store);
      final man = Storekeeper(tester, server, hub, s, store, Random(seed), job);
      await man.work();
      await man.finish();
      expect(man.booked, man.floor, reason: 'on the floor ${man.floor}, booked ${man.booked}\n${man.log.join('\n')}');
      await tester.pumpWidget(const SizedBox());
      await man.wait(1000);
    });
  }

  final cases = [for (final job in Job.values) for (final copies in [true, false]) (job, copies)];
  for (final seed in env.seeds.difference(_regressionSeeds)) {
    final (job, copies) = cases[seed % cases.length];
    away(seed, job, copies);
  }
  for (final seed in _regressionSeeds) {
    for (final (job, copies) in cases) {
      away(seed, job, copies);
    }
  }
}
