import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';

import 'scan_rule.dart';

/// AI review v19 #2 A12: the fake server answers GET /v1/scan by the same matrix of codes as the real one
/// (tests/scan_matrix.json, checked on the server by tests/test_scan.py).
void main() {
  test('the fake server reads codes like the server: the shared matrix', () async {
    final m = jsonDecode(File('../tests/scan_matrix.json').readAsStringSync()) as Map<String, dynamic>;
    final world = m['world'] as Map<String, dynamic>;
    final full = tagCodeOf(1), empty = tagCodeOf(2);
    final badDigit = '${empty.substring(0, 11)}${(int.parse(empty[11]) + 1) % 10}';
    final names = {'{full}': full, '{empty}': empty, '{bad_digit}': badDigit, '{never_printed}': tagCodeOf(900000000)};
    String name(Object? c) => names['$c'] ?? '$c';

    final rows = <String, Map<String, dynamic>>{};
    var id = 1;
    for (final p in world['places'] as List) {
      rows['$p'] = {'location_id': id++, 'kind': 'storage', 'code': '$p'};
    }
    for (final t in world['tags'] as List) {
      final code = name((t as Map)['code']);
      rows[code] = {'location_id': id++, 'kind': 'tag', 'code': code, 'parent_code': t['place']};
    }
    final items = <String, List<Object?>>{};
    for (final it in world['items'] as List) {
      final row = {'item_id': id++, 'sku': (it as Map)['sku']};
      for (final c in [it['sku'], ...it['barcodes'] as List]) {
        items['$c'] = [row];
      }
    }
    final w = ScanWorld(
      location: (c) async => rows[c],
      items: (c) async => items[c] ?? const [],
      codes: () => rows.keys,
      imported: {for (final c in world['imported'] as List) '$c'},
      printed: {full, empty, for (final c in world['printed_empty'] as List) name(c)},
      patterns: ['${world['pattern']}'],
      gs1: matrixGs1,
    );
    for (final c in (m['cases'] as List).cast<Map<String, dynamic>>()) {
      final code = name(c['code']);
      final got = [for (final ctx in const ['any', 'place', 'item']) (await classifyScan(w, code, ctx))['kind']];
      expect(got, [c['any'], c['place'], c['item']], reason: code);
      final r = await classifyScan(w, code, 'any');
      for (final key in const ['adopt', 'reason', 'suggested', 'gs1']) {
        if (c.containsKey(key)) expect(r[key], c[key], reason: '$code $key');
      }
      if (c.containsKey('matches')) expect(r['matches'], c['matches'], reason: code);
    }
  });
}
