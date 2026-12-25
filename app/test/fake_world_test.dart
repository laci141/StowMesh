import 'dart:convert';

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

  group('refuses what the real server refuses (review v20 chapter C):', () {
    Future<(int, Map<String, dynamic>)> send(FakeServer s, String command, Map<String, Object?> body, {DateTime? at}) async {
      s.session ??= 'sess';
      final r = await s.handle(http.Request('POST', Uri.parse('http://fake/v1/commands/$command'))
        ..headers['Authorization'] = 'Bearer ${s.session}'
        ..body = jsonEncode({'step_id': 'step-${s.commands.length}-$command', 'client_time': ?at?.toIso8601String(), ...body}));
      return (r.statusCode, jsonDecode(r.body) as Map<String, dynamic>);
    }

    const move = {'stock_id': 201, 'qty': '1', 'to_location_id': 101};

    test('an unknown field, a missing one, a time that is not one', () async {
      final s = FakeServer();
      expect((await send(s, 'putaway', {...move, 'to_location': 5})).$1, 422);
      expect((await send(s, 'putaway', {'stock_id': 201, 'to_location_id': 101})).$1, 422);
      expect((await send(s, 'putaway', {...move, 'client_time': 'noon'})).$1, 422);
      expect(s.badRequests, hasLength(3));
      expect(s.acceptedSteps, isEmpty);
      expect((await send(s, 'putaway', move)).$1, 200);
    });

    test('a command of another role', () async {
      final s = FakeServer()..userCommands = ['pick'];
      expect((await send(s, 'receive', {'inbound_line_id': 61, 'qty': '1', 'location_id': 103})).$1, 403);
      expect((await send(s, 'answer_check', {'question': 'empty', 'location_id': 101, 'item_id': 40, 'ok': true})).$1, 200);
    });

    test('a code of the label shape without the confirmation', () async {
      final s = FakeServer()..tagPatterns = [r'[0-9A-Z]{8}'];
      final (status, body) = await send(s, 'putaway', {...move, 'tag_code': '6C21K8B0'});
      expect((status, body['error']), (409, 'adopt_needed'));
      expect((await send(s, 'putaway', {...move, 'tag_code': '6C21K8B0', 'adopt': true})).$1, 200);
      expect((await send(s, 'putaway', {...move, 'tag_code': '6C21K8B0'})).$1, 200, reason: 'a label from now on');
    });

    test('more parameters than the server reads', () async {
      final s = FakeServer()..session = 'sess';
      Future<int> ask(int n) async => (await s.handle(http.Request('GET',
              Uri.parse('http://fake/v1/scan/batch?${[for (var i = 0; i < n; i++) 'code=C$i'].join('&')}'))
            ..headers['Authorization'] = 'Bearer sess')).statusCode;
      expect((await ask(100), await ask(211)), (200, 422));
    });

    test('late steps after a colleague: a tag stays where he put it, a count is entered again', () async {
      final s = FakeServer()..userCommands = ['tag_move', 'count_scan'];
      final before = DateTime.now().subtract(const Duration(minutes: 5));
      s.colleagueTakes(202, 4, 'NEZARADENE');
      final (_, late) = await send(s, 'tag_move', {'tag_code': 'TG0000000034', 'to_location_id': 101}, at: before);
      expect(late['superseded'], isTrue);
      s.colleagueTakes(201, 1, 'A-01-02');
      const count = {'count_id': 9, 'location_id': 101, 'item_id': 40, 'qty': '3', 'mode': 'set'};
      expect((await send(s, 'count_scan', count, at: before)).$2['needs_recount'], isTrue);
      expect((await send(s, 'count_scan', {...count, 'mode': 'recount'}, at: DateTime.now().add(const Duration(seconds: 1)))).$2['needs_recount'],
          isFalse);
    });
  });
}
