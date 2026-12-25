import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:stowmesh_scanner/api.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/steps.dart';
import 'package:stowmesh_scanner/ui_log.dart';
import 'package:stowmesh_scanner/widgets/work_steps.dart';

import 'fake_server.dart';
import 'flow_skips.dart';
import 'loans_test.dart' show scan, tap;
import 'review_helpers.dart' show typeOnKeypad;

/// Review v17 (19. 12. 2026, main 3c8c248): a step whose result is unknown keeps its id until the result is clear.
/// Every test was red on 3c8c248 and stays as a regression test.
WorkStep receipt(int n) => WorkStep('receive_free', {
      'warehouse_id': 1,
      'receipt_lines': List.generate(n, (_) => {'item_id': 40, 'location_id': 102, 'qty': '1'}),
    });

Future<Session> signedIn(FakeServer server, [MemoryStore? store]) async {
  final s = newSession(server, store);
  await s.connect('https://example.invalid', deviceToken);
  await s.login('jano', '1234');
  return s;
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  // V5 — the step kept over a logout lost its id when the resend after the login lost its answer too
  test('V5 another outage on recovery keeps the original step', () async {
    final server = FakeServer()..userCommands = ['receive_free', 'putaway', 'tag_move'];
    final s = await signedIn(server);
    final step = receipt(1);
    s.unsent = UnsentStep(step, s.user!.id);
    await s.sessionExpired();
    server.loseNextRequest = true;
    await s.login('jano', '1234');
    expect(s.notice?.$1, 'unsent_unknown');
    expect(s.unsent?.step.id, step.id);

    await s.retryUnsent(); // "Send again" on the home screen: the same id
    expect(s.notice?.$1, 'unsent_ok');
    expect(s.unsent, isNull);
    expect(server.commands.where((c) => c['step_id'] == step.id), hasLength(1));
  });

  test('V5 written on the server, answer lost on recovery: sent again it is written once', () async {
    final server = FakeServer()..userCommands = ['receive_free', 'putaway', 'tag_move'];
    final s = await signedIn(server);
    final step = receipt(1);
    s.unsent = UnsentStep(step, s.user!.id);
    await s.sessionExpired();
    server.loseNextAnswer = true;
    await s.login('jano', '1234');
    expect(s.unsent?.step.id, step.id);
    await s.retryUnsent();
    expect(s.notice?.$1, 'unsent_ok');
    expect(server.acceptedSteps.where((id) => id == step.id), hasLength(1));
  });

  test('V5 the kept step survives a restart of the app, for this server and person only', () async {
    final server = FakeServer()..userCommands = ['receive_free', 'putaway', 'tag_move'];
    final store = MemoryStore();
    final s = await signedIn(server, store);
    final step = receipt(1);
    s.unsent = UnsentStep(step, s.user!.id);
    await Future<void>.delayed(Duration.zero);

    final again = newSession(server, store); // the process was killed and started again
    await again.start();
    expect(again.stage, Stage.loggedIn);
    expect(again.unsent?.step.id, step.id);
    expect(again.unsent?.step.body, step.body);
    expect(again.notice?.$1, 'unsent_unknown'); // offered, never sent on its own
    expect(server.commands.where((c) => c['step_id'] == step.id), isEmpty);

    await again.disconnect(); // another registration of the device: the step still waits for its person (review v20 A3)
    await Future<void>.delayed(Duration.zero);
    expect(again.unsent, isNull);
    expect(await store.read('unsent|https://example.invalid|5'), isNotNull);
    await again.connect('https://example.invalid', deviceToken);
    await again.login('jano', '1234');
    expect(server.commands.where((c) => c['step_id'] == step.id), hasLength(1));
    expect(await store.read('unsent|https://example.invalid|5'), isNull);
  });

  test('V5 a kept step of another person is not sent under this one', () async {
    final server = FakeServer()..userCommands = ['receive_free', 'putaway', 'tag_move'];
    final s = await signedIn(server);
    s.unsent = UnsentStep(receipt(1), -1);
    await s.sessionExpired();
    await s.login('jano', '1234');
    expect(s.notice?.$1, 'unsent_other'); // review v18 H4: it waits for its own person, this one is only told
    expect(s.unsent, isNull);
    expect(server.commands, isEmpty);
  });

  // V6 — an unreadable success was taken as a refusal and the pending step was dropped
  test('V6 a malformed success reply leaves the result unknown', () async {
    final server = FakeServer()..userCommands = ['receive_free', 'putaway', 'tag_move'];
    final s = await signedIn(server);
    server.failNext = (200, '{');
    await expectLater(runStep(s, receipt(1)),
        throwsA(isA<ApiException>().having((e) => e.isUnanswered, 'unanswered', true)));
  });

  test('V6 an empty 200 after a real write: unknown, the same id writes it once', () async {
    final server = FakeServer()..userCommands = ['receive_free', 'putaway', 'tag_move'];
    final s = await signedIn(server);
    final step = receipt(1);
    server
      ..proxyNextAnswer = 200
      ..proxyBody = '';
    await expectLater(runStep(s, step), throwsA(isA<ApiException>().having((e) => e.isUnanswered, 'unanswered', true)));
    await runStep(s, step);
    expect(server.acceptedSteps.where((id) => id == step.id), hasLength(1));
  });

  // S3 — lines collected before the one step lived only in the screen: a forced logout closed it and they were gone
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

  Future<void> again(WidgetTester tester, Session s, String login, String tile) async {
    await s.logout(why: 'idle'); // the idle limit: the screens close
    await tester.pumpAndSettle();
    await s.login(login, '1234');
    await tester.pumpAndSettle();
    await tap(tester, tile);
  }

  testWidgets('S3 receipt lines, supplier and delivery note come back after the idle logout, never to another person',
      (tester) async {
    final (server, s, hub) = await app(tester, ['receive_free'], 'menu.receive_free');
    await scan(tester, hub, 'B-05-01');
    await scan(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '5');
    await tap(tester, 'rcf.add');
    await scan(tester, hub, '8580000000099');
    await typeOnKeypad(tester, '3');
    await tap(tester, 'rcf.add');
    await tester.enterText(find.byKey(const Key('rcf.supplier')), 'Würth');
    await tester.enterText(find.byKey(const Key('rcf.delivery_note')), 'DL-778');
    await tester.pumpAndSettle();

    await again(tester, s, 'fero', 'menu.receive_free'); // another person on the shared reader: nothing offered
    expect(find.byKey(const Key('ask.yes')), findsNothing);
    expect(find.byKey(const Key('rcf.line.0')), findsNothing);

    await again(tester, s, 'jano', 'menu.receive_free');
    expect(find.text('Vrátiť rozpracované riadky — 2 riadky?'), findsOneWidget);
    await tap(tester, 'ask.yes');
    expect(find.byKey(const Key('rcf.line.1')), findsOneWidget);
    expect(tester.widget<TextField>(find.byKey(const Key('rcf.supplier'))).controller!.text, 'Würth');
    expect(tester.widget<TextField>(find.byKey(const Key('rcf.delivery_note'))).controller!.text, 'DL-778');
    await tap(tester, 'rcf.send');
    await tap(tester, 'ask.yes');
    final sent = server.sent('receive_free').single;
    expect((sent['supplier'], sent['delivery_note'], (sent['receipt_lines'] as List).length), ('Würth', 'DL-778', 2));

    await again(tester, s, 'jano', 'menu.receive_free'); // sent: nothing kept any more
    expect(find.byKey(const Key('ask.yes')), findsNothing);
  });

  testWidgets('S3 issue lines with reason and recipient come back; dropped ones do not', (tester) async {
    final (server, s, hub) = await app(tester, ['issue_stock'], 'menu.issue');
    await scan(tester, hub, 'B-05-01');
    await scan(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '2');
    await tap(tester, 'iss.add');
    final reason = find.byWidgetPredicate((w) => w is ChoiceChip && '${w.key}'.contains('iss.reason.')).first;
    await tester.tap(reason);
    await tester.pumpAndSettle();
    await tester.enterText(find.byKey(const Key('iss.recipient')), 'Dielňa 2');
    await tester.pumpAndSettle();

    await again(tester, s, 'jano', 'menu.issue');
    await tap(tester, 'ask.yes');
    expect(find.byKey(const Key('iss.line.0')), findsOneWidget);
    expect(tester.widget<ChoiceChip>(reason).selected, isTrue);
    expect(tester.widget<TextField>(find.byKey(const Key('iss.recipient'))).controller!.text, 'Dielňa 2');

    await again(tester, s, 'jano', 'menu.issue');
    await tap(tester, 'ask.no'); // dropped on purpose
    expect(find.byKey(const Key('iss.line.0')), findsNothing);
    await again(tester, s, 'jano', 'menu.issue');
    expect(find.byKey(const Key('ask.yes')), findsNothing);
    expect(server.sent('issue_stock'), isEmpty);
  });

  // S4 — one step takes at most 100 lines; the reader let the person collect more and the API refused them all
  test('S4 the fake enforces the real API limit on lines', () async {
    final s = await signedIn(FakeServer()..userCommands = ['receive_free']);
    await expectLater(runStep(s, receipt(101)),
        throwsA(isA<ApiException>().having((e) => e.status, 'HTTP 4xx', inInclusiveRange(400, 499))));
    await runStep(s, receipt(100));
  });

  testWidgets('S4 the 101st line is not added: the screen offers to send the 100 first', (tester) async {
    final (server, _, hub) = await app(tester, ['receive_free'], 'menu.receive_free');
    await scan(tester, hub, 'B-05-01');
    for (var i = 0; i < 100; i++) {
      await scan(tester, hub, '8580000000001');
      await typeOnKeypad(tester, '1');
      await tap(tester, 'rcf.add');
    }
    expect(find.text('100 riadkov z 100'), findsOneWidget);
    await scan(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '1');
    await tap(tester, 'rcf.add');
    expect(find.text('Jeden krok vezme najviac 100 riadkov'), findsOneWidget);
    await tap(tester, 'ask.no');
    expect(find.byKey(const Key('rcf.line.100')), findsNothing);
    expect(server.sent('receive_free'), isEmpty); // never split without the person
    await tap(tester, 'rcf.add');
    await tap(tester, 'ask.yes');
    expect((server.sent('receive_free').single['receipt_lines'] as List).length, 100);
  });

  // S5 — the trailing zeros were cut from the whole text: 1.2e-10 became 1.2e-1
  test('S5 decimal formatting keeps the order of the number; more than thousandths is refused', () {
    expect(num.parse(formatQty('1.2e-10')), 1.2e-10);
    expect(formatQty('2.500'), '2.5');
    expect(parseQty('0.00000000012'), isNull);
    expect(parseQty('1.2e-10'), isNull);
    expect(parseQty('1,2345'), isNull);
    expect(parseQty('1,2340'), 1.234);
    expect(parseQty('0'), isNull);
    expect(parseQty('0', zero: true), 0);
    expect(qtyText(0.1 + 0.2), '0.3');
  });

  test('S6 an action not offered fails unless declared; a declared one offered again fails too', () {
    final key = flowSkipKey('issue', 'reason', 'Back', false);
    final declared = {key};
    expect(flowSkipProblem(key, offered: false, declared: declared), isNull);
    expect(flowSkipProblem(key, offered: true, declared: declared), contains('remove the line'));
    final lost = flowSkipKey('issue', 'reason', 'Send', false);
    expect(flowSkipProblem(lost, offered: false, declared: declared), contains('did a required action disappear'));
    expect(flowSkipProblem(flowSkipKey('issue', 'reason', 'Back', true), offered: false, declared: declared), isNotNull,
        reason: 'the Zebra screen is declared on its own');
  });

  test('S6 the declared list exists and is sorted, one combination per line', () {
    final lines = File(flowSkipsFile).readAsLinesSync().where((l) => l.isNotEmpty && !l.startsWith('#')).toList();
    expect(lines, isNotEmpty);
    expect(lines, [...lines]..sort());
    expect(lines.toSet().length, lines.length);
    expect(lines.every((l) => l.split(' | ').length >= 3), isTrue);
  });

  test('B3 before the server says yes nothing of the record is on the device; a yes writes it, a no drops it', () async {
    final dir = await Directory.systemTemp.createTemp('uilog17');
    final file = File('${dir.path}/ui_events.jsonl');
    final store = MemoryStore();
    final log = UiLog();
    await log.open(store, dir: dir);
    for (var i = 0; i < UiLog.maxUnknown + 5; i++) {
      log.add('scan', {'code': 'A-$i'}, 'PickOrderScreen');
    }
    await Future<void>.delayed(const Duration(milliseconds: 200));
    expect(file.existsSync(), isFalse, reason: 'no consent yet: memory only');
    expect(log.queue, hasLength(UiLog.maxUnknown));
    log.setEnabled(true);
    await Future<void>.delayed(const Duration(milliseconds: 200));
    expect(file.readAsLinesSync(), hasLength(UiLog.maxUnknown));
    log.setEnabled(false);
    await Future<void>.delayed(const Duration(milliseconds: 200));
    expect(file.existsSync(), isFalse);

    final unknown = MemoryStore();          // an older app left a file written before any answer
    file.writeAsStringSync('{"r":"ab12cd34","n":0,"t":1,"k":"tap","d":{}}\n');
    final next = UiLog();
    await next.open(unknown, dir: dir);
    expect(next.queue, isEmpty);
    expect(file.existsSync(), isFalse);
    await dir.delete(recursive: true);
  });
}
