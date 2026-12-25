import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'fake_server.dart';
import 'review_helpers.dart';

/// A document did not load and the person taps "Retry" twice, because the answer is slow: one request goes out, the
/// button is off at once and the screen says it waits (ce20b50, review v20 chapter C: nothing guarded it).

const _retry = Key('work.retry');

Future<void> _retryTwice(WidgetTester tester, FakeServer server, String path) async {
  expect(find.byKey(_retry), findsOneWidget, reason: 'the load failed');
  server.unreachable.clear();
  server.latency = const Duration(seconds: 2);
  server.calls.clear();
  await tester.tap(find.byKey(_retry));
  await tester.pump();
  await tester.pump(const Duration(milliseconds: 100));
  final again = find.byKey(_retry);
  if (again.evaluate().isNotEmpty) {
    expect(tester.widget<ButtonStyleButton>(again).onPressed, isNull, reason: 'the load is on the way');
    await tester.tap(again, warnIfMissed: false);
  }
  await tester.pump(const Duration(milliseconds: 500));
  expect(find.byKey(const Key('work.wait')), findsOneWidget, reason: 'the screen says it waits');
  await tester.pumpAndSettle();
  server.latency = Duration.zero;
  expect(server.calls.where((c) => c == 'GET $path'), hasLength(1));
  expect(find.byKey(_retry), findsNothing, reason: 'loaded');
}

void main() {
  testWidgets('order to pick', (tester) async {
    final (server, _) = await openTile(tester, FakeServer(), 'menu.pick');
    server.unreachable.add('/v1/work/pick');
    await tester.tap(find.text('A-01-02'));
    await tester.pumpAndSettle();
    await _retryTwice(tester, server, '/v1/work/pick');
  });

  testWidgets('receipt', (tester) async {
    final fake = FakeServer();
    fake.userCommands = [...fake.userCommands, 'receive', 'correct_receipt', 'close_receipt'];
    final (server, _) = await openTile(tester, fake, 'menu.receive');
    server.unreachable.add('/v1/inbound-orders/7');
    await tester.tap(find.text('PR-7'));
    await tester.pumpAndSettle();
    await _retryTwice(tester, server, '/v1/inbound-orders/7');
  });

  testWidgets('goods to move', (tester) async {
    final (server, _) = await openTile(tester, FakeServer()..unreachable.add('/v1/work/putaway'), 'menu.putaway');
    await _retryTwice(tester, server, '/v1/work/putaway');
  });
}
