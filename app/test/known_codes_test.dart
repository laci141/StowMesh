import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/api.dart';
import 'package:stowmesh_scanner/code_kind.dart';

/// B2 (design 20 chapter 3): the codes of a document are asked ahead in one GET /v1/scan/batch; a scan of a plain one
/// (one kind, nothing to ask) needs no call and no network, anything else is asked when scanned as before.
void main() {
  Map<String, dynamic> row(String code, List<String> matches, {Map<String, Object?> more = const {}}) => {
        'asked': code,
        'code': code,
        'kind': matches.isEmpty ? 'unknown' : matches.first,
        'matches': matches,
        'items': matches.contains('item') ? [{'item_id': 7, 'sku': 'X-100'}] : const [],
        'location': matches.contains('location') || matches.contains('tag') ? {'location_id': 3, 'code': code} : null,
        'suggested': null,
        'corrected_from': null,
        'adopt': false,
        'reason': null,
        'other_warehouse': false,
        'gs1': null,
        ...more,
      };

  final answers = {
    '8580000000024': row('8580000000024', ['item']),
    'A-01': row('A-01', ['location']),
    'TG0000000018': row('TG0000000018', ['tag']),
    'A-03': row('A-03', ['location', 'item']), // an SKU that is also a place: the screen asks (#2 A10)
    'A-O1': row('A-O1', [], more: {'suggested': 'A-01'}), // a typo: only a suggestion (#2 A2)
    '6C21K8A3': row('6C21K8A3', ['new_tag'], more: {'adopt': true}), // a label only after a yes (#2 A3)
    'B-02': row('B-02', ['location'], more: {'other_warehouse': true}),
  };

  late List<String> calls;
  var down = false;
  Future<Map<String, dynamic>> get(String path, Map<String, Object?> q) async {
    calls.add(path);
    if (down) throw ApiException(0, 'network', 'no network');
    if (path == '/v1/scan/batch') {
      return {'rows': [for (final c in q['code'] as List) answers['$c'] ?? row('$c', [])]};
    }
    if (path == '/v1/scan') return answers['${q['code']}'] ?? row('${q['code']}', []);
    throw ApiException(404, 'not_found', path);
  }

  setUp(() {
    calls = [];
    down = false;
  });

  test('a plain code of the document is read without a call, also without the network', () async {
    final known = KnownCodes();
    await known.learn(get, answers.keys, warehouseId: 1);
    expect(calls, ['/v1/scan/batch']);
    expect(known.length, 3);
    down = true;
    for (final (code, kind) in [('8580000000024', 'item'), ('A-01', 'location'), ('TG0000000018', 'tag')]) {
      for (final context in ['any', 'place', 'item']) {
        final s = await scanCode(get, code, context: context, warehouseId: 1, known: known);
        expect((s.kind, s.data['known']), (kind, true), reason: '$code $context');
      }
    }
    expect((await scanCode(get, '8580000000024', warehouseId: 1, known: known)).itemIds, {7});
    expect(calls, ['/v1/scan/batch']);
  });

  test('a code to ask about, of another warehouse or another screen warehouse goes to the server', () async {
    final known = KnownCodes();
    await known.learn(get, answers.keys, warehouseId: 1);
    calls.clear();
    for (final code in ['A-03', 'A-O1', '6C21K8A3', 'B-02', 'ZZZ']) {
      await scanCode(get, code, warehouseId: 1, known: known);
    }
    expect(calls.where((c) => c == '/v1/scan').length, 5);
    calls.clear();
    await scanCode(get, 'A-01', warehouseId: 2, known: known); // the screen scans in another warehouse
    await scanCode(get, 'A-01', warehouseId: 1, known: known, extra: const {'borrower': true});
    expect(calls, ['/v1/scan', '/v1/scan']);
  });

  test('a lost answer leaves the codes to be asked again, a known code is not asked twice', () async {
    final known = KnownCodes();
    down = true;
    await known.learn(get, ['A-01'], warehouseId: 1); // never throws
    expect(known.length, 0);
    down = false;
    await known.learn(get, ['A-01'], warehouseId: 1);
    await known.learn(get, ['A-01', ' A-01 ', '', null], warehouseId: 1);
    expect((calls.length, known.length), (2, 1));
    await known.learn(get, ['A-01'], warehouseId: 2); // another warehouse starts anew
    expect(known.read('A-01', 1), isNull);
    expect(known.read('A-01', 2)?.kind, 'location');
  });
}
