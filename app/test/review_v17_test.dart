import 'package:flutter_test/flutter_test.dart';

import 'package:stowmesh_scanner/api.dart';
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/steps.dart';

import 'fake_server.dart';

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
    final server = FakeServer();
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
    final server = FakeServer();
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
    final server = FakeServer();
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

    await again.disconnect(); // another registration of the device: nothing kept
    await Future<void>.delayed(Duration.zero);
    expect(await store.read('unsent_step'), isNull);
  });

  test('V5 a kept step of another person is not sent under this one', () async {
    final server = FakeServer();
    final s = await signedIn(server);
    s.unsent = UnsentStep(receipt(1), -1);
    await s.sessionExpired();
    await s.login('jano', '1234');
    expect(s.notice?.$1, 'unsent_other');
    expect(s.unsent, isNull);
    expect(server.commands, isEmpty);
  });

  // V6 — an unreadable success was taken as a refusal and the pending step was dropped
  test('V6 a malformed success reply leaves the result unknown', () async {
    final server = FakeServer();
    final s = await signedIn(server);
    server.failNext = (200, '{');
    await expectLater(runStep(s, receipt(1)),
        throwsA(isA<ApiException>().having((e) => e.isUnanswered, 'unanswered', true)));
  });

  test('V6 an empty 200 after a real write: unknown, the same id writes it once', () async {
    final server = FakeServer();
    final s = await signedIn(server);
    final step = receipt(1);
    server
      ..proxyNextAnswer = 200
      ..proxyBody = '';
    await expectLater(runStep(s, step), throwsA(isA<ApiException>().having((e) => e.isUnanswered, 'unanswered', true)));
    await runStep(s, step);
    expect(server.acceptedSteps.where((id) => id == step.id), hasLength(1));
  });
}
