import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;

import 'fake_server.dart';

/// #241: the fake server's warehouse rules — nothing is written into a closed document — catch a write that got
/// past the command handlers. The simulators check [FakeServer.worldViolations] after every move.
void main() {
  Future<void> request(FakeServer s) => s.handle(http.Request('GET', Uri.parse('http://fake/v1/version')));

  test('a change of a closed parcel is a violation; reopening and closing again is not', () async {
    final s = FakeServer();
    s.parcels['p5'] = {'parcel_id': 5, 'status': 'closed', 'units': 2, 'content': <Map<String, Object?>>[]};
    await request(s);
    expect(s.worldViolations, isEmpty);

    s.parcels['p5']!['units'] = 3;
    await request(s);
    expect(s.worldViolations.single, contains('changed closed parcel 5'));

    s.worldViolations.clear();
    s.parcels['p5']!['status'] = 'open'; // reopen_parcel
    await request(s);
    s.parcels['p5']!
      ..['units'] = 4
      ..['status'] = 'closed';
    await request(s);
    expect(s.worldViolations, isEmpty);
  });

  test('a cancelled parcel is never opened again', () async {
    final s = FakeServer();
    s.parcels['p6'] = {'parcel_id': 6, 'status': 'cancelled', 'units': 0};
    await request(s);
    s.parcels['p6']!['status'] = 'open';
    await request(s);
    expect(s.worldViolations.single, contains('opened cancelled parcel 6'));
  });

  test('a change of a closed receipt is a violation', () async {
    final s = FakeServer();
    s.closedInbound.add({'order_id': 7, 'erp_doc_no': 'PR-7', 'status': 'closed'});
    await request(s);
    expect(s.worldViolations, isEmpty);

    s.inboundLines.first['qty_received'] = '5.000';
    await request(s);
    expect(s.worldViolations.single, contains('changed closed receipt PR-7'));
  });
}
