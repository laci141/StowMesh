import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/api.dart' show ApiException;
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/step_queue.dart';
import 'package:stowmesh_scanner/steps.dart';

import 'fake_server.dart';
import 'review_helpers.dart' show typeOnKeypad;
import 'review_v22_queue_test.dart' show message, queueOn;
import 'review_v23_away_test.dart' show settle;
import 'review_v24_away_test.dart' show say, press, open, openAgain;

/// Review v24, areas 2, 4 and 5: what the scanner says of the goods, told_settled, the lines collected before an update.
const url = 'http://10.0.0.5:8080';

/// A device that cannot write some of its records (full).
class FullStore extends MemoryStore {
  bool Function(String key, String? value) full = (_, _) => false;

  @override
  Future<void> write(String key, String? value) async {
    if (value != null && full(key, value)) throw StateError('No space left on device');
    return super.write(key, value);
  }
}

Future<Session> login(FakeServer server, Store store, {String who = 'jano'}) async {
  final s = newSession(server, store);
  await s.start();
  if (s.stage == Stage.disconnected) await s.connect(url, deviceToken);
  if (s.stage != Stage.loggedIn) await s.login(who, '1234');
  return s;
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  WorkStep pick() => WorkStep('pick', {'task_id': 7, 'qty': '1', 'location_id': 101});

  /// The step waited in the queue and the server refused it.
  Future<QueuedStep> refused(FakeServer server, Session s) async {
    await s.queue.add(pick(), 'pick:3', label: '1 ks');
    server.refuseNext = ('pick', 'over_pick', 'Viac, ako treba');
    await s.flushQueue();
    return s.queue.refused.single;
  }

  testWidgets('T1 the instruction shown, the device full, restarted, settled by the office: the drop does not say told_settled', (tester) async {
    final server = FakeServer()..offline = queueOn;
    final store = FullStore();
    var s = await login(server, store);
    await refused(server, s);
    final hub = ScanHub();
    addTearDown(hub.dispose);
    await tester.pumpWidget(StowmeshApp(session: s, scanner: hub));
    await tester.pumpAndSettle();
    store.full = (k, _) => k.startsWith('queue|');
    await press(tester, 'queue.badge');
    expect(find.text('Vráť tovar na miesto, odkiaľ si ho vzal.'), findsOneWidget);
    await tester.pumpWidget(const SizedBox());
    store.full = (_, _) => false;
    s = await login(server, store);
    server.officeSettled.add(s.queue.refused.single.step.id);
    await s.askSettled();
    await s.queue.discard(s.queue.refused.single);
    await s.flushQueue();
    expect(server.dropped.values.single['told_settled'], isNull);
  });

  test('T2 the instruction shown while the steps could not be moved to the number of the installation: it stays told', () async {
    const inst = '11111111-1111-4111-8111-111111111111';
    final server = FakeServer()..offline = queueOn;           // a server before the number
    final store = FullStore();
    var s = await login(server, store);
    final q = await refused(server, s);
    s.unsent = UnsentStep(WorkStep('return_loan', {'loan_id': 80, 'qty': '1', 'location_id': 101}), 5);
    await s.logout();
    server.installation = inst;                                // the server was updated, the device is nearly full
    store.full = (k, _) => k.startsWith('unsent|inst:');
    server.commandsDown = true;
    await s.login('jano', '1234');
    expect(s.queue.refused.single.told, false);
    await s.queue.tell(s.queue.refused.single);                // the list "Not through" is shown
    await s.logout();
    store.full = (_, _) => false;
    await s.login('jano', '1234');
    expect(s.queue.refused.singleWhere((x) => x.step.id == q.step.id).told, true);
  });

  testWidgets('T3 a return lost on the way, entered again: what "Not through" says of the older step does not receive it twice', (tester) async {
    final (server, hub, s) = await open(tester,
        ['receive_return', 'create_return', 'cancel_return', 'close_receipt', 'correct_receipt'], 'menu.returns', doc: 'ret.order.5');
    Future<void> one() async {
      await say(tester, hub, '8580000000001');
      await typeOnKeypad(tester, '1');
      for (final k in ['ret.cond.sellable', 'ret.reason.WRONG_PART', 'ret.confirm']) {
        await press(tester, k);
      }
    }

    await one();
    server.loseNextRequest = true;                             // Wi-Fi: the request never comes to the server
    await say(tester, hub, 'RAMPA');
    await openAgain(tester, 'ret.order.5');
    expect(find.textContaining('1 / 2', skipOffstage: false), findsNothing);
    await one();                                               // the screen says nothing was received
    expect(find.textContaining('1 / 2', skipOffstage: false), findsWidgets);
    await press(tester, 'queue.badge');
    final says = tester.widget<Text>(find.byKey(const Key('queue.refused.action'))).data!;
    expect(says, startsWith('Ten istý tovar si potom zapísal znova.'));
    if (says.contains('pošli krok znova')) await press(tester, 'queue.again');
    await tester.pumpAndSettle();
    expect(num.parse('${server.returnLines[5]!.firstWhere((l) => l['item_id'] == 40)['qty_received']}'), 1,
        reason: 'the card said: $says; ${message(tester)}, ${s.queue.length}');
  });

  test('T4 a drop the server keeps refusing: the person has a way out of "Not through"', () async {
    final server = FakeServer()..offline = queueOn;
    final s = await login(server, MemoryStore());
    final q = await refused(server, s);
    server.failNext = (403, '{"error": "forbidden", "message": "x"}');
    await s.queue.discard(q);
    await s.flushQueue();
    for (var i = 0; i < 5; i++) {
      server.failNext = (403, '{"error": "forbidden", "message": "x"}');
      await s.queue.again(s.queue.refused);
      await s.flushQueue();
    }
    expect(s.queue.refused, hasLength(1));                     // documents the state: it never ends by itself
    expect(server.sent('pick'), isEmpty);
  });

  testWidgets('T4 … after the second refusal the person leaves it to the office and it goes off the device', (tester) async {
    final server = FakeServer()..offline = queueOn;
    final store = MemoryStore();
    final s = await login(server, store);
    final q = await refused(server, s);
    final hub = ScanHub();
    addTearDown(hub.dispose);
    await tester.pumpWidget(StowmeshApp(session: s, scanner: hub));
    await tester.pumpAndSettle();
    server.failNext = (403, '{"error": "forbidden", "message": "x"}');
    await s.queue.discard(q);
    await s.flushQueue();
    await press(tester, 'queue.badge');
    expect(find.byKey(const Key('queue.hand_over')), findsNothing); // the first refusal may pass
    server.failNext = (403, '{"error": "forbidden", "message": "x"}');
    await s.queue.again(s.queue.refused);
    await s.flushQueue();
    await tester.pumpAndSettle();
    await press(tester, 'queue.hand_over');
    await press(tester, 'queue.discard.yes');
    expect(s.queue.length, 0);
    expect(store.values.keys.where((k) => k.startsWith('queue|')), isEmpty);
    expect(server.sent('pick'), isEmpty);
  });

  test('T5 the same goods entered again: known also after a restart; a refused one does not count', () async {
    final server = FakeServer()..offline = queueOn;
    final store = MemoryStore();
    var s = await login(server, store);
    await s.queue.keepAside(pick(), label: '1 ks', of: 'pick:3');
    final id = s.queue.refused.single.step.id;
    s.queue.repeat({id, 'other'}, 'later');
    expect(s.queue.isRepeated(s.queue.refused.single), true);
    await Future<void>.delayed(Duration.zero);
    s = await login(server, store);
    expect(s.queue.isRepeated(s.queue.refused.single), true);
    s.queue.notRepeated('another');
    expect(s.queue.isRepeated(s.queue.refused.single), true);
    s.queue.notRepeated('later');
    expect(s.queue.isRepeated(s.queue.refused.single), false);
  });

  for (final (how, repeated) in [('dropped', false), ('written', true), ('settled', true)]) {
    testWidgets('T6 the goods entered again, that step without an answer dropped too, the server says "$how": the older one is '
        '${repeated ? '' : 'not '}entered again', (tester) async {
      final server = FakeServer()
        ..userCommands = ['putaway', 'tag_move']
        ..offline = queueOn;
      final store = MemoryStore();
      var s = await login(server, store);
      WorkStep move() => WorkStep('putaway', {'stock_id': 201, 'qty': '4', 'to_location_id': 101});
      final older = move(), later = move();
      bool isRepeated() => s.queue.isRepeated(s.queue.refused.singleWhere((q) => q.step.id == older.id));
      if (how == 'written') {
        server.answersLost = true;                             // written, the reader does not know it
        await s.queue.add(later, 'stock:201', label: '4 ks');
        await s.flushQueue();
        await s.queue.setAside(s.queue.steps.singleWhere((q) => q.step.id == later.id));
        server.answersLost = false;
      } else {
        await s.queue.keepAside(later, label: '4 ks');
        if (how == 'settled') server.officeSettled.add(later.id);
      }
      await s.queue.keepAside(older, label: '4 ks'); // last: a step set aside holds the later ones of its stock
      s.queue.repeat({older.id}, later.id);
      await s.queue.discard(s.queue.refused.singleWhere((q) => q.step.id == later.id));
      expect(isRepeated(), true);                              // it may be written: nobody knows yet
      await s.flushQueue();
      expect((s.queue.length, server.sent('putaway').length), (1, how == 'written' ? 1 : 0));
      expect(isRepeated(), repeated);
      s = await login(server, store);                          // the app started again
      expect(isRepeated(), repeated);
      final hub = ScanHub();
      addTearDown(hub.dispose);
      await tester.pumpWidget(StowmeshApp(session: s, scanner: hub));
      await tester.pumpAndSettle();
      await press(tester, 'queue.badge');
      expect(tester.widget<Text>(find.byKey(const Key('queue.refused.action'))).data,
          startsWith(repeated ? 'Ten istý tovar si potom zapísal znova.' : 'Tovar nechaj, kde je'));
    });
  }

  for (final (how, repeated) in [('dropped', false), ('written', true), ('settled', true), ('settled, not dropped', true)]) {
    test('T7 the goods entered again and refused, the older step without an answer "$how": the later one is '
        '${repeated ? '' : 'not '}entered already', () async {
      final server = FakeServer()
        ..userCommands = ['putaway']
        ..offline = queueOn;
      final store = MemoryStore();
      var s = await login(server, store);
      WorkStep move() => WorkStep('putaway', {'stock_id': 201, 'qty': '4', 'to_location_id': 101});
      final older = move(), later = move();
      QueuedStep of(WorkStep x) => s.queue.refused.singleWhere((q) => q.step.id == x.id);
      if (how == 'written') {
        server.answersLost = true;                             // written, the reader does not know it
        await s.queue.add(older, 'stock:201', label: '4 ks');
        await s.flushQueue();
        await s.queue.setAside(s.queue.steps.single);
        server.answersLost = false;
      } else {
        await s.queue.keepAside(older, label: '4 ks');
      }
      s.queue.repeat({older.id}, later.id);
      await s.queue.keepRefused(later, ApiException(409, 'location_blocked', 'x'), label: '4 ks');
      expect((s.queue.isRepeated(of(older)), s.queue.isRepeated(of(later))), (false, false));
      if (how.startsWith('settled')) server.officeSettled.add(older.id);
      if (how == 'settled, not dropped') {
        await s.askSettled();
        expect(of(older).refused?['code'], 'step_settled');
      } else {
        await s.queue.discard(of(older));
        expect(s.queue.isRepeated(of(later)), true);           // it may be written: nobody knows yet
        await s.flushQueue();
        expect(s.queue.length, 1);
      }
      expect(s.queue.isRepeated(of(later)), repeated);
      s = await login(server, store);                          // the app started again
      expect(s.queue.isRepeated(of(later)), repeated);
    });
  }

  const inst = 'inst:11111111-1111-4111-8111-111111111111';
  Map<String, Object?> lines(int n) => {
        'lines': [for (var i = 0; i < n; i++) {'item_id': 500 + i, 'sku': 'X$i', 'qty': '1'}]
      };

  test('U1 the lines of the older app, the device full at the first login: they are offered, not hidden', () async {
    final server = FakeServer()
      ..installation = inst.substring(5)
      ..offline = queueOn;
    final store = FullStore();
    final s = newSession(server, store);
    await s.start();
    await s.connect(url, deviceToken);
    store.values.addAll({'draft|$url|5|receive_free': jsonEncode(lines(12)), 'draft_keys': jsonEncode(['draft|$url|5|receive_free'])});
    store.full = (k, _) => k.startsWith('draft|inst:');
    await s.login('jano', '1234');
    expect((await s.readDraft('receive_free'))?['lines'], hasLength(12), reason: 'kept: ${store.values.keys.where((k) => k.startsWith('draft|'))}');
  });

  test('U2 the lines of the older app hidden by a full device, new ones begun: the older ones are not lost', () async {
    final server = FakeServer()
      ..installation = inst.substring(5)
      ..offline = queueOn;
    final store = FullStore();
    final s = newSession(server, store);
    await s.start();
    await s.connect(url, deviceToken);
    store.values.addAll({'draft|$url|5|receive_free': jsonEncode(lines(12)), 'draft_keys': jsonEncode(['draft|$url|5|receive_free'])});
    store.full = (k, _) => k.startsWith('draft|inst:');
    await s.login('jano', '1234');
    store.full = (_, _) => false;                              // some place again
    await s.saveDraft('receive_free', lines(1));
    await s.logout();
    await s.login('jano', '1234');
    expect(store.values.values.where((v) => v.contains('X11')), isNotEmpty, reason: 'kept: ${store.values.keys}');
  });

  test('U3 lines collected while the server was put back to a version without its number: the newer ones win', () async {
    final server = FakeServer()
      ..installation = inst.substring(5)
      ..offline = queueOn;
    final store = MemoryStore();
    final s = await login(server, store);
    await s.saveDraft('receive_free', lines(1));
    await s.logout();
    server.installation = null;                                // the older server for a day
    await s.login('jano', '1234');
    await s.saveDraft('receive_free', lines(12));
    await s.logout();
    server.installation = inst.substring(5);
    await s.login('jano', '1234');
    expect(store.values.values.where((v) => v.contains('X11')), isNotEmpty, reason: 'kept: ${store.values.keys}');
  });

  for (final how in ['the list of the records not written', 'the app killed before the old record went', 'more lines added, the list not written']) {
    test('U4 the lines of the older app half moved ($how): once sent they are not offered again', () async {
      final server = FakeServer()
        ..installation = inst.substring(5)
        ..offline = queueOn;
      final store = FullStore();
      final s = newSession(server, store);
      await s.start();
      await s.connect(url, deviceToken);
      const old = 'draft|$url|5|receive_free', moved = 'draft|$inst|5|receive_free';
      final killed = how.startsWith('the app killed'), more = how.startsWith('more lines');
      store.values.addAll({
        old: jsonEncode(lines(12)),
        if (killed) moved: jsonEncode(lines(12)),
        'draft_keys': jsonEncode([old, if (killed) moved]),
      });
      if (!killed) store.full = (k, _) => k == 'draft_keys' || (more && k.startsWith('draft|inst:'));
      await s.login('jano', '1234');
      expect((await s.readDraft('receive_free'))?['lines'], hasLength(12));
      if (more) {
        store.full = (k, _) => k == 'draft_keys';
        await s.saveDraft('receive_free', lines(13));
      } else {
        store.full = (_, _) => false;
      }
      await s.saveDraft('receive_free', null);                 // sent
      store.full = (_, _) => false;
      expect(await s.readDraft('receive_free'), isNull, reason: 'kept: ${store.values.keys}');
      await s.logout();
      await s.login('jano', '1234');
      expect(await s.readDraft('receive_free'), isNull, reason: 'kept: ${store.values.keys}');
    });
  }

  testWidgets('G1 a step refused, its answer lost, settled by the office: the same goods are not booked a second time without a word', (tester) async {
    final (server, hub, s) = await open(tester,
        ['receive_return', 'create_return', 'cancel_return', 'close_receipt', 'correct_receipt'], 'menu.returns', doc: 'ret.order.5');
    Future<void> one() async {
      await say(tester, hub, '8580000000001');
      await typeOnKeypad(tester, '1');
      for (final k in ['ret.cond.sellable', 'ret.reason.WRONG_PART', 'ret.confirm']) {
        await press(tester, k);
      }
    }

    await one();
    server
      ..refuseNext = ('receive_return', 'location_blocked', 'Miesto je zablokované')
      ..answersLost = true;                                    // refused, the refusal never comes to the reader
    await say(tester, hub, 'RAMPA');
    server.answersLost = false;
    server.officeSettled.add(s.unsent!.step.id);               // the office booked the piece by hand
    await openAgain(tester, 'ret.order.5');
    await one();
    await settle(tester);
    expect(server.returnLines[5]!.firstWhere((l) => l['item_id'] == 40)['qty_received'], '0.000', reason: 'said: ${message(tester)}');
    expect(message(tester), contains('Kancelária to už vyriešila'));
    expect(s.queue.refused.single.refused?['code'], 'step_settled'); // it waits there and asks nothing more
    await one();                                               // told: now it is another piece
    await settle(tester);
    expect(num.parse('${server.returnLines[5]!.firstWhere((l) => l['item_id'] == 40)['qty_received']}'), 1, reason: message(tester));
  });
}
