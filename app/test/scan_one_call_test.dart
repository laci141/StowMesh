import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/api.dart';
import 'package:stowmesh_scanner/code_kind.dart';

import 'loans_test.dart' show open, scan;

/// AI review v19 #2 A21: a screen asks the server once per scan — Loans gets the borrower of a card with /v1/scan,
/// Shelf check reads all codes of a photo in one /v1/scan/batch.
void main() {
  testWidgets('Loans: a borrower card is one call, not /v1/borrowers and then /v1/scan', (tester) async {
    final (server, hub) = await open(tester, ['lend', 'return_loan'], 'menu.loans');
    final before = server.calls.length;
    await scan(tester, hub, 'OS-42');
    final asked = server.calls.skip(before).toList();
    expect(asked.where((c) => c == 'GET /v1/scan'), hasLength(1), reason: '$asked');
    expect(asked.where((c) => c.contains('/v1/borrowers')), isEmpty, reason: '$asked');
    expect(find.byKey(const Key('loan.who')), findsOneWidget); // the lending of that borrower opened
  });

  test('Shelf check: the codes of one photo in one call, each code once, by the code as asked', () async {
    final asked = <String>[];
    Future<Map<String, dynamic>> get(String path, Map<String, Object?> q) async {
      asked.add(path);
      return {
        'rows': [
          for (final c in q['code'] as List) {'asked': c, 'code': '$c'.toUpperCase(), 'kind': 'unknown', 'matches': [], 'items': []},
        ],
      };
    }
    final got = await scanCodes(get, ['abc', '8580000000001'], context: 'item', warehouseId: 1);
    expect(asked, ['/v1/scan/batch']);
    expect(got.keys, ['abc', '8580000000001']);
  });

  test('Shelf check: a server before /v1/scan/batch is asked code by code', () async {
    final asked = <String>[];
    Future<Map<String, dynamic>> get(String path, Map<String, Object?> q) async {
      asked.add(path);
      if (path == '/v1/scan/batch') throw ApiException(404, 'not_found', '');
      return {'code': q['code'], 'kind': 'unknown', 'matches': [], 'items': []};
    }
    final got = await scanCodes(get, ['A', 'B'], context: 'item');
    expect(asked, ['/v1/scan/batch', '/v1/scan', '/v1/scan']);
    expect(got.keys, ['A', 'B']);
  });
}
