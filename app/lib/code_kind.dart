import 'api.dart';
import 'tag_shape.dart';

/// A GET of the screen (path, query) → the JSON answer.
typedef Getter = Future<Map<String, dynamic>> Function(String path, Map<String, Object?> query);

/// What a scanned code is — one rule on the server, GET /v1/scan (review v19 H1): every screen asks the same way and
/// gets one answer in one call instead of deciding by itself from the shape of a tag, /v1/items and /v1/locations.
///
/// [kind]: `tag` (a tag in the system, [location] is its row), `location` (a place), `item` ([items]), `new_tag` (a tag
/// code not in the warehouse yet: printed, adopted, or of the shape of the labels of the warehouse), `bad_tag` (an own
/// tag with a wrong check digit or never printed), `unknown`. [matches] = every kind the code has.
class Scanned {
  Scanned(this.data);

  final Map<String, dynamic> data;

  /// The code as scanned (normalized).
  String get code => '${data['code']}';
  String get kind => '${data['kind']}';

  /// The code as scanned when an older server corrected a typo (then [code] is the corrected one).
  String? get correctedFrom => data['corrected_from'] as String?;

  /// The only known code that differs by O/0 or I/1 — a suggestion, never taken by itself (V4, #2 A2).
  String? get suggested => data['suggested'] as String?;
  List<String> get matches => [for (final m in data['matches'] as List? ?? const []) '$m'];
  Map<String, dynamic>? get location => data['location'] as Map<String, dynamic>?;
  int? get locationId => location?['location_id'] as int?;
  List<Map<String, dynamic>> get items => (data['items'] as List? ?? const []).cast<Map<String, dynamic>>();
  Set<int> get itemIds => {for (final i in items) i['item_id'] as int};
  Map<String, dynamic>? get issued => data['issued'] as Map<String, dynamic>?;
  bool get otherWarehouse => data['other_warehouse'] == true;

  /// GS1 data of the code (#2 A11): {gtin, lot, expiry, serial, count, sscc}, null when the code is not GS1 data.
  Map<String, dynamic>? get gs1 => data['gs1'] as Map<String, dynamic>?;

  /// The expiry date from AI 17 of a GS1 code — the person does not type it again (#2 A11).
  DateTime? get bestBefore => DateTime.tryParse('${gs1?['expiry'] ?? ''}');

  /// The borrower of a card (asked with `borrower`; #2 A21).
  Map<String, dynamic>? get borrower => data['borrower'] as Map<String, dynamic>?;

  /// A code of the shape of the warehouse's labels not adopted yet (`new_tag` with `adopt`): a label only once the
  /// person says it is a new label stuck now (AI review v19 #2 A3) — until then not a tag anywhere (A20).
  bool get adoptable => kind == 'new_tag' && data['adopt'] == true;

  /// A tag of any state: in the system, new, or a code of the tag form that is not valid — not a code to adopt.
  bool get isTag => kind == 'tag' || (kind == 'new_tag' && !adoptable) || kind == 'bad_tag';
  bool get isPlace => kind == 'location' || kind == 'tag';
}

/// [context]: `place` (a step "scan the place"), `item` (a step "scan the goods" — a tag stands for its goods) or `any`.
/// [confirm] (AI review v19 #2 A2): the code differs from the only known code by O/0 or I/1 — the person says whether
/// the label is that code (true = read the suggested code); without it the scanned code stays as it is.
/// [extra] (#2 A21: one call for a screen): `{'borrower': true}` adds the borrower of a card (Loans), `{'new_goods':
/// true}` the number of waiting rows of new goods with the code.
Future<Scanned> scanCode(
  Getter get,
  String code, {
  String context = 'any',
  int? warehouseId,
  Future<bool> Function(String scanned, String suggested)? confirm,
  Map<String, Object?> extra = const {},
}) async {
  final s = await _scanOnce(get, code, context, warehouseId, extra);
  final other = s.suggested;
  if (other == null || confirm == null || s.borrower != null || !(s.kind == 'unknown' || s.adoptable)) return s;
  if (!await confirm(s.code, other)) return s;
  final again = await _scanOnce(get, other, context, warehouseId, extra);
  return again.suggested == null ? again : s;
}

/// AI review v19 #2 A21: what each of more codes is in one call (Shelf check: the codes of one photo) — by the code as
/// asked. A server before GET /v1/scan/batch is asked code by code.
Future<Map<String, Scanned>> scanCodes(Getter get, List<String> codes, {String context = 'any', int? warehouseId}) async {
  if (codes.isEmpty) return {};
  try {
    final r = await get('/v1/scan/batch', {'code': codes, 'context': context, 'warehouse_id': ?warehouseId});
    return {
      for (final row in (r['rows'] as List).cast<Map<String, dynamic>>()) '${row['asked']}': _asScanned(Scanned(row)),
    };
  } on ApiException catch (e) {
    if (e.status != 404) rethrow;
    return {for (final c in codes) c: await _scanOnce(get, c, context, warehouseId, const {})};
  }
}

Future<Scanned> _scanOnce(Getter get, String code, String context, int? warehouseId, Map<String, Object?> extra) async {
  try {
    final s = Scanned(
      await get('/v1/scan', {
        'code': code,
        'context': context,
        'warehouse_id': ?warehouseId,
        for (final e in extra.entries) e.key: e.value,
      }),
    );
    // review v19 V11: a place code of more warehouses and the screen did not say which — nothing is chosen by chance
    if (s.data['reason'] == 'warehouse_required') throw ApiException(409, 'scan_warehouse', '');
    return _asScanned(s);
  } on ApiException catch (e) {
    if (e.status != 404) rethrow;
    return _asScanned(Scanned(await _beforeScan(get, code, context))); // a server before /v1/scan
  }
}

/// Review v19 V4: a code the server corrected (O/0, I/1) never becomes a place, tag or item by itself — the screen gets
/// the code as scanned and unknown; the correction is only [suggested]. (The storing screen asks yes/no on its own.)
Scanned _asScanned(Scanned s) {
  final asked = s.correctedFrom;
  if (asked == null) return s;
  return Scanned({
    'code': asked,
    'kind': 'unknown',
    'matches': const <String>[],
    'items': const [],
    'suggested': s.code,
  });
}

/// The same answer from /v1/items and /v1/locations for a server without /v1/scan (an app updated before the server).
Future<Map<String, dynamic>> _beforeScan(Getter get, String code, String context) async {
  final upper = code.trim().toUpperCase();
  final locs = await get('/v1/locations', {'code': upper});
  final rows = (locs['rows'] as List).cast<Map<String, dynamic>>();
  final items = (await get('/v1/items', {'code': code}))['rows'] as List;
  final loc = rows.firstOrNull;
  final matches = [
    if (loc != null) loc['kind'] == 'tag' ? 'tag' : 'location',
    if (items.isNotEmpty) 'item',
    if (loc == null && items.isEmpty && tagRe.hasMatch(upper)) 'new_tag',
  ];
  const order = {
    'place': ['tag', 'location', 'new_tag', 'bad_tag', 'item'],
    'item': ['item', 'tag', 'new_tag', 'location', 'bad_tag'],
    'any': ['tag', 'location', 'item', 'new_tag', 'bad_tag'],
  };
  return {
    'code': locs['code'] ?? upper,
    'corrected_from': locs['corrected_from'],
    'kind': order[context]!.firstWhere(matches.contains, orElse: () => 'unknown'),
    'matches': matches,
    'location': loc,
    'items': items,
    'issued': locs['issued'],
  };
}
