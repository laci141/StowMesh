import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/step_queue.dart';
import 'package:stowmesh_scanner/steps.dart';

import 'fake_server.dart';

/// Review v23 (A9, A14): what the device keeps belongs to one database; a drop the server refuses is not forgotten.
void main() {
  const a = '11111111-1111-4111-8111-111111111111', b = '22222222-2222-4222-8222-222222222222';
  const url = 'http://10.0.0.5:8080';

  test('D1 lines collected for one database are not offered on another one at the same address', () async {
    final server = FakeServer()
      ..installation = a
      ..offline = {'max_steps': 2000, 'max_hours': 8};
    final s = newSession(server);
    await s.start();
    await s.connect(url, deviceToken);
    await s.login('jano', '1234');
    await s.saveDraft('receive_free', {'lines': [{'item_id': 501, 'sku': 'X', 'qty': '1'}]});
    server.installation = b;                                  // restored from a backup / another database
    await s.refresh();
    expect(s.stage, Stage.loggedOut);
    await s.login('jano', '1234');
    expect(await s.readDraft('receive_free'), isNull);
  });

  for (final (code, status) in [('concurrent_change', 409), ('forbidden', 403)]) {
    test('Q1 a drop the server refuses with $code is not forgotten', () async {
      final server = FakeServer()..offline = {'max_steps': 2000, 'max_hours': 8};
      final s = newSession(server);
      await s.start();
      await s.connect(url, deviceToken);
      await s.login('jano', '1234');
      final step = WorkStep('pick', {'task_id': 7, 'qty': '1', 'location_id': 101});
      await s.queue.keepAside(step, of: 'pick:3');
      server.failNext = (status, '{"error": "$code", "message": "x"}');
      await s.queue.discard(s.queue.refused.single);
      await s.flushQueue();
      if (s.queue.steps.isNotEmpty) {
        await s.queue.again(s.queue.refused);
        await s.flushQueue();
      }
      expect(server.dropped.keys, [step.id]);
      expect(StepQueue.dropCommand, 'drop_refused_step');
    });
  }
}
