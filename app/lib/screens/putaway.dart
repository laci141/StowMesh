import 'dart:async';

import 'package:flutter/material.dart';

import '../api.dart';
import '../app_scope.dart';
import '../code_kind.dart';
import '../scan.dart';
import '../steps.dart';
import '../widgets/scan_bar.dart';
import '../theme/stow_theme.dart';
import '../widgets/stow_ui.dart';
import '../widgets/work_steps.dart';
import 'tag_store.dart';

/// One row of stock that can be moved (GET /v1/work/putaway: the ramp or one source — a place, a cart; GET /v1/stock
/// for a tag found elsewhere) with the suggested place where it should go (Z91).
class PutRow {
  PutRow.fromJson(Map<String, dynamic> j)
    : json = j,
      stockId = j['stock_id'] as int,
      itemId = j['item_id'] as int,
      sku = '${j['sku']}',
      itemName = '${j['item_name'] ?? ''}',
      uom = '${j['uom'] ?? ''}',
      locationId = j['location_id'] as int,
      locationCode = '${j['location_code'] ?? ''}',
      isTag = j['location_kind'] == 'tag',
      placeCode = '${j['place_code'] ?? j['location_code'] ?? ''}',
      qty = formatQty('${_free(j)}'),
      holdCode = j['hold_code'] as String?,
      erpPending = j['erp_pending'] == true,
      orderId = j['order_id'] as int?,
      docNo = j['erp_doc_no'] as String?,
      suggestId = (j['suggestion'] as Map?)?['location_id'] as int?,
      suggestCode = (j['suggestion'] as Map?)?['location_code'] as String?,
      suggestPlace = _place((j['suggestion'] as Map?)?['building'], (j['suggestion'] as Map?)?['location_code']),
      others = [
        for (final s in ((j['suggestion'] as Map?)?['others'] as List? ?? const []))
          '${_place((s as Map)['building'], s['location_code'])} (${formatQty('${s['qty']}')} ${j['uom'] ?? ''})',
      ];

  /// "H1 · A-12-03" when the warehouse has more buildings (B1, AI review v19 #2), else the code alone.
  static String? _place(Object? building, Object? code) =>
      code == null ? null : (building == null ? '$code' : '$building · $code');

  final Map<String, dynamic> json;
  final int stockId;
  final int itemId;
  final String sku;
  final String itemName;
  final String uom;
  final int locationId;
  final String locationCode;
  final bool isTag; // the stock lies in a tag (sticker of a pallet/box)
  final String placeCode;
  final String qty; // what can be moved: on hand minus reserved
  final String? holdCode;
  final bool erpPending;
  final int? orderId; // the receipt the goods came with (ramp only)
  final String? docNo;
  final int? suggestId; // where it should go: where the item lies, or the nearest empty place (null = scan any)
  final String? suggestCode;
  final String? suggestPlace; // the code with its building when the warehouse has more
  final List<String> others; // other places where the item lies

  static num _free(Map<String, dynamic> j) {
    final q = num.tryParse('${j['qty']}') ?? 0;
    final a = num.tryParse('${j['allocated_qty'] ?? 0}') ?? 0;
    return q - a;
  }
}

enum PutStage { source, item, target, qty }

/// The one move (Z92): from the ramp, a place or a cart — item (or the tag it lies in), where it goes, how much.
/// The server suggests the place (where the item lies; "full" = the next suggestion) and orders the rows by the route
/// of the suggestions. The target can be a place, a cart, an existing tag of the same item, or a new tag scanned after
/// the place.
class PutawayScreen extends StatefulWidget {
  const PutawayScreen({super.key});

  @override
  State<PutawayScreen> createState() => _PutawayScreenState();
}

class _PutawayScreenState extends State<PutawayScreen> with ScanListener, WorkSteps {
  List<PutRow>? _ramp;
  List<Map<String, dynamic>> _carts = const []; // carts with goods (on their way to places)
  String? _place; // moving from this place or cart (not the ramp)
  int? _placeId;
  List<PutRow> _placeRows = const [];
  bool _stale = false; // a move was written, the lists are not read since (review v19 V9)
  PutStage _stage = PutStage.source;
  PutRow? _row;
  bool _rowOld = false; // a move of the queue changed what is left and the row taken was not read since
  int _changes = 0; // moves refused or sent again so far (a row being taken meanwhile is looked up again)
  Set<int> _onRamp = const {}; // stock ids of the ramp as read, also those the queue moves away whole
  String? _sourceTag; // the item was picked up by scanning its tag
  int? _targetId;
  String? _targetCode;
  String? _targetKind; // the kind of the target location ('receiving' = a ramp)
  String? _newTag;
  bool _adopt = false; // _newTag is a code of the label shape the person confirmed as a new label (A3)
  bool _manual = false;
  final _qty = TextEditingController();

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    // B2: a move of the queue the server refuses was taken off the lists here — read them again (putaway monkey);
    // when that reading is lost, "Retry" reads them: the goods of the move are missing there (seed 5029)
    watchRefusalsOf((d) => d.startsWith('stock:') || d.startsWith('tag:'), () {
      _stale = true;
      _changes++;
      return guard(_readAgain);
    });
    if (_ramp == null && !busy) _loadRamp();
  }

  @override
  void dispose() {
    _qty.dispose();
    super.dispose();
  }

  Future<Map<String, dynamic>> _get(String path, Map<String, Object?> query, {bool learn = true}) async {
    Future<Map<String, dynamic>> read() => withSession(context, (s) => s.api!.get(path, token: s.token, query: query));
    // the lists of stock lose the moves of the queue (_lessQueued): read while none is on the way (review run 256)
    final r = await (path == '/v1/work/putaway' || path == '/v1/stock' ? settled(null, read) : read());
    if (learn && path == '/v1/work/putaway') learnCodes(_get, r['codes']); // B2: goods and places read without a call
    return r;
  }

  Future<void> _loadRamp() async {
    startBusy();
    try {
      final r = await _lists();
      if (!mounted) return;
      final rows = [for (final x in r['rows'] as List) PutRow.fromJson(x as Map<String, dynamic>)];
      setState(() {
        _onRamp = {for (final x in rows) x.stockId};
        _ramp = _lessQueued(rows);
        _carts = (r['carts'] as List).cast<Map<String, dynamic>>();
      });
      if (fromKept == null) learnCodes(_get, r['codes']);
      if (_row == null) return;
      // the server answers again and its list replaces the copy of the device while a row is taken: a colleague may have
      // taken from it meanwhile (putaway monkey, seed 376147)
      try {
        await _follow();
      } catch (_) {
        _rowOld = _row != null; // read before the move
        rethrow;
      }
      if (mounted && _row == null) fail(t('err.insufficient_stock')); // the form does not go without a word
    } catch (e) {
      fail(e);
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  /// The ramp and the carts, kept on the device (review run 264: after a restart without network the ramp opens from
  /// its copy and the moves go on into the queue). The carts first: the ramp is less the queue right after its reading
  /// (a step sent after it and taken from the queue would not be subtracted).
  Future<Map<String, dynamic>> _lists() => loadDoc(_listDoc, () async {
        final carts = await _get('/v1/work/putaway-carts', {});
        final r = await _get('/v1/work/putaway', {}, learn: false); // learnt after the copy is kept (with its codes)
        return {'rows': r['rows'], 'carts': carts['rows'], 'codes': r['codes']};
      }, again: _loadRamp);

  static const _listDoc = 'list:putaway';

  Future<List<PutRow>> _stock(Map<String, Object?> query) async {
    final r = await _get('/v1/stock', {...query, 'limit': 200});
    return _lessQueued([for (final x in r['rows'] as List) PutRow.fromJson(x as Map<String, dynamic>)])
        .where((p) => (num.tryParse(p.qty) ?? 0) > 0)
        .toList();
  }

  /// What lies on one source (a place, a cart) with suggestions, in the route order.
  Future<List<PutRow>> _rowsAt(int placeId) => _rowsOf({'location_id': placeId});

  Future<List<PutRow>> _rowsOf(Map<String, Object?> query) async {
    final r = await _get('/v1/work/putaway', query);
    return _lessQueued([for (final x in r['rows'] as List) PutRow.fromJson(x as Map<String, dynamic>)])
        .where((p) => (num.tryParse(p.qty) ?? 0) > 0)
        .toList();
  }

  void _toSource() {
    _place = null;
    _placeId = null;
    _placeRows = const [];
    _clearRow();
    _stage = PutStage.source;
  }

  @override
  String? get chosenGoods => _row == null ? null : 'stock_id:${_row!.stockId}';

  @override
  void letGo() => _toSource();

  void _clearRow() {
    _row = null;
    _rowOld = false;
    _sourceTag = null;
    _targetId = null;
    _targetCode = null;
    _targetKind = null;
    _newTag = null;
    _adopt = false;
    _manual = false;
  }

  /// Taking a row holds its suggested empty place for the item (review v19 V5): the list only reads, so the place of
  /// the suggestion comes from the server now (another worker may have taken the one of the list meanwhile).
  /// Without network (B2) the suggestion of the list stays: the move goes into the queue anyway.
  Future<PutRow> _hold(PutRow row) async {
    try {
      final r = await withSession(
        context,
        (s) => s.api!.post('/v1/work/putaway/hold', token: s.token, body: {'stock_id': row.stockId}),
      );
      return PutRow.fromJson({...row.json, 'suggestion': r['suggestion']});
    } on ApiException catch (e) {
      if (e.code == 'not_found' && mounted) await _takenByOthers(); // the row is gone: the list without it
      if (!e.isUnanswered || !mounted || App.of(context).session.queue.maxSteps == 0) rethrow;
      App.of(context).session.queue.online = false;
      return row;
    }
  }

  Future<void> _take(PutRow row, {String? tag, bool manual = false}) async {
    final before = _changes;
    _select(await _hold(row), tag: tag, manual: manual);
    await _followSince(before);
  }

  /// The row came from lists read before a move of the queue was refused or sent again.
  Future<void> _followSince(int before) async {
    if (_changes == before) return;
    _rowOld = true;
    if (!_stale) await _follow(); // stale: the reading on the way follows it, a lost one is read before the move
  }

  void _select(PutRow row, {String? tag, bool manual = false}) {
    _clearRow();
    _row = row;
    _sourceTag = tag;
    _manual = manual;
    suggestQty(_qty, row.qty);
    _stage = PutStage.target;
  }

  @override
  void onScan(Scan scan) {
    if (blocked) return;
    final code = scan.code.trim();
    final upper = code.toUpperCase();
    switch (_stage) {
      case PutStage.source:
        guard(() => _scanSource(code, upper, scan.manual));
      case PutStage.item:
        guard(() => _scanItem(code, upper, scan.manual));
      case PutStage.target:
      case PutStage.qty:
        guard(() => _scanTarget(upper, scan.manual));
    }
  }

  /// Ramp item, a tag (its content), or a place or a cart to move from.
  Future<void> _scanSource(String code, String upper, bool manual) async {
    final s = await _scan(code, 'item');
    if (s.isTag) return _scanTag(s.code, manual);
    final ids = s.itemIds;
    if (s.kind == 'item') {
      // the ramp did not load (lost answer): load it now, or every ramp item reads as "not on the ramp"
      if (_ramp == null) {
        final r = await _get('/v1/work/putaway', {});
        _ramp = _lessQueued([for (final x in r['rows'] as List) PutRow.fromJson(x as Map<String, dynamic>)]);
      }
      // a ramp longer than the loaded list (the receipt location holds old goods): ask for the item itself
      final row = _ramp?.where((r) => ids.contains(r.itemId)).firstOrNull ??
          (await _rowsOf({'item_id': ids.toList()})).firstOrNull;
      if (row == null) return fail(t('put.not_on_ramp', {'code': code}));
      await _take(row, manual: manual);
      return ok();
    }
    if (s.kind != 'location') return fail(t('put.unknown_code', {'code': code}));
    await _fromPlace(s.locationId!, s.code);
  }

  /// Moving from a place or a cart: what lies there, in the route order of the suggestions.
  Future<void> _fromPlace(int id, String code) async {
    final rows = await _rowsAt(id);
    if (rows.isEmpty) return fail(t('put.place_empty', {'place': code}));
    _clearRow();
    _place = code;
    _placeId = id;
    _placeRows = rows;
    _stage = PutStage.item;
    ok();
  }

  /// Item (or its tag) at the place chosen before.
  Future<void> _scanItem(String code, String upper, bool manual) async {
    final s = await _scan(code, 'item');
    if (s.isTag) return _scanTag(s.code, manual);
    final ids = s.itemIds;
    final row = _placeRows.where((r) => ids.contains(r.itemId)).firstOrNull ??
        (ids.isEmpty ? null : (await _rowsOf({'location_id': _placeId, 'item_id': ids.toList()})).firstOrNull);
    if (row == null) return fail(t('put.not_here', {'code': code, 'place': _place}));
    await _take(row, manual: manual);
    ok();
  }

  Future<void> _scanTag(String tag, bool manual) async {
    // a tag of the list has its suggestion; a tag found elsewhere is moved without one
    final known = [..._placeRows, ...?_ramp].where((r) => r.isTag && r.locationCode == tag).toList();
    final rows = known.isNotEmpty ? known : await _stock({'tag_code': tag});
    if (rows.isEmpty) return fail(t('put.unknown_tag', {'code': tag}));
    if (_place != null && rows.first.placeCode != _place) {
      return fail(t('put.not_here', {'code': tag, 'place': _place}));
    }
    await _take(rows.first, tag: tag, manual: manual);
    ok();
  }

  /// Where it goes: a place, an existing tag of the same item, or (after a place) a new tag.
  Future<void> _scanTarget(String code, bool manual) async {
    final row = _row!;
    final s = await _scan(code, 'place');
    if (_row == null && heldBack != null && error == heldBack) return; // let go meanwhile, the person was told why
    if (_row?.stockId != row.stockId) return fail(t('err.insufficient_stock')); // the queue moves all of it meanwhile
    final loc = s.isPlace ? s.location! : null;
    code = s.code;
    if (loc == null) {
      if (s.adoptable) {
        if (_targetId == null) return fail(t('put.tag_place_first', {'code': code}));
        return unawaited(_adoptTag(code, manual)); // asked after the scan step, not under its busy bar
      }
      if (!s.isTag) {
        // a second piece of the same item (two buckets with one code): the count already holds all of it
        if (s.itemIds.contains(row.itemId)) {
          return warn(t('put.same_item', {'qty': _qty.text, 'uom': row.uom}));
        }
        return fail(t('pick.unknown_place', {'code': code}));
      }
      if (s.kind == 'bad_tag') return fail(t('put.unknown_tag', {'code': code}));
      if (_targetId == null) return fail(t('put.tag_place_first', {'code': code}));
      _newTag = code;
      _adopt = false;
      _manual = _manual || manual;
      _stage = PutStage.qty;
      return ok();
    }
    if (loc['kind'] == 'tag' && loc['tag_item_id'] != row.itemId) {
      return fail(t('put.tag_other_item', {'code': code}));
    }
    if (loc['location_id'] == row.locationId) return fail(t('put.same_place'));
    _targetId = loc['location_id'] as int;
    _targetCode = code;
    _targetKind = loc['kind'] as String?;
    _newTag = null;
    _adopt = false;
    _manual = _manual || manual;
    _stage = PutStage.qty;
    ok();
  }

  /// A code of the warehouse's label shape after a place: a new label only after a yes (A3).
  Future<void> _adoptTag(String code, bool manual) async {
    final row = _row;
    if (!await askAdopt(code) || !mounted || _row?.stockId != row?.stockId || _targetId == null) return;
    setState(() {
      _newTag = code;
      _adopt = true;
      _manual = _manual || manual;
      _stage = PutStage.qty;
    });
    ok();
  }

  /// Keypad: a smaller quantity and Enter = confirm (review v16 A2).
  @override
  void onKey(PadKey key) {
    if (!blocked && _stage == PutStage.qty && _row != null) qtyKey(key, _qty, _pressConfirm);
  }

  /// One call per scan: the server says what the code is (review v19 H1, M7).
  Future<Scanned> _scan(String code, String context) => scanHere(_get, code, context: context);

  Future<void> _pressConfirm() async {
    if (!pressMeantOld(_qty)) await _confirm();
  }

  Future<void> _confirm() async {
    if (_rowOld && !await _rowRead()) return;
    final row = _row!;
    final q = parseQty(_qty.text);
    if (q == null) return fail(t('pick.bad_qty'));
    // more than lies free on the row: the server refuses it — said here, never kept in the queue (putaway monkey)
    if (q > (num.tryParse(row.qty) ?? 0) + 0.0005) return fail(t('err.insufficient_stock'));
    await _send(
      WorkStep('putaway', {
        'stock_id': row.stockId,
        'qty': qtyText(q),
        'to_location_id': _targetId,
        'tag_code': ?_newTag,
        if (_newTag != null && _adopt) 'adopt': true,
        'entry_method': _manual ? 'manual' : 'scan',
      }, item: row.itemId),
    );
  }

  Future<void> _moveTag() async {
    if (_rowOld && !await _rowRead()) return;
    await _send(WorkStep('tag_move', {'tag_code': _sourceTag, 'to_location_id': _targetId}, item: _row!.itemId));
  }

  /// The lists did not read back after a change in the queue: what is left is read before it is moved, never guessed.
  Future<bool> _rowRead() async {
    await guard(() => _readAgain(offer: false));
    if (mounted && _row == null) fail(t('err.insufficient_stock'));
    return mounted && _row != null && !_rowOld;
  }

  /// "It is full": the suggested place takes no more of the item — the next suggestion comes (Z91).
  Future<void> _full() async {
    final row = _row!;
    await guard(() async {
      if (await run(WorkStep('mark_full', {'location_id': row.suggestId, 'item_id': row.itemId})) == null) return;
      await _afterFull(row);
    });
  }

  /// After "it is full" (also its retry, review v19 V9): the lists and the chosen row with its next suggestion.
  Future<void> _afterFull(PutRow row) async {
    final place = row.suggestCode;
    final rows = _placeId != null ? await _rowsAt(_placeId!) : await _rampRows();
    if (_placeId != null) {
      _placeRows = rows;
    } else {
      _ramp = rows;
    }
    final again =
        rows.where((r) => r.stockId == row.stockId).firstOrNull ??
        (await _rowsOf({
          'location_id': ?_placeId,
          'item_id': [row.itemId],
        })).where((r) => r.stockId == row.stockId).firstOrNull;
    if (again != null) {
      final before = _changes, held = await _hold(again);
      if (_row?.stockId == row.stockId) {
        _update(held);
        await _followSince(before);
      }
    } else {
      // a colleague took all of it meanwhile: the form went on offering it (putaway monkey, seed 701525)
      await _follow();
      if (mounted && _row == null) return fail(t('err.insufficient_stock'));
    }
    if (mounted) warn(t('put.marked_full', {'place': place}));
  }

  Future<List<PutRow>> _rampRows() async {
    final r = await _get('/v1/work/putaway', {});
    return _lessQueued([for (final x in r['rows'] as List) PutRow.fromJson(x as Map<String, dynamic>)]);
  }

  Future<void> _send(WorkStep step) async {
    Map<String, dynamic>? r;
    final row = _row!;
    final doc = _docOf(step);
    // onto a ramp, or onto the place the goods lie on (out of a tag): a list of the screen gains a row it cannot
    // foretell — such a move needs the server (putaway monkey)
    final here = _targetKind == 'receiving' || (_targetCode != null && _targetCode == _row?.placeCode);
    await guard(() async => r = _foretold(step) && !here
        ? await runQueued(step, doc, label: _label(step))
        : await runAfterQueue(step, doc, label: _label(step)));
    // the copy of the ramp kept on the device does not foretell the new row either: kept again with the next reading
    if (r != null && (here || !_foretold(step)) && mounted) unawaited(App.of(context).session.kept.drop(_listDoc));
    if (r != null && mounted) await _after(step, row, queued: r!['queued'] == true);
    if (r == null && heldBack != null && mounted) setState(letGo); // an older step did it: chosen again from what is left
  }

  /// B2 offline: the steps of one stock row (or one tag) in the queue of the device.
  static String _docOf(WorkStep s) => s.command == 'tag_move' ? 'tag:${s.args['tag_code']}' : 'stock:${s.args['stock_id']}';

  /// Design 20, 4.1: a move to a scanned known place is foretold (the stock goes from the source to the place); a new
  /// label (adopt) needs the server.
  static bool _foretold(WorkStep s) =>
      (s.command == 'putaway' || s.command == 'tag_move') && s.args['to_location_id'] != null && s.args['adopt'] != true;

  String _label(WorkStep s) {
    final to = _newTag ?? _targetCode ?? '';
    if (s.command == 'tag_move') return '${s.args['tag_code']} → $to';
    final row = _row;
    return '${formatQty('${s.args['qty']}')} ${row?.uom ?? ''} · ${row?.sku ?? ''} · ${row?.placeCode ?? ''} → $to';
  }

  /// The moves of the queue are done here, though the server has not got them: their stock shrinks or goes from the
  /// lists (a reload never offers the same move a second time).
  List<PutRow> _lessQueued(List<PutRow> rows) => _less(rows, [for (final q in waitingOf(null)) q.step]);

  /// [rows] without the moves [steps] (only once each: rows already less some moves lose only the new ones).
  static List<PutRow> _less(List<PutRow> rows, Iterable<WorkStep> steps) {
    final moved = <int, num>{}, tags = <String>{};
    for (final s in steps) {
      final a = s.args;
      if (s.command == 'putaway' && a['stock_id'] is int) {
        moved[a['stock_id'] as int] = (moved[a['stock_id']] ?? 0) + (num.tryParse('${a['qty']}') ?? 0);
      } else if (s.command == 'tag_move') {
        tags.add('${a['tag_code']}');
      }
    }
    if (moved.isEmpty && tags.isEmpty) return rows;
    return [
      for (final r in rows)
        if (!(r.isTag && tags.contains(r.locationCode)))
          if (moved[r.stockId] == null)
            r
          else if ((num.tryParse(r.qty) ?? 0) - moved[r.stockId]! > 0.0005)
            PutRow.fromJson({...r.json, 'qty': (num.tryParse(r.qty) ?? 0) - moved[r.stockId]!, 'allocated_qty': 0}),
    ];
  }

  /// The lists did not load, or a written move was not read back (V9): the error keeps "Retry", which reads again
  /// (putaway monkey: an empty ramp in red without a way to read it).
  @override
  bool get canReload => (_stale || _ramp == null) && !busy;

  @override
  Future<void> retry() async {
    final step = pending;
    if (step != null && step.command == 'mark_full') {
      final row = _row;
      await guard(() async {
        if (await run(step) == null) return;
        row != null ? await _afterFull(row) : await _reload();
      });
    } else if (step != null) {
      await _send(step);
    } else if (_stale) {
      await guard(_readAgain);
    } else if (_ramp == null) {
      await guard(_loadRamp);
    }
  }

  Future<void> _after(WorkStep step, PutRow row, {bool queued = false}) async {
    final place = _newTag ?? _targetCode ?? '';
    final text = step.command == 'tag_move'
        ? t('put.tag_done', {'tag': _sourceTag, 'place': place})
        : t('put.done', {'qty': step.args['qty'], 'uom': row.uom, 'place': place});
    if (queued) {
      // B2: kept in the queue — the lists of the screen lose the move here, nothing is read from the server
      setState(() {
        if (_placeId != null) {
          _clearRow();
          _placeRows = _less(_placeRows, [if (!isRead(step)) step]);
          _stage = PutStage.item;
          if (_placeRows.isEmpty) _toSource();
        } else {
          _toSource();
        }
        if (_ramp != null) _ramp = _less(_ramp!, [if (!isRead(step)) step]);
      });
      if (_ramp == null) {
        // the ramp has not loaded yet (a tag or a place was scanned without it): not read is not empty — it is read now,
        // and when that is lost the error keeps "Retry" (putaway monkey, seed 748774)
        await _loadRamp();
        if (!mounted || _ramp == null) return;
      }
      return ok(text);
    }
    // AI review v19 V9: the move is written — the form goes at once, the old lists with it; a failed read after
    // it only offers reading again ("Retry"), never a second move of the same count
    setState(() {
      if (_placeId != null) {
        _clearRow();
        _placeRows = const [];
        _stage = PutStage.item;
      } else {
        _toSource();
      }
      _ramp = const [];
      _stale = true;
    });
    await guard(_readAgain);
    if (mounted && error == null) ok(text);
  }

  /// A colleague took the goods meanwhile: the server refused the move, the list must not offer what is not there any
  /// more (simulator with a colleague, review v20). The error stays; the row chosen shows what is left, or goes.
  @override
  Future<void> onRejected(ApiException e) async {
    if (e.code == 'insufficient_stock' || e.code == 'not_found') await _takenByOthers();
  }

  Future<void> _takenByOthers() async {
    try {
      await _reload();
      await _follow(offer: true);
      if (mounted && _row != null) qtyReplaced(_qty);
    } on ApiException {
      _stale = true; // the lists were not read: "Retry" reads them
      _rowOld = _row != null;
    }
  }

  /// The row taken as the lists just read have it: a colleague took from it, or a move of the queue was refused or sent
  /// again (review run 348: the form went on offering 10 with 4 of them on their way). Nothing left = the form goes.
  /// [offer]: see [_update].
  Future<void> _follow({bool? offer}) async {
    final row = _row, place = _placeId;
    if (row == null) return;
    if (pending != null) {
      _rowOld = true; // a step without an answer keeps its form; what is left is read before the next one
      return;
    }
    bool same(PutRow r) => r.stockId == row.stockId;
    final rows = place != null ? _placeRows = await _rowsAt(place) : _ramp!;
    var left = rows.where(same).firstOrNull;
    if (left == null && (place != null || !_onRamp.contains(row.stockId))) {
      left = (await _rowsOf({'location_id': ?place, 'item_id': [row.itemId]})).where(same).firstOrNull;
      if (left == null && place == null && row.isTag) { // a tag scanned elsewhere than on the ramp
        left = (await _stock({'tag_code': row.locationCode}))
            .where((r) => same(r) && r.placeCode == row.placeCode).firstOrNull;
      }
    }
    if (!mounted || _row?.stockId != row.stockId) return;
    setState(() {
      if (left != null) {
        _update(PutRow.fromJson({...left.json, 'suggestion': row.json['suggestion']}), offer: offer);
      } else if (_placeRows.isNotEmpty) {
        _clearRow();
        _stage = PutStage.item;
      } else {
        _toSource();
      }
    });
  }

  /// [now] in place of the row taken. Its quantity is offered when the person typed no other one ([offer] null), always
  /// (true) or never (false: the person has just confirmed what the field says).
  void _update(PutRow now, {bool? offer}) {
    final untouched = _qty.text == _row!.qty;
    _row = now;
    _rowOld = false;
    if (!(offer ?? untouched)) return;
    final grew = (num.tryParse(now.qty) ?? 0) > (num.tryParse(_qty.text) ?? 0);
    suggestQty(_qty, now.qty);
    if (grew) qtyReplaced(_qty); // a press on its way meant the smaller quantity shown before
  }

  /// The row taken, for the simulator.
  @visibleForTesting
  PutRow? get taken => _row;

  Future<void> _readAgain({bool? offer}) async {
    try {
      await _reload();
      await _follow(offer: offer);
    } catch (_) {
      _rowOld = _row != null;
      rethrow;
    }
    if (_placeId != null && _placeRows.isEmpty) _toSource();
    _stale = false;
  }

  Future<void> _reload() async {
    final r = await _lists();
    final rows = [for (final x in r['rows'] as List) PutRow.fromJson(x as Map<String, dynamic>)];
    _onRamp = {for (final x in rows) x.stockId};
    _ramp = _lessQueued(rows);
    _carts = (r['carts'] as List).cast<Map<String, dynamic>>();
    if (fromKept == null) learnCodes(_get, r['codes']);
    if (_placeId != null && _stage == PutStage.item) _placeRows = await _rowsAt(_placeId!);
  }

  Future<void> _batch() async {
    await Navigator.of(context).push(MaterialPageRoute<void>(builder: (_) => const TagStoreScreen()));
    if (mounted) await guard(_loadRamp);
  }

  void _cancel() => setState(() {
        error = null;
        if (_place != null) {
          _clearRow();
          _stage = PutStage.item;
        } else {
          _toSource();
        }
      });

  String _prompt() => switch (_stage) {
        PutStage.source => t('put.scan_source'),
        PutStage.item => t('put.scan_item', {'place': _place}),
        PutStage.target => t('put.scan_target'),
        PutStage.qty => t('put.check_qty'),
      };

  ScanBar _scanBar() => switch (_stage) {
        PutStage.source => ScanBar(
            prompt: _prompt(), kind: ScanKind.article, label: t('scan.l.any'),
            title: t('put.l.from_ramp'), hint: t('put.hint_source')),
        PutStage.item => ScanBar(
            prompt: _prompt(), kind: ScanKind.article, title: t('put.l.item_at', {'place': _place})),
        PutStage.target => ScanBar(
            prompt: _prompt(), kind: ScanKind.location, label: t('scan.l.any'),
            title: t('put.l.target'), hint: t('put.hint_target')),
        PutStage.qty => ScanBar(
            prompt: _prompt(), kind: ScanKind.count, label: t('scan.l.check'),
            title: t('pick.and_confirm'), hint: t('recv.hint_qty')),
      };

  /// Back with a scanned source (and target, count) asks before it drops them (#2 A28): nothing is written yet. A step
  /// waiting for its answer is kept on leaving (S6), so it does not ask then.
  bool get _unsaved => _row != null && pending == null;

  Future<void> _leave() async {
    final drop = await askYesNo(t('put.leave_q', {'sku': _row?.sku ?? ''}), icon: Icons.delete_outline, careful: true,
        detail: t('put.leave_detail'), yes: t('iss.leave_yes'), no: t('iss.leave_no'));
    if (drop != true || !mounted) return;
    setState(_toSource);
    Navigator.pop(context);
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final row = _row;
    return PopScope(
      canPop: !_unsaved,
      onPopInvokedWithResult: (didPop, _) {
        if (!didPop && !busy) _leave();
      },
      child: WorkScaffold(
      title: t('put.title'),
      busy: busy,
      error: error,
      actions: [
        if (_stage == PutStage.source)
          IconButton(
              tooltip: t('common.refresh'),
              icon: const Icon(Icons.refresh),
              onPressed: busy ? null : () => guard(_loadRamp)),
        if (_stage == PutStage.item)
          IconButton(key: const Key('put.back'), icon: const Icon(Icons.close), onPressed: () => setState(_toSource)),
      ],
      messages: messages(theme),
      scanBar: _scanBar(),
      body: ListView(
        padding: const EdgeInsets.all(StowSizes.screenPadding),
        children: [if (row != null) _move(row) else ..._list()],
      ),
      secondary: [
        // several pieces to one place: the place first, then each piece's sticker (the former tile, 21.12.)
        if (_stage == PutStage.source &&
            App.of(context).session.can('tag_move') &&
            App.of(context).session.batchMove != 'off')
          OutlinedButton.icon(
            key: const Key('put.batch'),
            onPressed: blocked ? null : _batch,
            icon: const Icon(Icons.inventory_2_outlined),
            label: Text(t('put.batch')),
          ),
        if (row != null)
          OutlinedButton.icon(
            key: const Key('put.cancel'),
            onPressed: blocked ? null : _cancel,
            icon: const Icon(Icons.close),
            label: Text(t('put.cancel')),
          ),
        if (row != null && row.suggestId != null && _targetId == null && App.of(context).session.can('mark_full'))
          OutlinedButton(
            key: const Key('put.full'),
            onPressed: blocked ? null : _full,
            child: Text(t('put.full')),
          ),
        if (row != null && _stage == PutStage.qty && _sourceTag != null && _newTag == null &&
            App.of(context).session.can('tag_move'))
          OutlinedButton(
            key: const Key('put.whole_tag'),
            onPressed: blocked ? null : _moveTag,
            child: Text(t('put.whole_tag', {'tag': _sourceTag}), textAlign: TextAlign.center),
          ),
      ],
      primary: row != null && _stage == PutStage.qty
          ? FilledButton.icon(
              key: const Key('put.confirm'),
              onPressed: blocked ? null : _pressConfirm,
              icon: const Icon(Icons.check),
              label: ListenableBuilder(
                listenable: _qty,
                builder: (_, _) => Text(t('pick.confirm_qty', {'qty': _qty.text, 'uom': row.uom}),
                    overflow: TextOverflow.ellipsis),
              ),
            )
          : null,
      ),
    );
  }

  List<Widget> _list() {
    final rows = _place != null ? _placeRows : (_ramp ?? const <PutRow>[]);
    final c = context.stowColors;
    final muted = Theme.of(context).colorScheme.onSurfaceVariant;
    return [
      if (_place == null && _carts.isNotEmpty) ...[
        ListHeader(t('put.carts')),
        for (final k in _carts)
          ListCard(
            key: Key('put.cart.${k['cart_location_id']}'),
            onTap: blocked ? null : () => guard(() => _fromPlace(k['cart_location_id'] as int, '${k['cart_code']}')),
            trailing: Icon(Icons.shopping_cart, size: 34, color: c.location),
            child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Text('${k['cart_code']}', style: monoStyle(context, 20, c.locationText)),
              Text(t('put.cart_row', {'n': k['item_count']}), style: const TextStyle(fontSize: 16)),
            ]),
          ),
      ],
      if (_place != null) ListHeader(t('put.from_place', {'place': _place})),
      if (_place == null && rows.isNotEmpty) ListHeader('${t('put.on_ramp')} · ${rows.first.placeCode}'),
      if (_place == null && _ramp != null && !_stale && rows.isEmpty)
        EmptyState(icon: Icons.forklift, title: t('put.ramp_empty')),
      for (final r in rows)
        ListCard(
          key: Key('put.row.${r.stockId}'),
          onTap: blocked ? null : () => guard(() => _take(r, manual: true)), // not scanned = typed by hand
          trailing: QtyHero(r.qty, r.uom, size: 34),
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(r.sku, style: monoStyle(context, 20, context.stowColors.articleText)),
            Text(r.itemName, maxLines: 1, overflow: TextOverflow.ellipsis, style: const TextStyle(fontSize: 16)),
            if (r.isTag) Text(r.locationCode, style: TextStyle(fontSize: 14, color: muted)),
            if (r.suggestCode != null)
              Text('→ ${r.suggestPlace}', key: Key('put.row_to.${r.stockId}'),
                  style: monoStyle(context, 16, c.locationText)),
            if (r.holdCode != null)
              Row(children: [
                Icon(Icons.block, size: 18, color: c.error),
                const SizedBox(width: 4),
                Flexible(child: Text(t('put.on_hold', {'hold': r.holdCode}),
                    style: TextStyle(fontSize: 14, fontWeight: FontWeight.w700, color: c.error))),
              ]),
            if (r.erpPending)
              Row(children: [
                Icon(Icons.hourglass_top, size: 18, color: c.warn),
                const SizedBox(width: 4),
                Flexible(child: Text(t('put.erp_pending'),
                    style: TextStyle(fontSize: 14, fontWeight: FontWeight.w700, color: c.warn))),
              ]),
          ]),
        ),
    ];
  }

  Widget _move(PutRow row) {
    final c = context.stowColors;
    return TaskCard(children: [
      Row(children: [
        Icon(Icons.check_circle, size: 30, color: c.done),
        const SizedBox(width: 10),
        Expanded(
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(row.sku, key: const Key('put.sku'), style: monoStyle(context, 26, context.stowColors.articleText)),
            Text(row.itemName, style: const TextStyle(fontSize: 18)),
          ]),
        ),
      ]),
      if (row.holdCode != null)
        Text(t('put.on_hold', {'hold': row.holdCode}), style: TextStyle(color: c.error, fontWeight: FontWeight.w700)),
      const SizedBox(height: 8),
      Row(children: [
        Icon(Icons.logout, size: 24, color: Theme.of(context).colorScheme.onSurfaceVariant),
        const SizedBox(width: 10),
        Expanded(child: Text(t('put.from', {'place': _sourceTag ?? row.locationCode}),
            style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w600))),
      ]),
      if (_targetId == null) ...[
        const SizedBox(height: 12),
        Text(
          row.suggestCode == null ? t('put.no_place') : t('put.go_to', {'place': row.suggestPlace}),
          key: const Key('put.suggestion'),
          style: monoStyle(context, row.suggestCode == null ? 18 : 28, c.locationText),
        ),
        if (row.others.isNotEmpty)
          Padding(
            padding: const EdgeInsets.only(top: 6),
            child: Text(t('put.others', {'places': row.others.join(', ')}), style: const TextStyle(fontSize: 16)),
          ),
      ],
      const SizedBox(height: 12),
      ScanFocus(
        active: _stage == PutStage.target,
        color: c.location,
        child: checkLine(_targetId != null,
            _targetCode == null ? t('put.scan_target') : t('put.to', {'place': _targetCode})),
      ),
      if (_newTag != null) checkLine(true, t('put.new_tag', {'tag': _newTag})),
      if (_stage == PutStage.qty) ...[
        const Divider(height: 28),
        FieldLabel(t('pick.l.qty'), align: TextAlign.center),
        const SizedBox(height: 8),
        QtyField(controller: _qty, uom: row.uom, fieldKey: const Key('put.qty')),
      ],
      const SizedBox(height: 16),
      StepBar(current: _stage == PutStage.target ? c.locationText : null, steps: [
        (t('pick.l.item'), StepMark.done),
        (t('put.step.target'), _targetId != null ? StepMark.done : StepMark.current),
        (t('put.step.confirm'), _stage == PutStage.qty ? StepMark.current : StepMark.todo),
      ]),
    ]);
  }
}
