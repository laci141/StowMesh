import 'package:flutter/material.dart';

import '../api.dart';
import '../app_scope.dart';
import '../scan.dart';
import '../step_queue.dart';
import '../steps.dart';
import '../strings.dart';
import '../widgets/scan_bar.dart';
import '../theme/stow_theme.dart';
import '../widgets/stow_ui.dart';
import '../widgets/work_steps.dart';
import '../theme/activity.dart';

/// One place to count (row of GET /v1/work/count).
class CountRow {
  CountRow.fromJson(Map<String, dynamic> j)
      : id = j['count_location_id'] as int,
        countId = j['count_id'] as int,
        locationId = j['location_id'] as int,
        locationCode = '${j['location_code']}',
        sku = j['scope'] == 'item' ? j['sku'] as String? : null,
        itemName = j['scope'] == 'item' ? j['item_name'] as String? : null,
        started = j['status'] == 'counting',
        uncertain = j['uncertain'] == true,
        why = j['why'] as Map<String, dynamic>?;

  final int id;
  final int countId;
  final int locationId;
  final String locationCode;
  final String? sku; // only this item is counted
  final String? itemName;
  final bool started;
  final bool uncertain; // Z81: counted twice differently by a colleague — someone else counts it
  final Map<String, dynamic>? why; // why the item is counted again: reason, by whom, at which order

  /// "After „Not found“ — J. Novak, order CV261216-P3 · Autodiely Horvath" (paper test 16.12.: a recount without a reason
  /// looked like another place).
  String? whyText(T t) {
    final w = why;
    if (w == null) return null;
    final order = w['erp_doc_no'] == null
        ? ''
        : t('count.why_order', {'no': w['erp_doc_no']}) + (w['customer'] == null ? '' : ' · ${w['customer']}');
    return t(w['reason'] == 'not_found' ? 'count.why_not_found' : 'count.why_incomplete',
            {'by': w['by'] ?? ''}) +
        (order.isEmpty ? '' : ', $order');
  }
}

/// What to count: open counting rounds by place, in the walk order. Scanning a place opens it.
class CountListScreen extends StatefulWidget {
  const CountListScreen({super.key});

  @override
  State<CountListScreen> createState() => _CountListScreenState();
}

class _CountListScreenState extends State<CountListScreen> with ScanListener, WorkSteps {
  List<CountRow>? _rows;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_rows == null && !busy) _load();
  }

  Future<void> _load() async {
    startBusy();
    try {
      final r = await loadDoc('list:count', () => withSession(context, (s) => s.api!.get('/v1/work/count', token: s.token)), again: _load);
      if (!mounted) return;
      setState(() => _rows = [for (final x in r['rows'] as List) CountRow.fromJson(x as Map<String, dynamic>)]);
    } catch (e) {
      fail(e);
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  @override
  Future<void> retry() async {}

  @override
  void onScan(Scan scan) {
    if (busy || _rows == null) return;
    final code = scan.code.trim().toUpperCase();
    final row = _rows!.where((r) => r.locationCode == code).firstOrNull;
    if (row == null) return fail(t('count.not_in_list', {'code': code}));
    _open(row, scanned: true);
  }

  Future<void> _open(CountRow row, {required bool scanned}) async {
    setState(() => error = null);
    final message = await Navigator.push<Object>(
        context, stowRoute(context, (_) => CountPlaceScreen(row: row, placeScanned: scanned)));
    if (!mounted) return;
    if (message is String) ok(message);
    if (message is GoneMeanwhile) warn(message.text);
    await guard(_load);
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final rows = _rows;
    final muted = theme.colorScheme.onSurfaceVariant;
    final c = context.stowColors;
    return WorkScaffold(
      title: t('count.title'),
      busy: busy,
      error: error,
      actions: [
        IconButton(tooltip: t('common.refresh'), icon: const Icon(Icons.refresh), onPressed: busy ? null : () => guard(_load)),
      ],
      messages: messages(theme),
      scanBar: ScanBar(prompt: t('count.scan_place'), kind: ScanKind.location, title: t('count.l.place_title')),
      body: ListView(
        padding: const EdgeInsets.all(StowSizes.screenPadding),
        children: [
          if (rows != null && rows.isEmpty) EmptyState(icon: Icons.checklist, title: t('count.empty')),
          if (rows != null && rows.isNotEmpty) ListHeader(t.n('count.n', rows.length)),
          for (final r in rows ?? const <CountRow>[])
            ListCard(
              key: Key('count.row.${r.id}'),
              onTap: busy ? null : () => _open(r, scanned: false),
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text(r.locationCode, style: monoStyle(context, 28, context.stowColors.locationText)),
                Wrap(spacing: 10, crossAxisAlignment: WrapCrossAlignment.center, children: [
                  Text(t('count.no', {'no': r.countId}), style: TextStyle(fontSize: 15, color: muted)),
                  if (r.sku != null)
                    Row(mainAxisSize: MainAxisSize.min, children: [
                      Icon(Icons.filter_alt, size: 18, color: c.articleText),
                      Text(t('count.only', {'sku': r.sku}),
                          style: TextStyle(fontSize: 15, fontWeight: FontWeight.w700, color: c.articleText)),
                    ]),
                  if (r.uncertain)
                    Row(mainAxisSize: MainAxisSize.min, children: [
                      Icon(Icons.rule, size: 18, color: c.warn),
                      Text(' ${t('count.uncertain')}',
                          style: TextStyle(fontSize: 15, fontWeight: FontWeight.w700, color: c.warn)),
                    ]),
                  if (r.started)
                    Row(mainAxisSize: MainAxisSize.min, children: [
                      Icon(Icons.pending, size: 18, color: c.warn),
                      Text(' ${t('count.started')}',
                          style: TextStyle(fontSize: 15, fontWeight: FontWeight.w700, color: c.warn)),
                    ]),
                ]),
                if (r.itemName != null && r.itemName!.isNotEmpty)
                  Text(r.itemName!, style: const TextStyle(fontSize: 17, fontWeight: FontWeight.w700)),
                if (r.whyText(t) case final why?)
                  Padding(
                    padding: const EdgeInsets.only(top: 4),
                    child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
                      Icon(Icons.info_outline, size: 18, color: muted),
                      const SizedBox(width: 4),
                      Expanded(
                          child: Text(why,
                              key: Key('count.why.${r.id}'), style: TextStyle(fontSize: 15, color: muted))),
                    ]),
                  ),
              ]),
            ),
        ],
      ),
    );
  }
}

/// An item (or a tag) of the counting round: what the system had there at the first scan, and what was entered.
class CountEntry {
  CountEntry.fromJson(Map<String, dynamic> j)
      : itemId = j['item_id'] as int,
        sku = '${j['sku']}',
        itemName = '${j['item_name'] ?? ''}',
        uom = '${j['uom'] ?? ''}',
        tagCode = j['tag_code'] as String?,
        entered = j['entered'] == true,
        counted = j['qty_counted'] == null ? null : formatQty('${j['qty_counted']}'),
        needsRecount = j['needs_recount'] == true,
        checked = j['checked'] == true;

  /// What the server answered to a count of [e] (also when the reload after it is lost, count monkey with outages).
  CountEntry.answered(CountEntry e, Map<String, dynamic> res, {bool check = false})
      : itemId = e.itemId,
        sku = e.sku,
        itemName = e.itemName,
        uom = e.uom,
        tagCode = e.tagCode,
        entered = true,
        counted = res['qty_counted'] == null ? e.counted : formatQty('${res['qty_counted']}'),
        needsRecount = res['needs_recount'] == true,
        checked = e.checked || check;

  /// B2 offline: what the device foretells after a count kept in the queue (the server says the rest when it gets it).
  CountEntry.kept(this.itemId, this.sku, this.itemName, this.uom, this.tagCode, String this.counted, {this.checked = false})
      : entered = true,
        needsRecount = false;

  final int itemId;
  final String sku;
  final String itemName;
  final String uom;
  final String? tagCode;
  final bool entered;
  final String? counted;
  final bool needsRecount; // moved between two entries: count the whole item again
  final bool checked; // counted a second time (Z81)

  bool get todo => !entered || needsRecount;

  /// The same item or tag in an entry, a target and a list of the server ("items" of a refusal).
  String get key => countKey(tagCode, itemId);

  String label(T t) => tagCode == null ? sku : '$sku · ${t('count.in_tag', {'tag': tagCode})}';
}

String countKey(String? tagCode, int? itemId) => tagCode ?? '$itemId';

/// What is being counted now: an item, or the content of a tag.
class _Target {
  _Target(this.itemId, this.sku, this.name, this.uom, this.tagCode);

  final int? itemId;
  final String sku;
  final String name;
  final String uom;
  final String? tagCode;

  String get key => countKey(tagCode, itemId);
}

enum CountStage { place, item, qty }

/// Counting one place blind (the expected quantity is never shown): place, then item or tag, then the quantity.
/// Before finishing, the items the system has there and nobody entered are listed — enter them, even as 0.
///
/// Counting with a check (Z81, warehouse setting count_check): "Place counted" first lists the
/// items the system has there and nobody entered — look once more and answer each "Not found" (0) or "Skip for now"
/// (stock unchanged); then the items whose total does not match are counted once more, blind. A second entry of an
/// item already entered always asks "add or correct" — Enter does nothing (the old WMS silently added 2 + 3).
class CountPlaceScreen extends StatefulWidget {
  const CountPlaceScreen({super.key, required this.row, this.placeScanned = false});

  final CountRow row;
  final bool placeScanned;

  @override
  State<CountPlaceScreen> createState() => _CountPlaceScreenState();
}

class _CountPlaceScreenState extends State<CountPlaceScreen> with ScanListener, WorkSteps {
  List<CountEntry>? _entries;
  bool _check = false; // the warehouse counts with a check (Z81)
  late CountStage _stage = widget.placeScanned ? CountStage.item : CountStage.place;
  _Target? _target;
  num? _seen; // the total of the target the person saw when choosing it (null = not entered)
  String? _late; // an older step of the target written since then
  bool _checking = false; // the target is counted once more (mode check)
  bool _deciding = false; // step 1: not entered items, each "not found" or "skip for now"
  final _skipped = <String>{};
  List<Map<String, dynamic>>? _toCheck; // step 2: items whose total does not match, from the server
  String _what = ''; // the item of the step being sent (also for "Retry")
  final _qty = TextEditingController();

  CountRow get row => widget.row;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    watchRefusals(_doc, _reloadRefused);
    if (_queue == null) (_queue = App.of(context).session.queue).sentListeners.add(_sentLater);
    if (_entries == null && !busy) _load();
  }

  StepQueue? _queue;

  /// B2 offline: the entry as it was before a count the screen foretold (by step id; null = not on the list).
  final _beforeKept = <String, CountEntry?>{};

  /// B2 offline: a count of the queue the server refused loads the place again; when that load is lost too, the
  /// screen takes back what it foretold of the refused count — a refused total is not shown as counted (gate
  /// 10c6466, seed 589736). The counts kept after it on the same entry are put over it again.
  Future<void> _reloadRefused() async {
    if (await _load() || !mounted || _entries == null) return;
    final steps = [for (final q in App.of(context).session.queue.steps) if (q.doc == _doc) q];
    String keyOf(WorkStep s) => countKey(s.args['tag_code'] as String?, s.args['item_id'] as int?);
    final list = [..._entries!];
    final redone = <String>{};
    for (var i = 0; i < steps.length; i++) {
      final q = steps[i];
      if (q.refused == null || !_beforeKept.containsKey(q.step.id) || !redone.add(keyOf(q.step))) continue;
      final key = keyOf(q.step), before = _beforeKept[q.step.id], at = list.indexWhere((e) => e.key == key);
      if (before != null) {
        at < 0 ? list.add(before) : list[at] = before;
      } else if (at >= 0) {
        list.removeAt(at);
      }
      for (final later in steps.skip(i + 1)) {
        if (later.refused == null && later.step.command == 'count_scan' && later.step.args['qty'] != null &&
            keyOf(later.step) == key) {
          _kept(list, later.step, later.shown);
        }
      }
    }
    setState(() => _entries = list);
  }

  /// B2 offline: a count of this place the queue wrote later; the server wants it counted again (the goods moved
  /// between the count and its arrival, design 20 4.3) — the entry goes back "to count" and the screen says so.
  /// Not when a later count of the same entry still waits in the queue: the screen shows that one, and its own
  /// answer tells (gate 0a84849, seed 28681: "not found" after it was shown "to count" while the server had 0).
  void _sentLater(QueuedStep q, Map<String, dynamic> res) {
    if (!mounted || !q.isOf(_doc)) return;
    String keyOf(WorkStep s) => countKey(s.args['tag_code'] as String?, s.args['item_id'] as int?);
    if (_target case final x? when q.step.command == 'count_scan' && keyOf(q.step) == x.key) {
      _late = q.label ?? '${formatQty('${q.step.args['qty']}')} ${x.uom} · ${x.sku} · ${row.locationCode}';
    }
    if (q.doc != _doc || res['needs_recount'] != true) return;
    if (_queue!.steps.any((p) => p.doc == _doc && p.refused == null && p.step.command == 'count_scan' &&
        p.step.args['qty'] != null && keyOf(p.step) == keyOf(q.step))) {
      return;
    }
    if (!_answered(q.step, res)) return;
    final sku = _entries!.firstWhere((e) => e.key == countKey(q.step.args['tag_code'] as String?, q.step.args['item_id'] as int?));
    fail(t('count.recount', {'sku': sku.label(t)}));
  }

  @override
  void dispose() {
    _queue?.sentListeners.remove(_sentLater);
    _qty.dispose();
    super.dispose();
  }

  Future<Map<String, dynamic>> _get(String path, [Map<String, Object?> query = const {}]) =>
      withSession(context, (s) => s.api!.get(path, token: s.token, query: query));

  /// Loads the entries of the place; false when they could not be loaded (the error is shown) or the round is gone.
  Future<bool> _load() async {
    startBusy();
    try {
      final r = await loadDoc(_doc, () => _get('/v1/work/count/${row.id}'), again: _load);
      if (!mounted) return false;
      if (r['status'] != 'pending' && r['status'] != 'counting') {
        // the round was finished meanwhile (e.g. the answer to "finish" got lost and the list did not reload): every
        // entry would be refused — back to the list, which has the new round if the place is to be counted again
        // a screen already leaving (the answer to "finish" came first) does not pop the list too (receive gate 9a41a2d)
        if (ModalRoute.of(context)?.isCurrent ?? false) {
          Navigator.pop(context, GoneMeanwhile(t('count.round_gone', {'place': row.locationCode})));
        }
        return false;
      }
      learnCodes(_get, r['codes']); // B2: the codes of the place read without a call
      setState(() {
        _check = r['check'] == true;
        final list = [for (final x in r['entries'] as List) CountEntry.fromJson(x as Map<String, dynamic>)];
        // B2 offline: the counts of this place still in the queue are entered here (review run 254)
        for (final q in waitingOf(_doc)) {
          if (q.step.command == 'count_scan' && q.step.args['qty'] != null) _kept(list, q.step, q.shown);
        }
        _entries = list;
      });
      return true;
    } catch (e) {
      fail(e);
      return false;
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  CountEntry? _entryOf(_Target x) =>
      _entries?.where((e) => e.tagCode == x.tagCode && (x.tagCode != null || e.itemId == x.itemId)).firstOrNull;

  num? _countedOf(_Target x) {
    final e = _entryOf(x);
    return e != null && e.entered ? num.parse(e.counted ?? '0') : null;
  }

  bool _inCheck(String key) => _toCheck?.any((i) => countKey(i['tag_code'] as String?, i['item_id'] as int?) == key) ?? false;

  /// Not entered and not yet decided (step 1).
  List<CountEntry> get _undecided =>
      (_entries ?? const <CountEntry>[]).where((e) => e.todo && !_skipped.contains(e.key)).toList();

  @override
  void onScan(Scan scan) {
    if (blocked) return;
    final code = scan.code.trim();
    switch (_stage) {
      case CountStage.place:
        if (code.toUpperCase() != row.locationCode) return fail(t('count.wrong_place', {'place': row.locationCode}));
        setState(() => _stage = CountStage.item);
        ok();
        if (_entries == null) guard(_load); // opened without network: its entries now, or the error stays shown
      case CountStage.item:
      case CountStage.qty:
        guard(() => _scanItem(code));
    }
  }

  /// What the main button (and Enter) does now; null = no main button: an item entered before must be added to or
  /// corrected by a deliberate choice.
  String? _mode() {
    final x = _target;
    if (x == null) return null;
    final before = _entryOf(x);
    if (before != null && before.needsRecount) return 'recount';
    if (_checking) return 'check';
    return before != null && before.entered ? null : 'set';
  }

  /// Keypad: the counted quantity and Enter = the main button (review v16 A2).
  @override
  void onKey(PadKey key) {
    final x = _target;
    if (blocked || _stage != CountStage.qty || x == null) return;
    final mode = _mode();
    qtyKey(key, _qty, () async {
      if (mode == null) return fail(t('count.choose'));
      await _enter(mode);
    });
  }

  /// The server says what the code is (review v19 H1): a tag (also a sticker of another system, Dielňa KOD 12036U3I,
  /// 21.12.) or an item.
  Future<void> _scanItem(String code) async {
    // the place did not load (opened without network): its entries first, or a second entry would not ask "add or
    // correct" (count monkey with Wi-Fi outages)
    if (_entries == null) {
      await _load();
      if (!mounted || _entries == null) return;
    }
    final s = await scanHere(_get, code, context: 'item');
    if (s.isTag) {
      final tag = s.code;
      final known = _entries?.where((e) => e.tagCode == tag).firstOrNull;
      if (known != null) return _select(_Target(known.itemId, known.sku, known.itemName, known.uom, tag));
      final loc = s.kind == 'tag' ? s.location : null;
      if (loc == null) return fail(t('count.unknown_tag', {'code': tag}));
      return _select(_Target(loc['tag_item_id'] as int?, tag, '', '', tag)); // found here, the server moves it
    }
    final items = s.kind == 'item' ? s.items : const <Map<String, dynamic>>[];
    if (items.isEmpty) return fail(isWebLink(code) ? t('scan.web_link') : t('count.unknown_item', {'code': code}));
    final it = items.firstWhere((i) => _entries?.any((e) => e.itemId == i['item_id']) ?? false,
        orElse: () => items.first); // one code, more owners: the one recorded here
    _select(_Target(it['item_id'] as int, '${it['sku']}', '${it['name'] ?? ''}', '${it['uom'] ?? ''}', null));
  }

  void _select(_Target x) {
    if (row.sku != null && x.tagCode == null && x.sku != row.sku) return fail(t('count.out_of_scope', {'sku': row.sku}));
    _target = x;
    _seen = _countedOf(x);
    _late = null;
    final before = _entryOf(x);
    _checking = _inCheck(x.key) && before != null && before.entered && !before.needsRecount;
    _qty.clear(); // blind: never prefilled
    _stage = CountStage.qty;
    ok();
  }

  void _selectEntry(CountEntry e) => _select(_Target(e.itemId, e.sku, e.itemName, e.uom, e.tagCode));

  void _cancel() => setState(() {
        _target = null;
        _checking = false;
        _stage = CountStage.item;
      });

  Future<void> _enter(String mode) async {
    final x = _target!;
    final q = parseQty(_qty.text, zero: true);
    if (q == null) return fail(t('count.bad_qty'));
    final before = _entryOf(x);
    if ((mode == 'add' || mode == 'set') && _countedOf(x) != _seen) {
      // the total changed under the typed quantity, e.g. by the same pieces entered before the place was left: they
      // would be added twice (capability review 448); chosen again, the person sees the new total first
      final late = _late?.split('\n').first;
      _cancel();
      return fail(late == null ? t('err.count_conflict') : t('offline.older_written', {'label': late}));
    }
    final qty = qtyText(q);
    _what = x.sku;
    await _send(WorkStep('count_scan', {
      'count_id': row.countId,
      'location_id': row.locationId,
      'qty': qty,
      if (x.tagCode != null) 'tag_code': x.tagCode else 'item_id': x.itemId,
      'mode': mode,
      if (before != null && before.entered && (mode == 'add' || mode == 'set')) 'from_qty': before.counted,
    }, item: x.itemId));
  }

  /// Step 1: looked once more and it is not there — 0.
  Future<void> _notFound(CountEntry e) async {
    _what = e.label(t);
    await _send(WorkStep('count_scan', {
      'count_id': row.countId,
      'location_id': row.locationId,
      'qty': '0',
      if (e.tagCode != null) 'tag_code': e.tagCode else 'item_id': e.itemId,
      'mode': 'not_found',
    }, item: e.itemId));
  }

  /// Step 1: not counted now — the stock stays as it is.
  Future<void> _skip(CountEntry e) async {
    setState(() => _skipped.add(e.key));
    ok(t('count.skipped_one', {'sku': e.label(t)}));
    await _continue();
  }

  /// B2 offline: the steps of this place in the queue of the device.
  String get _doc => 'count:${row.id}';

  /// A count whose result the device foretells (design 20, 4.1): an item or a tag of the list, or a new item —
  /// not a check (step 2 decides on the server) and not a tag the list does not have (the server may move it here).
  bool _foretold(WorkStep step) {
    if (step.command != 'count_scan' || step.args['mode'] == 'check') return false;
    final tag = step.args['tag_code'] as String?;
    return tag == null ? step.args['item_id'] is int : (_entries?.any((e) => e.tagCode == tag) ?? false);
  }

  Future<void> _send(WorkStep step) async {
    Map<String, dynamic>? r;
    final x = _target;
    final label = step.args['mode'] == 'not_found'
        ? '${t('count.not_found_done', {'sku': _what})} · ${row.locationCode}'
        : '${formatQty('${step.args['qty']}')} ${x?.uom ?? ''} · $_what · ${row.locationCode}';
    await guard(() async =>
        r = _foretold(step) ? await runQueued(step, _doc, label: label, shown: _shown) : await runAfterQueue(step, _doc, label: label));
    if (r == null && heldBack != null && mounted) _cancel(); // an older step did it: "Add" again would count it twice
    if (r == null || !mounted) return;
    final res = r!;
    if (step.command == 'finish_location') return _finished(res);
    final mode = step.args['mode'];
    final key = countKey(step.args['tag_code'] as String?, step.args['item_id'] as int?);
    final uom = _target?.uom ?? '';
    final kept = res['queued'] == true ? _keep(step, x) : null;
    if (kept == null) {
      _answered(step, res, shown: x == null ? null : {'sku': x.sku, 'name': x.name, 'uom': x.uom, 'item_id': x.itemId}); // the list says it even
      // when the reload below is lost — also a new item, not on the list yet
      await guard(_load);
    }
    if (!mounted) return;
    setState(() {
      _target = null;
      _checking = false;
      _stage = CountStage.item;
      if (mode == 'check' || res['needs_recount'] == true) {
        _toCheck?.removeWhere((i) => countKey(i['tag_code'] as String?, i['item_id'] as int?) == key);
      }
    });
    if (res['needs_recount'] == true) return fail(t('count.recount', {'sku': _what}));
    ok(switch (mode) {
      'not_found' => t('count.not_found_done', {'sku': _what}),
      'check' => t('count.checked', {'sku': _what}),
      _ => t('count.entered', {'sku': _what, 'qty': kept ?? formatQty('${res['qty_counted']}'), 'uom': uom}),
    });
    if (mode == 'not_found' || mode == 'check') await _continue(); // a plain count does not finish by itself
  }

  /// The answer of the server to a count of an entry of the list: its total, and "count again" when the goods moved
  /// meanwhile (also a late count from the queue, design 20 4.3). True when it asks to count again.
  bool _answered(WorkStep step, Map<String, dynamic> res, {Map<String, Object?>? shown}) {
    if (step.command != 'count_scan' || res['qty_counted'] == null && res['needs_recount'] == null) return false;
    final key = countKey(step.args['tag_code'] as String?, step.args['item_id'] as int?);
    final list = [...?_entries];
    var i = list.indexWhere((e) => e.key == key);
    if (i < 0 && shown != null && step.args['qty'] != null && _kept(list, step, shown) != null) i = list.length - 1;
    if (i < 0) return false;
    list[i] = CountEntry.answered(list[i], res, check: step.args['mode'] == 'check');
    setState(() => _entries = list);
    return list[i].needsRecount;
  }

  /// A count kept in the queue: the entry as the server will write it (the same sum, design 20, 4.1); returns the sum.
  String _keep(WorkStep step, _Target? x) {
    final list = [...?_entries];
    final key = countKey(step.args['tag_code'] as String?, step.args['item_id'] as int?);
    _beforeKept[step.id] = list.where((e) => e.key == key).firstOrNull;
    final sum = _kept(list, step, x == null ? null : {'sku': x.sku, 'name': x.name, 'uom': x.uom, 'item_id': x.itemId});
    setState(() => _entries = list);
    return sum ?? '';
  }

  /// Puts the entry of a kept count into [list]; null when the item is not known here (no entry and no [shown]).
  static String? _kept(List<CountEntry> list, WorkStep step, Map<String, Object?>? shown) {
    final a = step.args, tag = a['tag_code'] as String?, id = (a['item_id'] ?? shown?['item_id']) as int?;
    final i = list.indexWhere((e) => e.tagCode == tag && (tag != null || e.itemId == id));
    final before = i < 0 ? null : list[i];
    if (before == null && (shown == null || id == null)) return null;
    final q = num.parse('${a['qty']}');
    final add = a['mode'] == 'add' && before != null && before.entered && !before.needsRecount;
    final sum = qtyText(add ? num.parse(before.counted ?? '0') + q : q);
    final e = CountEntry.kept(before?.itemId ?? id!, before?.sku ?? '${shown!['sku']}', before?.itemName ?? '${shown!['name']}',
        before?.uom ?? '${shown!['uom']}', tag, sum);
    i < 0 ? list.add(e) : list[i] = e;
    return sum;
  }

  /// The item of a count, kept with the step in the queue: a new item is shown again after a reload.
  Map<String, Object?>? get _shown => _target == null ? null : {'sku': _target!.sku, 'name': _target!.name, 'uom': _target!.uom, 'item_id': _target!.itemId};

  /// After a step of the check: everything decided (step 1) or counted once more (step 2) — finish again.
  Future<void> _continue() async {
    if (!_check) return;
    if (_deciding && _undecided.isEmpty) {
      setState(() => _deciding = false);
      return _finish();
    }
    if (!_deciding && _toCheck != null && _toCheck!.isEmpty) {
      setState(() => _toCheck = null);
      return _finish();
    }
  }

  void _finished(Map<String, dynamic> res) {
    final place = row.locationCode;
    final unsure = [for (final i in (res['uncertain'] as List?) ?? const []) '${(i as Map)['sku']}'];
    final skipped = res['skipped'] as int? ?? 0;
    final text = switch (res['status']) {
      'done' => t('count.finished', {'place': place}),
      _ when unsure.isNotEmpty => t('count.finished_uncertain', {'place': place, 'skus': unsure.join(', ')}),
      _ when skipped > 0 => t('count.finished_skipped', {'place': place, 'n': skipped}),
      _ => t('count.finished_incomplete', {'place': place}),
    };
    // what the count changed in the stock, item by item (paper test 16.12.: after the check count the difference was
    // written without a word)
    final sku = {for (final e in _entries ?? const <CountEntry>[]) e.itemId: e.sku};
    final changed = [
      for (final ch in (res['changes'] as List?) ?? const [])
        if ((ch as Map)['expected'] != null)
          t('count.changed', {
            'sku': sku[ch['item_id']] ?? '${ch['item_id']}',
            'from': formatQty('${ch['expected']}'),
            'to': formatQty('${ch['counted']}'),
          }),
    ];
    if (ModalRoute.of(context)?.isCurrent ?? false) {
      Navigator.pop(context, changed.isEmpty ? text : '$text\n${changed.join('\n')}');
    }
  }

  @override
  Future<void> onRejected(ApiException e) async {
    // somebody else entered meanwhile: show the new total; no open round: finished meanwhile, back to the list
    if (e.code == 'count_conflict' || e.code == 'not_found') await readAfterRefusal(_load);
    if (!mounted) return;
    // the total may hold these pieces already (an older step written late): chosen again, or one more press of "Add"
    // would count them twice (capability review 450)
    if (e.code == 'count_conflict') _cancel();
    if (_target case final x?) _seen = _countedOf(x); // told by the refusal
    final data = e.data;
    final items = data is Map ? [for (final i in (data['items'] as List?) ?? const []) (i as Map).cast<String, dynamic>()] : null;
    // the reload failed: its error stays shown, not a question about entries the screen does not have
    if (e.code == 'count_open') {           // step 1 (the server knows of an item the list did not have yet)
      if (!await _load() || !mounted) return;
      setState(() => _deciding = true);
      warn(t('count.missing_q', {'n': _undecided.length}));
    } else if (e.code == 'count_check' && items != null) {   // step 2
      if (!await _load() || !mounted) return;
      setState(() => _toCheck = items);
      // which items, not just how many (paper test 16.12.: "Count mismatch: 1" — one what?)
      warn(t('count.check_items', {'skus': [for (final i in items) '${i['sku'] ?? i['item_id']}'].join(', ')}));
    }
  }

  @override
  Future<void> retry() async {
    final step = pending;
    if (step != null) return _send(step);
    if (refusalUnread && await _load() && mounted) setState(() => error = null);
  }

  /// A refused count whose load was lost: what the screen took back is not read from the server.
  @override
  bool get canReload => refusalUnread && !busy;

  Future<void> _finish() async {
    // opened without network: what the place holds first — else "finish" would not ask about the items not counted
    // (gate 3be4da9, seed 803767)
    if (_entries == null && !await _load()) return;
    if (!mounted) return;
    if (_check) {
      final open = _undecided;
      if (open.isNotEmpty) {
        setState(() => _deciding = true);
        warn(t('count.missing_q', {'n': open.length}));
        return;
      }
      _deciding = false;
    } else {
      final todo = (_entries ?? const <CountEntry>[]).where((e) => e.todo).toList();
      if (todo.isNotEmpty) {
        final yes = await askYesNo(t('count.finish_incomplete_q', {'n': todo.length}));
        if (yes != true || !mounted) return;
      }
    }
    final partial = _check && (_entries ?? const <CountEntry>[]).any((e) => e.todo && _skipped.contains(e.key));
    await _send(WorkStep('finish_location',
        {'count_id': row.countId, 'location_id': row.locationId, if (partial) 'partial': true}));
  }

  String _prompt() => switch (_stage) {
        CountStage.place => t('count.scan_this_place', {'place': row.locationCode}),
        CountStage.item => t('count.scan_item'),
        CountStage.qty => t('count.enter_qty'),
      };

  ScanBar _scanBar() => switch (_stage) {
        CountStage.place => ScanBar(prompt: _prompt(), kind: ScanKind.location, target: row.locationCode),
        CountStage.item => ScanBar(prompt: _prompt(), kind: ScanKind.article, title: t('count.l.item')),
        CountStage.qty => ScanBar(prompt: _prompt(), kind: ScanKind.count, hint: t('count.hint_item'),
            title: _target?.sku ?? ''),
      };

  Widget _qtyLabel(String text, String uom) => ListenableBuilder(
        listenable: _qty,
        builder: (_, _) => Text('$text ${_qty.text} ${_qty.text.isEmpty ? '' : uom}'.trim(), overflow: TextOverflow.ellipsis),
      );

  Widget _todoCard(CountEntry e) {
    final c = context.stowColors;
    final muted = Theme.of(context).colorScheme.onSurfaceVariant;
    final skipped = _skipped.contains(e.key);
    return ListCard(
      key: Key('count.todo.${e.key}'),
      onTap: blocked ? null : () => _selectEntry(e),
      leading: Icon(e.needsRecount ? Icons.sync_problem : (skipped ? Icons.skip_next : Icons.radio_button_unchecked),
          color: e.needsRecount ? c.warn : muted),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text(e.label(t), style: monoStyle(context, 18)),
        Text(e.needsRecount ? t('count.recount_short') : (skipped ? t('count.skipped') : e.itemName),
            style: TextStyle(fontSize: 15, color: e.needsRecount ? c.warn : muted)),
        if (_deciding && !skipped)
          Padding(
            padding: const EdgeInsets.only(top: 8),
            child: Wrap(spacing: 8, runSpacing: 8, children: [
              OutlinedButton.icon(
                key: Key('count.not_found.${e.key}'),
                onPressed: blocked ? null : () => _notFound(e),
                icon: const Icon(Icons.search_off),
                label: Text(t('count.not_found')),
              ),
              OutlinedButton.icon(
                key: Key('count.skip.${e.key}'),
                onPressed: blocked ? null : () => _skip(e),
                icon: const Icon(Icons.skip_next),
                label: Text(t('count.skip')),
              ),
            ]),
          ),
      ]),
    );
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final c = context.stowColors;
    final entries = _entries ?? const <CountEntry>[];
    final todo = entries.where((e) => e.todo).toList();
    final check = entries.where((e) => !e.todo && _inCheck(e.key)).toList();
    final done = entries.where((e) => !e.todo && !_inCheck(e.key)).toList();
    final x = _target;
    final before = x == null ? null : _entryOf(x);
    final mode = _mode();
    return WorkScaffold(
      title: t('count.sub', {'no': row.countId}),
      docNo: row.locationCode,
      busy: busy,
      error: error,
      messages: messages(theme),
      scanBar: _scanBar(),
      body: ListView(
        padding: const EdgeInsets.all(StowSizes.screenPadding),
        children: [
          if (row.sku != null)
            Padding(
              padding: const EdgeInsets.only(bottom: 8),
              child: Row(children: [
                Icon(Icons.filter_alt, color: c.articleText),
                Text(' ${t('count.only', {'sku': row.sku})}',
                    style: TextStyle(fontSize: 17, fontWeight: FontWeight.w700, color: c.articleText)),
              ]),
            ),
          if (_stage == CountStage.qty && x != null) _entry(x, before),
          if (_stage != CountStage.place) ...[
            if (check.isNotEmpty) ...[
              const SizedBox(height: 16),
              FieldLabel(t('count.check_title')),
              for (final e in check)
                ListCard(
                  key: Key('count.check.${e.key}'),
                  onTap: blocked ? null : () => _selectEntry(e),
                  leading: Icon(Icons.rule, color: c.warn),
                  child: Text(e.label(t), style: monoStyle(context, 18)), // blind: the first total is not shown
                ),
            ],
            if (todo.isNotEmpty) ...[
              const SizedBox(height: 16),
              FieldLabel(t(_deciding ? 'count.missing_title' : (_check ? 'count.todo_check' : 'count.todo'))),
              for (final e in todo) _todoCard(e),
            ],
            if (done.isNotEmpty) ...[
              const SizedBox(height: 16),
              FieldLabel(t('count.done_list')),
              for (final e in done)
                ListCard(
                  key: Key('count.done.${e.key}'),
                  onTap: blocked ? null : () => _selectEntry(e),
                  leading: Icon(Icons.check_circle, color: c.done),
                  trailing: Text('${e.counted} ${e.uom}', style: const TextStyle(fontSize: 22, fontWeight: FontWeight.w900)),
                  child: Text(e.label(t), style: monoStyle(context, 18)),
                ),
            ],
          ],
        ],
      ),
      secondary: [
        if (_stage == CountStage.qty && x != null)
          OutlinedButton.icon(
            key: const Key('count.cancel'),
            onPressed: blocked ? null : _cancel,
            icon: const Icon(Icons.close),
            label: Text(t('put.cancel')),
          ),
        if (_stage == CountStage.qty && x != null && mode == null) ...[
          // entered before: add or correct, both on purpose (Enter does nothing)
          OutlinedButton.icon(
            key: const Key('count.add'),
            onPressed: blocked ? null : () => _enter('add'),
            icon: const Icon(Icons.add),
            label: _qtyLabel(t('count.add'), x.uom),
          ),
          OutlinedButton.icon(
            key: const Key('count.set'),
            onPressed: blocked ? null : () => _enter('set'),
            icon: const Icon(Icons.edit),
            label: _qtyLabel(t('count.set'), x.uom),
          ),
        ],
        if (_stage == CountStage.item)
          OutlinedButton.icon(
            key: const Key('count.finish'),
            onPressed: blocked ? null : _finish,
            icon: const Icon(Icons.task_alt),
            label: Text(t('count.finish')),
          ),
      ],
      primary: _stage == CountStage.qty && x != null && mode != null
          ? FilledButton.icon(
              key: Key(switch (mode) { 'recount' => 'count.recount_btn', 'check' => 'count.check_btn', _ => 'count.confirm' }),
              onPressed: blocked ? null : () => _enter(mode),
              icon: Icon(mode == 'recount' ? Icons.done_all : Icons.check),
              label: switch (mode) {
                'recount' => Text(t('count.recount_btn'), overflow: TextOverflow.ellipsis),
                'check' => _qtyLabel(t('count.check_btn').toUpperCase(), x.uom),
                _ => _qtyLabel(t('put.confirm').toUpperCase(), x.uom),
              },
            )
          : null,
    );
  }

  Widget _note(String text, {Key? key}) {
    final c = context.stowColors;
    return Container(
      key: key,
      margin: const EdgeInsets.only(bottom: 12),
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(
          color: c.warnContainer, borderRadius: BorderRadius.circular(StowSizes.radiusButton),
          border: Border.all(color: c.warn, width: 2)),
      child: Row(children: [
        Icon(Icons.warning, color: c.warn),
        const SizedBox(width: 8),
        Expanded(child: Text(text,
            style: TextStyle(fontSize: 17, fontWeight: FontWeight.w700, color: c.onWarnContainer))),
      ]),
    );
  }

  Widget _entry(_Target x, CountEntry? before) {
    final recount = before != null && before.needsRecount;
    final again = before != null && before.entered && !recount;
    return TaskCard(children: [
      if (recount) _note(t('count.recount', {'sku': x.sku})),
      if (_checking) _note(t('count.check_card'), key: const Key('count.check_note')),
      Row(children: [
        Icon(Icons.view_week, size: 30, color: context.stowColors.articleText),
        const SizedBox(width: 10),
        Expanded(
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(x.sku, key: const Key('count.sku'), style: monoStyle(context, 26, context.stowColors.articleText)),
            if (x.name.isNotEmpty) Text(x.name, style: const TextStyle(fontSize: 18)),
            if (x.tagCode != null) Text(t('count.in_tag', {'tag': x.tagCode}), style: const TextStyle(fontSize: 16)),
          ]),
        ),
      ]),
      if (again && !_checking)  // the check is blind also to the first total
        Padding(
          padding: const EdgeInsets.only(top: 8),
          child: Text(t('count.so_far', {'qty': before.counted, 'uom': before.uom}),
              key: const Key('count.so_far'), style: const TextStyle(fontSize: 17, fontWeight: FontWeight.w700)),
        ),
      if (again && !_checking)
        Text(t('count.add_or_set'), key: const Key('count.add_or_set'), style: const TextStyle(fontSize: 16)),
      const SizedBox(height: 12),
      QtyField(controller: _qty, uom: x.uom, fieldKey: const Key('count.qty')),
    ]);
  }
}
