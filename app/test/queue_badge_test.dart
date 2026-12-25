import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'count_offline_test.dart' show count, openCounting, waitForQueue;
import 'count_test.dart' show scan, tap;
import 'zebra_screen.dart';

String? badge(WidgetTester tester) {
  final f = find.byKey(const Key('queue.badge.text'));
  return f.evaluate().isEmpty ? null : tester.widget<Text>(f).data;
}

/// Design 20, chapters 6 and 7: the badge of the queue in the header and the list "Not through".
void main() {
  testWidgets('the header shows the network and the queue; a refused step is red, the list says what to do with the '
      'goods, and it goes again corrected with its own id', (tester) async {
    final (server, hub, session) = await openCounting(tester);
    expect(find.byKey(const Key('queue.badge')), findsOneWidget);
    expect(badge(tester), isNull); // network, nothing waits: only the green dot
    expect(find.byKey(const Key('queue.state.online')), findsOneWidget);

    await scan(tester, hub, 'A-01-02');
    server.down = true;
    await scan(tester, hub, '8580000000001');
    await count(tester, '5', 'count.confirm');
    expect(badge(tester), '1'); // the header of a work screen: the number, the colour says why
    expect(find.byKey(const Key('queue.state.offline')), findsOneWidget);
    final id = session.queue.steps.single.step.id;

    server.down = false;
    server.refuseNext = ('count_scan', 'bad_qty', 'Počet je mimo rozsahu');
    await waitForQueue(tester);
    expect(session.queue.refused.length, 1);
    expect(find.byKey(const Key('queue.state.refused')), findsOneWidget);

    await tester.tap(find.byKey(const Key('queue.badge')));
    await tester.pumpAndSettle();
    expect(find.text('Neprešlo (1)'), findsOneWidget);
    expect(find.text('5 ks · BRZ-100 · A-01-02'), findsOneWidget);
    expect(find.text('Počet je mimo rozsahu'), findsOneWidget);
    expect(find.text('Miesto spočítaj znova.'), findsOneWidget);

    await tester.tap(find.byKey(const Key('queue.resend')));
    await tester.pumpAndSettle();
    await tester.enterText(find.byKey(const Key('scan.manual.field')), '7');
    await tap(tester, 'scan.manual.ok');
    await tester.pumpAndSettle();
    expect(session.queue.length, 0);
    final sent = server.sent('count_scan').single;
    expect((sent['qty'], sent['step_id']), ('7', id));
    expect(server.entries.firstWhere((e) => e['item_id'] == 40)['qty_counted'], '7');
    expect(badge(tester), isNull);
  });

  testWidgets('a refused step is dropped only after the question', (tester) async {
    final (server, hub, session) = await openCounting(tester);
    await scan(tester, hub, 'A-01-02');
    server.down = true;
    await scan(tester, hub, '8580000000001');
    await count(tester, '5', 'count.confirm');
    server.down = false;
    server.refuseNext = ('count_scan', 'bad_state', 'Kolo je uzavreté');
    await waitForQueue(tester);

    await tester.tap(find.byKey(const Key('queue.badge')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('queue.discard')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Zrušiť'));
    await tester.pumpAndSettle();
    expect(session.queue.refused.length, 1); // "Cancel" keeps it

    await tester.tap(find.byKey(const Key('queue.discard')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('queue.discard.yes')));
    await tester.pumpAndSettle();
    expect(session.queue.length, 0);
    expect(server.sent('count_scan'), isEmpty);
  });

  testWidgets('Zebra, larger font, a long refusal: the buttons under the edge of the list are reached by a finger and '
      'the step is dropped (review run 339)', (tester) async {
    await tester.runAsync(loadRealFonts);
    useZebraScreen(tester, fontScale: 1.15);
    final (server, hub, session) = await openCounting(tester);
    await scan(tester, hub, 'A-01-02');
    server.down = true;
    await scan(tester, hub, '8580000000001');
    await count(tester, '5', 'count.confirm');
    server.down = false;
    server.refuseNext = ('count_scan', 'bad_state', 'Kolo inventúry je medzitým uzavreté a miesto A-01-02 v ňom už '
        'spočítal kolega z druhej zmeny. Počet z tejto čítačky sa preto nezapísal, výsledok kolegu ostáva v platnosti '
        'a rozdiel sa rieši v kancelárii pri uzavretí inventúry.');
    await waitForQueue(tester);

    await tester.tap(find.byKey(const Key('queue.badge')));
    await tester.pumpAndSettle();
    final discard = find.byKey(const Key('queue.discard'));
    final list = find.ancestor(of: discard, matching: find.byType(ListView)).first;
    expect(discard.hitTestable(), findsNothing); // else this test proves nothing
    for (final key in ['queue.discard', 'queue.again', 'queue.resend']) {
      for (var k = 0; k < 5 && find.byKey(Key(key)).hitTestable().evaluate().isEmpty; k++) {
        await tester.drag(list, const Offset(0, -120));
        await tester.pumpAndSettle();
      }
      expect(find.byKey(Key(key)).hitTestable(), findsOneWidget, reason: key);
    }
    for (var k = 0; k < 5 && discard.hitTestable().evaluate().isEmpty; k++) {
      await tester.drag(list, const Offset(0, 60));
      await tester.pumpAndSettle();
    }
    await tester.tap(discard);
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('queue.discard.yes')));
    await tester.pumpAndSettle();
    expect(session.queue.length, 0);
    expect(server.sent('count_scan'), isEmpty);
  });

  testWidgets('a server without the queue shows no badge', (tester) async {
    await openCounting(tester, offline: {'max_steps': 0, 'max_hours': 8});
    expect(find.byKey(const Key('queue.badge')), findsNothing);
  });
}
