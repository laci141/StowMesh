import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'loans_test.dart' show open, scan, tap;
import 'putaway_test.dart' show openPutaway;
import 'review_helpers.dart' show typeOnKeypad;

void main() {
  testWidgets('A lost refresh after a successful shelf move must not offer a second move', (tester) async {
    final (server, hub) = await openPutaway(tester);
    await scan(tester, hub, 'B-05-01');
    await scan(tester, hub, '8580000000001');
    await scan(tester, hub, 'A-01-02');
    await typeOnKeypad(tester, '1'); // two available, so another one could also succeed
    server.loseNextGet = '/v1/work/putaway';
    await tap(tester, 'put.confirm');
    expect(server.sent('putaway').single['qty'], '1');
    expect(server.loseNextGet, isNull);
    final button = find.byKey(const Key('put.confirm'));
    if (button.evaluate().isNotEmpty && tester.widget<FilledButton>(button).onPressed != null) {
      await tap(tester, 'put.confirm');
    }
    expect(server.sent('putaway').map((b) => b['step_id']).toSet(), hasLength(1),
        reason: 'One physical action must not create another movement during recovery');
  });

  for (final issue in [false, true]) {
    final cmd = issue ? 'issue_stock' : 'receive_free';
    final prefix = issue ? 'iss' : 'rcf';
    final field = issue ? 'issue_lines' : 'receipt_lines';
    testWidgets('$cmd keeps line 101 after a lost response and retry', (tester) async {
      final (server, hub) = await open(tester, [cmd], issue ? 'menu.issue' : 'menu.receive_free');
      await scan(tester, hub, 'B-05-01');
      if (issue) await tap(tester, 'iss.reason.DAMAGED');
      for (var n = 0; n < 101; ++n) {
        await scan(tester, hub, n == 100 ? '8580000000099' : '8580000000001');
        await typeOnKeypad(tester, n == 100 ? '7' : '1');
        await tap(tester, '$prefix.add');
      }
      server.loseNextAnswer = true;
      await tap(tester, 'ask.yes');
      await tap(tester, 'work.retry');
      final requests = server.sent(cmd).toList();
      expect(requests, hasLength(2));
      expect(requests[0]['step_id'], requests[1]['step_id']);
      expect(requests.first[field], hasLength(100));
      expect(find.byKey(Key('$prefix.line.0')), findsOneWidget);
      await tap(tester, '$prefix.send');
      await tap(tester, 'ask.yes');
      final next = server.sent(cmd).last[field] as List;
      expect(next, hasLength(1));
      expect(next.single['item_id'], 41);
      expect(next.single['qty'], '7');
    });
  }

  for (final issue in [false, true]) {
    final cmd = issue ? 'issue_stock' : 'receive_free';
    final prefix = issue ? 'iss' : 'rcf';
    testWidgets('AI review v19 S6: $cmd — a typed count is not dropped by the next scan or by Back', (tester) async {
      final (server, hub) = await open(tester, [cmd], issue ? 'menu.issue' : 'menu.receive_free');
      await scan(tester, hub, 'B-05-01');
      if (issue) await tap(tester, 'iss.reason.DAMAGED');
      await scan(tester, hub, '8580000000001');
      await typeOnKeypad(tester, '7');
      await scan(tester, hub, '8580000000099');                             // another item: asked first
      expect(find.textContaining('BRZ-100: zadané 7'), findsOneWidget);
      await tap(tester, 'ask.yes');                                         // "Pridať 7"
      expect(find.byKey(Key('$prefix.line.0')), findsOneWidget);
      expect(tester.widget<Text>(find.byKey(Key('$prefix.sku'))).data, 'FIL-200');

      await typeOnKeypad(tester, '3');
      await scan(tester, hub, '8580000000001');
      await tap(tester, 'ask.no');                                          // "Zahodiť": dropped on purpose
      expect(tester.widget<Text>(find.byKey(Key('$prefix.sku'))).data, 'BRZ-100');
      expect(find.byKey(Key('$prefix.line.1')), findsNothing);

      await tester.binding.handlePopRoute();                                // the system Back asks for the line
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('ask.no')), findsOneWidget);
      await tap(tester, 'ask.no');
      expect(find.byKey(Key('$prefix.line.0')), findsOneWidget);
      expect(server.sent(cmd), isEmpty);
    });
  }

  testWidgets('AI review v19 S6: leaving after a lost answer keeps the step; home sends it again with its id',
      (tester) async {
    final (server, hub) = await openPutaway(tester);
    await scan(tester, hub, 'B-05-01');
    await scan(tester, hub, '8580000000001');
    await scan(tester, hub, 'A-01-02');
    await typeOnKeypad(tester, '1');
    server.loseNextAnswer = true;
    await tap(tester, 'put.confirm');
    expect(find.byKey(const Key('work.retry')), findsOneWidget);
    await tester.binding.handlePopRoute();                                  // the person gives up and leaves
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('home.notice')), findsOneWidget);
    expect(tester.widget<Text>(find.byKey(const Key('home.notice'))).data,
        'Posledný krok nemal odpoveď, keď si odišiel z obrazovky — skontroluj ho alebo ho pošli znova');
    await tap(tester, 'home.notice_retry');
    final sent = server.sent('putaway').toList();
    expect(sent, hasLength(2));
    expect(sent[1]['step_id'], sent[0]['step_id']);
  });
}
