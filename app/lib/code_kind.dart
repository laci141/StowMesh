import 'api.dart';
import 'tag_shape.dart';
import 'warehouse_codes.dart';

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
  KnownCodes? known,
  WarehouseCodes? offline,
}) async {
  final local = extra.isEmpty ? known?.read(code, warehouseId) : null;
  if (local != null) return local;
  // the waiting rows of new goods only add to the answer (a known item is received offline, design 20 4.1); the
  // borrower of a card needs the server
  final plain = extra.keys.every((k) => k == 'new_goods');
  if (offline != null && plain && offline.serverLost) {
    final kept = offline.read(code, warehouseId);
    if (kept != null) return kept;
  }
  final Scanned s;
  try {
    s = await _scanOnce(get, code, context, warehouseId, extra);
    offline?.serverLost = false;
  } on ApiException catch (e) {
    // B2 (design 20 chapter 5): without the network the codes of the warehouse kept on the device; a code they do not
    // know is "not known without the network" — never "unknown" (the storeman must not stick a new label for nothing)
    if (!e.isNetwork || offline == null || !plain || e.code == 'insecure_http') rethrow;
    offline.serverLost = true;
    return offline.read(code, warehouseId) ?? (throw ApiException(0, 'offline_code', e.message));
  }
  final other = s.suggested;
  if (other == null || confirm == null || s.borrower != null || !(s.kind == 'unknown' || s.adoptable)) return s;
  if (!await confirm(s.code, other)) return s;
  final again = await _scanOnce(get, other, context, warehouseId, extra);
  return again.suggested == null ? again : s;
}

/// B2 (design 20 chapter 3): the server's answers for the codes a document expects (its `codes`), asked ahead with
/// GET /v1/scan/batch — a scan of such a code is then read without a call and without the network. The answer is the
/// server's own; the app has no rule of its own. Only a plain answer is kept: one kind (a tag, a place or an item),
/// nothing suggested, nothing to adopt, no question (an SKU that is also a place), not of another warehouse. Any other
/// code is asked when scanned, as before. The answers belong to one warehouse and live as long as the screen.
class KnownCodes {
  final _answers = <String, Map<String, dynamic>>{};
  final _asked = <String>{};
  int? _warehouseId;

  int get length => _answers.length;

  /// Asks the server for the [codes] not asked yet, 100 in a call (the server takes 200 parameters at most, review v20 A18). Never throws:
  /// a lost answer leaves its codes to be asked when scanned. Codes of another warehouse than before start anew.
  Future<void> learn(Getter get, Iterable<Object?> codes, {int? warehouseId}) async {
    if (warehouseId != _warehouseId) {
      _answers.clear();
      _asked.clear();
      _warehouseId = warehouseId;
    }
    final fresh = [for (final c in codes) if (c is String && c.trim().isNotEmpty && _asked.add(c.trim())) c.trim()];
    for (var k = 0; k < fresh.length; k += 100) {
      final part = fresh.sublist(k, k + 100 > fresh.length ? fresh.length : k + 100);
      try {
        final r = await get('/v1/scan/batch', {'code': part, 'context': 'any', 'warehouse_id': ?warehouseId});
        if (warehouseId != _warehouseId) return; // another document meanwhile
        for (final row in (r['rows'] as List? ?? const []).cast<Map<String, dynamic>>()) {
          if (_plain(row)) _answers['${row['asked']}'] = row;
        }
      } catch (_) {
        _asked.removeAll(part);
        return;
      }
    }
  }

  /// The answers learnt, for the copy of the document kept on the device (review run 263).
  Map<String, dynamic> toJson() => {'warehouse_id': _warehouseId, 'answers': _answers};

  /// The answers of a copy kept on the device: a scan of its codes needs no network after a restart either.
  void restore(Map<String, dynamic> j) {
    final answers = j['answers'];
    if (answers is! Map) return;
    _warehouseId = j['warehouse_id'] as int?;
    _answers
      ..clear()
      ..addAll({for (final e in answers.entries) '${e.key}': Map<String, dynamic>.from(e.value as Map)});
    _asked
      ..clear()
      ..addAll(_answers.keys);
  }

  /// The kept answer for [code] in [warehouseId] (the warehouse the screen asks in), null = ask the server.
  Scanned? read(String code, int? warehouseId) {
    if (warehouseId != _warehouseId) return null;
    final a = _answers[code.trim()];
    return a == null ? null : Scanned({...a, 'known': true});
  }

  static bool _plain(Map<String, dynamic> r) {
    final m = r['matches'] as List? ?? const [];
    return m.length == 1 &&
        const ['tag', 'location', 'item'].contains(m.first) &&
        r['kind'] == m.first &&
        r['suggested'] == null &&
        r['corrected_from'] == null &&
        r['adopt'] != true &&
        r['reason'] == null &&
        r['other_warehouse'] != true &&
        r['gs1'] == null;
  }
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
