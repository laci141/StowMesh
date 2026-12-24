import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/session.dart';

import 'fake_server.dart';
import 'loans_test.dart' show scan, tap;
import 'review_helpers.dart' show key, typeOnKeypad;
import 'review_v17_test.dart' show receipt, signedIn;

/// Review v18 (20. 12. 2026, main e1291f4, follow-up after v17): a kept step survives a colleague on the shared
/// reader (H4), ESC on the restore question keeps the draft (M2), the line that did not fit into 100 starts the next
/// list (M3).
void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  // H4 — a colleague logging in dropped the kept step of the first person
  test('the original worker can reconcile a pending step after another shift', () async {
    final server = FakeServer()..userCommands = ['receive_free', 'putaway', 'tag_move'];
    final s = await signedIn(server);
    final step = receipt(1);
    s.unsent = UnsentStep(step, s.user!.id);
    await s.sessionExpired();
    await s.login('fero', '1234');
    expect(server.commands, isEmpty);
    expect(s.unsent, isNull); // the colleague neither gets nor sends it
    expect(s.notice?.$1, 'unsent_other'); // only told that one waits (review v16 A6)
    await s.logout(why: 'idle');
    await s.login('jano', '1234');
    expect(s.unsent?.step.id == step.id || server.commands.any((c) => c['step_id'] == step.id), isTrue);
    expect(server.commands.where((c) => c['step_id'] == step.id), hasLength(1)); // sent again with its own id
    expect(s.notice?.$1, 'unsent_ok');
  });

  test('H4 the kept step of each person waits for them over a restart; a colleague\'s own step is theirs', () async {
    final server = FakeServer()..userCommands = ['receive_free', 'putaway', 'tag_move'];
    final store = MemoryStore();
    final s = await signedIn(server, store);
    final mine = receipt(1);
    s.unsent = UnsentStep(mine, s.user!.id);
    await s.sessionExpired();
    await s.login('fero', '1234');
    final theirs = receipt(2);
    s.unsent = UnsentStep(theirs, s.user!.id); // fero's own step without an answer
    await Future<void>.delayed(Duration.zero);

    final again = newSession(server, store); // restart with fero still logged in
    await again.start();
    expect(again.unsent?.step.id, theirs.id);
    await again.logout(why: 'idle');
    await again.login('jano', '1234');
    expect(server.commands.where((c) => c['step_id'] == mine.id), hasLength(1));
    expect(server.commands.where((c) => c['step_id'] == theirs.id), isEmpty);
    await again.logout(why: 'idle');
    await again.login('fero', '1234');
    expect(server.commands.where((c) => c['step_id'] == theirs.id), hasLength(1));
  });

  test('H4 a step kept by v17 (one record for the device) still reaches its person', () async {
    final server = FakeServer()..userCommands = ['receive_free', 'putaway', 'tag_move'];
    final store = MemoryStore();
    final s = await signedIn(server, store);
    final step = receipt(1);
    await store.write('unsent_step',
        '{"server": "${s.api!.baseUrl}", "user_id": ${s.user!.id}, "step": ${_json(step)}}');
    await s.sessionExpired();
    await s.login('jano', '1234');
    expect(server.commands.where((c) => c['step_id'] == step.id), hasLength(1));
    expect(await store.read('unsent_step'), isNull);
  });

  Future<(FakeServer, Session, ScanHub)> app(WidgetTester tester, List<String> commands, String tile) async {
    final server = FakeServer()..userCommands = commands;
    final s = newSession(server);
    final hub = ScanHub()..startKeyboard();
    addTearDown(hub.dispose);
    await s.start();
    await s.connect('http://10.0.0.5:8080', deviceToken);
    await s.login('jano', '1234');
    await tester.pumpWidget(StowmeshApp(session: s, scanner: hub));
    await tester.pumpAndSettle();
    await tap(tester, tile);
    return (server, s, hub);
  }

  Future<void> again(WidgetTester tester, Session s, String tile) async {
    await s.logout(why: 'idle');
    await tester.pumpAndSettle();
    await s.login('jano', '1234');
    await tester.pumpAndSettle();
    await tap(tester, tile);
  }

  // M2 — the restore question took ESC for "Drop"
  testWidgets('ESC on the restore prompt preserves the draft', (tester) async {
    final (_, session, hub) = await app(tester, ['receive_free'], 'menu.receive_free');
    await scan(tester, hub, 'B-05-01');
    await scan(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '5');
    await tap(tester, 'rcf.add');
    expect(await session.readDraft('receive_free'), isNotNull);
    await again(tester, session, 'menu.receive_free');
    expect(find.byKey(const Key('ask.yes')), findsOneWidget);
    await key(tester, LogicalKeyboardKey.escape);
    expect(await session.readDraft('receive_free'), isNotNull);
    expect(find.byKey(const Key('menu.receive_free')), findsOneWidget); // back in the menu, asked again next time

    await tap(tester, 'menu.receive_free');
    expect(find.byKey(const Key('ask.yes')), findsOneWidget);
    await tap(tester, 'ask.no'); // only the explicit answer drops it
    expect(await session.readDraft('receive_free'), isNull);
  });

  // M3 — "the next line waits" but the line in progress was cleared after the 100 were sent
  Future<void> fill100(WidgetTester tester, ScanHub hub, String add, [Future<void> Function()? afterFirst]) async {
    for (var i = 0; i < 100; i++) {
      await scan(tester, hub, '8580000000001');
      await typeOnKeypad(tester, '1');
      await tap(tester, add);
      if (i == 0) await afterFirst?.call();
    }
    await scan(tester, hub, '8580000000099'); // the 101st line: another item, 7 pieces
    await typeOnKeypad(tester, '7');
    await tap(tester, add);
    expect(find.text('Jeden krok vezme najviac 100 riadkov'), findsOneWidget);
    await tap(tester, 'ask.yes');
  }

  testWidgets('M3 receipt: the 101st line is the first line of the next list, sent exactly once', (tester) async {
    final (server, session, hub) = await app(tester, ['receive_free'], 'menu.receive_free');
    await scan(tester, hub, 'B-05-01');
    await fill100(tester, hub, 'rcf.add', () async {
      await tester.enterText(find.byKey(const Key('rcf.supplier')), 'Würth');
      await tester.pumpAndSettle();
    });
    final first = server.sent('receive_free').single['receipt_lines'] as List;
    expect(first, hasLength(100));
    expect(first.where((l) => l['qty'] == '7'), isEmpty);
    expect(find.byKey(const Key('rcf.line.0')), findsOneWidget);
    expect(find.byKey(const Key('rcf.line.1')), findsNothing);
    expect(find.textContaining('je prvý v novom zozname'), findsOneWidget);
    expect((await session.readDraft('receive_free'))?['lines'], hasLength(1)); // kept like any other line

    await scan(tester, hub, '8580000000001'); // the next list goes on at the same place
    await typeOnKeypad(tester, '2');
    await tap(tester, 'rcf.add');
    await tap(tester, 'rcf.send');
    await tap(tester, 'ask.yes');
    final next = server.sent('receive_free').last;
    expect(next['supplier'], 'Würth');
    expect([for (final l in next['receipt_lines'] as List) l['qty']], ['7', '2']);
  });

  testWidgets('M3 issue: the 101st line is the first line of the next list with the same reason', (tester) async {
    final (server, _, hub) = await app(tester, ['issue_stock'], 'menu.issue');
    await scan(tester, hub, 'B-05-01');
    final reason = find.byWidgetPredicate((w) => w is ChoiceChip && '${w.key}'.contains('iss.reason.')).first;
    await tester.tap(reason);
    await tester.pumpAndSettle();
    await fill100(tester, hub, 'iss.add');
    final first = server.sent('issue_stock').single;
    expect(first['issue_lines'] as List, hasLength(100));
    expect(find.byKey(const Key('iss.line.0')), findsOneWidget);
    expect(find.byKey(const Key('iss.line.1')), findsNothing);
    await tap(tester, 'iss.send');
    await tap(tester, 'ask.yes');
    final next = server.sent('issue_stock').last;
    expect(next['reason'], first['reason']);
    expect([for (final l in next['issue_lines'] as List) l['qty']], ['7']);
  });
}

String _json(dynamic step) => jsonEncode(step.toJson());
