import 'dart:convert';
import 'dart:io';

import 'package:path_provider/path_provider.dart';

import 'api.dart';
import 'code_kind.dart';

/// The directory of the codes kept on the device (tests: a temporary one; null file system = memory only).
Future<Directory> Function() codesDir = getApplicationSupportDirectory;

/// B2 (design 20 chapter 5): the codes of a warehouse kept on the device — its places and tags, the SKUs and barcodes
/// of items — so a scan is read without the network also outside a document. The answers are the server's own
/// (GET /v1/sync/codes keeps only the plain ones: one kind, nothing suggested, no other warehouse); the device has no
/// rule of its own, and it is only recognition, never stock. In parts with a hash each: a sync asks the hashes and
/// then only the parts that changed. Kept in a file per server and warehouse, so it survives a restart.
class WarehouseCodes {
  WarehouseCodes({this.every = const Duration(minutes: 5)});

  /// A sync asks the server at most this often (unless forced).
  final Duration every;
  DateTime Function() clock = DateTime.now;

  DateTime? _lostUntil;

  /// The server did not answer a scan just now: for a minute the codes kept here are read first, so each scan does not
  /// wait out the whole limit of the call (Wi-Fi without a way to the server, review v20 A17).
  bool get serverLost => _lostUntil != null && clock().isBefore(_lostUntil!);
  set serverLost(bool lost) => _lostUntil = lost ? clock().add(const Duration(minutes: 1)) : null;

  String? _server;
  final _codes = <int, _Codes>{};

  /// The codes of [server] (another server: other codes).
  void open(String server) {
    if (server == _server) return;
    _server = server;
    _codes.clear();
  }

  /// How many codes of [warehouseId] the device keeps.
  int count(int warehouseId) => _codes[warehouseId]?.rows.length ?? 0;

  /// When the codes of [warehouseId] were last checked with the server.
  DateTime? syncedAt(int warehouseId) => _codes[warehouseId]?.synced;

  /// The kept answer for [code] in [warehouseId] (a Scanned like GET /v1/scan, `offline` true), null = not known.
  Scanned? read(String code, int? warehouseId) {
    final c = warehouseId == null ? null : _codes[warehouseId];
    final r = c?.rows[code.trim()];
    if (c == null || r == null) return null;
    final kind = '${r[2]}', what = r[4] as List;
    final loc = kind == 'item' ? null : Map<String, dynamic>.fromIterables(c.locationColumns, what);
    return Scanned({
      'code': r[1],
      'kind': kind,
      'matches': [kind],
      'location': loc,
      'warehouses': r[3],
      'items': kind == 'item'
          ? [for (final i in what) Map<String, dynamic>.fromIterables(c.itemColumns, i as List)]
          : const <Map<String, dynamic>>[],
      'corrected_from': null,
      'suggested': null,
      'adopt': false,
      'reason': null,
      'gs1': null,
      'issued': null,
      'other_warehouse': false,
      'offline': true,
    });
  }

  /// Loads the kept codes of [warehouseId] and asks the server for the parts that changed — at most every [every]
  /// unless [force]. Never throws: without the network (or on a server before the sync) the kept codes stay.
  /// true = the codes are as the server has them now.
  Future<bool> sync(Getter get, int warehouseId, {bool force = false}) async {
    final server = _server;
    if (server == null) return false;
    final c = _codes[warehouseId] ??= await _load(server, warehouseId);
    if (!force && c.synced != null && clock().difference(c.synced!) < every) return true;
    try {
      final hashes = [for (final h in (await get('/v1/sync/codes', {'warehouse_id': warehouseId}))['buckets'] as List) '$h'];
      final stale = [for (var b = 0; b < hashes.length; b++) if (hashes[b] != (c.hashes.length > b ? c.hashes[b] : '')) b];
      for (var k = 0; k < stale.length; k += 8) {
        final r = await get('/v1/sync/codes', {'warehouse_id': warehouseId, 'bucket': stale.skip(k).take(8).toList()});
        if (server != _server) return false; // logged in to another server meanwhile
        c.locationColumns = [for (final x in r['location_columns'] as List) '$x'];
        c.itemColumns = [for (final x in r['item_columns'] as List) '$x'];
        for (final e in (r['parts'] as Map).entries) {
          c.replace(int.parse('${e.key}'), '${e.value['hash']}', (e.value['rows'] as List).cast<List>());
        }
      }
      c.hashes = [for (var b = 0; b < hashes.length; b++) c.hashes.length > b ? c.hashes[b] : ''];
      c.synced = clock();
      await _save(server, warehouseId, c);
      return true;
    } on ApiException {
      return false;
    } on FormatException {
      return false;
    }
  }

  Future<File?> _file(String server, int warehouseId) async {
    try {
      final d = await codesDir();
      final key = base64Url.encode(utf8.encode(server)).replaceAll('=', '');
      return File('${d.path}/codes_${key}_$warehouseId.json');
    } on Object {
      return null; // no file system (tests): memory only
    }
  }

  Future<_Codes> _load(String server, int warehouseId) async {
    final f = await _file(server, warehouseId);
    try {
      if (f != null && f.existsSync()) return _Codes.fromJson(jsonDecode(await f.readAsString()) as Map<String, dynamic>);
    } on Object {
      // a file cut off when the app was killed: synced again from nothing
    }
    return _Codes();
  }

  Future<void> _save(String server, int warehouseId, _Codes c) async {
    final f = await _file(server, warehouseId);
    if (f == null) return;
    try {
      final tmp = File('${f.path}.tmp');
      await tmp.writeAsString(jsonEncode(c.toJson()), flush: true);
      await tmp.rename(f.path);
    } on Object {
      // a full disk: kept in memory, saved with the next sync
    }
  }
}

class _Codes {
  _Codes();

  factory _Codes.fromJson(Map<String, dynamic> j) {
    final c = _Codes()
      ..locationColumns = [for (final x in j['location_columns'] as List) '$x']
      ..itemColumns = [for (final x in j['item_columns'] as List) '$x']
      ..synced = null; // a restart asks the server again when it can
    final parts = (j['parts'] as Map).cast<String, dynamic>();
    final hashes = (j['hashes'] as List).cast<String>();
    for (final e in parts.entries) {
      final b = int.parse(e.key);
      c.replace(b, hashes[b], (e.value as List).cast<List>());
    }
    c.hashes = hashes;
    return c;
  }

  List<String> hashes = const [];
  List<String> locationColumns = const [], itemColumns = const [];
  DateTime? synced;
  final rows = <String, List>{}; // asked code → [asked, code, kind, warehouses, place or items]
  final _parts = <int, List<List>>{};

  void replace(int part, String hash, List<List> fresh) {
    for (final r in _parts[part] ?? const <List>[]) {
      rows.remove('${r[0]}');
    }
    _parts[part] = fresh;
    for (final r in fresh) {
      rows['${r[0]}'] = r;
    }
    if (hashes.length <= part) hashes = [...hashes, for (var b = hashes.length; b <= part; b++) ''];
    hashes = [...hashes]..[part] = hash;
  }

  Map<String, Object?> toJson() => {
        'hashes': hashes,
        'location_columns': locationColumns,
        'item_columns': itemColumns,
        'parts': {for (final e in _parts.entries) '${e.key}': e.value},
      };
}
