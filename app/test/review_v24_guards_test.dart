import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:stowmesh_scanner/api.dart';
import 'package:stowmesh_scanner/screens/receive.dart';
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/step_queue.dart';
import 'package:stowmesh_scanner/steps.dart';

import 'fake_server.dart';
import 'review_helpers.dart' show typeOnKeypad;
import 'review_v22_queue_test.dart' show start, message, queueOn;
import 'review_v23_away_test.dart' show SlowServer;
import 'review_v24_away_test.dart' show say, press, leave, open, openAgain, got, count;

/// The question about the older step gets its answer late.
class SlowAsk extends SlowServer {
  Completer<void>? asked;

  @override
  Future<http.Response> handle(http.Request r) async {
    if (r.url.path == '/v1/sync/steps') await asked?.future;
    return super.handle(r);
  }
}

/// The first list of loans is read at once and comes late.
class LateList extends SlowServer {
  Completer<void>? list;

  @override
  Future<http.Response> handle(http.Request r) async {
    final res = await super.handle(r), late = r.url.path == '/v1/loans' ? list : null;
    if (late != null) {
      list = null;
      await late.future;
    }
    return res;
  }
}

/// Review v24: fixes since v22 that no test held (found by disabling them one by one).
void main() {
  const receive = ['receive', 'correct_receipt', 'close_receipt'];

  for (final reopened in [false, true]) {
    testWidgets('H1 a line set aside comes to the server late${reopened ? ', the receipt read since' : ''}: '
        '${reopened ? 'the next pieces go at once' : 'the next pieces wait until the person knows'}', (tester) async {
      final (server, hub, s) = await open(tester, receive, 'menu.receive', doc: 'recv.order.7',
          offline: const {'max_steps': 0, 'max_hours': 8});
      Future<void> enter(String n) async {
        await say(tester, hub, '8580000000001');
        await typeOnKeypad(tester, n);
        await press(tester, 'recv.confirm');
      }

      await say(tester, hub, 'rampa');
      server
        ..nextCommandLate = true
        ..lateHeld = true;
      await enter('4');
      await openAgain(tester, 'recv.order.7');
      await enter('4');                                        // the server does not know the first: it waits in "Not through"
      expect(got(server, 61), 4);
      expect(s.queue.refused, hasLength(1));
      await server.lateArrives();
      expect(got(server, 61), 8);
      if (reopened) await openAgain(tester, 'recv.order.7');
      await enter('1');
      expect(got(server, 61), reopened ? 9 : 8, reason: 'said: ${message(tester)}');
      if (!reopened) expect(message(tester), startsWith('Neodoslané'));
    });
  }

  for (final aside in [false, true]) {
    testWidgets('H2 the receipt left while the server is asked about the older line${aside ? ' set aside' : ''}: '
        'the line entered last is not lost', (tester) async {
      forgetReceivingPlace();
      final server = SlowAsk()
        ..offline = aside ? queueOn : const {'max_steps': 0, 'max_hours': 8}
        ..userCommands = receive;
      final (hub, s) = await start(tester, server);
      await press(tester, 'menu.receive');
      await press(tester, 'recv.order.7');
      Future<void> enter(String n) async {
        await say(tester, hub, '8580000000001');
        await typeOnKeypad(tester, n);
        await press(tester, 'recv.confirm');
      }

      await say(tester, hub, 'rampa');
      server.commandsDown = true;
      await enter('4');
      if (aside) await s.queue.setAside(s.queue.steps.single); // in "Not through", the server does not know it
      await leave(tester);
      server.commandsDown = false;
      await press(tester, 'recv.order.7');
      final asked = server.asked = Completer<void>();
      await enter('3');
      expect(server.sent('receive'), isEmpty);
      await leave(tester);                                     // does not wait for the answer about the first
      asked.complete();
      server.asked = null;
      await tester.pump(const Duration(seconds: 1));
      for (var i = 0; i < 3; i++) { // "Retry" on the home screen, one step after the other
        await s.retryUnsent();
        await tester.pump(const Duration(seconds: 1));
      }
      final kept = [for (final q in s.queue.steps) q.step, ?s.unsent?.step, ...server.sent('receive').map((c) => WorkStep('receive', {'qty': c['qty']}))];
      expect(kept.map((x) => '${x.args['qty']}'), contains('3'), reason: 'not through: ${s.queue.refused.map((q) => q.label)}, ${s.notice}');
    });
  }

  group('the queue of the device', () {
    late MemoryStore store;
    late StepQueue q;
    Future<StepQueue> opened() async {
      final q = StepQueue(store)..tellsSettled = true;
      await q.open('srv', 5);
      return q;
    }

    WorkStep pick() => WorkStep('pick', {'task_id': 7, 'qty': '1', 'location_id': 101});
    Future<Map<String, dynamic>> refuse(WorkStep _) async => throw ApiException(409, 'concurrent_change', 'x', const {}, null);

    setUp(() async {
      store = MemoryStore();
      q = await opened();
    });

    test('H3 a step set aside while its answer was on the way goes into the queue once', () async {
      final step = pick();
      await q.keepAside(step, of: 'pick:3');
      expect(await q.add(step, 'pick:3'), true);
      expect(q.length, 1);
    });

    test('H4 a drop the server refused waits as not sent, "Send all again" takes it', () async {
      await q.keepAside(pick(), of: 'pick:3');
      await q.discard(q.refused.single);
      await q.flush(refuse);
      expect(q.refused.single.isLocal, true);
    });

    test('H6 a step refused on its own screen counts as told: its drop does not say told_settled', () async {
      final step = pick();
      await q.keepRefused(step, ApiException(409, 'over_pick', 'x', const {}, null), of: 'pick:3');
      await q.officeSettled({step.id});
      await q.discard(q.refused.single);
      expect(q.steps.single.step.args['told_settled'], isNull);
    });

    test('H9 a step without an answer the office settled is not among those the server does not know', () async {
      final step = pick();
      await q.keepAside(step, of: 'pick:3');
      await q.officeSettled({step.id});
      expect(q.refused.single.isLocal, false);
    });

    test('H5 the instruction shown is kept at once: the reader switched off after it still knows', () async {
      await q.add(pick(), 'pick:3');
      await q.flush(refuse);
      await q.tell(q.refused.single);
      expect((await opened()).refused.single.told, true);
    });
  });

  group('the lines collected on a screen', () {
    const number = '11111111-1111-4111-8111-111111111111', url = 'http://10.0.0.5:8080';
    const older = 'draft|$url|5|receive_free', now = 'draft|inst:$number|5|receive_free';
    Map<String, Object?> line(String sku) => {'lines': [{'item_id': 1, 'sku': sku, 'qty': '1'}]};

    Future<String?> offered(Map<String, String> kept) async {
      final server = SlowServer()..installation = number;
      final store = MemoryStore(), s = newSession(server, store);
      await s.start();
      await s.connect(url, deviceToken);
      store.values.addAll(kept);
      await s.login('jano', '1234');
      if (kept.isEmpty) {
        await s.saveDraft('receive_free', line('A'));
        await s.logout();
        await s.login('jano', '1234');
      }
      final d = await s.readDraft('receive_free');
      return d == null ? null : '${((d['lines'] as List).single as Map)['sku']}';
    }

    test('H7 are offered after a logout', () async => expect(await offered({}), 'A'));
    test('H7 of an older app are offered', () async => expect(await offered({
          older: jsonEncode(line('OLD')),
          'draft_keys': jsonEncode([older]),
        }), 'OLD'));
    test('H7 of an older app do not replace the newer ones', () async => expect(await offered({
          older: jsonEncode(line('OLD')),
          now: jsonEncode(line('NEW')),
          'draft_keys': jsonEncode([older, now]),
        }), 'NEW'));
  });

  testWidgets('H8 the answer comes on the home screen: its notice goes', (tester) async {
    final (server, hub, s) = await open(tester, receive, 'menu.receive', doc: 'recv.order.7',
        offline: const {'max_steps': 0, 'max_hours': 8});
    await say(tester, hub, 'rampa');
    final gate = server.gate = Completer<void>();
    await say(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '4');
    await press(tester, 'recv.confirm');
    await leave(tester);
    await leave(tester);
    expect(find.byKey(const Key('home.notice')), findsOneWidget);
    gate.complete();
    await tester.pump(const Duration(seconds: 1));
    expect(s.unsent, null);
    expect(find.byKey(const Key('home.notice')), findsNothing);
  });

  test('H10 more than a hundred steps in "Not through": the last one is asked about, too', () async {
    final server = SlowServer()..offline = queueOn;
    final s = newSession(server);
    await s.start();
    await s.connect('http://10.0.0.5:8080', deviceToken);
    await s.login('jano', '1234');
    for (var i = 0; i < 120; i++) {
      await s.queue.keepAside(WorkStep('pick', {'task_id': i, 'qty': '1', 'location_id': 101}), of: 'pick:3');
    }
    server.officeSettled.add(s.queue.refused.last.step.id);
    await s.askSettled();
    expect(s.queue.refused.last.refused?['code'], 'step_settled');
  });

  test('H11 a step of a screen left whose item is to be counted again: the copies on the device go', () async {
    final server = SlowServer()..offline = queueOn;
    final s = newSession(server);
    await s.start();
    await s.connect('http://10.0.0.5:8080', deviceToken);
    await s.login('jano', '1234');
    await s.kept.keep('pick:3', {'rows': []});
    expect(await s.kept.read('pick:3'), isNotNull);
    s.queue.wroteAway(WorkStep('pick', {'task_id': 7, 'qty': '1'}), {'needs_recount': true}, of: 'pick:3', inCopy: true);
    expect(await s.kept.read('pick:3'), isNull);
  });

  testWidgets('H12 a piece of a loan returned, the loan opened again, the reading after it lost: returned once', (tester) async {
    final (server, hub, _) = await open(tester, ['lend', 'return_loan'], 'menu.loans');
    Future<void> one() async {
      await tester.enterText(find.byKey(const Key('loan.return_qty')), '1');
      await say(tester, hub, 'A-01-02');
    }

    await press(tester, 'loan.80');
    final gate = server.gate = Completer<void>();
    await one();
    server.gate = null;
    await leave(tester);
    await press(tester, 'loan.80');
    server.unreachable.add('/v1/loans');
    gate.complete();
    await tester.pump(const Duration(seconds: 1));
    server.unreachable.clear();
    await one();                                               // the screen still says two
    await tester.pumpAndSettle();
    expect(server.sent('return_loan'), hasLength(1), reason: 'said: ${message(tester)}');
  });

  testWidgets('H13 lent and left, the same thing lent again before the answer: it is not sent', (tester) async {
    final (server, hub, _) = await open(tester, ['lend', 'return_loan'], 'menu.loans');
    Future<void> lend() async {
      await press(tester, 'loan.lend');
      for (final code in ['OS-42', 'A-01-02', '8580000000001']) {
        await say(tester, hub, code);
      }
      await press(tester, 'loan.confirm');
    }

    final gate = server.gate = Completer<void>();
    await lend();
    server.gate = null;
    await leave(tester);
    await lend();
    expect(message(tester), startsWith('Neodoslané'));
    gate.complete();
    await tester.pump(const Duration(seconds: 1));
    expect(server.sent('lend'), hasLength(1));
  });

  testWidgets('H14 the list of loans read before a return comes after the one read later: the later one stays', (tester) async {
    final server = LateList()
      ..offline = queueOn
      ..userCommands = ['lend', 'return_loan'];
    final (hub, _) = await start(tester, server);
    await press(tester, 'menu.loans');
    await press(tester, 'loan.80');
    final gate = server.gate = Completer<void>(), list = Completer<void>();
    await tester.enterText(find.byKey(const Key('loan.return_qty')), '1');
    await say(tester, hub, 'A-01-02');
    server
      ..gate = null
      ..list = list;
    await leave(tester);
    if (server.list != null) { // the list under the form was not read again: opened anew
      await leave(tester);
      await press(tester, 'menu.loans');
    }
    expect(server.list, isNull);
    gate.complete();
    await tester.pump(const Duration(seconds: 1));
    final now = count(tester, 'loan.80');
    list.complete();
    await tester.pump(const Duration(seconds: 1));
    expect((now, count(tester, 'loan.80')), ('1', '1'));
  });
}
