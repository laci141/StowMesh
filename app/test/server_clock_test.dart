import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:stowmesh_scanner/api.dart';
import 'package:stowmesh_scanner/steps.dart';

/// B2 offline (design 20, 4.3): a step carries the time of its scan on the server's clock — the device learns how
/// far its own clock is off from the Date header of the answers.
void main() {
  tearDown(() => serverClockOffset = Duration.zero);

  ApiClient clientAnswering(DateTime serverTime) => ApiClient('http://10.0.0.5:8080',
      client: MockClient((_) async => http.Response('{"ok": true}', 200,
          headers: {'content-type': 'application/json', 'date': HttpDate.format(serverTime)})));

  testWidgets('a device clock an hour behind: the step carries the time of the server', (tester) async {
    final serverTime = DateTime.now().toUtc().add(const Duration(hours: 1));
    await clientAnswering(serverTime).get('/v1/auth/me', token: 't');
    final step = WorkStep('count_scan', {});
    expect(step.at.difference(serverTime).inSeconds.abs(), lessThanOrEqualTo(2));
    expect(step.body['client_time'], step.at.toIso8601String());
  });

  testWidgets('a clock within the second of the Date header is not corrected', (tester) async {
    await clientAnswering(DateTime.now().toUtc()).get('/v1/auth/me', token: 't');
    expect(serverClockOffset, Duration.zero);
  });

  testWidgets('an answer without a Date header or with a broken one keeps what was learnt', (tester) async {
    learnServerClock(HttpDate.format(DateTime.now().toUtc().subtract(const Duration(minutes: 5))), DateTime.now());
    final learnt = serverClockOffset;
    expect(learnt.inSeconds, inInclusiveRange(-301, -299)); // -5 min within the second of the header
    learnServerClock(null, DateTime.now());
    learnServerClock('yesterday', DateTime.now());
    expect(serverClockOffset, learnt);
  });
}
