import 'dart:convert';
import 'dart:io';

import 'package:stowmesh_scanner/tag_shape.dart';

/// The rule of GET /v1/scan (stowmesh/api/scan.classify) for the fake server — checked against the same matrix of codes
/// as the server (tests/scan_matrix.json, app/test/scan_matrix_test.dart; AI review v19 #2 A12), so the screens are
/// tested with the answers of the real server: a suggestion instead of a corrected code (A2), `adopt` (A3), `bad_tag`.
class ScanWorld {
  ScanWorld({
    required this.location,
    required this.items,
    required this.codes,
    this.imported = const {},
    this.issued = const {},
    this.printed,
    this.patterns = const [],
    this.gs1 = const {},
  });

  /// GS1 data of codes (#2 A11) as the server reads them — the fake does not parse GS1 ([matrixGs1]).
  final Map<String, Map<String, dynamic>?> gs1;

  /// The location or tag row of exactly this code (null = none).
  final Future<Map<String, dynamic>?> Function(String code) location;

  /// Items of exactly this code (an SKU or a barcode).
  final Future<List<Object?>> Function(String code) items;

  /// Every code of a location or tag (for the only code that differs by O/0 or I/1).
  final Iterable<String> Function() codes;

  final Set<String> imported; // tag_import (Z72)
  final Set<String> issued; // tag_issued (Z82)
  final Set<String>? printed; // own tags printed; null = every TG… with a correct check digit
  final List<String> patterns; // foreign_tag_pattern of the warehouse (Z93)
}

const _order = {
  'place': ['tag', 'location', 'new_tag', 'bad_tag', 'item'],
  'item': ['item', 'tag', 'new_tag', 'location', 'bad_tag'],
  'any': ['tag', 'location', 'item', 'new_tag', 'bad_tag'],
};
const _typo = {'O': '0', '0': 'O', 'I': '1', '1': 'I'};
final _own = RegExp(r'^TG[0-9]{10}$');
final _foreignCode = RegExp(r'^[A-Z0-9-]{1,20}$');

/// Luhn of the 9 digits of an own tag (core.tag_check_digit).
String tagCheckDigit(String n9) {
  var total = 0;
  for (var i = 0; i < n9.length; i++) {
    var d = n9.codeUnitAt(n9.length - 1 - i) - 48;
    if (i.isEven) {
      d *= 2;
      if (d > 9) d -= 9;
    }
    total += d;
  }
  return '${(10 - total % 10) % 10}';
}

/// The own tag of serial number [n] (core.tag_code).
String tagCodeOf(int n) {
  final n9 = '$n'.padLeft(9, '0');
  return 'TG$n9${tagCheckDigit(n9)}';
}

List<String> _typoVariants(String code) {
  final spots = [for (var i = 0; i < code.length; i++) if (_typo.containsKey(code[i])) i];
  if (spots.isEmpty || spots.length > 8) return const [];
  return [
    for (var mask = 1; mask < 1 << spots.length; mask++)
      [for (var i = 0; i < code.length; i++) spots.contains(i) && (mask >> spots.indexOf(i)) & 1 == 1 ? _typo[code[i]] : code[i]]
          .join(),
  ];
}

/// core.barcode_candidates: a GTIN is also compared without its leading zeros.
List<String> _candidates(String s) {
  final out = [s];
  if (RegExp(r'^[0-9]+$').hasMatch(s) && const [8, 12, 13, 14].contains(s.length)) {
    final g = s.padLeft(14, '0');
    for (final n in const [14, 13, 12, 8]) {
      if (g.substring(0, 14 - n).replaceAll('0', '').isEmpty) out.add(g.substring(14 - n));
    }
  }
  return out.toSet().toList();
}

Future<Map<String, dynamic>> classifyScan(ScanWorld w, String raw, String context) async {
  final asked = raw.trim().toUpperCase();
  final gs1 = w.gs1[raw.trim()];
  final gtin = gs1?['gtin'] as String?;
  // core.barcode_candidates: GS1 data → the forms of its GTIN
  final candidates = _candidates(raw.trim()) + (gtin == null ? const [] : _candidates(gtin));
  var items = const <Object?>[];
  for (final c in {raw.trim(), asked, ...candidates}) {
    items = await w.items(c);
    if (items.isNotEmpty) break;
  }
  final goods = items.isNotEmpty || candidates.any(gtinValid);
  final loc = await w.location(asked);
  Map<String, dynamic>? suggestion;
  // reads.label_shape: a code of the shape of a label (own TG or a foreign pattern) is never corrected (#2 A2)
  final labelShape =
      _own.hasMatch(asked) || (!gtinValid(asked) && w.patterns.any((p) => RegExp('^(?:$p)\$').hasMatch(asked)));
  if (loc == null && !w.issued.contains(asked) && !w.imported.contains(asked) && !goods && !labelShape) {
    final all = {...w.codes(), ...w.issued};
    final hits = {for (final v in _typoVariants(asked)) if (all.contains(v)) v};
    if (hits.length == 1) {
      final row = await w.location(hits.first);
      suggestion = {'code': hits.first, 'kind': row == null || row['kind'] == 'tag' ? 'tag' : 'location', 'location': row};
    }
  }
  final matches = <String>[];
  String? reason;
  var adopt = false;
  if (loc != null) matches.add(loc['kind'] == 'tag' ? 'tag' : 'location');
  if (items.isNotEmpty) matches.add('item');
  if (loc == null || loc['kind'] != 'tag') {
    if (_own.hasMatch(asked)) {
      if (tagCheckDigit(asked.substring(2, 11)) != asked[11]) {
        matches.add('bad_tag');
        reason = 'check_digit';
      } else if (w.printed != null && !w.printed!.contains(asked)) {
        matches.add('bad_tag');
        reason = 'not_printed';
      } else {
        matches.add('new_tag');
      }
    } else if (loc == null && items.isEmpty) {
      if (w.imported.contains(asked)) {
        matches.add('new_tag');
      } else if (_foreignCode.hasMatch(asked) &&
          !gtinValid(asked) &&
          w.patterns.any((p) => RegExp('^(?:$p)\$').hasMatch(asked))) {
        matches.add('new_tag');
        adopt = true;
      }
    }
  }
  return {
    'code': asked,
    'corrected_from': null,
    'suggested': suggestion?['code'],
    'suggestion': suggestion,
    'kind': _order[context]!.firstWhere(matches.contains, orElse: () => 'unknown'),
    'matches': matches,
    'location': loc,
    'other_warehouse': false,
    'items': items,
    'adopt': adopt,
    'reason': reason,
    'gs1': gs1,
  };
}

/// The GS1 codes of the shared matrix with the data the server reads from them (tests/test_scan.py checks it).
final Map<String, Map<String, dynamic>?> matrixGs1 = {
  for (final c in ((jsonDecode(File('../tests/scan_matrix.json').readAsStringSync()) as Map)['cases'] as List)
      .cast<Map<String, dynamic>>())
    if (c['gs1'] != null) '${c['code']}': c['gs1'] as Map<String, dynamic>,
};
