import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;

import 'fake_server.dart';

/// Review v19 P-6: the fake server answers the key GETs in the shape of the real server. The real shapes are written by
/// tests/test_app_contract.py (pytest) into test/contract/server_shapes.json. The fake server may leave a field out,
/// but it must not answer a field the real server does not have, nor another JSON type — otherwise the app tests pass
/// against an answer the app never gets.

/// The same shape as shape() in tests/test_app_contract.py.
Object shape(Object? v) {
  if (v is Map) return {for (final k in (v.keys.map((k) => '$k').toList()..sort())) k: shape(v[k])};
  if (v is List) {
    Object? merged;
    for (final x in v) {
      merged = merged == null ? shape(x) : _merge(merged, shape(x));
    }
    return merged == null ? [] : [merged];
  }
  if (v == null) return 'null';
  if (v is bool) return 'bool';
  if (v is num) return 'number';
  return 'string';
}

Object _merge(Object a, Object b) {
  if (a is Map && b is Map) {
    return {
      for (final k in {...a.keys, ...b.keys})
        '$k': a.containsKey(k) && b.containsKey(k) ? _merge(a[k] as Object, b[k] as Object) : (a[k] ?? b[k]) as Object,
    };
  }
  if (a is List && b is List) return a.isEmpty ? b : (b.isEmpty ? a : [_merge(a.first as Object, b.first as Object)]);
  if (a == 'null') return b;
  return a;
}

/// What the fake answers beyond the real shape: a field the server does not have, or another type.
List<String> beyond(Object fake, Object? real, String at) {
  // the real answer had nothing there in its world (null, an empty list or object): any value is possible
  if (real == null || real == 'null' || (real is List && real.isEmpty) || (real is Map && real.isEmpty)) return [];
  if (fake == 'null') return [];
  if (real is Map && real.containsKey('|')) {
    final ok = (real['|'] as List).any((r) => beyond(fake, r as Object, at).isEmpty);
    return ok ? [] : ['$at: ${jsonEncode(fake)} is none of ${jsonEncode(real['|'])}'];
  }
  if (fake is Map && real is Map) {
    return [
      for (final k in fake.keys)
        if (!real.containsKey(k)) '$at.$k: the server has no such field' else ...beyond(fake[k] as Object, real[k], '$at.$k'),
    ];
  }
  if (fake is List && real is List) return fake.isEmpty ? [] : beyond(fake.first as Object, real.first, '$at[]');
  if (fake is String && real is String && fake == real) return [];
  return ['$at: the fake server answers ${jsonEncode(fake)}, the server ${jsonEncode(real)}'];
}

void main() {
  final contract =
      jsonDecode(File('test/contract/server_shapes.json').readAsStringSync()) as Map<String, dynamic>;

  test('the fake server answers in the shape of the real server', () async {
    final server = FakeServer();
    final session = newSession(server);
    await session.start();
    await session.connect('http://10.0.0.5:8080', deviceToken);
    await session.login('jano', '1234');
    Future<Object> get(String path, Map<String, String> q) async {
      final r = http.Request('GET', Uri.http('10.0.0.5:8080', path, q))
        ..headers['Authorization'] = 'Bearer ${server.session}';
      final res = await server.handle(r);
      expect(res.statusCode, 200, reason: '$path $q: ${res.body}');
      return shape(jsonDecode(res.body));
    }

    // the same questions as in tests/test_app_contract.py, on the data of the fake server
    final asked = <String, (String, Map<String, String>)>{
      'auth_me': ('/v1/auth/me', {}),
      'work_putaway': ('/v1/work/putaway', {}),
      'work_putaway_item': ('/v1/work/putaway', {'item_id': '41'}),
      'items_by_code': ('/v1/items', {'code': 'BRZ-100'}),
      'locations_by_code': ('/v1/locations', {'code': 'A-01-02'}),
      'scan_place': ('/v1/scan', {'code': 'A-01-02', 'context': 'place'}),
      'scan_item': ('/v1/scan', {'code': 'BRZ-100', 'context': 'item'}),
      'sync_steps': ('/v1/sync/steps', {'step_id': '6f1c0c55-2f4e-4d8e-9a57-0b7c1f3a9e01'}), // review run 256
    };
    final posted = <String, (String, Map<String, Object>)>{
      'work_putaway_hold': ('/v1/work/putaway/hold', {'stock_id': 201}),   // taking a row (review v19 V5)
    };
    expect({...asked.keys, ...posted.keys}, contract.keys.toSet(), reason: 'every answer of the contract is asked');
    final wrong = <String>[];
    for (final MapEntry(key: name, value: (path, q)) in asked.entries) {
      expect(contract[name]['path'], path);
      final fake = await get(path, q);
      expect(fake is Map && fake.isNotEmpty, isTrue, reason: name);
      wrong.addAll(beyond(fake, contract[name]['shape'], name));
    }
    for (final MapEntry(key: name, value: (path, body)) in posted.entries) {
      expect(contract[name]['path'], path);
      final r = http.Request('POST', Uri.http('10.0.0.5:8080', path))
        ..headers['Authorization'] = 'Bearer ${server.session}'
        ..body = jsonEncode(body);
      final res = await server.handle(r);
      expect(res.statusCode, 200, reason: '$path: ${res.body}');
      wrong.addAll(beyond(shape(jsonDecode(res.body)), contract[name]['shape'], name));
    }
    expect(wrong, isEmpty, reason: wrong.join('\n'));
  });
}
