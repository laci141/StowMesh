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

  /// The code as the server found it (normalized; a typo O/0 or I/1 corrected).
  String get code => '${data['code']}';
  String get kind => '${data['kind']}';
  /// The code as scanned when the server corrected a typo (then [code] is the corrected one).
  String? get correctedFrom => data['corrected_from'] as String?;
  List<String> get matches => [for (final m in data['matches'] as List? ?? const []) '$m'];
  Map<String, dynamic>? get location => data['location'] as Map<String, dynamic>?;
  int? get locationId => location?['location_id'] as int?;
  List<Map<String, dynamic>> get items => (data['items'] as List? ?? const []).cast<Map<String, dynamic>>();
  Set<int> get itemIds => {for (final i in items) i['item_id'] as int};
  Map<String, dynamic>? get issued => data['issued'] as Map<String, dynamic>?;
  bool get otherWarehouse => data['other_warehouse'] == true;

  /// A tag of any state: in the system, new, or a code of the tag form that is not valid.
  bool get isTag => kind == 'tag' || kind == 'new_tag' || kind == 'bad_tag';
  bool get isPlace => kind == 'location' || kind == 'tag';
}

/// [context]: `place` (a step "scan the place"), `item` (a step "scan the goods" — a tag stands for its goods) or `any`.
Future<Scanned> scanCode(Getter get, String code, {String context = 'any', int? warehouseId}) async {
  try {
    return Scanned(await get('/v1/scan', {'code': code, 'context': context, 'warehouse_id': ?warehouseId}));
  } on ApiException catch (e) {
    if (e.status != 404) rethrow;
    return Scanned(await _beforeScan(get, code, context)); // a server before /v1/scan
  }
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
