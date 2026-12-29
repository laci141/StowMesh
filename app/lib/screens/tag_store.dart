import 'dart:async';

import 'package:flutter/material.dart';

import '../api.dart';
import '../app_scope.dart';
import '../code_kind.dart';
import '../scan.dart';
import '../step_queue.dart';
import '../steps.dart';
import '../theme/activity.dart';
import '../theme/stow_theme.dart';
import '../widgets/scan_bar.dart';
import '../widgets/stow_ui.dart';
import '../widgets/work_steps.dart';
import 'new_goods.dart';

/// One stored piece: a tag, or (item = true) a row of an item without a tag — then [tag] is "qty uom · from".
/// [step] = the id of the step that moved it (null = it lay here already).
typedef StoredTag = ({String tag, String sku, String name, String place, bool moved, bool item, String? step});

/// Storing tagged goods on a place: scan the place once, then every tag lying there — each scan moves the whole tag
/// (its stock and reservations go with it). The place stays until another place is scanned. Tags are recognised by
/// the server (/v1/locations kind tag), so also codes taken over from another system (Z72), not only TG….
class TagStoreScreen extends StatefulWidget {
  const TagStoreScreen({super.key});

  @override
  State<TagStoreScreen> createState() => _TagStoreScreenState();
}

class _TagStoreScreenState extends State<TagStoreScreen> with ScanListener, WorkSteps {
  ({int id, String code})? _place;
  Map<String, dynamic>? _pendingTag; // the tag of the step waiting for "Retry"
  String? _note; // the typed code was corrected (O/0, I/1) — said with the result
  final List<StoredTag> _done = [];
  final List<StoredTag> _notThrough = []; // listed here before their step went to "Not through"
  // Z82: a tag that left the warehouse (issued) and was found on a shelf again — put it back on the place
  Map<String, dynamic>? _issued;
  Map<String, dynamic>? _row; // a ramp row of more pieces waiting for its count (A1)
  final _qty = TextEditingController();

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    watchRefusalsOf((doc) => doc.startsWith('tag:') || doc.startsWith('stock:'), _listThrough);
    if (_queue == null) (_queue = App.of(context).session.queue).sentListeners.add(_written);
  }

  StepQueue? _queue;

  /// The server has a step that ended in "Not through" here after all - its answer was on the way when it was set aside,
  /// or it was dropped and written before that: the goods are stored, nothing waits any more (review v22 A26).
  void _written(QueuedStep q, Map<String, dynamic> r) {
    final id = q.step.command != StepQueue.dropCommand
        ? q.step.id
        : (r['status'] == 'written' ? q.step.args['dropped_step'] : null);
    if (id != null && mounted && _notThrough.any((d) => d.step == id)) setState(() => _back((d) => d.step == id));
    // the screen was left before the answer to its move, the counted row was read before that move: scanned again
    final row = _row, a = q.step.args;
    if (mounted && !busy && row != null && q.doc.startsWith('step:') && q.step.command == 'putaway' && a['stock_id'] == row['stock_id']) {
      setState(() => _row = null);
      fail(t(r['queued'] == true ? 'offline.older_first' : 'offline.older_written',
          {'label': '${formatQty('${a['qty']}')} ${row['uom'] ?? ''} · ${row['sku']}'}));
    }
  }

  void _back(bool Function(StoredTag d) which) {
    final back = [for (final d in _notThrough) if (which(d)) d];
    _notThrough.removeWhere(back.contains);
    for (final d in back) {
      if (d.item || !_done.any((x) => !x.item && x.tag == d.tag)) _done.insert(0, d); // else it was moved again since
    }
  }

  @override
  void dispose() {
    _queue?.sentListeners.remove(_written);
    _qty.dispose();
    super.dispose();
  }

  /// A move kept in the queue that ended in "Not through" is not stored here: it leaves the list, and comes back when
  /// the person sends it again (tag store monkey with outages, seeds 561826 and 562129: the list kept its green check).
  Future<void> _listThrough() async {
    refusalUnread = false; // the series reads the stock with every scan, it shows no list that could be old
    final steps = App.of(context).session.queue.steps;
    final refused = {for (final q in steps) if (q.refused != null) q.step.id};
    final waiting = {for (final q in steps) if (q.refused == null) q.step.id};
    setState(() {
      _back((d) => waiting.contains(d.step));
      _notThrough.addAll(_done.where((d) => refused.contains(d.step)));
      _done.removeWhere((d) => refused.contains(d.step));
    });
  }

  Future<Map<String, dynamic>> _get(String path, Map<String, Object?> query) =>
      withSession(context, (s) => s.api!.get(path, token: s.token, query: query));

  @override
  void onScan(Scan scan) {
    if (blocked) return;
    FocusManager.instance.primaryFocus?.unfocus();
    guard(() => _scan(scan.code.trim(), typed: scan.manual));
  }

  /// Keypad while a found tag or a ramp row waits: the quantity and Enter = put it back / move it.
  @override
  void onKey(PadKey key) {
    if (blocked) return;
    if (_issued != null) return qtyKey(key, _qty, _return);
    if (_row != null) qtyKey(key, _qty, _moveTyped);
  }

  /// GET /v1/locations; without the network the place or tag from the codes of the warehouse kept on the device (B2).
  Future<Map<String, dynamic>> _locations(String code, bool typed) async {
    final s = App.of(context).session;
    Map<String, dynamic> kept(Scanned k) =>
        {'rows': [k.location], 'code': k.code, 'corrected_from': null, 'issued': null, 'offline': true};
    if (s.codes.serverLost) {
      final k = s.codes.read(code, s.scanWarehouseId);
      if (k != null && k.isPlace) return kept(k);
    }
    try {
      final r = await _get('/v1/locations', {'code': code, if (typed) 'typed': 'true'});
      s.codes.serverLost = false;
      return r;
    } on ApiException catch (e) {
      if (!e.isNetwork || !mounted) rethrow;
      s.codes.serverLost = true;
      final k = s.codes.read(code, s.scanWarehouseId);
      if (k == null) throw ApiException(0, 'offline_code', e.message);
      if (!k.isPlace) rethrow; // an item needs the lists of the server (what lies where)
      return kept(k);
    }
  }

  Future<void> _scan(String code, {bool typed = false}) async {
    final r = await _locations(code.toUpperCase(), typed); // an item is asked as scanned: an SKU may be Skrutka-M8 (v20 A28)
    final loc = (r['rows'] as List).cast<Map<String, dynamic>>().firstOrNull;
    final issued = r['issued'] as Map<String, dynamic>?;
    final found = '${r['code'] ?? code.toUpperCase()}';
    _note = r['corrected_from'] != null ? t('ts.corrected', {'typed': code, 'code': found}) : null;
    setState(() => _issued = _row = null); // another scan leaves a found tag or a counted row waiting
    if (issued != null) {
      final place = _place;
      if (place == null) return fail(t('ts.place_first', {'code': found}));
      suggestQty(_qty, formatQty('${issued['qty']}'));
      setState(() => _issued = issued);
      return warn(_withNote(t('ts.issued_q', {'tag': found, 'place': place.code})));
    }
    if (loc == null) return _notTag(code);
    if (loc['kind'] != 'tag') {
      final place = (id: loc['location_id'] as int, code: found);
      // review v19 V4: a corrected place becomes the target of every next tag only after a yes
      if (r['corrected_from'] != null) return unawaited(_placeCorrected(place, code));
      setState(() => _place = place);
      return ok(_note);
    }
    final place = _place;
    if (place == null) return fail(t('ts.place_first', {'code': found}));
    // B2: the tag lies where its last move still waiting in the queue takes it; the codes of the warehouse kept on the
    // device know what a tag is, not where it lies now (design 20, chapter 5) — without the network the move goes,
    // the server knows (tag store monkey with outages: a tag moved meanwhile was "already here" by the old codes)
    final waiting = waitingOf('tag:$found').where((q) => q.step.command == 'tag_move').lastOrNull;
    final at = waiting != null ? waiting.step.args['to_location_id'] : (r['offline'] == true ? null : loc['parent_id']);
    // its move still waits: the row keeps the step, it leaves the list when the step ends in "Not through" (seed 363513)
    if (at == place.id) return _stored(loc, place.code, moved: false, step: waiting?.step.id);
    // review v19 V4: a code corrected by the server (O/0, I/1) moves a whole tag only after the person says it is it
    if (r['corrected_from'] != null) return unawaited(_moveCorrected(loc, found, code, place));
    _pendingTag = loc;
    await _send(WorkStep('tag_move', {'tag_code': found, 'to_location_id': place.id}, item: loc['tag_item_id'] as int?));
  }

  /// Asked after the scan step, not under its busy bar.
  Future<void> _placeCorrected(({int id, String code}) place, String typed) async {
    final yes = await askYesNo(
      t('ts.place_corrected_q', {'code': place.code, 'typed': typed}),
      icon: Icons.spellcheck,
      careful: true,
      detail: t('ts.place_corrected_detail'),
      yes: t('ts.place_corrected_yes', {'code': place.code}),
    );
    if (!mounted) return;
    if (yes == false) return guard(() => _notTag(typed)); // #2 A2: not that place — the code as scanned
    if (yes != true) return;
    setState(() => _place = place);
    ok(_note);
  }

  /// Asked after the scan step, not under its busy bar.
  Future<void> _moveCorrected(
    Map<String, dynamic> loc,
    String found,
    String typed,
    ({int id, String code}) place,
  ) async {
    final yes = await askYesNo(
      t('ts.corrected_q', {'code': found, 'typed': typed}),
      icon: Icons.spellcheck,
      careful: true,
      detail: t('ts.corrected_detail'),
      yes: t('ts.corrected_yes', {'code': found}),
    );
    if (!mounted || _place != place) return;
    if (yes == false) return guard(() => _notTag(typed)); // #2 A2: not that tag — the code as scanned
    if (yes != true) return;
    _pendingTag = loc;
    await guard(() => _send(
        WorkStep('tag_move', {'tag_code': found, 'to_location_id': place.id}, item: loc['tag_item_id'] as int?)));
  }

  /// Neither a place nor a tag: an item code (21.12.: the place once, then only codes) goes to the place, or a
  /// code the warehouse does not know is offered as new goods on this place.
  Future<void> _notTag(String code) async {
    if (isWebLink(code)) return fail(t('scan.web_link'));
    final r = await _get('/v1/items', {'code': code});
    final items = (r['rows'] as List).cast<Map<String, dynamic>>();
    if (items.isNotEmpty) return _item(code, items);
    if (!mounted) return;
    if (!App.of(context).session.can('capture_new_goods')) return fail(t('ts.unknown', {'code': code}));
    unawaited(_askNewGoods(code)); // asked after the scan step, not under its busy bar
  }

  /// An item scanned at the place takes it off the ramp only (AI review v19 #2 A1): a tag row moves as the whole tag,
  /// one piece moves at once, more pieces ask the count. Goods on a shelf are never taken by an item scan — that is
  /// Presun, where the storeman sees where from.
  Future<void> _item(String code, List<Map<String, dynamic>> items) async {
    final place = _place;
    final sku = '${items.first['sku']}';
    // B4: a warehouse moving only tags here (setting batch_move = tags) moves items in Presun
    if (!mounted) return;
    if (App.of(context).session.batchMove == 'tags') return fail(t('ts.items_off', {'sku': sku}));
    if (place == null) return fail(t('ts.place_first', {'code': sku}));
    final ids = [for (final i in items) i['item_id'] as int];
    final away = [
      for (final s in _free((await settled(null, () => _get('/v1/work/putaway', {'item_id': ids})))['rows'] as List))
        if (s['place_id'] != place.id) s
    ];
    if (away.isEmpty) {
      // nothing left on the ramp: some of it here already = the second bucket of a row moved whole (Dielňa 21.12.);
      // on a shelf it is only said where it lies
      final rows = <Map<String, dynamic>>[];
      for (final id in ids) {
        rows.addAll(_free((await settled(null, () => _get('/v1/stock', {'item_id': id, 'limit': 200})))['rows'] as List));
      }
      if (rows.isEmpty) return fail(t('ts.item_nowhere', {'sku': sku}));
      if (rows.any((s) => s['place_id'] == place.id)) return ok(t('ts.item_already', {'sku': sku, 'place': place.code}));
      final codes = {for (final s in rows) '${s['place_code']}'};
      return fail(t('ts.item_on_shelf', {'sku': sku, 'places': codes.take(5).join(', ')}));
    }
    final places = {for (final s in away) '${s['place_code']}'};
    if (places.length > 1) return fail(t('ts.item_places', {'sku': sku, 'places': places.take(5).join(', ')}));
    // S5: two tags of the item on one ramp hold other quantities — the scan of the item says not which one is held
    final tags = {
      for (final s in away)
        if (s['location_kind'] == 'tag') '${s['location_code']}',
    };
    if (tags.isNotEmpty && away.length > 1) {
      return fail(t('ts.item_tags', {'sku': sku, 'tags': tags.take(5).join(', ')}));
    }
    final s = away.first;
    if (s['location_kind'] == 'tag') {
      _pendingTag = {'code': s['location_code'], 'tag_sku': s['sku'], 'tag_item_name': s['item_name']};
      return _send(WorkStep('tag_move', {'tag_code': s['location_code'], 'to_location_id': place.id},
          item: s['item_id'] as int?));
    }
    if ((s['free'] as num) == 1) return _moveRow(s, 1, place);
    _qty.clear();
    setState(() => _row = s);
    warn(t('ts.row_q', {'sku': sku, 'qty': formatQty('${s['free']}'), 'uom': '${s['uom'] ?? ''}'}));
  }

  /// The count typed for the ramp row and Enter or MOVE.
  Future<void> _moveTyped() async {
    final s = _row, place = _place;
    if (s == null || place == null) return;
    final q = parseQty(_qty.text);
    if (q == null || q <= 0) return fail(t('pick.bad_qty'));
    if (q > (s['free'] as num)) {
      return fail(t('ts.row_max', {'max': formatQty('${s['free']}'), 'uom': '${s['uom'] ?? ''}'}));
    }
    await guard(() => _moveRow(s, q, place));
  }

  Future<void> _moveRow(Map<String, dynamic> s, num q, ({int id, String code}) place) async {
    _pendingTag = s;
    await _send(
      WorkStep('putaway', {
        'stock_id': s['stock_id'],
        'qty': qtyText(q),
        'to_location_id': place.id,
        'entry_method': 'scan',
      }, item: s['item_id'] as int?),
    );
  }

  /// Stock rows with something free to move, not packed in a parcel; 'free' = the quantity, 'place_id' = the place.
  /// Less what the moves still waiting in the queue take from them.
  List<Map<String, dynamic>> _free(List rows) {
    final gone = <Object?, num>{};
    for (final q in waitingOf(null)) {
      final a = q.step.args;
      if (q.step.command == 'putaway') gone[a['stock_id']] = (gone[a['stock_id']] ?? 0) + (num.tryParse('${a['qty']}') ?? 0);
    }
    return [
      for (final s in rows.cast<Map<String, dynamic>>())
        if (s['parcel_id'] == null)
          if ((num.tryParse('${s['qty']}') ?? 0) - (num.tryParse('${s['allocated_qty'] ?? 0}') ?? 0) - (gone[s['stock_id']] ?? 0)
              case final f when f > 0.0005)
            {...s, 'free': f, 'place_id': s['place_id'] ?? s['location_id']}
    ];
  }

  Future<void> _askNewGoods(String code) async {
    final yes = await askYesNo(t('recv.new_goods_q', {'code': code}), icon: Icons.add_a_photo_outlined,
        detail: t('ts.new_goods_detail'), yes: t('recv.new_goods_yes'), no: t('recv.new_goods_no'));
    if (yes != true || !mounted) return;
    final saved = await Navigator.push<Object>(
        context, stowRoute(context, (_) => NewGoodsScreen(barcode: code, place: _place)));
    if (saved is String && mounted) ok(saved);
  }

  Future<void> _return() async {
    final issued = _issued, place = _place;
    if (issued == null || place == null) return;
    final q = parseQty(_qty.text);
    if (q == null) return fail(t('pick.bad_qty'));
    final max = num.parse('${issued['qty']}');
    if (q > max) return fail(t('ts.ret_max', {'max': formatQty('${issued['qty']}'), 'uom': '${issued['uom'] ?? ''}'}));
    _pendingTag = {'code': issued['code'], 'tag_sku': issued['sku'], 'tag_item_name': issued['name']};
    await guard(() => _send(WorkStep('tag_return',
        {'tag_code': issued['code'], 'to_location_id': place.id, 'qty': qtyText(q)}, item: issued['item_id'] as int?)));
  }

  /// B2: a move without network, or whose answer is lost, goes into the queue of the device with its own id (the same
  /// documents as in Presun: one tag, one stock row), so the storeman goes on; returning an issued tag needs the
  /// server. A move of a tag (stock row) whose earlier moves still wait in the queue goes behind them, never before
  /// (tag store monkey with outages: the tag put on A-01-03 ended on NEZARADENE, where the waiting moves took it).
  Future<void> _send(WorkStep step) async {
    final a = step.args, to = _codeOf(step);
    final r = switch (step.command) {
      'tag_move' => await runQueued(step, 'tag:${a['tag_code']}', label: '${a['tag_code']} → $to'),
      'putaway' => await runQueued(step, 'stock:${a['stock_id']}',
          label: '${formatQty('${a['qty']}')} ${_pendingTag?['uom'] ?? ''} · ${_pendingTag?['sku'] ?? ''} → $to'),
      _ => await run(step, label: '${formatQty('${a['qty']}')} ${_issued?['uom'] ?? ''} · ${a['tag_code']} → $to'),
    };
    final loc = _pendingTag;
    if (r == null && heldBack != null && mounted) setState(() => _row = null); // an older step did it: scanned again from what is left
    if (r == null || loc == null || !mounted) return;
    _pendingTag = null;
    if (step.command == 'putaway') {
      setState(() => _row = null);
      return _storedItem(loc, _codeOf(step), formatQty('${step.args['qty']}'), step.id);
    }
    final back = step.command == 'tag_return';
    if (back) setState(() => _issued = null);
    _stored(loc, _codeOf(step), moved: back || r['moved'] != false, returned: back ? formatQty('${r['qty']}') : null,
        step: step.id);
  }

  String _codeOf(WorkStep step) => step.args['to_location_id'] == _place?.id ? _place!.code : '';

  String _withNote(String text) => _note == null ? text : '$_note · $text';

  void _stored(Map<String, dynamic> loc, String place, {required bool moved, String? returned, String? step}) {
    final tag = '${loc['code']}';
    setState(() {
      _done.removeWhere((d) => !d.item && d.tag == tag);
      _done.insert(0, (tag: tag, sku: '${loc['tag_sku'] ?? ''}', name: '${loc['tag_item_name'] ?? ''}',
          place: place, moved: moved, item: false, step: step));
    });
    final args = {'tag': tag, 'sku': '${loc['tag_sku'] ?? ''}', 'place': place, 'qty': returned ?? ''};
    ok(_withNote(t(returned != null ? 'ts.returned' : (moved ? 'ts.moved' : 'ts.already'), args)));
  }

  void _storedItem(Map<String, dynamic> s, String place, String qty, String step) {
    final args = {'sku': '${s['sku']}', 'qty': qty, 'uom': '${s['uom'] ?? ''}', 'from': '${s['location_code']}',
        'place': place};
    setState(() => _done.insert(0, (tag: '$qty ${args['uom']} · ${args['from']}'.trim(), sku: args['sku']!,
        name: '${s['item_name'] ?? ''}', place: place, moved: true, item: true, step: step)));
    ok(_withNote(t('ts.item_moved', args)));
  }

  /// "2022-01-20" -> "20. 1. 2022".
  static String _day(Object? iso) {
    final d = DateTime.tryParse('$iso');
    return d == null ? '${iso ?? ''}' : '${d.day}. ${d.month}. ${d.year}';
  }

  Widget _issuedCard(Map<String, dynamic> i) {
    final muted = Theme.of(context).colorScheme.onSurfaceVariant;
    final to = '${i['issued_to'] ?? ''}'.trim();
    return TaskCard(key: const Key('ts.issued'), padding: const EdgeInsets.all(14), children: [
      Text('${i['code']}', style: monoStyle(context, 20)),
      Text('${i['sku']}', key: const Key('ts.issued.sku'), style: monoStyle(context, 22, context.stowColors.articleText)),
      if ('${i['name'] ?? ''}'.isNotEmpty) Text('${i['name']}', style: const TextStyle(fontSize: 16)),
      const SizedBox(height: 6),
      Text(t('ts.issued', {'date': _day(i['issued_on']), 'qty': formatQty('${i['qty']}'), 'uom': '${i['uom'] ?? ''}'}),
          key: const Key('ts.issued.when'), style: const TextStyle(fontSize: 16, fontWeight: FontWeight.w700)),
      if (to.isNotEmpty) Text(to, style: TextStyle(fontSize: 15, color: muted)),
      const SizedBox(height: 10),
      QtyField(controller: _qty, uom: '${i['uom'] ?? ''}', fieldKey: const Key('ts.qty'), small: true, min: 1,
          max: num.tryParse('${i['qty']}')),
    ]);
  }

  Widget _rowCard(Map<String, dynamic> s) {
    final muted = Theme.of(context).colorScheme.onSurfaceVariant;
    return TaskCard(
      key: const Key('ts.row'),
      padding: const EdgeInsets.all(14),
      children: [
        Text('${s['sku']}', style: monoStyle(context, 22, context.stowColors.articleText)),
        if ('${s['item_name'] ?? ''}'.isNotEmpty) Text('${s['item_name']}', style: const TextStyle(fontSize: 16)),
        Text(
          t('ts.row_from', {
            'qty': formatQty('${s['free']}'),
            'uom': '${s['uom'] ?? ''}',
            'from': '${s['location_code']}',
          }),
          style: TextStyle(fontSize: 15, color: muted),
        ),
        const SizedBox(height: 10),
        QtyField(
          controller: _qty,
          uom: '${s['uom'] ?? ''}',
          fieldKey: const Key('ts.row_qty'),
          small: true,
          min: 1,
          max: s['free'] as num,
        ),
      ],
    );
  }

  @override
  Future<void> retry() async {
    final step = pending;
    if (step != null) await guard(() => _send(step));
  }

  /// A ramp row waiting for its count or a found tag waiting to be put back: Back asks before it drops it (#2 A28).
  /// The moved tags are written already; a step waiting for its answer is kept on leaving (S6).
  bool get _unsaved => (_row != null || _issued != null) && pending == null;

  Future<void> _leave() async {
    final sku = '${_row?['sku'] ?? _issued?['sku'] ?? ''}';
    final drop = await askYesNo(t('put.leave_q', {'sku': sku}), icon: Icons.delete_outline, careful: true,
        detail: t('put.leave_detail'), yes: t('iss.leave_yes'), no: t('iss.leave_no'));
    if (drop != true || !mounted) return;
    setState(() {
      _row = null;
      _issued = null;
    });
    Navigator.pop(context);
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final muted = theme.colorScheme.onSurfaceVariant;
    final place = _place;
    final here = [for (final d in _done) if (d.place == place?.code) d];
    return PopScope(
      canPop: !_unsaved,
      onPopInvokedWithResult: (didPop, _) {
        if (!didPop && !busy) _leave();
      },
      child: WorkScaffold(
      title: t('ts.title'),
      busy: busy,
      error: error,
      messages: messages(theme),
      strip: place == null
          ? null
          : InfoStrip(
              icon: Icons.shelves,
              iconColor: context.stowColors.locationText,
              child: Text(place.code, key: const Key('ts.place'),
                  style: monoStyle(context, 22, context.stowColors.locationText)),
            ),
      scanBar: place == null
          ? ScanBar(prompt: t('ts.scan_place'), kind: ScanKind.location)
          : ScanBar(prompt: t('ts.scan_tag', {'place': place.code}), kind: ScanKind.article, label: t('scan.l.any'),
              title: t('ts.l.tags'), hint: t('ts.hint_tag')),
      body: ListView(
        padding: const EdgeInsets.all(StowSizes.screenPadding),
        children: [
          if (_issued != null) ...[_issuedCard(_issued!), const SizedBox(height: 12)],
          if (_row != null) ...[_rowCard(_row!), const SizedBox(height: 12)],
          if (place == null) EmptyState(icon: Icons.shelves, title: t('ts.intro')),
          if (place != null) ListHeader(t('ts.here', {'place': place.code, 'n': '${here.length}'})),
          for (final (i, d) in here.indexed)
            ListCard(
              key: Key(d.item ? 'ts.item.${d.sku}.${here.length - i}' : 'ts.tag.${d.tag}'),
              trailing: Icon(d.moved ? Icons.check_circle : Icons.check_circle_outline,
                  color: d.moved ? context.stowColors.done : muted),
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text(d.sku, style: monoStyle(context, 18, context.stowColors.articleText)),
                if (d.name.isNotEmpty)
                  Text(d.name, maxLines: 1, overflow: TextOverflow.ellipsis, style: const TextStyle(fontSize: 16)),
                Text(d.moved ? d.tag : '${d.tag} · ${t('ts.was_here')}', style: TextStyle(fontSize: 14, color: muted)),
              ]),
            ),
        ],
      ),
      secondary: [
        if (_issued != null)
          OutlinedButton.icon(
            key: const Key('ts.not_return'),
            onPressed: blocked ? null : () => setState(() { _issued = null; info = null; }),
            icon: const Icon(Icons.close),
            label: Text(t('ts.not_return')),
          ),
        if (_row != null)
          OutlinedButton.icon(
            key: const Key('ts.not_move'),
            onPressed: blocked
                ? null
                : () => setState(() {
                    _row = null;
                    info = null;
                  }),
            icon: const Icon(Icons.close),
            label: Text(t('ts.not_move')),
          ),
      ],
      primary: _issued != null
          ? FilledButton.icon(
              key: const Key('ts.return'),
              onPressed: blocked ? null : _return,
              icon: const Icon(Icons.assignment_return),
              label: Text(t('ts.return').toUpperCase()),
            )
          : _row != null
          ? FilledButton.icon(
              key: const Key('ts.move'),
              onPressed: blocked ? null : _moveTyped,
              icon: const Icon(Icons.move_down),
              label: Text(t('ts.move').toUpperCase()),
            )
          : null,
      ),
    );
  }
}
