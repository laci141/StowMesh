import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/steps.dart';

import 'fake_server.dart';
import 'review_helpers.dart' show typeOnKeypad;
import 'review_v22_queue_test.dart' show start, message, queueOn;
import 'review_v23_away_test.dart' show settle;
import 'review_v24_away_test.dart' show say, press, has;
import 'review_v24_guards_test.dart' show SlowAsk;

/// Review v24 A4/A9, capability review 491: the lines collected for an issue or a receipt without a document stay on the
/// device until their step is there.
void main() {
  /// One line of the item 8580000000001 for each of [counts], not sent.
  Future<void> collect(WidgetTester tester, ScanHub hub, String command, List<String> counts) async {
    final add = command == 'issue_stock' ? 'iss.add' : 'rcf.add';
    await say(tester, hub, 'B-05-01');
    for (final n in counts) {
      await say(tester, hub, '8580000000001');
      await typeOnKeypad(tester, n);
      await press(tester, add);
    }
    if (command != 'issue_stock') return;
    final reason = find.byWidgetPredicate((w) => w.key is ValueKey<String> && (w.key as ValueKey<String>).value.startsWith('iss.reason.'));
    await tester.ensureVisible(reason.first);
    await tester.tap(reason.first);
    await settle(tester);
  }

  Future<void> send(WidgetTester tester, String command) async {
    await press(tester, command == 'issue_stock' ? 'iss.send' : 'rcf.send');
    await tester.pump(const Duration(seconds: 1));
    await press(tester, 'ask.yes');
  }

  /// Where the device keeps the quantities [counts] of one step or draft.
  List<String> keptAt(MemoryStore store, List<String> counts) => [
        for (final e in store.values.entries)
          if (counts.every((n) => RegExp('"qty":"$n"').hasMatch(e.value))) e.key.split('|').first,
      ];

  for (final (command, tile, line) in [
    ('receive_free', 'menu.receive_free', 'rcf.line'),
    ('issue_stock', 'menu.issue', 'iss.line'),
  ]) {
    testWidgets('L1 $command: the reader switched off while the server is asked about the older step: the new lines are offered again',
        (tester) async {
      final server = SlowAsk()
        ..offline = queueOn
        ..userCommands = [command];
      final store = MemoryStore();
      final (hub, s) = await start(tester, server, store);
      await press(tester, tile);
      server.gate = Completer<void>();                         // never opens: the older step does not come to the server
      await collect(tester, hub, command, ['1']);
      await send(tester, command);
      expect(server.held, [command], reason: 'said: ${message(tester)}');
      final off = MemoryStore()..values.addAll(store.values);
      await tester.pumpWidget(const SizedBox());               // the battery
      s.queue.close();
      await tester.pump(const Duration(minutes: 1));
      server.gate = null;

      final (hub2, s2) = await start(tester, server, off);
      final old = s2.unsent!.step.id;
      await press(tester, tile);
      await collect(tester, hub2, command, ['2', '3']);
      expect(keptAt(off, ['2', '3']), ['draft']);
      server.asked = Completer<void>();                        // the question about the older step has no answer yet
      await send(tester, command);
      await settle(tester);
      expect(server.sent(command), isEmpty, reason: 'said: ${message(tester)}');
      expect(keptAt(off, ['2', '3']), isNotEmpty, reason: 'on the device: ${jsonEncode(off.values)}');

      final again = MemoryStore()..values.addAll(off.values);  // the battery once more
      await tester.pumpWidget(const SizedBox());
      s2.queue.close();
      await tester.pump(const Duration(minutes: 1));
      server.asked = null;
      final (_, s3) = await start(tester, server, again);
      expect(s3.unsent?.step.id, old);
      await press(tester, tile);
      await tester.pump(const Duration(seconds: 1));
      expect(has('ask.yes'), true, reason: 'the lines are not offered');
      await press(tester, 'ask.yes');
      expect([for (var i = 0; i < 3; i++) has('$line.$i')], [true, true, false]);
    });

    // with collected lines Back does not leave the screen while the step is on the way, a logout by the server does
    testWidgets('L2 $command: logged out while the server is asked about the older step: the lines wait in their step, not on the screen too',
        (tester) async {
      final server = SlowAsk()
        ..offline = queueOn
        ..userCommands = [command];
      final store = MemoryStore();
      final (hub, s) = await start(tester, server, store);
      await press(tester, tile);
      server.gate = Completer<void>();
      await collect(tester, hub, command, ['1']);
      await send(tester, command);
      final off = MemoryStore()..values.addAll(store.values);
      await tester.pumpWidget(const SizedBox());
      s.queue.close();
      await tester.pump(const Duration(minutes: 1));
      server.gate = null;
      final (hub2, s2) = await start(tester, server, off);
      final old = s2.unsent!.step.id;
      await press(tester, tile);
      await collect(tester, hub2, command, ['2', '3']);
      final asked = server.asked = Completer<void>();
      await send(tester, command);
      await s2.sessionExpired();
      await settle(tester);
      expect(has(command == 'issue_stock' ? 'iss.send' : 'rcf.send'), false);
      asked.complete();
      server.asked = null;
      await settle(tester);
      expect(keptAt(off, ['2', '3']), ['draft']);              // the older step still has the only place of a kept step
      await s2.login('jano', '1234');
      await settle(tester);
      expect(keptAt(off, ['2', '3']), ['unsent']);
      await press(tester, tile);
      await tester.pump(const Duration(seconds: 1));
      expect(has('ask.yes'), false, reason: 'the step has the lines, they are offered a second time');
      await s2.retryUnsent();
      await settle(tester);
      final lines = command == 'issue_stock' ? 'issue_lines' : 'receipt_lines';
      expect([for (final c in server.sent(command)) (c['step_id'] == old, (c[lines] as List).length)], [(true, 1), (false, 2)]);
      expect(off.values.keys.where((k) => k.startsWith('draft|') || k.startsWith('unsent|')), isEmpty);
    });
  }

  Map<String, Object?> line(String qty) =>
      {'location_id': 102, 'place': 'B-05-01', 'item_id': 40, 'sku': 'BRZ-100', 'uom': 'ks', 'qty': qty};

  for (final at in ['unsent', 'queue']) {
    for (final carry in [false, true]) {
      test('L3 switched off between the record of the step ($at) and that of its lines${carry ? ', one line did not fit' : ''}: '
          'the lines sent are not offered again', () async {
        final server = SlowAsk()
          ..offline = queueOn
          ..userCommands = ['receive_free'];
        final store = MemoryStore(), s = newSession(server, store);
        await s.start();
        await s.connect('http://10.0.0.5:8080', deviceToken);
        await s.login('jano', '1234');
        await s.saveDraft('receive_free', {'lines': [line('2')], 'step': 'other', 'sent': 1});
        expect(await s.readDraft('receive_free'), isNotNull);  // its step was never kept
        final step = WorkStep('receive_free', {
          'warehouse_id': 1,
          'receipt_lines': [{'item_id': 40, 'qty': '2', 'location_id': 102}],
        });
        server.commandsDown = true;
        at == 'unsent' ? s.unsent = UnsentStep(step, 5) : await s.queue.add(step, 'free:${step.id}');
        await s.readDraft('receive_free');                     // after the writes on the way
        final off = MemoryStore()..values.addAll(store.values);
        off.values.updateAll((k, v) => k.startsWith('draft|')
            ? jsonEncode({'lines': [line('2'), if (carry) line('7')], 'step': step.id, 'sent': 1})
            : v);
        s.queue.close();
        server.commandsDown = false;
        final s2 = newSession(server, off);
        await s2.start();
        await s2.retryUnsent();
        await s2.flushQueue();
        expect(server.sent('receive_free').map((c) => c['step_id']).toSet(), {step.id});
        final d = await s2.readDraft('receive_free');
        expect(d?['lines'], carry ? [line('7')] : null);
        expect(d?['step'], isNull);
      });
    }
  }

  testWidgets('L4 a full list refused, the reader switched off: the line that did not fit is still there', (tester) async {
    final server = SlowAsk()
      ..offline = queueOn
      ..userCommands = ['issue_stock'];
    final store = MemoryStore();
    final (hub, s) = await start(tester, server, store);
    await press(tester, 'menu.issue');
    await collect(tester, hub, 'issue_stock', ['1']);
    await s.readDraft('issue');
    final key = store.values.keys.singleWhere((k) => k.startsWith('draft|'));
    Map<String, dynamic> kept(MemoryStore st) => jsonDecode(st.values[key]!) as Map<String, dynamic>;
    final off = MemoryStore()..values.addAll(store.values);
    off.values[key] = jsonEncode({...kept(store), 'lines': [for (var i = 0; i < 100; i++) line('1'), line('7')]});
    await tester.pumpWidget(const SizedBox());
    s.queue.close();
    await start(tester, server, off);
    await press(tester, 'menu.issue');
    await tester.pump(const Duration(seconds: 1));
    await press(tester, 'ask.yes');
    server.refuseNext = ('issue_stock', 'location_blocked', 'Miesto je zablokované');
    await send(tester, 'issue_stock');
    expect(server.refuseNext, null, reason: 'said: ${message(tester)}');
    expect(kept(off)['lines'], hasLength(101));
    expect((kept(off)['lines'] as List).last, line('7'));
    await send(tester, 'issue_stock');
    await tester.pumpAndSettle();
    expect(server.sent('issue_stock'), hasLength(1), reason: 'said: ${message(tester)}');
    expect(kept(off)['lines'], [line('7')]);
  });

  for (final (command, tile, draft, prefix) in [
    ('receive_free', 'menu.receive_free', 'receive_free', 'rcf'),
    ('issue_stock', 'menu.issue', 'issue', 'iss'),
  ]) {
    final sentLines = command == 'issue_stock' ? 'issue_lines' : 'receipt_lines';

    /// The screen with a full list brought back from the device; [waiting] = one more line (7) waits behind it.
    Future<(ScanHub, FakeServer, MemoryStore, String)> full(WidgetTester tester, {required bool waiting}) async {
      final server = SlowAsk()
        ..offline = queueOn
        ..userCommands = [command];
      final store = MemoryStore();
      final (hub, s) = await start(tester, server, store);
      await press(tester, tile);
      await collect(tester, hub, command, ['1']);
      await s.readDraft(draft);
      final key = store.values.keys.singleWhere((k) => k.startsWith('draft|'));
      final off = MemoryStore()..values.addAll(store.values);
      off.values[key] = jsonEncode({
        ...jsonDecode(store.values[key]!) as Map<String, dynamic>,
        'lines': [for (var i = 0; i < 100; i++) line('1'), if (waiting) line('7')],
      });
      await tester.pumpWidget(const SizedBox());
      s.queue.close();
      final (hub2, _) = await start(tester, server, off);
      await press(tester, tile);
      await tester.pump(const Duration(seconds: 1));
      await press(tester, 'ask.yes');
      return (hub2, server, off, key);
    }

    List<Object?> quantities(Object? lines) => [for (final l in lines as List) (l as Map)['qty']];

    testWidgets('L5 $command: another line while one already waits behind the full list: both start the next list', (tester) async {
      final (hub, server, off, key) = await full(tester, waiting: true);
      await say(tester, hub, '8580000000001');
      await typeOnKeypad(tester, '9');
      await press(tester, '$prefix.add');
      await press(tester, 'ask.yes');
      await tester.pumpAndSettle();
      expect(server.sent(command), hasLength(1), reason: 'said: ${message(tester)}');
      expect(quantities(server.sent(command).single[sentLines]), List.filled(100, '1'));
      expect(quantities((jsonDecode(off.values[key]!) as Map)['lines']), ['7', '9']);
      expect([for (var i = 0; i < 3; i++) has('$prefix.line.$i')], [true, true, false]);
    });

    testWidgets('L6 $command: a full list refused, one line taken out: the line that did not fit goes once', (tester) async {
      final (hub, server, off, key) = await full(tester, waiting: false);
      await say(tester, hub, '8580000000001');
      await typeOnKeypad(tester, '9');
      server.refuseNext = (command, 'location_blocked', 'Miesto je zablokované');
      await press(tester, '$prefix.add');
      await press(tester, 'ask.yes');
      await tester.pumpAndSettle();
      expect(server.refuseNext, null, reason: 'said: ${message(tester)}');
      final remove = find.byKey(ValueKey('$prefix.remove.0'));
      await tester.ensureVisible(remove);
      await tester.tap(remove);
      await settle(tester);
      if (has('$prefix.add')) await press(tester, '$prefix.add');  // the line is still typed
      await send(tester, command);
      await tester.pumpAndSettle();
      expect(server.sent(command), hasLength(1), reason: 'said: ${message(tester)}');
      final sent = quantities(server.sent(command).single[sentLines]);
      final left = off.values[key] == null ? const [] : quantities((jsonDecode(off.values[key]!) as Map)['lines']);
      expect([...sent, ...left].where((q) => q == '9'), hasLength(1), reason: 'sent $sent, left $left');
      expect([...sent, ...left], hasLength(100));
    });

    testWidgets('L7 $command: refused with the screen open, the reader switched off at any write: the lines are there, once', (tester) async {
      final server = SlowAsk()
        ..offline = queueOn
        ..userCommands = [command];
      final store = CopiedStore();
      final (hub, s) = await start(tester, server, store);
      await press(tester, tile);
      await collect(tester, hub, command, ['2', '3']);
      await s.readDraft(draft);
      expect(keptAt(store, ['2', '3']), ['draft']);
      store.copies.clear();
      server.refuseNext = (command, 'location_blocked', 'Miesto je zablokované');
      await send(tester, command);
      await tester.pumpAndSettle();
      expect(server.refuseNext, null, reason: 'said: ${message(tester)}');
      final copies = [...store.copies];
      expect(copies.any((c) => keptAt(c, ['2', '3']).contains('unsent')), true);
      expect(keptAt(copies.last, ['2', '3']), ['draft']);
      expect([for (final c in copies) keptAt(c, ['2', '3']).isNotEmpty], everyElement(true),
          reason: [for (final c in copies) '${keptAt(c, ['2', '3'])}'].join(' '));
      await tester.pumpWidget(const SizedBox());
      s.queue.close();
      for (final (i, c) in copies.indexed) {
        final s2 = newSession(server, c);
        await s2.start();
        final lines = (await s2.readDraft(draft))?['lines'] as List?;
        expect((s2.unsent == null ? 0 : 2) + (lines?.length ?? 0), 2, reason: 'copy $i of ${copies.length}: ${jsonEncode(c.values)}');
        final inStep = s2.unsent != null;
        await s2.retryUnsent();
        s2.queue.close();
        if (!inStep) continue;
        final s3 = newSession(server, c);                      // the step is written, the app started once more
        await s3.start();
        expect((s3.unsent, await s3.readDraft(draft)), (null, null), reason: 'copy $i of ${copies.length}: ${jsonEncode(c.values)}');
        s3.queue.close();
      }
    });
  }
}

/// The storage of the device as it was after each write.
class CopiedStore extends MemoryStore {
  final copies = <MemoryStore>[];
  @override
  Future<void> write(String key, String? value) async {
    await super.write(key, value);
    copies.add(MemoryStore()..values.addAll(values));
  }
}
